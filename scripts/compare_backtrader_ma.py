"""Cross-check one-symbol moving-average execution against Backtrader.

This is a validation utility, not a second production backtest path.  It first
compares both engines with zero costs and the same adjusted bars, then compares
this project's A-share model with a portable Backtrader baseline that lacks
China-specific corporate-action, tax, status, and price-limit handling.
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import backtrader as bt
import pandas as pd

from stock_backtester.backtest import load_processed_date_range
from stock_backtester.data.research import load_corporate_actions, load_security_status
from stock_backtester.market_rules import AShareCostModel
from stock_backtester.portfolio import PortfolioBacktestResult, run_portfolio_backtest
from stock_backtester.strategies.moving_average import double_moving_average_target_weights


class SignalData(bt.feeds.PandasData):
    lines = ("signal",)
    params = (("signal", "signal"),)


class MinimumCommission(bt.CommInfoBase):
    params = (
        ("commission", 0.0),
        ("minimum", 0.0),
        ("stocklike", True),
        ("commtype", bt.CommInfoBase.COMM_PERC),
        ("percabs", True),
    )

    def _getcommission(self, size: float, price: float, pseudoexec: bool) -> float:
        del pseudoexec
        if not size:
            return 0.0
        return max(abs(size) * price * self.p.commission, self.p.minimum)


class MovingAverageParityStrategy(bt.Strategy):
    params = (
        ("lot_size", 100),
        ("commission_rate", 0.0),
        ("minimum_commission", 0.0),
        ("slippage_rate", 0.0),
    )

    def __init__(self) -> None:
        self.daily: list[dict[str, object]] = []
        self.trades: list[dict[str, object]] = []

    def next_open(self) -> None:
        if len(self.data) < 2:
            return
        desired_long = bool(self.data.signal[-1] > 0)
        current_shares = int(self.position.size)
        if desired_long and current_shares == 0:
            open_price = float(self.data.open[0])
            execution_price = open_price * (1 + self.p.slippage_rate)
            cash = float(self.broker.getcash())
            shares = int(cash // (execution_price * self.p.lot_size)) * self.p.lot_size
            while shares > 0:
                commission = max(
                    shares * execution_price * self.p.commission_rate,
                    self.p.minimum_commission,
                )
                if shares * execution_price + commission <= cash:
                    break
                shares -= self.p.lot_size
            if shares > 0:
                order = self.buy(size=shares)
                order.addinfo(market_price=open_price)
        elif not desired_long and current_shares > 0:
            order = self.sell(size=current_shares)
            order.addinfo(market_price=float(self.data.open[0]))

    def notify_order(self, order: bt.Order) -> None:
        if order.status != order.Completed:
            return
        self.trades.append(
            {
                "date": bt.num2date(order.executed.dt).date().isoformat(),
                "side": "buy" if order.isbuy() else "sell",
                "shares": abs(int(order.executed.size)),
                "execution_price": float(order.executed.price),
                "commission": float(order.executed.comm),
                "slippage_cost": abs(
                    float(order.executed.price) - float(order.info.market_price)
                )
                * abs(int(order.executed.size)),
            }
        )

    def next(self) -> None:
        self.daily.append(
            {
                "date": self.data.datetime.date(0).isoformat(),
                "equity": float(self.broker.getvalue()),
            }
        )


def _zero_cost_model() -> AShareCostModel:
    return AShareCostModel(
        commission_rate=0,
        minimum_commission=0,
        slippage_bps=0,
        stamp_duty_before_2023_08_28=0,
        stamp_duty_from_2023_08_28=0,
        transfer_fee_before_2022_04_29=0,
        bse_transfer_fee_before_2022_04_29=0,
        transfer_fee_from_2022_04_29=0,
    )


def _anchor_targets(targets: pd.DataFrame, start_date: date) -> pd.DataFrame:
    dates = pd.to_datetime(targets["date"]).dt.normalize()
    pieces: list[pd.DataFrame] = []
    prior = dates[dates <= pd.Timestamp(start_date)]
    if not prior.empty:
        anchor = targets[dates == prior.max()].copy()
        anchor["date"] = pd.Timestamp(start_date)
        pieces.append(anchor)
    later = targets[dates > pd.Timestamp(start_date)]
    if not later.empty:
        pieces.append(later)
    if not pieces:
        raise ValueError("指定区间没有可执行的双均线目标")
    return pd.concat(pieces, ignore_index=True)


def _backtrader_run(
    market: pd.DataFrame,
    signals: pd.DataFrame,
    *,
    initial_cash: float,
    lot_size: int,
    commission_rate: float,
    minimum_commission: float,
    slippage_bps: float,
) -> dict[str, Any]:
    frame = market.merge(signals, on="date", how="left", validate="one_to_one")
    frame["signal"] = frame["signal"].fillna(0).astype(int)
    frame = frame.set_index("date").sort_index()
    frame["openinterest"] = 0

    cerebro = bt.Cerebro(cheat_on_open=True, stdstats=False)
    cerebro.adddata(SignalData(dataname=frame))
    cerebro.addstrategy(
        MovingAverageParityStrategy,
        lot_size=lot_size,
        commission_rate=commission_rate,
        minimum_commission=minimum_commission,
        slippage_rate=slippage_bps / 10_000,
    )
    cerebro.broker.setcash(initial_cash)
    cerebro.broker.addcommissioninfo(
        MinimumCommission(
            commission=commission_rate,
            minimum=minimum_commission,
        )
    )
    if slippage_bps:
        cerebro.broker.set_slippage_perc(
            slippage_bps / 10_000,
            slip_open=True,
            slip_match=True,
            slip_out=True,
        )
    [strategy] = cerebro.run(runonce=False)
    final_equity = float(cerebro.broker.getvalue())
    return {
        "engine": f"backtrader {bt.__version__}",
        "final_equity": final_equity,
        "total_return": final_equity / initial_cash - 1,
        "trade_count": len(strategy.trades),
        "commission": sum(float(trade["commission"]) for trade in strategy.trades),
        "slippage_cost": sum(float(trade["slippage_cost"]) for trade in strategy.trades),
        "daily": strategy.daily,
        "trades": strategy.trades,
    }


def _project_summary(result: PortfolioBacktestResult) -> dict[str, Any]:
    return {
        "engine": "stock-backtester",
        "final_equity": result.final_equity,
        "total_return": result.total_return,
        "trade_count": result.trade_count,
        "explicit_fees": result.total_explicit_fees,
        "dividend_tax": result.total_dividend_tax,
        "slippage_cost": result.total_slippage_cost,
    }


def _maximum_daily_equity_gap(
    project: PortfolioBacktestResult,
    backtrader_result: dict[str, Any],
) -> float:
    left = project.daily[["date", "equity"]].copy()
    left["date"] = pd.to_datetime(left["date"])
    right = pd.DataFrame(backtrader_result["daily"])
    right["date"] = pd.to_datetime(right["date"])
    compared = left.merge(right, on="date", suffixes=("_project", "_backtrader"))
    if compared.empty:
        return math.nan
    return float((compared["equity_project"] - compared["equity_backtrader"]).abs().max())


def compare(args: argparse.Namespace) -> dict[str, object]:
    warmup_days = max(args.long_window * 3, 90)
    adjusted_root = args.data_root / "processed/daily/adjust=qfq"
    unadjusted_root = args.data_root / "processed/daily_unadjusted"
    signal_history = load_processed_date_range(
        adjusted_root,
        start_date=args.start_date,
        end_date=args.end_date,
        columns=["date", "symbol", "close"],
        warmup_calendar_days=warmup_days,
    )
    signal_history = signal_history[signal_history["symbol"].astype(str) == args.symbol].copy()
    if signal_history.empty:
        raise ValueError(f"没有找到 {args.symbol} 的前复权行情")
    targets = _anchor_targets(
        double_moving_average_target_weights(
            signal_history,
            short_window=args.short_window,
            long_window=args.long_window,
        ),
        args.start_date,
    )

    independent = signal_history.sort_values("date").copy()
    independent["short_ma"] = independent["close"].rolling(args.short_window).mean()
    independent["long_ma"] = independent["close"].rolling(args.long_window).mean()
    independent["signal"] = (independent["short_ma"] > independent["long_ma"]).astype(int)
    signals = independent.loc[
        (independent["date"].dt.date >= args.start_date)
        & (independent["date"].dt.date <= args.end_date),
        ["date", "signal"],
    ]

    columns = ["date", "symbol", "open", "high", "low", "close", "volume", "amount"]
    adjusted_market = load_processed_date_range(
        adjusted_root,
        start_date=args.start_date,
        end_date=args.end_date,
        columns=columns,
    )
    adjusted_market = adjusted_market[
        adjusted_market["symbol"].astype(str) == args.symbol
    ].reset_index(drop=True)
    unadjusted_market = load_processed_date_range(
        unadjusted_root,
        start_date=args.start_date,
        end_date=args.end_date,
        columns=columns,
    )
    unadjusted_market = unadjusted_market[
        unadjusted_market["symbol"].astype(str) == args.symbol
    ].reset_index(drop=True)

    project_control = run_portfolio_backtest(
        adjusted_market,
        targets,
        initial_cash=args.initial_cash,
        lot_size=args.lot_size,
        cost_model=_zero_cost_model(),
    )
    backtrader_control = _backtrader_run(
        adjusted_market,
        signals,
        initial_cash=args.initial_cash,
        lot_size=args.lot_size,
        commission_rate=0,
        minimum_commission=0,
        slippage_bps=0,
    )

    realistic_costs = AShareCostModel(
        commission_rate=args.commission_rate,
        minimum_commission=args.minimum_commission,
        slippage_bps=args.slippage_bps,
        slippage_model="fixed",
    )
    project_realistic = run_portfolio_backtest(
        unadjusted_market,
        targets,
        initial_cash=args.initial_cash,
        lot_size=args.lot_size,
        cost_model=realistic_costs,
        corporate_actions=load_corporate_actions(args.data_root),
        security_status=load_security_status(args.data_root),
        delisting_policy="strict",
    )
    backtrader_portable = _backtrader_run(
        adjusted_market,
        signals,
        initial_cash=args.initial_cash,
        lot_size=args.lot_size,
        commission_rate=args.commission_rate,
        minimum_commission=args.minimum_commission,
        slippage_bps=args.slippage_bps,
    )

    control_project = _project_summary(project_control)
    control_gap = project_control.final_equity - float(backtrader_control["final_equity"])
    realistic_project = _project_summary(project_realistic)
    realistic_gap = project_realistic.final_equity - float(backtrader_portable["final_equity"])
    return {
        "schema_version": 1,
        "scope": {
            "symbol": args.symbol,
            "start_date": args.start_date.isoformat(),
            "end_date": args.end_date.isoformat(),
            "short_window": args.short_window,
            "long_window": args.long_window,
            "initial_cash": args.initial_cash,
            "lot_size": args.lot_size,
        },
        "controlled_parity": {
            "description": "same qfq OHLCV, independent SMA signal, next-open, zero costs",
            "project": control_project,
            "backtrader": {
                key: value
                for key, value in backtrader_control.items()
                if key not in {"daily", "trades"}
            },
            "final_equity_gap": control_gap,
            "maximum_daily_equity_gap": _maximum_daily_equity_gap(
                project_control, backtrader_control
            ),
            "project_trades": project_control.trades.to_dict("records"),
            "backtrader_trades": backtrader_control["trades"],
        },
        "a_share_model_gap": {
            "description": (
                "project uses unadjusted execution, explicit corporate actions, A-share "
                "tax/status rules; Backtrader baseline uses qfq bars plus commission/slippage"
            ),
            "project": realistic_project,
            "backtrader": {
                key: value
                for key, value in backtrader_portable.items()
                if key not in {"daily", "trades"}
            },
            "final_equity_gap": realistic_gap,
            "maximum_daily_equity_gap": _maximum_daily_equity_gap(
                project_realistic, backtrader_portable
            ),
        },
        "limitations": [
            "single-symbol cross-check; it does not validate multi-asset allocation",
            "Backtrader baseline has no historical stamp duty, transfer fee, dividend tax, ST, "
            "price-limit, suspension, participation-cap, or delisting event model",
            "matching results prove core scheduling/accounting parity, not data correctness",
        ],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path("data"))
    parser.add_argument("--symbol", default="000001")
    parser.add_argument("--start-date", type=date.fromisoformat, default=date(2020, 1, 1))
    parser.add_argument("--end-date", type=date.fromisoformat, default=date(2025, 12, 31))
    parser.add_argument("--short-window", type=int, default=20)
    parser.add_argument("--long-window", type=int, default=60)
    parser.add_argument("--initial-cash", type=float, default=1_000_000)
    parser.add_argument("--lot-size", type=int, default=100)
    parser.add_argument("--commission-rate", type=float, default=0.0003)
    parser.add_argument("--minimum-commission", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, default=5.0)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("outputs/engine_comparison_backtrader.json"),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    result = compare(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    controlled = result["controlled_parity"]
    model_gap = result["a_share_model_gap"]
    print(f"对照结果：{args.output.resolve()}")
    print(f"零成本期末权益差：{controlled['final_equity_gap']:.6f}")
    print(f"零成本最大逐日权益差：{controlled['maximum_daily_equity_gap']:.6f}")
    print(f"A 股完整模型与通用 Backtrader 基线期末权益差：{model_gap['final_equity_gap']:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
