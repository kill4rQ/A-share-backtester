"""A small long-only double-moving-average strategy."""

from __future__ import annotations

import pandas as pd

from stock_backtester.exceptions import BacktestError


def double_moving_average_signals(
    close: pd.Series,
    short_window: int = 20,
    long_window: int = 60,
) -> pd.DataFrame:
    """Return moving averages and a long/flat signal calculated at each close.

    A signal of 1 means the short average is above the long average. The backtest
    engine deliberately delays this signal until the next trading day's open.
    """

    if short_window <= 0 or long_window <= 0:
        raise BacktestError("均线周期必须是正整数")
    if short_window >= long_window:
        raise BacktestError("短期均线周期必须小于长期均线周期")

    numeric_close = pd.to_numeric(close, errors="coerce")
    short_ma = numeric_close.rolling(short_window, min_periods=short_window).mean()
    long_ma = numeric_close.rolling(long_window, min_periods=long_window).mean()
    signal = (short_ma > long_ma).astype("int8")

    return pd.DataFrame(
        {
            "short_ma": short_ma,
            "long_ma": long_ma,
            "signal": signal,
        },
        index=close.index,
    )


def double_moving_average_target_weights(
    market_data: pd.DataFrame,
    short_window: int = 20,
    long_window: int = 60,
) -> pd.DataFrame:
    """Build complete equal-weight target portfolios when any symbol changes state."""

    required = {"date", "symbol", "close"}
    missing = sorted(required - set(market_data.columns))
    if missing:
        raise BacktestError(f"双均线策略数据缺少字段：{', '.join(missing)}")

    prepared = market_data.loc[:, ["date", "symbol", "close"]].copy()
    prepared["date"] = pd.to_datetime(prepared["date"], errors="coerce").dt.normalize()
    prepared["symbol"] = prepared["symbol"].astype("string").str.zfill(6)
    prepared["close"] = pd.to_numeric(prepared["close"], errors="coerce")
    if prepared.empty or prepared.isna().any().any():
        raise BacktestError("双均线策略数据为空或存在缺失值")

    events: list[pd.DataFrame] = []
    for symbol, group in prepared.sort_values(["symbol", "date"]).groupby("symbol"):
        group = group.reset_index(drop=True)
        indicators = double_moving_average_signals(
            group["close"],
            short_window=short_window,
            long_window=long_window,
        )
        symbol_events = group.loc[:, ["date"]].copy()
        symbol_events["symbol"] = str(symbol)
        symbol_events["signal"] = indicators["signal"].astype(int)
        events.append(symbol_events)

    combined = pd.concat(events, ignore_index=True).sort_values(["date", "symbol"])
    state: dict[str, int] = {}
    targets: list[dict[str, object]] = []
    fallback_symbol = str(combined["symbol"].min())
    for signal_date, day_events in combined.groupby("date", sort=True):
        changed = False
        for event in day_events.itertuples(index=False):
            previous = state.get(event.symbol, 0)
            current = int(event.signal)
            if current != previous:
                changed = True
            state[event.symbol] = current
        if not changed:
            continue
        active = sorted(symbol for symbol, signal in state.items() if signal == 1)
        if active:
            weight = 1 / len(active)
            targets.extend(
                {"date": signal_date, "symbol": symbol, "target_weight": weight}
                for symbol in active
            )
        else:
            targets.append({"date": signal_date, "symbol": fallback_symbol, "target_weight": 0.0})

    if not targets:
        raise BacktestError("指定区间内双均线没有产生任何持仓变化")
    return pd.DataFrame(targets)
