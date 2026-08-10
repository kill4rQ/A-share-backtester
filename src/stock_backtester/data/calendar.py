"""A-share exchange trading-calendar acquisition."""

from __future__ import annotations

from datetime import date

import pandas as pd

from stock_backtester.exceptions import DataDownloadError


def fetch_a_share_trading_calendar(start_date: date, end_date: date) -> pd.DataFrame:
    """Fetch and normalize historical market trading dates exposed by AKShare."""

    try:
        import akshare as ak

        raw = ak.tool_trade_date_hist_sina()
    except Exception as exc:
        raise DataDownloadError(f"获取 A 股交易日历失败：{exc}") from exc

    if not isinstance(raw, pd.DataFrame) or "trade_date" not in raw.columns:
        raise DataDownloadError("A 股交易日历缺少 trade_date 字段")
    calendar = pd.DataFrame({"date": pd.to_datetime(raw["trade_date"], errors="coerce")})
    calendar = calendar.dropna().drop_duplicates("date").sort_values("date")
    calendar = calendar[
        (calendar["date"] >= pd.Timestamp(start_date))
        & (calendar["date"] <= pd.Timestamp(end_date))
    ].reset_index(drop=True)
    if calendar.empty:
        raise DataDownloadError("指定区间内没有 A 股交易日")
    return calendar
