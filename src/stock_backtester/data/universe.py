"""Discover a reproducible A-share universe snapshot through AKShare."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd

from stock_backtester.exceptions import DataDownloadError


@dataclass(frozen=True)
class UniverseSnapshot:
    data: pd.DataFrame
    sources: tuple[str, ...]
    warnings: tuple[str, ...]


def _pick_column(data: pd.DataFrame, candidates: tuple[str, ...]) -> str | None:
    for candidate in candidates:
        if candidate in data.columns:
            return candidate
    return None


def _exchange(symbol: str) -> str:
    if symbol.startswith("6"):
        return "SSE"
    if symbol.startswith(("0", "3")):
        return "SZSE"
    if symbol.startswith(("4", "8", "9")):
        return "BSE"
    return "UNKNOWN"


def _normalize_universe_frame(
    data: pd.DataFrame,
    *,
    status: str,
    source: str,
) -> pd.DataFrame:
    code_column = _pick_column(
        data,
        ("code", "证券代码", "公司代码", "股票代码", "A股代码", "代码"),
    )
    name_column = _pick_column(
        data,
        ("name", "证券简称", "公司简称", "股票简称", "A股简称", "简称"),
    )
    if code_column is None or name_column is None:
        raise DataDownloadError(f"{source} 股票目录缺少代码或简称字段")

    listing_column = _pick_column(
        data,
        ("上市日期", "A股上市日期", "list_date", "listing_date"),
    )
    delisting_column = _pick_column(
        data,
        (
            "终止上市日期",
            "退市日期",
            "暂停上市日期",
            "delist_date",
            "delisting_date",
        ),
    )

    normalized = pd.DataFrame(
        {
            "symbol": data[code_column].astype("string").str.strip().str.zfill(6),
            "name": data[name_column].astype("string").str.strip(),
            "status": status,
            "source": source,
        }
    )
    normalized["list_date"] = (
        pd.to_datetime(data[listing_column], errors="coerce").dt.date
        if listing_column is not None
        else None
    )
    normalized["delist_date"] = (
        pd.to_datetime(data[delisting_column], errors="coerce").dt.date
        if delisting_column is not None
        else None
    )
    normalized = normalized[normalized["symbol"].str.fullmatch(r"\d{6}", na=False)]
    normalized = normalized[~normalized["symbol"].str.startswith(("200", "900"), na=False)]
    normalized["exchange"] = normalized["symbol"].map(_exchange)
    return normalized[normalized["exchange"] != "UNKNOWN"].reset_index(drop=True)


def _call_optional(
    function: Any,
    kwargs: dict[str, object],
    *,
    status: str,
    source: str,
    warnings: list[str],
) -> pd.DataFrame | None:
    try:
        data = function(**kwargs)
        if not isinstance(data, pd.DataFrame) or data.empty:
            raise ValueError("未返回数据")
        return _normalize_universe_frame(data, status=status, source=source)
    except Exception as exc:
        warnings.append(f"{source} 获取失败：{exc}")
        return None


def fetch_a_share_universe(
    *,
    include_delisted: bool = True,
    start_date: date | None = None,
) -> UniverseSnapshot:
    """Return current A shares plus best-effort Shanghai/Shenzhen delisted shares."""

    try:
        import akshare as ak
    except Exception as exc:
        raise DataDownloadError(f"加载 AKShare 失败：{exc}") from exc

    warnings: list[str] = []
    frames: list[pd.DataFrame] = []
    sources: list[str] = []
    exchange_calls = (
        (ak.stock_info_sh_name_code, {"symbol": "主板A股"}, "stock_info_sh_name_code"),
        (ak.stock_info_sh_name_code, {"symbol": "科创板"}, "stock_info_sh_name_code_kcb"),
        (ak.stock_info_sz_name_code, {"symbol": "A股列表"}, "stock_info_sz_name_code"),
        (ak.stock_info_bj_name_code, {}, "stock_info_bj_name_code"),
    )

    current = _call_optional(
        ak.stock_info_a_code_name,
        {},
        status="listed",
        source="stock_info_a_code_name",
        warnings=warnings,
    )
    if current is None:
        for function, kwargs, source in exchange_calls:
            frame = _call_optional(
                function,
                kwargs,
                status="listed",
                source=source,
                warnings=warnings,
            )
            if frame is not None:
                frames.append(frame)
                sources.append(source)
    else:
        enrichments: list[pd.DataFrame] = []
        for function, kwargs, source in exchange_calls:
            frame = _call_optional(
                function,
                kwargs,
                status="listed",
                source=source,
                warnings=warnings,
            )
            if frame is not None:
                enrichments.append(frame)
                sources.append(source)
        if enrichments:
            listing_reference = (
                pd.concat(enrichments, ignore_index=True)
                .dropna(subset=["list_date"])
                .drop_duplicates("symbol", keep="first")
                .set_index("symbol")["list_date"]
            )
            current["list_date"] = current["list_date"].combine_first(
                current["symbol"].map(listing_reference)
            )
        frames.append(current)
        sources.insert(0, "stock_info_a_code_name")

    if not frames:
        details = "；".join(warnings)
        raise DataDownloadError(f"无法获取当前 A 股列表：{details}")

    if include_delisted:
        delisted_calls = (
            (
                ak.stock_info_sh_delist,
                {"symbol": "全部"},
                "stock_info_sh_delist",
            ),
            (
                ak.stock_info_sz_delist,
                {"symbol": "终止上市公司"},
                "stock_info_sz_delist",
            ),
        )
        for function, kwargs, source in delisted_calls:
            frame = _call_optional(
                function,
                kwargs,
                status="delisted",
                source=source,
                warnings=warnings,
            )
            if frame is not None:
                if start_date is not None and frame["delist_date"].notna().any():
                    frame = frame[
                        frame["delist_date"].isna() | (frame["delist_date"] >= start_date)
                    ]
                frames.append(frame)
                sources.append(source)

    universe = pd.concat(frames, ignore_index=True)
    universe["_listed_first"] = universe["status"].eq("listed").astype(int)
    universe = (
        universe.sort_values(["symbol", "_listed_first"], ascending=[True, False])
        .drop_duplicates("symbol", keep="first")
        .drop(columns="_listed_first")
        .sort_values("symbol")
        .reset_index(drop=True)
    )
    return UniverseSnapshot(universe, tuple(sources), tuple(warnings))
