"""Point-in-time research facts: adjustment factors, actions, status and indices."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd

from stock_backtester.data.cleaning import clean_daily_data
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
    "ex_date",
    "record_date",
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
    "symbol",
    "event_type",
    "cash_per_share",
    "share_multiplier",
    "settlement_type",
    "replacement_symbol",
    "replacement_ratio",
    "recovery_rate",
    "source",
]


@dataclass(frozen=True)
class ResearchDataResult:
    manifest_path: Path
    adjustment_rows: int
    dividend_rows: int
    split_rows: int
    delisting_rows: int
    status_rows: int
    index_rows: int


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
        qfq_presence = qfq[["date", "symbol", "close"]].merge(
            raw[["date", "symbol"]],
            on=["date", "symbol"],
            how="left",
            indicator=True,
        )
        missing_raw = qfq_presence[qfq_presence["_merge"] == "left_only"].copy()
        if not missing_raw.empty:
            missing_raw = missing_raw.rename(columns={"close": "qfq_close"})
            missing_raw["reason"] = "missing_unadjusted_bar"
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
    """Create terminal events without guessing a settlement type."""

    root = Path(output_dir).expanduser().resolve()
    universe = _load_universe(root)
    events: list[dict[str, object]] = []
    for row in universe[universe["status"] == "delisted"].itertuples(index=False):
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
                "settlement_type": "unresolved",
                "cash_per_share": None,
                "replacement_symbol": None,
                "replacement_ratio": None,
                "recovery_rate": None,
                "source": str(row.source),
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
    return 0.05 if is_st else 0.10


def build_security_status(
    output_dir: str | Path,
    sz_name_changes: pd.DataFrame,
) -> pd.DataFrame:
    """Build effective-date status intervals; only SZSE name history is complete."""

    root = Path(output_dir).expanduser().resolve()
    universe = _load_universe(root)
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
            rows.append(
                {
                    "symbol": symbol,
                    "effective_from": effective_from,
                    "effective_to": effective_to,
                    "security_name": name,
                    "status": ("delisting_period" if is_delisting else "st" if is_st else "listed"),
                    "is_st": is_st,
                    "is_delisting_period": is_delisting,
                    "is_tradable": True,
                    "eligible_for_buy": not is_delisting,
                    "price_limit_ratio": _price_limit_ratio(symbol, effective_from, is_st),
                    "history_complete": security.exchange == "SZSE",
                    "source": (
                        "SZSE stock_info_sz_change_name"
                        if security.exchange == "SZSE"
                        else "universe snapshot; dated name history unavailable"
                    ),
                }
            )
    status = pd.DataFrame(rows, columns=STATUS_COLUMNS).sort_values(["symbol", "effective_from"])
    _atomic_parquet(status, root / "security_status" / "history.parquet")
    _atomic_parquet(
        changes.sort_values(["证券代码", "变更日期"]),
        root / "security_status" / "szse_name_changes.parquet",
    )
    return status.reset_index(drop=True)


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
        normalized["symbol"] = source["symbol"].astype("string").str.zfill(6)
        normalized["event_type"] = event_type
        for column in (
            "cash_per_share",
            "share_multiplier",
            "settlement_type",
            "replacement_symbol",
            "replacement_ratio",
            "recovery_rate",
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
    sz_name_loader: Callable[[], pd.DataFrame] | None = None,
    index_loader: Callable[[str], pd.DataFrame] | None = None,
    now: datetime | None = None,
    progress: Callable[[str], None] | None = None,
) -> ResearchDataResult:
    """Build local facts and fetch the available bulk point-in-time references."""

    root = Path(output_dir).expanduser().resolve()
    if dividend_loader is None or sz_name_loader is None or index_loader is None:
        import akshare as ak

        dividend_loader = dividend_loader or (lambda report: ak.stock_fhps_em(date=report))
        sz_name_loader = sz_name_loader or (lambda: ak.stock_info_sz_change_name(symbol="简称变更"))
        index_loader = index_loader or (
            lambda index_code: ak.index_stock_cons_weight_csindex(symbol=index_code)
        )

    if progress is not None:
        progress("正在从前复权与不复权收盘价派生逐日复权因子")
    adjustment_artifacts, adjustment_rows = build_adjustment_factors(root)
    qfq_manifest = json.loads((root / "metadata" / "manifest.json").read_text(encoding="utf-8"))
    qfq_rows = sum(int(artifact["rows"]) for artifact in qfq_manifest["processed"].values())
    adjustment_coverage = {
        "qfq_rows": qfq_rows,
        "matched_factor_rows": adjustment_rows,
        "unmatched_qfq_rows": qfq_rows - adjustment_rows,
        "rule": "inner join on date+symbol; factor must be finite and positive",
    }
    if progress is not None:
        progress("正在生成退市终止事件（未证实结算方式保持 unresolved）")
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
            "delisting_settlement": "unresolved until event-specific evidence is imported",
            "rights": "schema present; bulk historical population not yet available",
            "mergers": "schema present; event-specific population not yet available",
            "historical_st": "SZSE dated name history; SSE/BSE history incomplete",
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
        delisting_rows=len(delistings),
        status_rows=len(status),
        index_rows=index_rows,
    )
