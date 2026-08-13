"""Reproducible benchmark series built from adjusted market observations."""

from __future__ import annotations

import math

import pandas as pd

from stock_backtester.exceptions import BacktestError


def equal_weight_market_benchmark(adjusted_close: pd.DataFrame) -> pd.Series:
    """Return a daily-rebalanced equal-weight index of observed symbol returns.

    This is a broad A-share research benchmark, not an official capitalization-
    weighted exchange index. Each symbol contributes equally whenever a valid
    adjusted close-to-close return is observable.
    """

    required = {"date", "symbol", "close"}
    missing = sorted(required - set(adjusted_close.columns))
    if missing:
        raise BacktestError(f"市场基准数据缺少字段：{', '.join(missing)}")
    prepared = adjusted_close.loc[:, ["date", "symbol", "close"]].copy()
    prepared["date"] = pd.to_datetime(prepared["date"], errors="coerce").dt.normalize()
    prepared["symbol"] = prepared["symbol"].astype("string").str.zfill(6)
    prepared["close"] = pd.to_numeric(prepared["close"], errors="coerce")
    if prepared.empty or prepared.isna().any().any():
        raise BacktestError("市场基准数据为空或存在缺失值")
    if prepared.duplicated(["date", "symbol"]).any():
        raise BacktestError("市场基准数据存在重复的日期和股票组合")
    finite = prepared["close"].map(lambda value: math.isfinite(float(value)))
    if not finite.all() or (prepared["close"] <= 0).any():
        raise BacktestError("市场基准收盘价必须是有限正数")

    prepared = prepared.sort_values(["symbol", "date"])
    previous = prepared.groupby("symbol", sort=False)["close"].shift(1)
    prepared["daily_return"] = prepared["close"] / previous - 1
    market_return = prepared.groupby("date", sort=True)["daily_return"].mean()
    all_dates = pd.DatetimeIndex(sorted(prepared["date"].unique()))
    market_return = market_return.reindex(all_dates).fillna(0.0)
    values = (1 + market_return).cumprod()
    values.name = "benchmark"
    return values
