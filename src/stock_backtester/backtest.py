"""A minimal next-bar backtest for the double-moving-average strategy."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from stock_backtester.exceptions import BacktestError
from stock_backtester.strategies.moving_average import double_moving_average_signals

REQUIRED_BACKTEST_COLUMNS = {"date", "symbol", "open", "close"}


@dataclass(frozen=True)
class BacktestResult:
    """Summary and auditable details from one backtest run."""

    symbol: str
    start_date: date
    end_date: date
    initial_cash: float
    final_equity: float
    total_return: float
    annualized_return: float
    benchmark_return: float
    max_drawdown: float
    trade_count: int
    open_position: bool
    equity_curve: pd.DataFrame
    trades: pd.DataFrame


def load_processed_data(path: str | Path) -> pd.DataFrame:
    """Load one processed Parquet dataset with a user-facing error on failure."""

    parquet_path = Path(path).expanduser().resolve()
    if not parquet_path.exists() or not (parquet_path.is_file() or parquet_path.is_dir()):
        raise BacktestError(f"找不到回测数据：{parquet_path}")
    try:
        return pd.read_parquet(parquet_path)
    except Exception as exc:
        raise BacktestError(f"读取 Parquet 失败：{exc}") from exc


def load_processed_date_range(
    path: str | Path,
    *,
    start_date: date,
    end_date: date,
    columns: Sequence[str] | None = None,
    warmup_calendar_days: int = 0,
) -> pd.DataFrame:
    """Read only relevant annual partitions and trim them to a date range."""

    if start_date > end_date:
        raise BacktestError("数据开始日期不能晚于结束日期")
    if warmup_calendar_days < 0:
        raise BacktestError("预热天数不能为负数")
    dataset_path = Path(path).expanduser().resolve()
    if not dataset_path.exists():
        raise BacktestError(f"找不到回测数据：{dataset_path}")
    lower_bound = start_date - timedelta(days=warmup_calendar_days)
    try:
        if dataset_path.is_file():
            data = pd.read_parquet(dataset_path, columns=columns)
        else:
            annual = sorted(dataset_path.glob("year=*/data.parquet"))
            if annual:
                selected = [
                    item
                    for item in annual
                    if lower_bound.year
                    <= int(item.parent.name.removeprefix("year="))
                    <= end_date.year
                ]
                if not selected:
                    raise BacktestError("指定日期范围没有对应的年度 Parquet")
                data = pd.concat(
                    [pd.read_parquet(item, columns=columns) for item in selected],
                    ignore_index=True,
                )
            else:
                data = pd.read_parquet(dataset_path, columns=columns)
    except BacktestError:
        raise
    except Exception as exc:
        raise BacktestError(f"读取年度 Parquet 失败：{exc}") from exc
    if "date" not in data.columns:
        raise BacktestError("回测数据缺少 date 字段")
    dates = pd.to_datetime(data["date"], errors="coerce")
    data = data[(dates.dt.date >= lower_bound) & (dates.dt.date <= end_date)].copy()
    if data.empty:
        raise BacktestError("指定日期范围内没有数据")
    return data.reset_index(drop=True)


def _prepare_data(
    data: pd.DataFrame,
    start_date: date | None,
    end_date: date | None,
) -> pd.DataFrame:
    missing = sorted(REQUIRED_BACKTEST_COLUMNS - set(data.columns))
    if missing:
        raise BacktestError(f"回测数据缺少字段：{', '.join(missing)}")

    prepared = data.loc[:, ["date", "symbol", "open", "close"]].copy()
    prepared["date"] = pd.to_datetime(prepared["date"], errors="coerce").dt.normalize()
    prepared["symbol"] = prepared["symbol"].astype("string")
    prepared["open"] = pd.to_numeric(prepared["open"], errors="coerce")
    prepared["close"] = pd.to_numeric(prepared["close"], errors="coerce")

    if start_date is not None:
        prepared = prepared[prepared["date"].dt.date >= start_date]
    if end_date is not None:
        prepared = prepared[prepared["date"].dt.date <= end_date]
    prepared = prepared.sort_values("date", kind="stable").reset_index(drop=True)

    if prepared.empty:
        raise BacktestError("指定日期范围内没有可回测数据")
    if prepared[["date", "symbol", "open", "close"]].isna().any().any():
        raise BacktestError("回测所需的日期、股票代码或价格存在缺失值")
    if prepared["date"].duplicated().any():
        raise BacktestError("回测数据存在重复交易日期")
    if prepared["symbol"].nunique() != 1:
        raise BacktestError("最小回测器每次只接受一只股票的数据")

    for column in ("open", "close"):
        finite = prepared[column].map(lambda value: math.isfinite(float(value)))
        if not finite.all() or (prepared[column] <= 0).any():
            raise BacktestError(f"回测字段 {column} 必须全部是有限正数")
    return prepared


def _maximum_affordable_shares(
    cash: float,
    price: float,
    lot_size: int,
    commission_rate: float,
    minimum_commission: float,
) -> int:
    shares = int(cash // (price * lot_size)) * lot_size
    while shares > 0:
        value = shares * price
        commission = max(value * commission_rate, minimum_commission)
        if value + commission <= cash:
            return shares
        shares -= lot_size
    return 0


def run_double_moving_average_backtest(
    data: pd.DataFrame,
    *,
    short_window: int = 20,
    long_window: int = 60,
    initial_cash: float = 100_000.0,
    commission_rate: float = 0.0003,
    minimum_commission: float = 5.0,
    lot_size: int = 100,
    start_date: date | None = None,
    end_date: date | None = None,
) -> BacktestResult:
    """Run a long/flat backtest, executing each close signal at the next open.

    This deliberately small model uses whole A-share board lots and symmetric
    commission. It does not yet model stamp duty, slippage, dividends, limit-up/
    limit-down execution, suspensions, or portfolio-level capital allocation.
    """

    if initial_cash <= 0:
        raise BacktestError("初始资金必须大于零")
    if commission_rate < 0 or minimum_commission < 0:
        raise BacktestError("手续费参数不能为负数")
    if lot_size <= 0:
        raise BacktestError("每手股数必须大于零")
    if start_date is not None and end_date is not None and start_date > end_date:
        raise BacktestError("回测开始日期不能晚于结束日期")

    prepared = _prepare_data(data, start_date, end_date)
    indicators = double_moving_average_signals(
        prepared["close"],
        short_window=short_window,
        long_window=long_window,
    )
    target_at_open = indicators["signal"].shift(1, fill_value=0)

    cash = float(initial_cash)
    shares = 0
    trades: list[dict[str, object]] = []
    daily: list[dict[str, object]] = []

    for index, row in prepared.iterrows():
        target = int(target_at_open.iloc[index])
        open_price = float(row["open"])

        if target == 1 and shares == 0:
            buy_shares = _maximum_affordable_shares(
                cash,
                open_price,
                lot_size,
                commission_rate,
                minimum_commission,
            )
            if buy_shares > 0:
                value = buy_shares * open_price
                commission = max(value * commission_rate, minimum_commission)
                cash -= value + commission
                shares = buy_shares
                trades.append(
                    {
                        "date": row["date"],
                        "side": "buy",
                        "price": open_price,
                        "shares": shares,
                        "commission": commission,
                        "cash_after": cash,
                    }
                )
        elif target == 0 and shares > 0:
            value = shares * open_price
            commission = max(value * commission_rate, minimum_commission)
            sold_shares = shares
            cash += value - commission
            shares = 0
            trades.append(
                {
                    "date": row["date"],
                    "side": "sell",
                    "price": open_price,
                    "shares": sold_shares,
                    "commission": commission,
                    "cash_after": cash,
                }
            )

        equity = cash + shares * float(row["close"])
        daily.append(
            {
                "date": row["date"],
                "close": float(row["close"]),
                "short_ma": indicators.at[index, "short_ma"],
                "long_ma": indicators.at[index, "long_ma"],
                "signal": int(indicators.at[index, "signal"]),
                "position_shares": shares,
                "cash": cash,
                "equity": equity,
            }
        )

    equity_curve = pd.DataFrame(daily)
    trade_frame = pd.DataFrame(
        trades,
        columns=["date", "side", "price", "shares", "commission", "cash_after"],
    )
    final_equity = float(equity_curve["equity"].iloc[-1])
    total_return = final_equity / initial_cash - 1
    elapsed_days = (prepared["date"].iloc[-1] - prepared["date"].iloc[0]).days
    years = elapsed_days / 365.25
    annualized_return = (
        (final_equity / initial_cash) ** (1 / years) - 1 if years > 0 else total_return
    )
    drawdown = equity_curve["equity"] / equity_curve["equity"].cummax() - 1
    benchmark_return = prepared["close"].iloc[-1] / prepared["close"].iloc[0] - 1

    return BacktestResult(
        symbol=str(prepared["symbol"].iloc[0]),
        start_date=prepared["date"].iloc[0].date(),
        end_date=prepared["date"].iloc[-1].date(),
        initial_cash=float(initial_cash),
        final_equity=final_equity,
        total_return=float(total_return),
        annualized_return=float(annualized_return),
        benchmark_return=float(benchmark_return),
        max_drawdown=float(drawdown.min()),
        trade_count=len(trade_frame),
        open_position=shares > 0,
        equity_curve=equity_curve,
        trades=trade_frame,
    )
