"""Resumable A-share daily warehouse with annual Parquet consolidation."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from stock_backtester.data.calendar import fetch_a_share_trading_calendar
from stock_backtester.data.cleaning import CORE_COLUMNS, REQUIRED_SOURCE_COLUMNS, clean_daily_data
from stock_backtester.data.provider import AkShareProvider, DailyDataProvider
from stock_backtester.data.universe import UniverseSnapshot, fetch_a_share_universe
from stock_backtester.data.validation import validate_daily_data
from stock_backtester.exceptions import DataDownloadError, DataValidationError

WAREHOUSE_SCHEMA_VERSION = 2
SOURCE_COLUMN_ORDER = ["日期", "股票代码", "开盘", "最高", "最低", "收盘", "成交量", "成交额"]


@dataclass(frozen=True)
class SymbolSyncResult:
    symbol: str
    status: str
    row_count: int = 0
    actual_start: str | None = None
    actual_end: str | None = None
    provider_interface: str | None = None
    validation_warnings: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class WarehouseSyncResult:
    manifest_path: Path
    validation_path: Path
    universe_path: Path
    dataset_version: str
    requested: int
    succeeded: int
    reused: int
    failed: int
    failures: tuple[SymbolSyncResult, ...]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_csv(data: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    data.to_csv(temporary, index=False, encoding="utf-8-sig")
    temporary.replace(path)


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _atomic_parquet(data: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    data.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)


def _raw_root(output_dir: Path, adjust: str) -> Path:
    if adjust == "none":
        return output_dir / "raw" / "daily_unadjusted" / "provider=akshare"
    return output_dir / "raw" / "provider=akshare" / f"adjust={adjust}"


def _raw_path(output_dir: Path, adjust: str, symbol: str) -> Path:
    return _raw_root(output_dir, adjust) / f"{symbol}.csv"


def _manifest_path(output_dir: Path, adjust: str) -> Path:
    if adjust == "qfq":
        return output_dir / "metadata" / "manifest.json"
    return output_dir / "metadata" / "manifests" / f"daily_adjust={adjust}.json"


def _coverage_path(output_dir: Path, adjust: str, symbol: str) -> Path:
    return output_dir / "metadata" / "coverage" / f"adjust={adjust}" / f"{symbol}.json"


def _read_coverage(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _read_existing_raw(path: Path) -> pd.DataFrame | None:
    if not path.is_file():
        return None
    return pd.read_csv(path, dtype={"股票代码": "string"})


def _date_range(data: pd.DataFrame) -> tuple[str | None, str | None]:
    dates = pd.to_datetime(data["日期"], errors="coerce").dropna()
    if dates.empty:
        return None, None
    return dates.min().date().isoformat(), dates.max().date().isoformat()


def _merge_raw(existing: pd.DataFrame | None, downloaded: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(REQUIRED_SOURCE_COLUMNS - set(downloaded.columns))
    if missing:
        raise DataDownloadError(f"下载数据缺少字段：{', '.join(missing)}")
    new_core = downloaded.loc[:, SOURCE_COLUMN_ORDER].copy()
    combined = new_core if existing is None else pd.concat([existing, new_core], ignore_index=True)
    combined["股票代码"] = combined["股票代码"].astype("string").str.zfill(6)
    combined["_date"] = pd.to_datetime(combined["日期"], errors="coerce")
    combined["日期"] = combined["_date"].dt.strftime("%Y-%m-%d")
    combined = (
        combined.sort_values("_date", kind="stable")
        .drop_duplicates("_date", keep="last")
        .drop(columns="_date")
        .reset_index(drop=True)
    )
    return combined.loc[:, SOURCE_COLUMN_ORDER]


def _sync_symbol(
    *,
    output_dir: Path,
    symbol: str,
    start_date: date,
    end_date: date,
    adjust: str,
    retries: int,
    provider_factory: Callable[[], DailyDataProvider],
    adopt_existing_coverage: bool,
) -> SymbolSyncResult:
    raw_path = _raw_path(output_dir, adjust, symbol)
    coverage_path = _coverage_path(output_dir, adjust, symbol)
    existing = _read_existing_raw(raw_path)
    existing_start: str | None = None
    existing_end: str | None = None
    if existing is not None:
        existing_start, existing_end = _date_range(existing)
        existing_report = validate_daily_data(
            clean_daily_data(existing).loc[:, CORE_COLUMNS],
            expected_symbol=symbol,
        )
        coverage = _read_coverage(coverage_path)
        coverage_covers = False
        if coverage is not None:
            try:
                coverage_covers = (
                    date.fromisoformat(str(coverage["request_start_date"])) <= start_date
                    and date.fromisoformat(str(coverage["request_end_date"])) >= end_date
                )
            except (KeyError, ValueError):
                coverage_covers = False
        date_range_covers = (
            existing_start is not None
            and existing_end is not None
            and date.fromisoformat(existing_start) <= start_date
            and date.fromisoformat(existing_end) >= end_date
        )
        if existing_report.is_valid and (
            coverage_covers or date_range_covers or adopt_existing_coverage
        ):
            if adopt_existing_coverage and not coverage_covers:
                _atomic_json(
                    coverage_path,
                    {
                        "request_start_date": start_date.isoformat(),
                        "request_end_date": end_date.isoformat(),
                        "actual_start_date": existing_start,
                        "actual_end_date": existing_end,
                        "provider_interface": "adopted_existing_raw",
                        "updated_at": datetime.now(UTC).isoformat(),
                    },
                )
            return SymbolSyncResult(
                symbol,
                "reused",
                len(existing),
                existing_start,
                existing_end,
                "local",
                tuple(issue.code for issue in existing_report.warnings),
            )
        if not existing_report.is_valid:
            existing = None
            existing_end = None

    fetch_start = start_date
    if existing_end is not None:
        fetch_start = max(start_date, date.fromisoformat(existing_end) - timedelta(days=14))

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        provider = provider_factory()
        try:
            downloaded = provider.fetch_daily(symbol, fetch_start, end_date, adjust)
            merged = _merge_raw(existing, downloaded)
            cleaned = clean_daily_data(merged).loc[:, CORE_COLUMNS]
            report = validate_daily_data(cleaned, expected_symbol=symbol)
            if not report.is_valid:
                codes = ", ".join(issue.code for issue in report.errors)
                raise DataValidationError(f"数据校验失败：{codes}")
            _atomic_csv(merged, raw_path)
            actual_start, actual_end = _date_range(merged)
            _atomic_json(
                coverage_path,
                {
                    "request_start_date": start_date.isoformat(),
                    "request_end_date": end_date.isoformat(),
                    "actual_start_date": actual_start,
                    "actual_end_date": actual_end,
                    "provider": {
                        "name": provider.provider_name,
                        "version": provider.provider_version,
                        "interface": provider.interface_name,
                    },
                    "updated_at": datetime.now(UTC).isoformat(),
                },
            )
            return SymbolSyncResult(
                symbol,
                "downloaded",
                len(merged),
                actual_start,
                actual_end,
                provider.interface_name,
                tuple(issue.code for issue in report.warnings),
            )
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(2**attempt, 8))

    return SymbolSyncResult(symbol, "failed", error=str(last_error))


def _parquet_schema() -> pa.Schema:
    return pa.schema(
        [
            pa.field("date", pa.timestamp("ns")),
            pa.field("symbol", pa.string()),
            pa.field("open", pa.float64()),
            pa.field("high", pa.float64()),
            pa.field("low", pa.float64()),
            pa.field("close", pa.float64()),
            pa.field("volume", pa.float64()),
            pa.field("amount", pa.float64()),
        ]
    )


def _rebuild_annual_parquet(
    output_dir: Path,
    *,
    adjust: str,
    start_date: date,
    end_date: date,
) -> dict[str, dict[str, object]]:
    raw_root = _raw_root(output_dir, adjust)
    processed_root = (
        output_dir / "processed" / "daily_unadjusted"
        if adjust == "none"
        else output_dir / "processed" / "daily" / f"adjust={adjust}"
    )
    processed_root.mkdir(parents=True, exist_ok=True)

    writers: dict[int, pq.ParquetWriter] = {}
    temporary_paths: dict[int, Path] = {}
    row_counts: dict[int, int] = {}
    schema = _parquet_schema()
    try:
        for raw_path in sorted(raw_root.glob("*.csv")):
            raw = pd.read_csv(raw_path, dtype={"股票代码": "string"})
            cleaned = clean_daily_data(raw).loc[:, CORE_COLUMNS]
            cleaned = cleaned[
                (cleaned["date"].dt.date >= start_date) & (cleaned["date"].dt.date <= end_date)
            ].copy()
            if cleaned.empty:
                continue
            cleaned["symbol"] = cleaned["symbol"].astype("string")
            for column in ("open", "high", "low", "close", "volume", "amount"):
                cleaned[column] = cleaned[column].astype("float64")

            for year, year_data in cleaned.groupby(cleaned["date"].dt.year, sort=True):
                year_value = int(year)
                if year_value not in writers:
                    year_dir = processed_root / f"year={year_value}"
                    year_dir.mkdir(parents=True, exist_ok=True)
                    temporary = year_dir / f".data.parquet.{uuid.uuid4().hex}.tmp"
                    temporary_paths[year_value] = temporary
                    writers[year_value] = pq.ParquetWriter(
                        temporary,
                        schema,
                        compression="zstd",
                    )
                    row_counts[year_value] = 0
                table = pa.Table.from_pandas(
                    year_data.loc[:, CORE_COLUMNS],
                    schema=schema,
                    preserve_index=False,
                )
                writers[year_value].write_table(table)
                row_counts[year_value] += len(year_data)
    except Exception:
        for writer in writers.values():
            writer.close()
        for path in temporary_paths.values():
            path.unlink(missing_ok=True)
        raise
    else:
        for writer in writers.values():
            writer.close()

    artifacts: dict[str, dict[str, object]] = {}
    for year, temporary in sorted(temporary_paths.items()):
        final_path = temporary.parent / "data.parquet"
        temporary.replace(final_path)
        relative = str(final_path.relative_to(output_dir))
        artifacts[str(year)] = {
            "path": relative,
            "rows": row_counts[year],
            "sha256": _sha256(final_path),
        }
    return artifacts


def _dataset_version(
    universe_hash: str,
    calendar_hash: str,
    yearly: dict[str, dict[str, object]],
) -> str:
    digest = hashlib.sha256()
    digest.update(universe_hash.encode())
    digest.update(calendar_hash.encode())
    for year, artifact in sorted(yearly.items()):
        digest.update(year.encode())
        digest.update(str(artifact["sha256"]).encode())
    return f"sha256:{digest.hexdigest()}"


def sync_daily_warehouse(
    output_dir: str | Path,
    *,
    start_date: date,
    end_date: date,
    adjust: str = "qfq",
    symbols: Sequence[str] | None = None,
    statuses: Sequence[str] | None = None,
    include_delisted: bool = True,
    workers: int = 4,
    retries: int = 2,
    provider_factory: Callable[[], DailyDataProvider] = AkShareProvider,
    universe_loader: Callable[..., UniverseSnapshot] = fetch_a_share_universe,
    calendar_loader: Callable[[date, date], pd.DataFrame] = fetch_a_share_trading_calendar,
    adopt_existing_coverage: bool = False,
    progress: Callable[[int, int, SymbolSyncResult], None] | None = None,
    now: Callable[[], datetime] | None = None,
) -> WarehouseSyncResult:
    """Synchronize raw symbol files, then atomically rebuild annual Parquet files."""

    if start_date > end_date:
        raise DataDownloadError("仓库开始日期不能晚于结束日期")
    if adjust not in {"none", "qfq", "hfq"}:
        raise DataDownloadError("仓库复权方式必须是 none、qfq 或 hfq")
    if workers <= 0 or retries < 0:
        raise DataDownloadError("并发数必须大于零，重试次数不能为负数")
    if statuses is not None:
        unknown_statuses = sorted(set(statuses) - {"listed", "delisted", "explicit"})
        if unknown_statuses:
            raise DataDownloadError(f"未知股票状态：{', '.join(unknown_statuses)}")

    root = Path(output_dir).expanduser().resolve()
    clock = now or (lambda: datetime.now(UTC))
    started_at = clock().astimezone(UTC)
    batch_id = started_at.strftime("%Y%m%dT%H%M%SZ")
    provider_probe = provider_factory()
    provider_metadata = {
        "name": provider_probe.provider_name,
        "version": provider_probe.provider_version,
    }

    if symbols is None:
        universe = universe_loader(include_delisted=include_delisted, start_date=start_date)
        universe_data = universe.data.copy()
    else:
        normalized_symbols = tuple(dict.fromkeys(str(item).strip().zfill(6) for item in symbols))
        universe_data = pd.DataFrame(
            {
                "symbol": normalized_symbols,
                "name": [""] * len(normalized_symbols),
                "exchange": [""] * len(normalized_symbols),
                "status": ["explicit"] * len(normalized_symbols),
                "source": ["cli"] * len(normalized_symbols),
                "list_date": [None] * len(normalized_symbols),
                "delist_date": [None] * len(normalized_symbols),
            }
        )
        universe = UniverseSnapshot(universe_data, ("cli",), ())

    listing_dates = pd.to_datetime(universe_data["list_date"], errors="coerce")
    delisting_dates = pd.to_datetime(universe_data["delist_date"], errors="coerce")
    universe_data = universe_data[
        (listing_dates.isna() | (listing_dates <= pd.Timestamp(end_date)))
        & (delisting_dates.isna() | (delisting_dates >= pd.Timestamp(start_date)))
    ].reset_index(drop=True)
    if statuses is not None:
        universe_data = universe_data[universe_data["status"].isin(statuses)].reset_index(drop=True)
    if universe_data.empty:
        raise DataDownloadError("指定日期区间内没有可同步的目标股票")

    warehouse_universe_data = universe_data.copy()
    manifest_sources = list(universe.sources)
    manifest_path = _manifest_path(root, adjust)
    previous_manifest_path = manifest_path
    if not previous_manifest_path.is_file():
        previous_manifest_path = root / "metadata" / "manifest.json"
    is_subset_sync = symbols is not None or statuses is not None
    if is_subset_sync and previous_manifest_path.is_file():
        try:
            previous_manifest = json.loads(previous_manifest_path.read_text(encoding="utf-8"))
            previous_universe_path = root / str(previous_manifest["universe"]["path"])
            previous_universe = pd.read_csv(
                previous_universe_path,
                dtype={"symbol": "string"},
            )
            warehouse_universe_data = (
                pd.concat([universe_data, previous_universe], ignore_index=True)
                .drop_duplicates("symbol", keep="last")
                .sort_values("symbol")
                .reset_index(drop=True)
            )
            manifest_sources = list(
                dict.fromkeys(
                    [*previous_manifest["universe"].get("sources", []), *manifest_sources]
                )
            )
        except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            universe = UniverseSnapshot(
                universe.data,
                universe.sources,
                (*universe.warnings, f"无法继承已有 universe：{exc}"),
            )

    universe_dir = root / "metadata" / "universe"
    universe_path = universe_dir / f"{batch_id}.csv"
    _atomic_csv(warehouse_universe_data, universe_path)
    universe_hash = _sha256(universe_path)

    calendar = calendar_loader(start_date, end_date)
    if "date" not in calendar.columns:
        raise DataDownloadError("交易日历缺少 date 字段")
    calendar = calendar.loc[:, ["date"]].copy()
    calendar["date"] = pd.to_datetime(calendar["date"], errors="coerce")
    calendar = calendar.dropna().drop_duplicates("date").sort_values("date").reset_index(drop=True)
    if calendar.empty:
        raise DataDownloadError("交易日历为空")
    calendar_path = root / "metadata" / "trading_calendar.parquet"
    _atomic_parquet(calendar, calendar_path)
    calendar_hash = _sha256(calendar_path)

    symbol_list = universe_data["symbol"].astype(str).tolist()
    symbol_start_dates: dict[str, date] = {}
    symbol_end_dates: dict[str, date] = {}
    for row in universe_data.itertuples(index=False):
        parsed_list_date = pd.to_datetime(row.list_date, errors="coerce")
        parsed_delist_date = pd.to_datetime(row.delist_date, errors="coerce")
        effective_start = start_date
        effective_end = end_date
        if not pd.isna(parsed_list_date):
            effective_start = max(start_date, parsed_list_date.date())
        if not pd.isna(parsed_delist_date):
            effective_end = min(end_date, parsed_delist_date.date())
        symbol_start_dates[str(row.symbol)] = effective_start
        symbol_end_dates[str(row.symbol)] = effective_end

    results: list[SymbolSyncResult] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(
                _sync_symbol,
                output_dir=root,
                symbol=symbol,
                start_date=symbol_start_dates[symbol],
                end_date=symbol_end_dates[symbol],
                adjust=adjust,
                retries=retries,
                provider_factory=provider_factory,
                adopt_existing_coverage=adopt_existing_coverage,
            ): symbol
            for symbol in symbol_list
        }
        for completed, future in enumerate(as_completed(futures), start=1):
            result = future.result()
            results.append(result)
            if progress is not None:
                progress(completed, len(futures), result)

    yearly = _rebuild_annual_parquet(
        root,
        adjust=adjust,
        start_date=start_date,
        end_date=end_date,
    )
    version = _dataset_version(universe_hash, calendar_hash, yearly)
    failures = tuple(result for result in results if result.status == "failed")
    validation_warnings = [
        {
            "symbol": result.symbol,
            "codes": list(result.validation_warnings),
        }
        for result in results
        if result.validation_warnings
    ]
    provider_interfaces = dict(
        sorted(
            Counter(
                result.provider_interface
                for result in results
                if result.provider_interface is not None and result.status != "failed"
            ).items()
        )
    )
    validation_path = root / "metadata" / "validation" / f"{batch_id}.json"
    validation_payload: dict[str, object] = {
        "batch_id": batch_id,
        "requested": len(results),
        "downloaded": sum(result.status == "downloaded" for result in results),
        "reused": sum(result.status == "reused" for result in results),
        "failed": len(failures),
        "warning_symbols": len(validation_warnings),
        "provider_interfaces": provider_interfaces,
        "universe_warnings": list(universe.warnings),
        "validation_warnings": validation_warnings,
        "failures": [result.__dict__ for result in failures],
    }
    _atomic_json(validation_path, validation_payload)

    manifest: dict[str, object] = {
        "warehouse_schema_version": WAREHOUSE_SCHEMA_VERSION,
        "dataset_version": version,
        "created_at": started_at.isoformat(),
        "completed_at": clock().astimezone(UTC).isoformat(),
        "request": {
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "period": "daily",
            "adjust": adjust,
            "statuses": list(statuses) if statuses is not None else None,
        },
        "provider": provider_metadata,
        "trading_calendar": {
            "path": str(calendar_path.relative_to(root)),
            "source": "AKShare tool_trade_date_hist_sina",
            "start_date": calendar["date"].min().date().isoformat(),
            "end_date": calendar["date"].max().date().isoformat(),
            "count": len(calendar),
            "sha256": calendar_hash,
        },
        "universe": {
            "path": str(universe_path.relative_to(root)),
            "sha256": universe_hash,
            "sources": manifest_sources,
            "include_delisted": include_delisted,
            "count": len(warehouse_universe_data),
            "warnings": list(universe.warnings),
            "limitation": (
                "Current A shares plus AKShare-reported Shanghai/Shenzhen suspended or "
                "terminated A shares; point-in-time membership, historical names, and exact "
                "event classification are not guaranteed complete."
            ),
        },
        "sync": {
            "downloaded": sum(result.status == "downloaded" for result in results),
            "reused": sum(result.status == "reused" for result in results),
            "failed": len(failures),
            "warning_symbols": len(validation_warnings),
            "provider_interfaces": provider_interfaces,
            "validation_report": str(validation_path.relative_to(root)),
            "coverage_root": str(
                (root / "metadata" / "coverage" / f"adjust={adjust}").relative_to(root)
            ),
        },
        "processed": yearly,
    }
    _atomic_json(manifest_path, manifest)

    return WarehouseSyncResult(
        manifest_path=manifest_path,
        validation_path=validation_path,
        universe_path=universe_path,
        dataset_version=version,
        requested=len(results),
        succeeded=sum(result.status == "downloaded" for result in results),
        reused=sum(result.status == "reused" for result in results),
        failed=len(failures),
        failures=failures,
    )
