"""Point-in-time research facts: adjustment factors, actions, status and indices."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd

from stock_backtester.data.cleaning import clean_daily_data
from stock_backtester.data.delisting_overrides import (
    DELISTING_SETTLEMENT_OVERRIDES,
    FORCED_DELISTING_TRANSFER_SOURCES,
)
from stock_backtester.exceptions import DataDownloadError

DIVIDEND_COLUMNS = [
    "symbol",
    "ex_date",
    "record_date",
    "cash_per_share",
    "announcement_date",
    "source",
]
SPLIT_COLUMNS = [
    "symbol",
    "ex_date",
    "record_date",
    "share_multiplier",
    "stock_dividend_per_share",
    "capitalization_per_share",
    "announcement_date",
    "source",
]
RIGHTS_COLUMNS = [
    "symbol",
    "record_date",
    "payment_start_date",
    "payment_end_date",
    "listing_date",
    "rights_per_share",
    "subscription_price",
    "source",
]
MERGER_COLUMNS = [
    "symbol",
    "event_date",
    "settlement_type",
    "cash_per_share",
    "replacement_symbol",
    "replacement_ratio",
    "source",
]
DELISTING_COLUMNS = [
    "symbol",
    "name",
    "exchange",
    "list_date",
    "last_trading_date",
    "delist_date",
    "settlement_type",
    "cash_per_share",
    "replacement_symbol",
    "replacement_ratio",
    "recovery_rate",
    "source",
]
STATUS_COLUMNS = [
    "symbol",
    "effective_from",
    "effective_to",
    "security_name",
    "status",
    "is_st",
    "is_delisting_period",
    "is_tradable",
    "eligible_for_buy",
    "price_limit_ratio",
    "price_limit_up_ratio",
    "price_limit_down_ratio",
    "price_limit_reason",
    "history_complete",
    "source",
]
INDEX_COLUMNS = [
    "index_code",
    "symbol",
    "weight",
    "effective_from",
    "effective_to",
    "observed_at",
    "history_complete",
    "source",
]
NORMALIZED_ACTION_COLUMNS = [
    "event_date",
    "listing_date",
    "symbol",
    "event_type",
    "cash_per_share",
    "share_multiplier",
    "settlement_type",
    "replacement_symbol",
    "replacement_ratio",
    "recovery_rate",
    "rights_per_share",
    "subscription_price",
    "source",
]


@dataclass(frozen=True)
class ResearchDataResult:
    manifest_path: Path
    adjustment_rows: int
    dividend_rows: int
    split_rows: int
    rights_rows: int
    delisting_rows: int
    status_rows: int
    index_rows: int


@dataclass(frozen=True)
class SecurityStatusSyncResult:
    requested: int
    succeeded: int
    failed: int
    interval_rows: int
    status_rows: int
    manifest_path: Path


@dataclass(frozen=True)
class IndexHistorySyncResult:
    requested_snapshots: int
    succeeded_snapshots: int
    failed_snapshots: int
    membership_rows: int
    manifest_path: Path


@dataclass(frozen=True)
class ResearchAuditResult:
    report_path: Path
    blocking_issues: tuple[str, ...]
    warnings: tuple[str, ...]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parquet_row_count(path: Path) -> int:
    import pyarrow.parquet as pq

    return int(pq.ParquetFile(path).metadata.num_rows)


def _atomic_parquet(data: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    data.to_parquet(temporary, index=False, compression="zstd")
    temporary.replace(path)


def _atomic_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def audit_research_data(output_dir: str | Path) -> ResearchAuditResult:
    """Audit local research facts without downloading or changing source facts."""

    root = Path(output_dir).expanduser().resolve()
    blocking: list[str] = []
    warnings: list[str] = []
    counts: dict[str, object] = {}

    action_files = {
        "dividends": (root / "corporate_actions/dividends.parquet", DIVIDEND_COLUMNS),
        "splits": (root / "corporate_actions/splits.parquet", SPLIT_COLUMNS),
        "rights": (root / "corporate_actions/rights.parquet", RIGHTS_COLUMNS),
        "mergers": (root / "corporate_actions/mergers.parquet", MERGER_COLUMNS),
        "delistings": (root / "corporate_actions/delistings.parquet", DELISTING_COLUMNS),
    }
    actions: dict[str, pd.DataFrame] = {}
    for name, (path, expected_columns) in action_files.items():
        if not path.is_file():
            blocking.append(f"缺少公司行为文件：{path.relative_to(root)}")
            continue
        actions[name] = pd.read_parquet(path)
        counts[f"{name}_rows"] = len(actions[name])
        missing = sorted(set(expected_columns) - set(actions[name].columns))
        if missing:
            blocking.append(f"{name} 表缺少字段：{', '.join(missing)}")

    delistings = actions.get("delistings")
    if delistings is not None:
        missing = sorted(set(DELISTING_COLUMNS) - set(delistings.columns))
        if missing:
            blocking.append(f"退市表缺少字段：{', '.join(missing)}")
        else:
            settlement_counts = {
                str(key): int(value)
                for key, value in delistings["settlement_type"]
                .fillna("unresolved")
                .value_counts()
                .items()
            }
            counts["delisting_settlement_counts"] = settlement_counts
            unresolved = settlement_counts.get("unresolved", 0)
            if unresolved:
                warnings.append(f"仍有 {unresolved} 个退市事件结算方式 unresolved")
            transferred = settlement_counts.get("transfer_board", 0)
            if transferred:
                warnings.append(
                    f"{transferred} 个强制退市事件已确认转入退市板块，"
                    "但退市板块逐日行情尚未完整接入"
                )
            cash = delistings["settlement_type"].isin(
                ["cash", "cash_acquisition", "privatization"]
            )
            cash_values = pd.to_numeric(
                delistings.loc[cash, "cash_per_share"], errors="coerce"
            )
            if cash.any() and (cash_values.isna().any() or (cash_values <= 0).any()):
                blocking.append("现金退市事件存在无效 cash_per_share")
            exchange = delistings["settlement_type"].isin(
                ["stock", "share_exchange", "absorption_merger"]
            )
            exchange_ratios = pd.to_numeric(
                delistings.loc[exchange, "replacement_ratio"], errors="coerce"
            )
            if exchange.any() and (
                delistings.loc[exchange, "replacement_symbol"].isna().any()
                or exchange_ratios.isna().any()
                or (exchange_ratios <= 0).any()
            ):
                blocking.append("换股退市事件缺少有效新代码或换股比例")

    try:
        warehouse_universe = _load_universe(root)
    except (DataDownloadError, KeyError, OSError, ValueError) as exc:
        blocking.append(f"无法核对日线股票覆盖：{exc}")
    else:
        universe_symbols = set(warehouse_universe["symbol"].astype(str).str.zfill(6))
        counts["universe_symbols"] = len(universe_symbols)
        daily_coverage: dict[str, dict[str, object]] = {}
        warehouse_specs = {
            "unadjusted": (
                root / "raw/daily_unadjusted/provider=akshare",
                root / "metadata/manifests/daily_adjust=none.json",
            ),
            "qfq": (
                root / "raw/provider=akshare/adjust=qfq",
                root / "metadata/manifest.json",
            ),
        }
        for label, (raw_root, manifest_path) in warehouse_specs.items():
            raw_symbols = {
                path.stem for path in raw_root.glob("*.csv") if path.stat().st_size > 100
            }
            missing_symbols = sorted(universe_symbols - raw_symbols)
            processed_rows = 0
            if manifest_path.is_file():
                warehouse_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                processed_artifacts = warehouse_manifest.get("processed", {})
                processed_rows = sum(
                    int(artifact.get("rows", 0))
                    for artifact in processed_artifacts.values()
                )
                mismatched_partitions: list[str] = []
                for artifact in processed_artifacts.values():
                    relative_path = str(artifact.get("path", ""))
                    partition_path = root / relative_path
                    expected_rows = int(artifact.get("rows", 0))
                    expected_hash = str(artifact.get("sha256", ""))
                    if (
                        not partition_path.is_file()
                        or _parquet_row_count(partition_path) != expected_rows
                        or _sha256(partition_path) != expected_hash
                    ):
                        mismatched_partitions.append(relative_path or "<missing path>")
                if mismatched_partitions:
                    preview = ", ".join(mismatched_partitions[:5])
                    suffix = "……" if len(mismatched_partitions) > 5 else ""
                    blocking.append(
                        f"{label} 年度分区与 manifest 不一致：{preview}{suffix}"
                    )
            else:
                blocking.append(
                    f"{label} 日线缺少 manifest：{manifest_path.relative_to(root)}"
                )
            daily_coverage[label] = {
                "raw_symbols": len(raw_symbols),
                "processed_rows": processed_rows,
                "missing_symbols": missing_symbols,
            }
            if missing_symbols:
                preview = ", ".join(missing_symbols[:10])
                suffix = "……" if len(missing_symbols) > 10 else ""
                blocking.append(
                    f"{label} 日线缺少 {len(missing_symbols)} 只股票：{preview}{suffix}"
                )
        counts["daily_coverage"] = daily_coverage

    status_path = root / "security_status/history.parquet"
    if not status_path.is_file():
        blocking.append("缺少证券状态文件：security_status/history.parquet")
    else:
        status = pd.read_parquet(status_path)
        missing = sorted(set(STATUS_COLUMNS) - set(status.columns))
        if missing:
            blocking.append(f"证券状态表缺少字段：{', '.join(missing)}")
        else:
            counts["security_status_rows"] = len(status)
            counts["security_status_symbols"] = int(status["symbol"].nunique())
            warehouse_manifest_path = root / "metadata/manifest.json"
            relevant_status = status
            if warehouse_manifest_path.is_file():
                warehouse = json.loads(
                    warehouse_manifest_path.read_text(encoding="utf-8")
                )
                request = warehouse.get("request", {})
                warehouse_start = pd.Timestamp(request.get("start_date"))
                warehouse_end = pd.Timestamp(request.get("end_date"))
                status_start = pd.to_datetime(status["effective_from"], errors="coerce")
                status_end = pd.to_datetime(status["effective_to"], errors="coerce")
                relevant_status = status[
                    (status_start <= warehouse_end)
                    & (status_end.isna() | (status_end >= warehouse_start))
                ]
            incomplete_symbols = int(
                relevant_status.loc[
                    ~relevant_status["history_complete"].astype(bool), "symbol"
                ].nunique()
            )
            counts["incomplete_security_status_symbols"] = incomplete_symbols
            if incomplete_symbols:
                incomplete_codes = set(
                    relevant_status.loc[
                        ~relevant_status["history_complete"].astype(bool), "symbol"
                    ].astype(str)
                )
                incomplete_by_exchange: dict[str, int] = {}
                try:
                    universe = _load_universe(root)
                    incomplete_universe = universe[
                        universe["symbol"].astype(str).isin(incomplete_codes)
                    ]
                    incomplete_by_exchange = {
                        str(key): int(value)
                        for key, value in incomplete_universe.groupby("exchange").size().items()
                    }
                except (DataDownloadError, KeyError, OSError, ValueError):
                    pass
                counts["incomplete_security_status_by_exchange"] = incomplete_by_exchange
                detail = ", ".join(
                    f"{exchange} {amount}只"
                    for exchange, amount in sorted(incomplete_by_exchange.items())
                )
                suffix = f"（{detail}）" if detail else ""
                warnings.append(
                    f"有 {incomplete_symbols} 只证券的历史状态未标记为完整{suffix}"
                )
            start = pd.to_datetime(status["effective_from"], errors="coerce")
            end = pd.to_datetime(status["effective_to"], errors="coerce")
            if start.isna().any() or (end.notna() & (start > end)).any():
                blocking.append("证券状态存在无效或倒置的有效期")
            ordered = status.assign(_start=start, _end=end).sort_values(
                ["symbol", "_start", "_end"]
            )
            prior_end = ordered.groupby("symbol", sort=False)["_end"].shift()
            next_start = ordered.groupby("symbol", sort=False)["_start"].shift(-1)
            if (
                (prior_end.notna() & (ordered["_start"] <= prior_end)).any()
                or (ordered["_end"].isna() & next_start.notna()).any()
            ):
                blocking.append("证券状态的同一股票有效期存在重叠")
            for column in ("price_limit_up_ratio", "price_limit_down_ratio"):
                ratios = pd.to_numeric(status[column], errors="coerce")
                if ratios.isna().any() or not ratios.between(0, 1).all():
                    blocking.append(f"证券状态 {column} 存在无效比例")

    factor_paths = sorted((root / "factors/adjustment").glob("year=*/data.parquet"))
    if not factor_paths:
        blocking.append("缺少年度复权因子")
    else:
        counts["adjustment_partitions"] = len(factor_paths)
        counts["adjustment_rows"] = sum(_parquet_row_count(path) for path in factor_paths)
    unmatched_path = root / "factors/adjustment/unmatched_qfq.parquet"
    if unmatched_path.is_file():
        unmatched_data = pd.read_parquet(unmatched_path)
        unmatched = len(unmatched_data)
        actionable_unmatched = int(
            unmatched_data["reason"].eq("missing_unadjusted_bar").sum()
        )
        counts["unmatched_adjustment_rows"] = unmatched
        counts["signal_only_zero_volume_rows"] = unmatched - actionable_unmatched
        if actionable_unmatched:
            warnings.append(f"有 {actionable_unmatched} 条可交易前复权记录缺少不复权行情")

    index_summary: dict[str, dict[str, object]] = {}
    for index_dir in sorted((root / "index_membership").glob("index=*")):
        paths = sorted(index_dir.glob("snapshot=*/data.parquet"))
        if not paths:
            continue
        index_summary[index_dir.name.removeprefix("index=")] = {
            "snapshots": len(paths),
            "first_snapshot": paths[0].parent.name.removeprefix("snapshot="),
            "last_snapshot": paths[-1].parent.name.removeprefix("snapshot="),
            "latest_members": _parquet_row_count(paths[-1]),
        }
    counts["indices"] = index_summary
    if not index_summary:
        warnings.append("没有任何指数成分快照")
    history_manifest = root / "metadata/index_history_manifest.json"
    if not history_manifest.is_file():
        warnings.append("没有指数历史同步 manifest")
    else:
        history = json.loads(history_manifest.read_text(encoding="utf-8"))
        failed = int(history.get("failed_snapshots", 0))
        if failed:
            warnings.append(f"指数历史有 {failed} 个快照下载失败")

    research_manifest = root / "metadata/research_manifest.json"
    if not research_manifest.is_file():
        blocking.append("缺少 metadata/research_manifest.json")
    else:
        manifest = json.loads(research_manifest.read_text(encoding="utf-8"))
        mismatches: list[str] = []
        for relative_path, metadata in manifest.get("artifacts", {}).items():
            artifact = root / relative_path
            if not artifact.is_file() or _sha256(artifact) != metadata.get("sha256"):
                mismatches.append(str(relative_path))
        if mismatches:
            preview = ", ".join(mismatches[:5])
            suffix = "……" if len(mismatches) > 5 else ""
            blocking.append(f"研究 manifest 与文件哈希不一致：{preview}{suffix}")

    report_path = root / "metadata/research_audit.json"
    _atomic_json(
        report_path,
        {
            "schema_version": 1,
            "created_at": datetime.now(UTC),
            "passed": not blocking,
            "blocking_issues": blocking,
            "warnings": warnings,
            "counts": counts,
        },
    )
    return ResearchAuditResult(
        report_path=report_path,
        blocking_issues=tuple(blocking),
        warnings=tuple(warnings),
    )


def _load_universe(root: Path) -> pd.DataFrame:
    manifest_path = root / "metadata" / "manifest.json"
    if not manifest_path.is_file():
        raise DataDownloadError("缺少 qfq manifest，无法定位股票池快照")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    universe_path = root / str(manifest["universe"]["path"])
    universe = pd.read_csv(universe_path, dtype={"symbol": "string"})
    universe["symbol"] = universe["symbol"].astype("string").str.zfill(6)
    return universe


def build_adjustment_factors(
    output_dir: str | Path,
    *,
    symbols: Sequence[str] | None = None,
) -> tuple[dict[str, dict[str, object]], int]:
    """Derive qfq factors from matching adjusted and unadjusted closes."""

    root = Path(output_dir).expanduser().resolve()
    qfq_root = root / "raw" / "provider=akshare" / "adjust=qfq"
    raw_root = root / "raw" / "daily_unadjusted" / "provider=akshare"
    requested = None if symbols is None else {str(item).zfill(6) for item in symbols}
    yearly: dict[int, list[pd.DataFrame]] = {}
    unmatched_frames: list[pd.DataFrame] = []
    for raw_path in sorted(raw_root.glob("*.csv")):
        symbol = raw_path.stem
        if requested is not None and symbol not in requested:
            continue
        qfq_path = qfq_root / raw_path.name
        if not qfq_path.is_file():
            continue
        raw = clean_daily_data(pd.read_csv(raw_path, dtype={"股票代码": "string"}))
        qfq = clean_daily_data(pd.read_csv(qfq_path, dtype={"股票代码": "string"}))
        qfq_presence = qfq[["date", "symbol", "close", "volume", "amount"]].merge(
            raw[["date", "symbol"]],
            on=["date", "symbol"],
            how="left",
            indicator=True,
        )
        missing_raw = qfq_presence[qfq_presence["_merge"] == "left_only"].copy()
        if not missing_raw.empty:
            missing_raw = missing_raw.rename(columns={"close": "qfq_close"})
            signal_only = (missing_raw["volume"] <= 0) | (missing_raw["amount"] <= 0)
            missing_raw["reason"] = "missing_unadjusted_bar"
            missing_raw.loc[signal_only, "reason"] = "signal_only_zero_volume_suspension"
            unmatched_frames.append(missing_raw[["date", "symbol", "qfq_close", "reason"]])
        merged = raw[["date", "symbol", "close"]].merge(
            qfq[["date", "symbol", "close"]],
            on=["date", "symbol"],
            how="inner",
            suffixes=("_unadjusted", "_qfq"),
        )
        merged["qfq_factor"] = merged["close_qfq"] / merged["close_unadjusted"]
        valid_factor = (
            merged["qfq_factor"].notna() & (merged["qfq_factor"] > 0) & merged["date"].notna()
        )
        invalid_factor = merged[~valid_factor]
        if not invalid_factor.empty:
            invalid = invalid_factor[["date", "symbol", "close_qfq"]].copy()
            invalid = invalid.rename(columns={"close_qfq": "qfq_close"})
            invalid["reason"] = "non_positive_or_missing_factor"
            unmatched_frames.append(invalid)
        merged = merged[valid_factor].copy()
        merged["source"] = "derived:qfq_close/unadjusted_close"
        factor = merged[["date", "symbol", "qfq_factor", "source"]]
        for year, group in factor.groupby(factor["date"].dt.year, sort=True):
            yearly.setdefault(int(year), []).append(group)

    artifacts: dict[str, dict[str, object]] = {}
    total = 0
    for year, frames in sorted(yearly.items()):
        data = (
            pd.concat(frames, ignore_index=True)
            .drop_duplicates(["date", "symbol"], keep="last")
            .sort_values(["date", "symbol"])
            .reset_index(drop=True)
        )
        path = root / "factors" / "adjustment" / f"year={year}" / "data.parquet"
        _atomic_parquet(data, path)
        total += len(data)
        artifacts[str(year)] = {
            "path": str(path.relative_to(root)),
            "rows": len(data),
            "sha256": _sha256(path),
        }
    unmatched = (
        pd.concat(unmatched_frames, ignore_index=True)
        if unmatched_frames
        else pd.DataFrame(columns=["date", "symbol", "qfq_close", "reason"])
    )
    unmatched = unmatched.sort_values(["date", "symbol"]).reset_index(drop=True)
    _atomic_parquet(unmatched, root / "factors" / "adjustment" / "unmatched_qfq.parquet")
    return artifacts, total


def build_delisting_events(output_dir: str | Path) -> pd.DataFrame:
    """Classify audited active exits and rule-based forced-delisting transfers."""

    root = Path(output_dir).expanduser().resolve()
    universe = _load_universe(root)
    events: list[dict[str, object]] = []
    for row in universe[universe["status"] == "delisted"].itertuples(index=False):
        override = DELISTING_SETTLEMENT_OVERRIDES.get(str(row.symbol), {})
        transfer_source = FORCED_DELISTING_TRANSFER_SOURCES.get(str(row.exchange))
        if not override and transfer_source is None:
            settlement_type = "unresolved"
            settlement_source = str(row.source)
        elif not override:
            settlement_type = "transfer_board"
            settlement_source = transfer_source
        else:
            settlement_type = str(override["settlement_type"])
            settlement_source = str(override.get("source", row.source))
        raw_path = root / "raw" / "daily_unadjusted" / "provider=akshare" / f"{row.symbol}.csv"
        last_trading_date: date | None = None
        if raw_path.is_file():
            raw_dates = pd.to_datetime(
                pd.read_csv(raw_path, usecols=["日期"])["日期"], errors="coerce"
            )
            if raw_dates.notna().any():
                last_trading_date = raw_dates.max().date()
        events.append(
            {
                "symbol": str(row.symbol),
                "name": str(row.name),
                "exchange": str(row.exchange),
                "list_date": row.list_date,
                "last_trading_date": last_trading_date,
                "delist_date": row.delist_date,
                "settlement_type": settlement_type,
                "cash_per_share": override.get("cash_per_share"),
                "replacement_symbol": override.get("replacement_symbol"),
                "replacement_ratio": override.get("replacement_ratio"),
                "recovery_rate": override.get("recovery_rate"),
                "source": settlement_source,
            }
        )
    data = pd.DataFrame(events, columns=DELISTING_COLUMNS)
    path = root / "corporate_actions" / "delistings.parquet"
    _atomic_parquet(data, path)
    return data


def _contains_st(name: object) -> bool:
    return "ST" in str(name).upper()


def _is_delisting_name(name: object) -> bool:
    text = str(name)
    return "退" in text or "摘牌" in text


def _price_limit_ratio(symbol: str, effective_from: date, is_st: bool) -> float:
    if symbol.startswith(("4", "8", "9")):
        return 0.30
    if symbol.startswith("688"):
        return 0.20
    if symbol.startswith(("300", "301")) and effective_from >= date(2020, 8, 24):
        return 0.20
    if is_st and effective_from < date(2026, 7, 6):
        return 0.05
    return 0.10


def _base_price_limits(
    symbol: str,
    effective_from: date,
    is_st: bool,
) -> tuple[float, float, str]:
    """Return the ordinary exchange-rule price limits for a status interval."""

    ratio = _price_limit_ratio(symbol, effective_from, is_st)
    return ratio, ratio, "board_and_risk_warning_rule"


def _uses_legacy_main_board_ipo_limits(symbol: str, exchange: str, list_date: date) -> bool:
    return (
        exchange in {"SSE", "SZSE"}
        and not symbol.startswith(("300", "301", "688"))
        and date(2014, 1, 1) <= list_date < date(2023, 4, 10)
    )


def _trading_sessions(
    root: Path,
    supplied: Sequence[object] | None,
) -> list[date]:
    if supplied is not None:
        values = pd.Series(list(supplied))
    else:
        path = root / "metadata" / "trading_calendar.parquet"
        if not path.is_file():
            return []
        calendar = pd.read_parquet(path)
        if "date" not in calendar.columns:
            raise DataDownloadError("交易日历缺少 date 字段")
        values = calendar["date"]
    parsed = pd.to_datetime(values, errors="coerce").dropna().dt.date
    return sorted(set(parsed))


def _first_sessions_on_or_after(
    sessions: Sequence[date],
    start: date,
    count: int,
) -> tuple[date, date] | None:
    selected = [session for session in sessions if session >= start][:count]
    # A truncated local calendar must not relabel its first available session as
    # the IPO/delisting first day for an event that happened before coverage.
    if len(selected) < count or selected[0] != start:
        return None
    return selected[0], selected[-1]


def _ipo_no_limit_session_count(symbol: str, exchange: str, list_date: date) -> int:
    if exchange == "BSE" and list_date >= date(2021, 11, 15):
        return 1
    if symbol.startswith("688") and list_date >= date(2019, 7, 22):
        return 5
    if symbol.startswith(("300", "301")) and list_date >= date(2020, 8, 24):
        return 5
    if exchange in {"SSE", "SZSE"} and list_date >= date(2023, 4, 10):
        return 5
    return 0


def _split_price_limit_exceptions(
    row: dict[str, object],
    exceptions: Sequence[tuple[date, date, str]],
) -> list[dict[str, object]]:
    segments = [row]
    for exception_start, exception_end, reason in exceptions:
        updated: list[dict[str, object]] = []
        for segment in segments:
            segment_start = segment["effective_from"]
            segment_end = segment["effective_to"]
            if not isinstance(segment_start, date) or (
                segment_end is not None and not isinstance(segment_end, date)
            ):
                raise DataDownloadError("证券状态价格限制区间的日期无效")
            overlap_start = max(segment_start, exception_start)
            overlap_end = exception_end if segment_end is None else min(segment_end, exception_end)
            if overlap_start > overlap_end:
                updated.append(segment)
                continue
            if segment_start < overlap_start:
                updated.append(
                    {
                        **segment,
                        "effective_to": overlap_start - timedelta(days=1),
                    }
                )
            up_ratio, down_ratio = (
                (0.44, 0.36)
                if reason == "legacy_main_board_ipo_44_up_36_down"
                else (0.0, 0.0)
            )
            updated.append(
                {
                    **segment,
                    "effective_from": overlap_start,
                    "effective_to": overlap_end,
                    "price_limit_ratio": max(up_ratio, down_ratio),
                    "price_limit_up_ratio": up_ratio,
                    "price_limit_down_ratio": down_ratio,
                    "price_limit_reason": reason,
                }
            )
            if segment_end is None or overlap_end < segment_end:
                updated.append(
                    {
                        **segment,
                        "effective_from": overlap_end + timedelta(days=1),
                    }
                )
        segments = updated
    return segments


def build_security_status(
    output_dir: str | Path,
    sz_name_changes: pd.DataFrame,
    *,
    trading_calendar: Sequence[object] | None = None,
) -> pd.DataFrame:
    """Build effective-date status intervals; only SZSE name history is complete."""

    root = Path(output_dir).expanduser().resolve()
    universe = _load_universe(root)
    sessions = _trading_sessions(root, trading_calendar)
    changes = sz_name_changes.copy()
    required = {"变更日期", "证券代码", "变更前简称", "变更后简称"}
    missing = sorted(required - set(changes.columns))
    if missing:
        raise DataDownloadError(f"深市简称历史缺少字段：{', '.join(missing)}")
    changes["证券代码"] = changes["证券代码"].astype("string").str.zfill(6)
    changes["变更日期"] = pd.to_datetime(changes["变更日期"], errors="coerce").dt.date
    change_groups = {
        str(symbol): group.dropna(subset=["变更日期"]).sort_values("变更日期")
        for symbol, group in changes.groupby("证券代码")
    }

    rows: list[dict[str, object]] = []
    for security in universe.itertuples(index=False):
        symbol = str(security.symbol)
        list_date = pd.to_datetime(security.list_date, errors="coerce")
        if pd.isna(list_date):
            continue
        start = list_date.date()
        delist = pd.to_datetime(security.delist_date, errors="coerce")
        terminal = None if pd.isna(delist) else delist.date()
        exceptions: list[tuple[date, date, str]] = []
        ipo_session_count = _ipo_no_limit_session_count(symbol, str(security.exchange), start)
        if ipo_session_count:
            ipo_range = _first_sessions_on_or_after(sessions, start, ipo_session_count)
            if ipo_range is not None:
                exceptions.append((*ipo_range, "ipo_no_price_limit"))
        elif _uses_legacy_main_board_ipo_limits(symbol, str(security.exchange), start):
            ipo_range = _first_sessions_on_or_after(sessions, start, 1)
            if ipo_range is not None:
                exceptions.append((*ipo_range, "legacy_main_board_ipo_44_up_36_down"))
        group = change_groups.get(symbol)
        intervals: list[tuple[date, date | None, str]] = []
        if security.exchange == "SZSE" and group is not None and not group.empty:
            first = group.iloc[0]
            first_change = first["变更日期"]
            if start < first_change:
                intervals.append(
                    (start, first_change - timedelta(days=1), str(first["变更前简称"]))
                )
            records = list(group.itertuples(index=False))
            for index, change in enumerate(records):
                effective_from = change.变更日期
                effective_to = terminal
                if index + 1 < len(records):
                    effective_to = records[index + 1].变更日期 - timedelta(days=1)
                intervals.append((effective_from, effective_to, str(change.变更后简称)))
        else:
            intervals.append((start, terminal, str(security.name)))

        for effective_from, effective_to, name in intervals:
            if terminal is not None:
                effective_to = terminal if effective_to is None else min(effective_to, terminal)
            if effective_to is not None and effective_from > effective_to:
                continue
            is_st = _contains_st(name)
            is_delisting = _is_delisting_name(name)
            interval_exceptions = list(exceptions)
            if is_delisting:
                delisting_first = _first_sessions_on_or_after(sessions, effective_from, 1)
                if delisting_first is not None:
                    interval_exceptions.append(
                        (*delisting_first, "delisting_first_day_no_price_limit")
                    )
            up_ratio, down_ratio, price_limit_reason = _base_price_limits(
                symbol,
                effective_from,
                is_st,
            )
            base_row = {
                "symbol": symbol,
                "effective_from": effective_from,
                "effective_to": effective_to,
                "security_name": name,
                "status": ("delisting_period" if is_delisting else "st" if is_st else "listed"),
                "is_st": is_st,
                "is_delisting_period": is_delisting,
                "is_tradable": True,
                "eligible_for_buy": not is_delisting,
                # Kept for readers written against the original symmetric schema.
                "price_limit_ratio": max(up_ratio, down_ratio),
                "price_limit_up_ratio": up_ratio,
                "price_limit_down_ratio": down_ratio,
                "price_limit_reason": price_limit_reason,
                "history_complete": security.exchange == "SZSE",
                "source": (
                    "SZSE stock_info_sz_change_name"
                    if security.exchange == "SZSE"
                    else "universe snapshot; dated name history unavailable"
                ),
            }
            rows.extend(_split_price_limit_exceptions(base_row, interval_exceptions))
    status = pd.DataFrame(rows, columns=STATUS_COLUMNS).sort_values(["symbol", "effective_from"])
    flags_path = root / "security_status" / "baostock_flags.parquet"
    if flags_path.is_file():
        status = _overlay_security_flags(status, pd.read_parquet(flags_path))
    _atomic_parquet(status, root / "security_status" / "history.parquet")
    _atomic_parquet(
        changes.sort_values(["证券代码", "变更日期"]),
        root / "security_status" / "szse_name_changes.parquet",
    )
    return status.reset_index(drop=True)


def _active_interval(
    rows: list[dict[str, object]],
    value_date: date,
) -> dict[str, object] | None:
    for row in reversed(rows):
        start = pd.Timestamp(row["effective_from"]).date()
        end_value = row.get("effective_to")
        end = None if end_value is None or pd.isna(end_value) else pd.Timestamp(end_value).date()
        if start <= value_date and (end is None or value_date <= end):
            return row
    return None


def _coalesce_status_rows(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    output: list[dict[str, object]] = []
    comparison = [
        column
        for column in STATUS_COLUMNS
        if column not in {"effective_from", "effective_to"}
    ]
    for row in sorted(rows, key=lambda item: (str(item["symbol"]), item["effective_from"])):
        if output and str(output[-1]["symbol"]) == str(row["symbol"]):
            previous_end = output[-1]["effective_to"]
            adjacent = (
                previous_end is not None
                and not pd.isna(previous_end)
                and pd.Timestamp(previous_end).date() + timedelta(days=1) == row["effective_from"]
            )
            same = all(output[-1].get(column) == row.get(column) for column in comparison)
            if adjacent and same:
                output[-1]["effective_to"] = row["effective_to"]
                continue
        output.append(row)
    return output


def _overlay_security_flags(base: pd.DataFrame, flags: pd.DataFrame) -> pd.DataFrame:
    """Overlay dated BaoStock ST/suspension flags without losing exchange exceptions."""

    base = base.copy()
    for column in ("price_limit_up_ratio", "price_limit_down_ratio"):
        if column not in base.columns:
            base[column] = base["price_limit_ratio"]
    required = {"symbol", "effective_from", "effective_to", "is_st", "is_tradable"}
    missing = sorted(required - set(flags.columns))
    if missing:
        raise DataDownloadError(f"BaoStock 证券状态缺少字段：{', '.join(missing)}")
    prepared = flags.copy()
    prepared["symbol"] = prepared["symbol"].astype("string").str.zfill(6)
    for column in ("effective_from", "effective_to"):
        prepared[column] = pd.to_datetime(prepared[column], errors="coerce").dt.date
    prepared = prepared.dropna(subset=["symbol", "effective_from", "effective_to"])
    flag_groups = {
        str(symbol): group.sort_values("effective_from").to_dict("records")
        for symbol, group in prepared.groupby("symbol", sort=False)
    }
    result: list[dict[str, object]] = []
    for symbol, base_group in base.groupby("symbol", sort=False):
        symbol = str(symbol)
        base_records = base_group.sort_values("effective_from").to_dict("records")
        flag_records = flag_groups.get(symbol)
        if not flag_records:
            result.extend(base_records)
            continue
        coverage_start = min(row["effective_from"] for row in flag_records)
        coverage_end = max(row["effective_to"] for row in flag_records)
        boundaries = {coverage_start, coverage_end + timedelta(days=1)}
        policy_change = date(2026, 7, 6)
        if coverage_start < policy_change <= coverage_end:
            boundaries.add(policy_change)
        for records in (base_records, flag_records):
            for row in records:
                start = pd.Timestamp(row["effective_from"]).date()
                end_value = row.get("effective_to")
                end = (
                    None
                    if end_value is None or pd.isna(end_value)
                    else pd.Timestamp(end_value).date()
                )
                if coverage_start < start <= coverage_end:
                    boundaries.add(start)
                if end is not None and coverage_start <= end < coverage_end:
                    boundaries.add(end + timedelta(days=1))
        ordered = sorted(boundaries)

        for row in base_records:
            start = pd.Timestamp(row["effective_from"]).date()
            end_value = row.get("effective_to")
            end = (
                None
                if end_value is None or pd.isna(end_value)
                else pd.Timestamp(end_value).date()
            )
            if start < coverage_start:
                before_coverage = coverage_start - timedelta(days=1)
                result.append(
                    {
                        **row,
                        "effective_to": min(end, before_coverage) if end else before_coverage,
                    }
                )
            if end is None or end > coverage_end:
                result.append(
                    {
                        **row,
                        "effective_from": max(
                            start, coverage_end + timedelta(days=1)
                        ),
                    }
                )

        for index, segment_start in enumerate(ordered[:-1]):
            segment_end = ordered[index + 1] - timedelta(days=1)
            base_row = _active_interval(base_records, segment_start)
            flag_row = _active_interval(flag_records, segment_start)
            if base_row is None or flag_row is None:
                continue
            is_st = bool(flag_row["is_st"])
            is_tradable = bool(flag_row["is_tradable"])
            is_delisting = bool(base_row["is_delisting_period"])
            no_limit = (
                float(base_row["price_limit_up_ratio"]) == 0
                and float(base_row["price_limit_down_ratio"]) == 0
            )
            asymmetric_limit = (
                float(base_row["price_limit_up_ratio"])
                != float(base_row["price_limit_down_ratio"])
            )
            if no_limit:
                up_ratio = down_ratio = 0.0
            elif asymmetric_limit:
                up_ratio = float(base_row["price_limit_up_ratio"])
                down_ratio = float(base_row["price_limit_down_ratio"])
            else:
                up_ratio = down_ratio = _price_limit_ratio(symbol, segment_start, is_st)
            result.append(
                {
                    **base_row,
                    "effective_from": segment_start,
                    "effective_to": segment_end,
                    "status": (
                        "delisting_period"
                        if is_delisting
                        else "suspended"
                        if not is_tradable
                        else "st"
                        if is_st
                        else "listed"
                    ),
                    "is_st": is_st,
                    "is_tradable": is_tradable,
                    "price_limit_ratio": max(up_ratio, down_ratio),
                    "price_limit_up_ratio": up_ratio,
                    "price_limit_down_ratio": down_ratio,
                    "price_limit_reason": (
                        base_row["price_limit_reason"]
                        if no_limit or asymmetric_limit
                        else "board_rule+baostock_historical_flags"
                    ),
                    "history_complete": True,
                    "source": "BaoStock daily isST/tradestatus + exchange rules",
                }
            )
    return pd.DataFrame(_coalesce_status_rows(result), columns=STATUS_COLUMNS).sort_values(
        ["symbol", "effective_from"]
    ).reset_index(drop=True)


def _compress_baostock_flags(symbol: str, data: pd.DataFrame) -> pd.DataFrame:
    required = {"date", "tradestatus", "isST"}
    missing = sorted(required - set(data.columns))
    if missing:
        raise DataDownloadError(f"BaoStock {symbol} 缺少字段：{', '.join(missing)}")
    daily = pd.DataFrame(
        {
            "symbol": str(symbol).zfill(6),
            "date": pd.to_datetime(data["date"], errors="coerce"),
            "is_st": pd.to_numeric(data["isST"], errors="coerce"),
            "is_tradable": pd.to_numeric(data["tradestatus"], errors="coerce"),
        }
    ).dropna()
    if daily.empty:
        return pd.DataFrame(
            columns=["symbol", "effective_from", "effective_to", "is_st", "is_tradable"]
        )
    daily["is_st"] = daily["is_st"].astype(int).astype(bool)
    daily["is_tradable"] = daily["is_tradable"].astype(int).astype(bool)
    daily = daily.sort_values("date").drop_duplicates("date", keep="last")
    starts = daily[["is_st", "is_tradable"]].ne(
        daily[["is_st", "is_tradable"]].shift()
    ).any(axis=1)
    groups = daily.loc[starts, ["symbol", "date", "is_st", "is_tradable"]].copy()
    groups = groups.rename(columns={"date": "effective_from"})
    groups["effective_to"] = groups["effective_from"].shift(-1) - pd.Timedelta(days=1)
    groups.loc[groups.index[-1], "effective_to"] = daily["date"].max()
    return groups[
        ["symbol", "effective_from", "effective_to", "is_st", "is_tradable"]
    ].reset_index(drop=True)


def _baostock_cache_path(root: Path, symbol: str, first: date, last: date) -> Path:
    return (
        root
        / "raw"
        / "reference"
        / "baostock_status"
        / f"{symbol}_{first:%Y%m%d}_{last:%Y%m%d}.parquet"
    )


def _download_baostock_chunk(
    root_text: str,
    tasks: list[tuple[str, str]],
    start_date: date,
    end_date: date,
) -> list[dict[str, str]]:
    import baostock as bs

    failures: list[dict[str, str]] = []
    login = bs.login()
    if login.error_code != "0":
        return [{"symbol": "*", "error": f"BaoStock 登录失败：{login.error_msg}"}]
    try:
        root = Path(root_text)
        for symbol, exchange in tasks:
            cache_path = _baostock_cache_path(root, symbol, start_date, end_date)
            if cache_path.is_file():
                continue
            prefix = "sh" if exchange == "SSE" else "sz"
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    result = bs.query_history_k_data_plus(
                        f"{prefix}.{symbol}",
                        "date,code,tradestatus,isST",
                        start_date=start_date.isoformat(),
                        end_date=end_date.isoformat(),
                        frequency="d",
                        adjustflag="3",
                    )
                    if result.error_code != "0":
                        raise DataDownloadError(result.error_msg)
                    rows = []
                    while result.next():
                        rows.append(result.get_row_data())
                    _atomic_parquet(pd.DataFrame(rows, columns=result.fields), cache_path)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt == 0:
                        with suppress(Exception):
                            bs.logout()
                        relogin = bs.login()
                        if relogin.error_code != "0":
                            break
            if last_error is not None:
                failures.append(
                    {
                        "symbol": symbol,
                        "error": f"{type(last_error).__name__}: {last_error}",
                    }
                )
    finally:
        bs.logout()
    return failures


def sync_historical_security_flags(
    output_dir: str | Path,
    *,
    start_date: date,
    end_date: date,
    loader: Callable[[str, date, date], pd.DataFrame] | None = None,
    workers: int = 4,
    progress: Callable[[int, int, str, str], None] | None = None,
) -> SecurityStatusSyncResult:
    """Download resumable SSE/SZSE daily ST and suspension flags from BaoStock."""

    root = Path(output_dir).expanduser().resolve()
    universe = _load_universe(root)
    universe = universe[universe["exchange"].isin(["SSE", "SZSE"])].copy()
    if workers <= 0:
        raise DataDownloadError("BaoStock 并发会话数必须大于零")
    logout: Callable[[], object] | None = None
    if loader is None and workers > 1:
        tasks = [
            (str(row.symbol).zfill(6), str(row.exchange))
            for row in universe.itertuples(index=False)
        ]
        chunks = [tasks[index::workers] for index in range(workers)]
        completed_symbols = 0
        with ProcessPoolExecutor(max_workers=workers) as executor:
            futures = [
                executor.submit(
                    _download_baostock_chunk,
                    str(root),
                    chunk,
                    start_date,
                    end_date,
                )
                for chunk in chunks
                if chunk
            ]
            for future in as_completed(futures):
                future.result()
                completed_symbols += len(chunks[futures.index(future)])
                if progress is not None:
                    progress(
                        min(completed_symbols, len(tasks)),
                        len(tasks),
                        "batch",
                        "downloaded",
                    )

        # A public BaoStock session can drop under parallel load.  Missing cache
        # entries are retried through one main-process session instead of turning
        # a transient batch failure into thousands of permanent symbol failures.
        import baostock as bs

        login = bs.login()
        if login.error_code != "0":
            raise DataDownloadError(f"BaoStock 降级会话登录失败：{login.error_msg}")

        def loader(code: str, first: date, last: date) -> pd.DataFrame:
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    result = bs.query_history_k_data_plus(
                        code,
                        "date,code,tradestatus,isST",
                        start_date=first.isoformat(),
                        end_date=last.isoformat(),
                        frequency="d",
                        adjustflag="3",
                    )
                    if result.error_code != "0":
                        raise DataDownloadError(result.error_msg)
                    rows = []
                    while result.next():
                        rows.append(result.get_row_data())
                    return pd.DataFrame(rows, columns=result.fields)
                except Exception as exc:
                    last_error = exc
                    if attempt < 2:
                        with suppress(Exception):
                            bs.logout()
                        relogin = bs.login()
                        if relogin.error_code != "0":
                            break
            if last_error is None:
                raise DataDownloadError(f"BaoStock {symbol} 未返回可用结果")
            raise last_error

        logout = bs.logout

    elif loader is None:
        import baostock as bs

        login = bs.login()
        if login.error_code != "0":
            raise DataDownloadError(f"BaoStock 登录失败：{login.error_msg}")

        def loader(code: str, first: date, last: date) -> pd.DataFrame:
            result = bs.query_history_k_data_plus(
                code,
                "date,code,tradestatus,isST",
                start_date=first.isoformat(),
                end_date=last.isoformat(),
                frequency="d",
                adjustflag="3",
            )
            if result.error_code != "0":
                raise DataDownloadError(result.error_msg)
            rows = []
            while result.next():
                rows.append(result.get_row_data())
            return pd.DataFrame(rows, columns=result.fields)

        logout = bs.logout

    frames: list[pd.DataFrame] = []
    failures: list[dict[str, str]] = []
    total = len(universe)
    try:
        for completed, security in enumerate(universe.itertuples(index=False), start=1):
            symbol = str(security.symbol).zfill(6)
            prefix = "sh" if security.exchange == "SSE" else "sz"
            cache_path = _baostock_cache_path(root, symbol, start_date, end_date)
            try:
                cache_hit = cache_path.is_file()
                source = (
                    pd.read_parquet(cache_path)
                    if cache_hit
                    else loader(f"{prefix}.{symbol}", start_date, end_date)
                )
                if not cache_hit:
                    _atomic_parquet(source, cache_path)
                intervals = _compress_baostock_flags(symbol, source)
                if not intervals.empty:
                    frames.append(intervals)
                status_text = "cached" if cache_hit else "downloaded"
            except Exception as exc:
                status_text = "failed"
                failures.append(
                    {"symbol": symbol, "error": f"{type(exc).__name__}: {exc}"}
                )
            if progress is not None and (
                completed == total or completed % 25 == 0 or status_text == "failed"
            ):
                progress(completed, total, symbol, status_text)
    finally:
        if logout is not None:
            logout()

    flags = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if flags.empty:
        raise DataDownloadError("BaoStock 未返回任何可用历史证券状态")
    flags_path = root / "security_status" / "baostock_flags.parquet"
    _atomic_parquet(flags, flags_path)
    history_path = root / "security_status" / "history.parquet"
    if not history_path.is_file():
        raise DataDownloadError("请先运行 sync-research 生成基础证券状态")
    status = _overlay_security_flags(pd.read_parquet(history_path), flags)
    _atomic_parquet(status, history_path)
    manifest_path = root / "metadata" / "security_status_manifest.json"
    _atomic_json(
        manifest_path,
        {
            "schema_version": 1,
            "created_at": datetime.now(UTC),
            "coverage": {"start_date": start_date, "end_date": end_date},
            "scope": "SSE and SZSE only; BaoStock does not cover BSE",
            "requested": total,
            "succeeded": total - len(failures),
            "failed": len(failures),
            "failures": failures,
            "artifacts": {
                str(flags_path.relative_to(root)): {
                    "rows": len(flags),
                    "sha256": _sha256(flags_path),
                },
                str(history_path.relative_to(root)): {
                    "rows": len(status),
                    "sha256": _sha256(history_path),
                },
            },
        },
    )
    return SecurityStatusSyncResult(
        requested=total,
        succeeded=total - len(failures),
        failed=len(failures),
        interval_rows=len(flags),
        status_rows=len(status),
        manifest_path=manifest_path,
    )


def sync_dividend_and_split_events(
    output_dir: str | Path,
    *,
    start_date: date,
    end_date: date,
    loader: Callable[[str], pd.DataFrame],
    failures: list[str] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fetch bulk report-period distributions and retain implemented events."""

    root = Path(output_dir).expanduser().resolve()
    frames: list[pd.DataFrame] = []
    for year in range(start_date.year - 1, end_date.year + 1):
        for month_day in ("0331", "0630", "0930", "1231"):
            report = f"{year}{month_day}"
            report_date = datetime.strptime(report, "%Y%m%d").date()
            if report_date > end_date:
                continue
            if year < start_date.year and month_day != "1231":
                continue
            cache_path = root / "raw" / "reference" / "distributions" / f"report={report}.parquet"
            try:
                if cache_path.is_file():
                    data = pd.read_parquet(cache_path)
                else:
                    data = loader(report)
                    if isinstance(data, pd.DataFrame):
                        _atomic_parquet(data, cache_path)
            except Exception as exc:
                if failures is not None:
                    failures.append(f"{report}: {type(exc).__name__}: {exc}")
                continue
            if isinstance(data, pd.DataFrame) and not data.empty:
                frames.append(data)
    combined = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if combined.empty:
        dividends = pd.DataFrame(columns=DIVIDEND_COLUMNS)
        splits = pd.DataFrame(columns=SPLIT_COLUMNS)
    else:
        combined["代码"] = combined["代码"].astype("string").str.zfill(6)
        combined["除权除息日"] = pd.to_datetime(combined["除权除息日"], errors="coerce")
        combined = combined[
            combined["方案进度"].astype(str).str.contains("实施", na=False)
            & combined["除权除息日"].notna()
            & (combined["除权除息日"].dt.date >= start_date)
            & (combined["除权除息日"].dt.date <= end_date)
        ].copy()
        cash = pd.to_numeric(combined["现金分红-现金分红比例"], errors="coerce")
        stock = pd.to_numeric(combined["送转股份-送转比例"], errors="coerce").fillna(0)
        capitalization = pd.to_numeric(combined["送转股份-转股比例"], errors="coerce").fillna(0)
        common = {
            "symbol": combined["代码"],
            "ex_date": combined["除权除息日"],
            "record_date": pd.to_datetime(combined["股权登记日"], errors="coerce"),
            "announcement_date": pd.to_datetime(combined["最新公告日期"], errors="coerce"),
            "source": "AKShare stock_fhps_em / Eastmoney",
        }
        dividends = pd.DataFrame({**common, "cash_per_share": cash / 10})
        dividends = dividends[dividends["cash_per_share"] > 0][DIVIDEND_COLUMNS]
        dividends = dividends.drop_duplicates(["symbol", "ex_date"], keep="last")
        splits = pd.DataFrame(
            {
                **common,
                "share_multiplier": 1 + (stock + capitalization) / 10,
                "stock_dividend_per_share": stock / 10,
                "capitalization_per_share": capitalization / 10,
            }
        )
        splits = splits[splits["share_multiplier"] > 1][SPLIT_COLUMNS]
        splits = splits.drop_duplicates(["symbol", "ex_date"], keep="last")

    _atomic_parquet(dividends, root / "corporate_actions" / "dividends.parquet")
    _atomic_parquet(splits, root / "corporate_actions" / "splits.parquet")
    for filename, columns in (
        ("rights.parquet", RIGHTS_COLUMNS),
        ("mergers.parquet", MERGER_COLUMNS),
    ):
        path = root / "corporate_actions" / filename
        if not path.exists():
            _atomic_parquet(pd.DataFrame(columns=columns), path)
    return dividends, splits


def sync_rights_events(
    output_dir: str | Path,
    *,
    start_date: date,
    end_date: date,
    loader: Callable[[], pd.DataFrame],
) -> pd.DataFrame:
    """Fetch and normalize the bulk Eastmoney historical rights-issue table."""

    root = Path(output_dir).expanduser().resolve()
    cache_path = root / "raw" / "reference" / "rights" / "stock_pg_em.parquet"
    if cache_path.is_file():
        source = pd.read_parquet(cache_path)
    else:
        source = loader()
        if not isinstance(source, pd.DataFrame):
            raise DataDownloadError("配股接口未返回 DataFrame")
        _atomic_parquet(source, cache_path)
    required = {
        "股票代码",
        "配股比例",
        "配股价",
        "股权登记日",
        "缴款起始日期",
        "缴款截止日期",
        "上市日",
    }
    missing = sorted(required - set(source.columns))
    if missing:
        raise DataDownloadError(f"配股数据缺少字段：{', '.join(missing)}")

    ratio = source["配股比例"].astype("string").str.extract(
        r"(?:10\s*配\s*)?([0-9]+(?:\.[0-9]+)?)", expand=False
    )
    ratio = pd.to_numeric(ratio, errors="coerce") / 10
    rights = pd.DataFrame(
        {
            "symbol": source["股票代码"].astype("string").str.zfill(6),
            "record_date": pd.to_datetime(source["股权登记日"], errors="coerce"),
            "payment_start_date": pd.to_datetime(
                source["缴款起始日期"], errors="coerce"
            ),
            "payment_end_date": pd.to_datetime(
                source["缴款截止日期"], errors="coerce"
            ),
            "listing_date": pd.to_datetime(source["上市日"], errors="coerce"),
            "rights_per_share": ratio,
            "subscription_price": pd.to_numeric(source["配股价"], errors="coerce"),
            "source": "AKShare stock_pg_em / Eastmoney RPT_IPO_ALLOTMENT",
        }
    )
    rights = rights.dropna(
        subset=["symbol", "record_date", "listing_date", "rights_per_share", "subscription_price"]
    )
    rights = rights[
        (rights["listing_date"].dt.date >= start_date)
        & (rights["listing_date"].dt.date <= end_date)
        & (rights["rights_per_share"] > 0)
        & (rights["subscription_price"] >= 0)
    ]
    rights = rights.drop_duplicates(
        ["symbol", "record_date", "listing_date"], keep="last"
    ).sort_values(["listing_date", "symbol"])
    rights = rights[RIGHTS_COLUMNS].reset_index(drop=True)
    _atomic_parquet(rights, root / "corporate_actions" / "rights.parquet")
    return rights


def write_index_snapshot(
    output_dir: str | Path,
    index_code: str,
    data: pd.DataFrame,
    *,
    observed_at: datetime,
) -> pd.DataFrame:
    """Persist one dated index snapshot; it is never backfilled into earlier dates."""

    root = Path(output_dir).expanduser().resolve()
    required = {"日期", "指数代码", "成分券代码", "权重"}
    missing = sorted(required - set(data.columns))
    if missing:
        raise DataDownloadError(f"指数成分快照缺少字段：{', '.join(missing)}")
    snapshot = pd.DataFrame(
        {
            "index_code": data["指数代码"].astype("string").str.zfill(6),
            "symbol": data["成分券代码"].astype("string").str.zfill(6),
            "weight": pd.to_numeric(data["权重"], errors="coerce") / 100,
            "effective_from": pd.to_datetime(data["日期"], errors="coerce"),
            "effective_to": pd.NaT,
            "observed_at": observed_at,
            "history_complete": False,
            "source": "AKShare index_stock_cons_weight_csindex / CSI current snapshot",
        }
    ).dropna(subset=["symbol", "effective_from"])
    snapshot = snapshot.drop_duplicates(["index_code", "symbol"], keep="last")
    snapshot_date = snapshot["effective_from"].max().date().isoformat()
    path = (
        root
        / "index_membership"
        / f"index={str(index_code).zfill(6)}"
        / f"snapshot={snapshot_date}"
        / "data.parquet"
    )
    if path.is_file():
        existing = pd.read_parquet(path)
        comparison_columns = [
            "index_code",
            "symbol",
            "weight",
            "effective_from",
            "effective_to",
            "history_complete",
            "source",
        ]
        existing_comparison = existing[comparison_columns].sort_values(["index_code", "symbol"])
        new_comparison = snapshot[comparison_columns].sort_values(["index_code", "symbol"])
        if existing_comparison.reset_index(drop=True).equals(new_comparison.reset_index(drop=True)):
            return existing[INDEX_COLUMNS]
    _atomic_parquet(snapshot[INDEX_COLUMNS], path)
    return snapshot[INDEX_COLUMNS]


def _normalize_baostock_index_snapshot(
    index_code: str,
    query_date: date,
    data: pd.DataFrame,
    *,
    observed_at: datetime,
) -> pd.DataFrame:
    """Normalize one historical BaoStock as-of membership response."""

    code_column = "code" if "code" in data.columns else "证券代码"
    if code_column not in data.columns:
        raise DataDownloadError("BaoStock 指数成分缺少 code 字段")
    symbols = (
        data[code_column]
        .astype("string")
        .str.lower()
        .str.replace(r"^(sh|sz)\.", "", regex=True)
        .str.zfill(6)
    )
    snapshot = pd.DataFrame(
        {
            "index_code": str(index_code).zfill(6),
            "symbol": symbols,
            "weight": float("nan"),
            "effective_from": pd.Timestamp(query_date),
            "effective_to": pd.NaT,
            "observed_at": observed_at,
            # Monthly sampling avoids look-ahead but can miss intra-month changes.
            "history_complete": False,
            "source": "BaoStock historical as-of monthly membership",
        }
    )
    snapshot = snapshot[
        snapshot["symbol"].str.fullmatch(r"\d{6}", na=False)
    ].drop_duplicates(["index_code", "symbol"], keep="last")
    return snapshot[INDEX_COLUMNS].sort_values("symbol").reset_index(drop=True)


def _monthly_as_of_dates(calendar: pd.Series, start_date: date, end_date: date) -> list[date]:
    sessions = pd.to_datetime(calendar, errors="coerce").dropna()
    sessions = sessions[
        (sessions.dt.date >= start_date) & (sessions.dt.date <= end_date)
    ].sort_values()
    if sessions.empty:
        raise DataDownloadError("请求范围内没有可用交易日，无法同步指数历史")
    frame = pd.DataFrame({"date": sessions})
    return [
        timestamp.date()
        for timestamp in frame.groupby(frame["date"].dt.to_period("M"))["date"].min()
    ]


def sync_historical_index_membership(
    output_dir: str | Path,
    *,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = ("000300", "000905"),
    loader: Callable[[str, date], pd.DataFrame] | None = None,
    now: datetime | None = None,
    progress: Callable[[int, int, str, date, str], None] | None = None,
) -> IndexHistorySyncResult:
    """Persist conservative monthly point-in-time index membership snapshots.

    BaoStock exposes historical as-of membership for CSI 300 and CSI 500.  We
    sample the first trading session of each month.  A snapshot is never made
    effective before its query date, so missing intra-month changes create lag
    rather than future leakage.
    """

    supported = {"000300", "000905"}
    normalized_codes = [str(code).zfill(6) for code in index_codes]
    unsupported = sorted(set(normalized_codes) - supported)
    if unsupported:
        raise DataDownloadError(
            "BaoStock 历史成分仅支持 000300/000905；不支持："
            + ", ".join(unsupported)
        )
    root = Path(output_dir).expanduser().resolve()
    calendar_path = root / "metadata" / "trading_calendar.parquet"
    if not calendar_path.is_file():
        raise DataDownloadError(f"缺少交易日历：{calendar_path}")
    calendar = pd.read_parquet(calendar_path)
    if "date" not in calendar.columns:
        raise DataDownloadError("交易日历缺少 date 字段")
    query_dates = _monthly_as_of_dates(calendar["date"], start_date, end_date)
    logout: Callable[[], object] | None = None
    if loader is None:
        import baostock as bs

        login = bs.login()
        if login.error_code != "0":
            raise DataDownloadError(f"BaoStock 登录失败：{login.error_msg}")

        def loader(code: str, value_date: date) -> pd.DataFrame:
            query = (
                bs.query_hs300_stocks
                if code == "000300"
                else bs.query_zz500_stocks
            )
            result = query(value_date.isoformat())
            if result.error_code != "0":
                raise DataDownloadError(result.error_msg)
            rows = []
            while result.next():
                rows.append(result.get_row_data())
            return pd.DataFrame(rows, columns=result.fields)

        logout = bs.logout

    timestamp = now or datetime.now(UTC)
    failures: list[dict[str, str]] = []
    membership_rows = 0
    completed = 0
    total = len(normalized_codes) * len(query_dates)
    try:
        for code in normalized_codes:
            for query_date in query_dates:
                cache_path = (
                    root
                    / "raw"
                    / "reference"
                    / "baostock_index"
                    / f"index={code}"
                    / f"query={query_date.isoformat()}.parquet"
                )
                try:
                    cache_hit = cache_path.is_file()
                    source = (
                        pd.read_parquet(cache_path)
                        if cache_hit
                        else loader(code, query_date)
                    )
                    if not cache_hit:
                        _atomic_parquet(source, cache_path)
                    snapshot = _normalize_baostock_index_snapshot(
                        code, query_date, source, observed_at=timestamp
                    )
                    if snapshot.empty:
                        raise DataDownloadError("指数成分响应为空")
                    path = (
                        root
                        / "index_membership"
                        / f"index={code}"
                        / f"snapshot={query_date.isoformat()}"
                        / "data.parquet"
                    )
                    _atomic_parquet(snapshot, path)
                    membership_rows += len(snapshot)
                    status = "cached" if cache_hit else "downloaded"
                except Exception as exc:
                    status = "failed"
                    failures.append(
                        {
                            "index_code": code,
                            "query_date": query_date.isoformat(),
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                completed += 1
                if progress is not None:
                    progress(completed, total, code, query_date, status)
    finally:
        if logout is not None:
            logout()

    manifest_path = root / "metadata" / "index_history_manifest.json"
    _atomic_json(
        manifest_path,
        {
            "schema_version": 1,
            "created_at": timestamp,
            "coverage": {"start_date": start_date, "end_date": end_date},
            "index_codes": normalized_codes,
            "sampling": "first trading session of each month",
            "lookahead_policy": "snapshot becomes usable on query_date only",
            "known_limitations": (
                "monthly sampling can lag intra-month changes; weights unavailable; "
                "CSI 1000 not supported by this free historical endpoint"
            ),
            "requested_snapshots": total,
            "succeeded_snapshots": total - len(failures),
            "failed_snapshots": len(failures),
            "membership_rows": membership_rows,
            "failures": failures,
        },
    )
    return IndexHistorySyncResult(
        requested_snapshots=total,
        succeeded_snapshots=total - len(failures),
        failed_snapshots=len(failures),
        membership_rows=membership_rows,
        manifest_path=manifest_path,
    )


def index_members_as_of(
    output_dir: str | Path,
    index_code: str,
    as_of: date,
) -> pd.DataFrame:
    """Return the latest observed snapshot without using a future snapshot."""

    root = Path(output_dir).expanduser().resolve()
    paths = sorted(
        (root / "index_membership" / f"index={str(index_code).zfill(6)}").glob(
            "snapshot=*/data.parquet"
        )
    )
    eligible = [
        path for path in paths if path.parent.name.removeprefix("snapshot=") <= as_of.isoformat()
    ]
    if not eligible:
        raise DataDownloadError(f"{index_code} 在 {as_of} 没有点时成分快照，禁止使用未来成分")
    return pd.read_parquet(eligible[-1])


def load_corporate_actions(output_dir: str | Path) -> pd.DataFrame:
    """Load fact tables into the normalized event schema used by the engine."""

    root = Path(output_dir).expanduser().resolve()
    frames: list[pd.DataFrame] = []
    specifications = (
        ("dividends.parquet", "ex_date", "dividend"),
        ("splits.parquet", "ex_date", "split"),
        ("rights.parquet", "record_date", "rights"),
        ("mergers.parquet", "event_date", "merger"),
        ("delistings.parquet", "delist_date", "delisting"),
    )
    for filename, date_column, event_type in specifications:
        path = root / "corporate_actions" / filename
        if not path.is_file():
            continue
        source = pd.read_parquet(path)
        if source.empty:
            continue
        if date_column not in source.columns or "symbol" not in source.columns:
            raise DataDownloadError(f"公司行为文件 {path} 缺少 {date_column} 或 symbol")
        normalized = pd.DataFrame(index=source.index)
        normalized["event_date"] = pd.to_datetime(source[date_column], errors="coerce")
        normalized["listing_date"] = (
            pd.to_datetime(source["listing_date"], errors="coerce")
            if "listing_date" in source.columns
            else pd.NaT
        )
        normalized["symbol"] = source["symbol"].astype("string").str.zfill(6)
        normalized["event_type"] = event_type
        for column in (
            "cash_per_share",
            "share_multiplier",
            "settlement_type",
            "replacement_symbol",
            "replacement_ratio",
            "recovery_rate",
            "rights_per_share",
            "subscription_price",
            "source",
        ):
            normalized[column] = source[column] if column in source.columns else None
        frames.append(normalized[NORMALIZED_ACTION_COLUMNS])
    if not frames:
        return pd.DataFrame(columns=NORMALIZED_ACTION_COLUMNS)
    events = pd.concat(frames, ignore_index=True)
    events = events.dropna(subset=["event_date", "symbol"])
    return events.sort_values(["event_date", "symbol", "event_type"]).reset_index(drop=True)


def load_security_status(output_dir: str | Path) -> pd.DataFrame:
    """Load effective-date security status facts if they have been built."""

    path = Path(output_dir).expanduser().resolve() / "security_status" / "history.parquet"
    if not path.is_file():
        raise DataDownloadError(f"缺少证券状态文件：{path}")
    return pd.read_parquet(path)


def sync_research_facts(
    output_dir: str | Path,
    *,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = ("000300", "000905", "000852"),
    dividend_loader: Callable[[str], pd.DataFrame] | None = None,
    rights_loader: Callable[[], pd.DataFrame] | None = None,
    sz_name_loader: Callable[[], pd.DataFrame] | None = None,
    index_loader: Callable[[str], pd.DataFrame] | None = None,
    now: datetime | None = None,
    progress: Callable[[str], None] | None = None,
) -> ResearchDataResult:
    """Build local facts and fetch the available bulk point-in-time references."""

    root = Path(output_dir).expanduser().resolve()
    if (
        dividend_loader is None
        or rights_loader is None
        or sz_name_loader is None
        or index_loader is None
    ):
        import akshare as ak

        dividend_loader = dividend_loader or (lambda report: ak.stock_fhps_em(date=report))
        rights_loader = rights_loader or ak.stock_pg_em
        sz_name_loader = sz_name_loader or (lambda: ak.stock_info_sz_change_name(symbol="简称变更"))
        index_loader = index_loader or (
            lambda index_code: ak.index_stock_cons_weight_csindex(symbol=index_code)
        )

    if progress is not None:
        progress("正在从前复权与不复权收盘价派生逐日复权因子")
    adjustment_artifacts, adjustment_rows = build_adjustment_factors(root)
    qfq_manifest = json.loads((root / "metadata" / "manifest.json").read_text(encoding="utf-8"))
    qfq_rows = sum(int(artifact["rows"]) for artifact in qfq_manifest["processed"].values())
    unmatched_factors = pd.read_parquet(
        root / "factors" / "adjustment" / "unmatched_qfq.parquet"
    )
    adjustment_coverage = {
        "qfq_rows": qfq_rows,
        "matched_factor_rows": adjustment_rows,
        "unmatched_qfq_rows": qfq_rows - adjustment_rows,
        "unmatched_reasons": {
            str(key): int(value)
            for key, value in unmatched_factors["reason"].value_counts().items()
        },
        "rule": "inner join on date+symbol; factor must be finite and positive",
    }
    if progress is not None:
        progress("正在生成退市终止事件（主动退出按公告、强制退市按转板规则）")
    delistings = build_delisting_events(root)
    if progress is not None:
        progress("正在下载深市历史简称并生成 ST/退市整理期状态")
    status = build_security_status(root, sz_name_loader())
    if progress is not None:
        progress("正在下载报告期分红送转事件")
    distribution_failures: list[str] = []
    dividends, splits = sync_dividend_and_split_events(
        root,
        start_date=start_date,
        end_date=end_date,
        loader=dividend_loader,
        failures=distribution_failures,
    )
    if progress is not None:
        progress("正在下载历史配股及缴款/上市日期")
    rights = sync_rights_events(
        root,
        start_date=start_date,
        end_date=end_date,
        loader=rights_loader,
    )
    timestamp = (now or datetime.now(UTC)).astimezone(UTC)
    index_frames = []
    for code in index_codes:
        if progress is not None:
            progress(f"正在保存 {code} 当前成分快照；不会回填到历史日期")
        index_frames.append(
            write_index_snapshot(root, code, index_loader(code), observed_at=timestamp)
        )
    index_rows = sum(len(frame) for frame in index_frames)

    tracked_paths = [
        root / "corporate_actions" / "dividends.parquet",
        root / "corporate_actions" / "splits.parquet",
        root / "corporate_actions" / "rights.parquet",
        root / "corporate_actions" / "mergers.parquet",
        root / "corporate_actions" / "delistings.parquet",
        root / "security_status" / "history.parquet",
        root / "security_status" / "szse_name_changes.parquet",
        root / "factors" / "adjustment" / "unmatched_qfq.parquet",
        *sorted(root.glob("index_membership/index=*/snapshot=*/data.parquet")),
    ]
    artifacts = {
        str(path.relative_to(root)): {"rows": len(pd.read_parquet(path)), "sha256": _sha256(path)}
        for path in tracked_paths
    }
    version_payload = {
        "coverage": [start_date.isoformat(), end_date.isoformat()],
        "adjustment_factors": adjustment_artifacts,
        "adjustment_factor_coverage": adjustment_coverage,
        "artifacts": artifacts,
        "indices": list(index_codes),
    }
    research_version = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(version_payload, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()
    )
    manifest_path = root / "metadata" / "research_manifest.json"
    manifest: dict[str, object] = {
        "schema_version": 1,
        "research_version": research_version,
        "created_at": timestamp.isoformat(),
        "coverage": {"start_date": start_date, "end_date": end_date},
        "adjustment_factors": adjustment_artifacts,
        "adjustment_factor_coverage": adjustment_coverage,
        "artifacts": artifacts,
        "indices": list(index_codes),
        "limitations": {
            "delisting_settlement": (
                "audited cash-option/share-exchange overrides are applied; other SSE/SZSE "
                "forced delistings are classified as transfer_board under exchange rules; "
                "post-transfer daily quotes and ultimate insolvency recoveries remain separate"
            ),
            "rights": (
                "Eastmoney bulk history; engine can ignore or subscribe with available cash; "
                "entitlement is recognized on listing_date, so the payment-to-listing receivable "
                "interval is not separately marked"
            ),
            "mergers": (
                "standalone table remains sparse; audited terminal share exchanges are stored "
                "in delistings.parquet"
            ),
            "historical_st": (
                "BaoStock SSE/SZSE flags are overlaid when the local cache exists; BSE history "
                "remains incomplete"
            ),
            "index_membership": "current dated snapshots only; no backfill into earlier dates",
            "distribution_report_failures": distribution_failures,
        },
    }
    _atomic_json(manifest_path, manifest)
    return ResearchDataResult(
        manifest_path=manifest_path,
        adjustment_rows=adjustment_rows,
        dividend_rows=len(dividends),
        split_rows=len(splits),
        rights_rows=len(rights),
        delisting_rows=len(delistings),
        status_rows=len(status),
        index_rows=index_rows,
    )
