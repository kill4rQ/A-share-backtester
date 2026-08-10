"""Daily multi-asset A-share portfolio backtest engine."""

from __future__ import annotations

import bisect
import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal

import pandas as pd

from stock_backtester.exceptions import BacktestError
from stock_backtester.market_rules import AShareCostModel

MARKET_COLUMNS = {"date", "symbol", "open", "high", "low", "close", "volume", "amount"}
TARGET_COLUMNS = {"date", "symbol", "target_weight"}
ACTION_REQUIRED_COLUMNS = {"event_date", "symbol", "event_type"}
STATUS_REQUIRED_COLUMNS = {
    "symbol",
    "effective_from",
    "effective_to",
    "is_tradable",
    "eligible_for_buy",
    "price_limit_ratio",
}


@dataclass(frozen=True)
class PortfolioBacktestResult:
    start_date: date
    end_date: date
    initial_cash: float
    final_equity: float
    total_return: float
    annualized_return: float
    annualized_volatility: float
    sharpe_ratio: float
    max_drawdown: float
    trade_count: int
    rejected_order_count: int
    total_explicit_fees: float
    total_slippage_cost: float
    daily: pd.DataFrame
    trades: pd.DataFrame
    orders: pd.DataFrame
    positions: pd.DataFrame
    corporate_actions: pd.DataFrame


def _prepare_market(data: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(MARKET_COLUMNS - set(data.columns))
    if missing:
        raise BacktestError(f"多股回测数据缺少字段：{', '.join(missing)}")
    market = data.loc[:, sorted(MARKET_COLUMNS)].copy()
    market["date"] = pd.to_datetime(market["date"], errors="coerce").dt.normalize()
    market["symbol"] = market["symbol"].astype("string").str.zfill(6)
    for column in ("open", "high", "low", "close", "volume", "amount"):
        market[column] = pd.to_numeric(market[column], errors="coerce")
    if market.empty or market.isna().any().any():
        raise BacktestError("多股回测数据为空或存在缺失值")
    if market.duplicated(["date", "symbol"]).any():
        raise BacktestError("多股回测数据存在重复的日期和股票组合")
    prices = market[["open", "high", "low", "close"]]
    finite = prices.map(lambda value: math.isfinite(float(value))).all().all()
    if not finite or (prices <= 0).any().any():
        raise BacktestError("多股回测价格必须是有限正数")
    return market.sort_values(["date", "symbol"]).reset_index(drop=True)


def _prepare_targets(targets: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(TARGET_COLUMNS - set(targets.columns))
    if missing:
        raise BacktestError(f"目标权重缺少字段：{', '.join(missing)}")
    prepared = targets.loc[:, ["date", "symbol", "target_weight"]].copy()
    prepared["date"] = pd.to_datetime(prepared["date"], errors="coerce").dt.normalize()
    prepared["symbol"] = prepared["symbol"].astype("string").str.zfill(6)
    prepared["target_weight"] = pd.to_numeric(prepared["target_weight"], errors="coerce")
    if prepared.empty or prepared.isna().any().any():
        raise BacktestError("目标权重为空或存在缺失值")
    if prepared.duplicated(["date", "symbol"]).any():
        raise BacktestError("同一信号日的同一股票存在重复权重")
    if (prepared["target_weight"] < 0).any():
        raise BacktestError("只做多引擎不接受负权重")
    totals = prepared.groupby("date")["target_weight"].sum()
    if (totals > 1 + 1e-9).any():
        raise BacktestError("单个调仓日的目标权重之和不能超过 1")
    return prepared.sort_values(["date", "symbol"]).reset_index(drop=True)


def _prepare_corporate_actions(data: pd.DataFrame | None) -> pd.DataFrame:
    columns = [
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
    if data is None or data.empty:
        return pd.DataFrame(columns=columns)
    missing = sorted(ACTION_REQUIRED_COLUMNS - set(data.columns))
    if missing:
        raise BacktestError(f"公司行为缺少字段：{', '.join(missing)}")
    prepared = data.copy()
    for column in columns:
        if column not in prepared.columns:
            prepared[column] = None
    prepared = prepared[columns]
    prepared["event_date"] = pd.to_datetime(prepared["event_date"], errors="coerce").dt.normalize()
    prepared["symbol"] = prepared["symbol"].astype("string").str.zfill(6)
    prepared["event_type"] = prepared["event_type"].astype("string").str.lower()
    for column in ("cash_per_share", "share_multiplier", "replacement_ratio", "recovery_rate"):
        prepared[column] = pd.to_numeric(prepared[column], errors="coerce")
    invalid = prepared["event_date"].isna() | prepared["symbol"].isna()
    if invalid.any():
        raise BacktestError("公司行为存在无效日期或股票代码")
    supported = {"dividend", "split", "merger", "delisting"}
    unknown = sorted(set(prepared["event_type"].dropna().astype(str)) - supported)
    if unknown:
        raise BacktestError(f"不支持的公司行为类型：{', '.join(unknown)}")
    return prepared.sort_values(["event_date", "symbol", "event_type"]).reset_index(drop=True)


def _prepare_security_status(data: pd.DataFrame | None) -> dict[str, list[dict[str, object]]]:
    if data is None or data.empty:
        return {}
    missing = sorted(STATUS_REQUIRED_COLUMNS - set(data.columns))
    if missing:
        raise BacktestError(f"证券状态缺少字段：{', '.join(missing)}")
    prepared = data.copy()
    prepared["symbol"] = prepared["symbol"].astype("string").str.zfill(6)
    prepared["effective_from"] = pd.to_datetime(
        prepared["effective_from"], errors="coerce"
    ).dt.normalize()
    prepared["effective_to"] = pd.to_datetime(
        prepared["effective_to"], errors="coerce"
    ).dt.normalize()
    prepared["price_limit_ratio"] = pd.to_numeric(prepared["price_limit_ratio"], errors="coerce")
    if prepared[["symbol", "effective_from"]].isna().any().any():
        raise BacktestError("证券状态存在无效股票代码或生效日期")
    if (
        prepared["price_limit_ratio"].isna().any()
        or not prepared["price_limit_ratio"].between(0, 1).all()
    ):
        raise BacktestError("证券状态的涨跌停比例必须在 0 到 1 之间")
    return {
        str(symbol): group.sort_values("effective_from").to_dict("records")
        for symbol, group in prepared.groupby("symbol", sort=False)
    }


def _status_on(
    records: dict[str, list[dict[str, object]]], symbol: str, timestamp: pd.Timestamp
) -> dict[str, object] | None:
    for row in reversed(records.get(symbol, [])):
        effective_from = pd.Timestamp(row["effective_from"])
        effective_to = row["effective_to"]
        if effective_from <= timestamp and (
            pd.isna(effective_to) or timestamp <= pd.Timestamp(effective_to)
        ):
            return row
    return None


def _number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _one_price_limit_blocked(
    row: pd.Series,
    previous_close: float | None,
    side: str,
    limit_ratio: float = 0.10,
) -> bool:
    if previous_close is None or previous_close <= 0:
        return False
    is_one_price = (
        max(float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]))
        - min(float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]))
        < 1e-9
    )
    change = float(row["open"]) / previous_close - 1
    threshold = max(float(limit_ratio) - 0.005, 0.0)
    return is_one_price and (
        (side == "buy" and change >= threshold) or (side == "sell" and change <= -threshold)
    )


def _empty_trade_frame() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "signal_date",
            "date",
            "symbol",
            "side",
            "market_price",
            "execution_price",
            "shares",
            "gross_value",
            "commission",
            "stamp_duty",
            "transfer_fee",
            "slippage_cost",
            "total_cost",
            "cash_after",
        ]
    )


def _empty_action_frame() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "date",
            "event_date",
            "symbol",
            "event_type",
            "settlement_type",
            "shares_before",
            "shares_after",
            "cash_change",
            "replacement_symbol",
            "replacement_shares",
            "status",
            "source",
        ]
    )


def run_portfolio_backtest(
    market_data: pd.DataFrame,
    target_weights: pd.DataFrame,
    *,
    initial_cash: float = 1_000_000.0,
    lot_size: int = 100,
    cost_model: AShareCostModel | None = None,
    trading_calendar: Iterable[object] | None = None,
    corporate_actions: pd.DataFrame | None = None,
    security_status: pd.DataFrame | None = None,
    delisting_policy: Literal["strict", "zero", "recovery"] = "strict",
    delisting_recovery_rate: float = 0.0,
) -> PortfolioBacktestResult:
    """Execute complete target portfolios on the next market day after each signal.

    Rebalances sell before buying, applies T+1 naturally at daily frequency, and
    retries temporarily rejected orders on later market days. Optional point-in-time
    status controls eligibility and price-limit ratios. Corporate actions must be
    paired with unadjusted prices; unresolved terminal events fail closed by default.
    """

    if initial_cash <= 0 or lot_size <= 0:
        raise BacktestError("初始资金和每手股数必须大于零")
    if delisting_policy not in {"strict", "zero", "recovery"}:
        raise BacktestError("退市策略必须是 strict、zero 或 recovery")
    if not 0 <= delisting_recovery_rate <= 1:
        raise BacktestError("退市回收率必须在 0 到 1 之间")
    market = _prepare_market(market_data)
    targets = _prepare_targets(target_weights)
    events = _prepare_corporate_actions(corporate_actions)
    relevant_symbols = set(market["symbol"].astype(str)) | set(targets["symbol"].astype(str))
    events = events[events["symbol"].astype(str).isin(relevant_symbols)].reset_index(drop=True)
    status_records = _prepare_security_status(security_status)
    costs = cost_model or AShareCostModel()

    market_dates = sorted(pd.DatetimeIndex(market["date"].unique()).tolist())
    if trading_calendar is None:
        calendar = market_dates
    else:
        supplied = pd.to_datetime(pd.Series(list(trading_calendar)), errors="coerce").dropna()
        supplied = supplied.dt.normalize()
        calendar = sorted(
            timestamp
            for timestamp in pd.DatetimeIndex(supplied.unique()).tolist()
            if market_dates[0] <= timestamp <= market_dates[-1]
        )
        if not calendar:
            raise BacktestError("交易日历与回测数据没有重叠日期")
        missing_market_dates = sorted(set(market_dates) - set(calendar))
        if missing_market_dates:
            raise BacktestError("交易日历未覆盖回测数据中的全部日期")
    market_groups = {
        timestamp: group.set_index("symbol")
        for timestamp, group in market.groupby("date", sort=True)
    }
    execution_targets: dict[pd.Timestamp, tuple[pd.Timestamp, dict[str, float]]] = {}
    for signal_date, group in targets.groupby("date", sort=True):
        index = bisect.bisect_right(calendar, signal_date)
        if index < len(calendar):
            execution_targets[calendar[index]] = (
                signal_date,
                dict(zip(group["symbol"].astype(str), group["target_weight"], strict=True)),
            )
    event_schedule: dict[pd.Timestamp, list[dict[str, object]]] = {}
    for event in events.to_dict("records"):
        index = bisect.bisect_left(calendar, pd.Timestamp(event["event_date"]))
        if index < len(calendar):
            event_schedule.setdefault(calendar[index], []).append(event)

    cash = float(initial_cash)
    holdings: dict[str, int] = {}
    last_close: dict[str, float] = {}
    daily_rows: list[dict[str, object]] = []
    trade_rows: list[dict[str, object]] = []
    order_rows: list[dict[str, object]] = []
    position_rows: list[dict[str, object]] = []
    corporate_action_rows: list[dict[str, object]] = []
    pending_actions: list[dict[str, object]] = []
    terminal_symbols: set[str] = set()
    previous_equity = float(initial_cash)

    for timestamp in calendar:
        day = market_groups.get(timestamp)
        if day is None:
            day = pd.DataFrame(columns=market.columns).set_index("symbol")
        day_fees = 0.0
        day_slippage = 0.0
        day_gross_traded = 0.0
        day_trade_count = 0
        day_rejected = 0

        for event in event_schedule.get(timestamp, []):
            symbol = str(event["symbol"])
            event_type = str(event["event_type"])
            settlement_value = event.get("settlement_type")
            settlement = (
                ""
                if settlement_value is None or pd.isna(settlement_value)
                else str(settlement_value).lower()
            )
            shares_before = holdings.get(symbol, 0)
            shares_after = shares_before
            cash_change = 0.0
            replacement_symbol: str | None = None
            replacement_shares = 0
            event_status = "applied" if shares_before > 0 else "no_position"

            if event_type == "dividend" and shares_before > 0:
                cash_per_share = _number(event.get("cash_per_share"))
                if cash_per_share is None or cash_per_share < 0:
                    raise BacktestError(f"{symbol} {timestamp.date()} 的现金分红金额无效")
                cash_change = shares_before * cash_per_share
                cash += cash_change
            elif event_type == "split" and shares_before > 0:
                multiplier = _number(event.get("share_multiplier"))
                if multiplier is None or multiplier <= 0:
                    raise BacktestError(f"{symbol} {timestamp.date()} 的送转比例无效")
                shares_after = int(round(shares_before * multiplier))
                holdings[symbol] = shares_after
                if symbol in last_close:
                    last_close[symbol] /= multiplier
            elif event_type in {"merger", "delisting"}:
                terminal_symbols.add(symbol)
                pending_actions = [
                    action for action in pending_actions if str(action["symbol"]) != symbol
                ]
                if shares_before > 0:
                    effective_settlement = settlement or "unresolved"
                    cash_per_share = _number(event.get("cash_per_share"))
                    replacement_ratio = _number(event.get("replacement_ratio"))
                    recovery_rate = _number(event.get("recovery_rate"))
                    replacement = event.get("replacement_symbol")
                    if replacement is not None and not pd.isna(replacement):
                        replacement_symbol = str(replacement).zfill(6)

                    if effective_settlement in {"cash", "cash_acquisition", "privatization"}:
                        if cash_per_share is None or cash_per_share < 0:
                            raise BacktestError(f"{symbol} 的现金结算缺少有效每股价格")
                        cash_change = shares_before * cash_per_share
                        cash += cash_change
                        holdings.pop(symbol, None)
                        shares_after = 0
                    elif effective_settlement in {
                        "stock",
                        "share_exchange",
                        "absorption_merger",
                    }:
                        if not replacement_symbol or replacement_ratio is None:
                            raise BacktestError(f"{symbol} 的换股结算缺少新代码或换股比例")
                        replacement_shares = int(round(shares_before * replacement_ratio))
                        holdings.pop(symbol, None)
                        holdings[replacement_symbol] = (
                            holdings.get(replacement_symbol, 0) + replacement_shares
                        )
                        shares_after = 0
                    elif effective_settlement in {"zero", "writeoff", "bankruptcy"}:
                        holdings.pop(symbol, None)
                        shares_after = 0
                    elif effective_settlement == "transfer_board":
                        terminal_mark = cash_per_share
                        if terminal_mark is None and recovery_rate is not None:
                            terminal_mark = last_close.get(symbol, 0.0) * recovery_rate
                        if terminal_mark is None and delisting_policy == "recovery":
                            terminal_mark = last_close.get(symbol, 0.0) * delisting_recovery_rate
                        if terminal_mark is None and delisting_policy == "zero":
                            terminal_mark = 0.0
                        if terminal_mark is None:
                            raise BacktestError(f"{symbol} 转入退市板块但缺少可审计残余价值")
                        last_close[symbol] = terminal_mark
                    elif delisting_policy == "zero":
                        holdings.pop(symbol, None)
                        shares_after = 0
                        settlement = "policy_zero"
                    elif delisting_policy == "recovery":
                        rate = (
                            recovery_rate if recovery_rate is not None else delisting_recovery_rate
                        )
                        cash_change = shares_before * last_close.get(symbol, 0.0) * rate
                        cash += cash_change
                        holdings.pop(symbol, None)
                        shares_after = 0
                        settlement = "policy_recovery"
                    else:
                        raise BacktestError(
                            f"{symbol} 于 {timestamp.date()} 终止上市，但结算方式 unresolved；"
                            "请补充事件证据，或显式选择 zero/recovery 假设"
                        )

            corporate_action_rows.append(
                {
                    "date": timestamp,
                    "event_date": event["event_date"],
                    "symbol": symbol,
                    "event_type": event_type,
                    "settlement_type": settlement,
                    "shares_before": shares_before,
                    "shares_after": shares_after,
                    "cash_change": cash_change,
                    "replacement_symbol": replacement_symbol,
                    "replacement_shares": replacement_shares,
                    "status": event_status,
                    "source": event.get("source"),
                }
            )

        if timestamp in execution_targets:
            signal_date, desired_weights = execution_targets[timestamp]
            all_symbols = set(holdings) | set(desired_weights)
            open_equity = cash
            for symbol, shares in holdings.items():
                if symbol in day.index:
                    mark = float(day.loc[symbol, "open"])
                else:
                    mark = last_close.get(symbol, 0.0)
                open_equity += shares * mark

            desired_shares: dict[str, int] = {}
            for symbol in all_symbols:
                weight = float(desired_weights.get(symbol, 0.0))
                if symbol in day.index:
                    reference_price = float(day.loc[symbol, "open"])
                else:
                    reference_price = last_close.get(symbol, 0.0)
                if reference_price > 0:
                    desired_shares[symbol] = (
                        int((open_equity * weight) // (reference_price * lot_size)) * lot_size
                    )
                else:
                    desired_shares[symbol] = holdings.get(symbol, 0)

            pending_actions = [
                {
                    "signal_date": signal_date,
                    "symbol": symbol,
                    "side": "sell",
                    "requested_shares": holdings.get(symbol, 0) - desired_shares[symbol],
                    "target_weight": desired_weights.get(symbol, 0.0),
                }
                for symbol in sorted(all_symbols)
                if holdings.get(symbol, 0) > desired_shares[symbol]
            ]
            pending_actions.extend(
                {
                    "signal_date": signal_date,
                    "symbol": symbol,
                    "side": "buy",
                    "requested_shares": desired_shares[symbol] - holdings.get(symbol, 0),
                    "target_weight": desired_weights.get(symbol, 0.0),
                }
                for symbol in sorted(all_symbols)
                if holdings.get(symbol, 0) < desired_shares[symbol]
            )

        if pending_actions:
            retry_actions: list[dict[str, object]] = []
            for action in pending_actions:
                signal_date = action["signal_date"]
                symbol = str(action["symbol"])
                side = str(action["side"])
                requested_shares = int(action["requested_shares"])
                target_weight = float(action["target_weight"])
                reason = ""
                filled_shares = 0
                status_row = _status_on(status_records, symbol, timestamp)
                if symbol in terminal_symbols:
                    reason = "terminal_security"
                elif status_row is not None and not bool(status_row["is_tradable"]):
                    reason = "security_not_tradable"
                elif (
                    side == "buy"
                    and status_row is not None
                    and not bool(status_row["eligible_for_buy"])
                ):
                    reason = "security_not_eligible_for_buy"
                elif symbol not in day.index:
                    reason = "missing_bar"
                else:
                    row = day.loc[symbol]
                    previous_close = last_close.get(symbol)
                    if float(row["volume"]) <= 0 or float(row["amount"]) <= 0:
                        reason = "suspended_or_no_liquidity"
                    elif _one_price_limit_blocked(
                        row,
                        previous_close,
                        side,
                        float(status_row["price_limit_ratio"]) if status_row is not None else 0.10,
                    ):
                        reason = "one_price_limit_board"
                    else:
                        market_price = float(row["open"])
                        candidate = int(requested_shares // lot_size) * lot_size
                        if side == "sell":
                            candidate = min(candidate, holdings.get(symbol, 0))
                        while side == "buy" and candidate > 0:
                            estimate = costs.calculate(
                                side="buy",
                                market_price=market_price,
                                shares=candidate,
                                trade_date=timestamp.date(),
                                symbol=symbol,
                            )
                            if estimate.gross_value + estimate.explicit_fees <= cash:
                                break
                            candidate -= lot_size
                        if candidate <= 0:
                            reason = "insufficient_cash_or_below_lot"
                        else:
                            breakdown = costs.calculate(
                                side=side,
                                market_price=market_price,
                                shares=candidate,
                                trade_date=timestamp.date(),
                                symbol=symbol,
                            )
                            if side == "buy":
                                cash -= breakdown.gross_value + breakdown.explicit_fees
                                holdings[symbol] = holdings.get(symbol, 0) + candidate
                            else:
                                cash += breakdown.gross_value - breakdown.explicit_fees
                                holdings[symbol] = holdings.get(symbol, 0) - candidate
                                if holdings[symbol] == 0:
                                    del holdings[symbol]
                            filled_shares = candidate
                            day_fees += breakdown.explicit_fees
                            day_slippage += breakdown.slippage_cost
                            day_gross_traded += breakdown.gross_value
                            day_trade_count += 1
                            trade_rows.append(
                                {
                                    "signal_date": signal_date,
                                    "date": timestamp,
                                    "symbol": symbol,
                                    "side": side,
                                    "market_price": market_price,
                                    "execution_price": breakdown.execution_price,
                                    "shares": candidate,
                                    "gross_value": breakdown.gross_value,
                                    "commission": breakdown.commission,
                                    "stamp_duty": breakdown.stamp_duty,
                                    "transfer_fee": breakdown.transfer_fee,
                                    "slippage_cost": breakdown.slippage_cost,
                                    "total_cost": breakdown.total_cost,
                                    "cash_after": cash,
                                }
                            )
                status = "filled" if filled_shares > 0 else "rejected"
                if status == "rejected":
                    day_rejected += 1
                    if reason in {
                        "missing_bar",
                        "suspended_or_no_liquidity",
                        "one_price_limit_board",
                    }:
                        retry_actions.append(action)
                order_rows.append(
                    {
                        "signal_date": signal_date,
                        "date": timestamp,
                        "symbol": symbol,
                        "side": side,
                        "target_weight": target_weight,
                        "requested_shares": requested_shares,
                        "filled_shares": filled_shares,
                        "status": status,
                        "reason": reason,
                    }
                )
            pending_actions = retry_actions

        for symbol, row in day.iterrows():
            last_close[str(symbol)] = float(row["close"])
        market_value = sum(
            shares * last_close.get(symbol, 0.0) for symbol, shares in holdings.items()
        )
        equity = cash + market_value
        daily_return = equity / previous_equity - 1 if previous_equity else 0.0
        daily_rows.append(
            {
                "date": timestamp,
                "cash": cash,
                "market_value": market_value,
                "equity": equity,
                "daily_return": daily_return,
                "cumulative_return": equity / initial_cash - 1,
                "turnover": day_gross_traded / previous_equity if previous_equity else 0.0,
                "explicit_fees": day_fees,
                "slippage_cost": day_slippage,
                "trade_count": day_trade_count,
                "rejected_order_count": day_rejected,
                "position_count": len(holdings),
            }
        )
        for symbol, shares in sorted(holdings.items()):
            close = last_close.get(symbol, 0.0)
            position_rows.append(
                {
                    "date": timestamp,
                    "symbol": symbol,
                    "shares": shares,
                    "close": close,
                    "market_value": shares * close,
                    "weight": shares * close / equity if equity else 0.0,
                }
            )
        previous_equity = equity

    daily_frame = pd.DataFrame(daily_rows)
    daily_frame["drawdown"] = daily_frame["equity"] / daily_frame["equity"].cummax() - 1
    trades = pd.DataFrame(trade_rows) if trade_rows else _empty_trade_frame()
    orders = pd.DataFrame(order_rows)
    positions = pd.DataFrame(position_rows)
    applied_actions = (
        pd.DataFrame(corporate_action_rows) if corporate_action_rows else _empty_action_frame()
    )
    final_equity = float(daily_frame["equity"].iloc[-1])
    total_return = final_equity / initial_cash - 1
    elapsed_days = (daily_frame["date"].iloc[-1] - daily_frame["date"].iloc[0]).days
    years = elapsed_days / 365.25
    annualized_return = (
        (final_equity / initial_cash) ** (1 / years) - 1 if years > 0 else total_return
    )
    daily_return_std = float(daily_frame["daily_return"].std(ddof=1))
    volatility = daily_return_std * math.sqrt(252)
    sharpe = (
        float(daily_frame["daily_return"].mean()) / daily_return_std * math.sqrt(252)
        if daily_return_std > 0
        else 0.0
    )

    return PortfolioBacktestResult(
        start_date=daily_frame["date"].iloc[0].date(),
        end_date=daily_frame["date"].iloc[-1].date(),
        initial_cash=float(initial_cash),
        final_equity=final_equity,
        total_return=float(total_return),
        annualized_return=float(annualized_return),
        annualized_volatility=volatility,
        sharpe_ratio=float(sharpe),
        max_drawdown=float(daily_frame["drawdown"].min()),
        trade_count=len(trades),
        rejected_order_count=int((orders.get("status") == "rejected").sum())
        if not orders.empty
        else 0,
        total_explicit_fees=float(
            trades["commission"].sum() + trades["stamp_duty"].sum() + trades["transfer_fee"].sum()
        ),
        total_slippage_cost=float(trades["slippage_cost"].sum()),
        daily=daily_frame,
        trades=trades,
        orders=orders,
        positions=positions,
        corporate_actions=applied_actions,
    )
