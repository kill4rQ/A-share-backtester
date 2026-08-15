from __future__ import annotations

import math

import pandas as pd
import pytest

from stock_backtester.exceptions import BacktestError
from stock_backtester.market_rules import AShareCostModel
from stock_backtester.portfolio import run_portfolio_backtest


def _zero_costs() -> AShareCostModel:
    return AShareCostModel(
        commission_rate=0,
        minimum_commission=0,
        slippage_bps=0,
        stamp_duty_before_2023_08_28=0,
        stamp_duty_from_2023_08_28=0,
        transfer_fee_before_2022_04_29=0,
        transfer_fee_from_2022_04_29=0,
    )


def _market() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for day in pd.date_range("2024-01-02", periods=3, freq="B"):
        for symbol, price in (("000001", 10.0), ("600519", 20.0)):
            rows.append(
                {
                    "date": day,
                    "symbol": symbol,
                    "open": price,
                    "high": price + 0.1,
                    "low": price - 0.1,
                    "close": price,
                    "volume": 10_000,
                    "amount": 100_000,
                }
            )
    return pd.DataFrame(rows)


def test_portfolio_executes_complete_weights_on_next_market_day() -> None:
    targets = pd.DataFrame(
        {
            "date": ["2024-01-02", "2024-01-02"],
            "symbol": ["000001", "600519"],
            "target_weight": [0.5, 0.5],
        }
    )

    result = run_portfolio_backtest(
        _market(),
        targets,
        initial_cash=10_000,
        cost_model=_zero_costs(),
    )

    assert result.trade_count == 2
    assert result.trades["date"].dt.date.unique().tolist() == [pd.Timestamp("2024-01-03").date()]
    assert set(result.trades["symbol"]) == {"000001", "600519"}
    assert result.final_equity == 10_000
    assert result.daily["position_count"].tolist() == [0, 2, 2]


@pytest.mark.parametrize(
    ("column", "value", "message"),
    [
        ("volume", -1, "成交量和成交额"),
        ("high", 9.0, "OHLC"),
    ],
)
def test_portfolio_rejects_invalid_market_invariants(
    column: str, value: float, message: str
) -> None:
    market = _market()
    market.loc[0, column] = value

    with pytest.raises(BacktestError, match=message):
        run_portfolio_backtest(market, _full_weight(), cost_model=_zero_costs())


def test_portfolio_rejects_non_finite_target_weight() -> None:
    targets = _full_weight()
    targets.loc[0, "target_weight"] = float("inf")

    with pytest.raises(BacktestError, match="有限数"):
        run_portfolio_backtest(_market(), targets, cost_model=_zero_costs())


@pytest.mark.parametrize("input_name", ["market", "target"])
def test_portfolio_rejects_non_six_digit_symbol(input_name: str) -> None:
    market = _market()
    targets = _full_weight()
    if input_name == "market":
        market.loc[0, "symbol"] = "invalid"
    else:
        targets.loc[0, "symbol"] = "invalid"

    with pytest.raises(BacktestError, match="六位数字"):
        run_portfolio_backtest(market, targets, cost_model=_zero_costs())


def test_portfolio_rejects_ambiguous_non_trading_day_signals() -> None:
    market = _single_market([10.0] * 6)
    targets = pd.DataFrame(
        {
            "date": ["2024-01-06", "2024-01-07"],
            "symbol": ["000001", "000001"],
            "target_weight": [0.5, 1.0],
        }
    )

    with pytest.raises(BacktestError, match="无法确定执行顺序"):
        run_portfolio_backtest(market, targets, cost_model=_zero_costs())


def test_portfolio_one_day_metrics_remain_finite() -> None:
    market = _single_market([10.0])
    targets = pd.DataFrame(
        {"date": ["2024-01-01"], "symbol": ["000001"], "target_weight": [1.0]}
    )

    result = run_portfolio_backtest(market, targets, cost_model=_zero_costs())

    assert math.isfinite(result.annualized_volatility)
    assert math.isfinite(result.sharpe_ratio)


def test_portfolio_rejects_buy_on_one_price_limit_board() -> None:
    market = _market()
    mask = (market["date"] == pd.Timestamp("2024-01-03")) & (market["symbol"] == "000001")
    market.loc[mask, ["open", "high", "low", "close"]] = 11.0
    targets = pd.DataFrame(
        {
            "date": ["2024-01-02"],
            "symbol": ["000001"],
            "target_weight": [1.0],
        }
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=10_000,
        cost_model=_zero_costs(),
    )

    assert result.trade_count == 1
    assert result.rejected_order_count == 1
    assert result.orders.iloc[0]["reason"] == "one_price_limit_board"


def test_portfolio_retries_temporarily_rejected_order_on_next_market_day() -> None:
    market = _market()
    blocked = (market["date"] == pd.Timestamp("2024-01-03")) & (market["symbol"] == "000001")
    market.loc[blocked, ["open", "high", "low", "close"]] = 11.0
    targets = pd.DataFrame(
        {
            "date": ["2024-01-02"],
            "symbol": ["000001"],
            "target_weight": [1.0],
        }
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=10_000,
        cost_model=_zero_costs(),
    )

    assert result.trade_count == 1
    assert result.rejected_order_count == 1
    assert result.orders["status"].tolist() == ["rejected", "filled"]
    assert result.trades.iloc[0]["date"] == pd.Timestamp("2024-01-04")


def test_portfolio_uses_calendar_to_record_and_retry_a_missing_market_day() -> None:
    market = _market()
    market = market[market["date"] != pd.Timestamp("2024-01-03")]
    targets = pd.DataFrame(
        {
            "date": ["2024-01-02"],
            "symbol": ["000001"],
            "target_weight": [1.0],
        }
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=10_000,
        cost_model=_zero_costs(),
        trading_calendar=pd.date_range("2024-01-02", "2024-01-04", freq="B"),
    )

    assert result.daily["date"].tolist() == list(pd.date_range("2024-01-02", "2024-01-04"))
    assert result.orders["reason"].tolist() == ["missing_bar", ""]
    assert result.trades.iloc[0]["date"] == pd.Timestamp("2024-01-04")


def _single_market(prices: list[float]) -> pd.DataFrame:
    dates = pd.date_range("2024-01-02", periods=len(prices), freq="B")
    return pd.DataFrame(
        {
            "date": dates,
            "symbol": ["000001"] * len(prices),
            "open": prices,
            "high": [price + 0.1 for price in prices],
            "low": [price - 0.1 for price in prices],
            "close": prices,
            "volume": [10_000] * len(prices),
            "amount": [100_000] * len(prices),
        }
    )


def _full_weight() -> pd.DataFrame:
    return pd.DataFrame({"date": ["2024-01-02"], "symbol": ["000001"], "target_weight": [1.0]})


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"symbol": "invalid"}, "无效日期、事件类型或股票代码"),
        ({"event_type": None}, "无效日期、事件类型或股票代码"),
        ({"cash_per_share": float("inf")}, "有限数"),
        ({"cash_per_share": -0.1}, "有限非负数"),
        ({"event_type": "unknown"}, "不支持的公司行为类型"),
        (
            {
                "event_type": "rights",
                "rights_per_share": 0.3,
                "subscription_price": 5.0,
                "listing_date": "2024-01-02",
            },
            "配股事件",
        ),
    ],
)
def test_portfolio_rejects_invalid_corporate_action(
    change: dict[str, object], message: str
) -> None:
    action: dict[str, object] = {
        "event_date": "2024-01-03",
        "symbol": "000001",
        "event_type": "dividend",
        "cash_per_share": 0.1,
    }
    action.update(change)

    with pytest.raises(BacktestError, match=message):
        run_portfolio_backtest(
            _single_market([10.0, 10.0]),
            _full_weight(),
            cost_model=_zero_costs(),
            corporate_actions=pd.DataFrame([action]),
        )


def test_portfolio_applies_cash_dividend_and_split_to_unadjusted_prices() -> None:
    market = _single_market([10.0, 10.0, 5.0])
    actions = pd.DataFrame(
        [
            {
                "event_date": "2024-01-04",
                "symbol": "000001",
                "event_type": "dividend",
                "cash_per_share": 0.1,
            },
            {
                "event_date": "2024-01-04",
                "symbol": "000001",
                "event_type": "split",
                "share_multiplier": 2.0,
            },
        ]
    )

    result = run_portfolio_backtest(
        market,
        _full_weight(),
        initial_cash=10_000,
        cost_model=_zero_costs(),
        corporate_actions=actions,
    )

    assert result.final_equity == pytest.approx(10_100)
    assert result.positions.iloc[-1]["shares"] == 2_000
    assert result.corporate_actions["cash_change"].sum() == pytest.approx(100)


def test_portfolio_subscribes_rights_on_record_date_and_lists_later() -> None:
    market = _single_market([10.0, 10.0, 10.0, 10.0])
    targets = pd.DataFrame(
        {"date": ["2024-01-02"], "symbol": ["000001"], "target_weight": [0.5]}
    )
    actions = pd.DataFrame(
        {
            "event_date": ["2024-01-04"],
            "listing_date": ["2024-01-05"],
            "symbol": ["000001"],
            "event_type": ["rights"],
            "rights_per_share": [0.3],
            "subscription_price": [5.0],
        }
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=20_000,
        cost_model=_zero_costs(),
        corporate_actions=actions,
        rights_policy="subscribe_with_cash",
    )

    assert result.positions.iloc[-1]["shares"] == 1_300
    assert result.corporate_actions["event_type"].tolist() == ["rights", "rights_listing"]
    assert result.corporate_actions.iloc[0]["cash_change"] == pytest.approx(-1_500)
    assert result.corporate_actions.iloc[0]["status"] == "subscribed_in_full"


def test_portfolio_can_fully_sell_odd_lot_created_by_split() -> None:
    market = _single_market([10.0, 10.0, 10.0, 10.0])
    targets = pd.DataFrame(
        {
            "date": ["2024-01-02", "2024-01-04"],
            "symbol": ["000001", "000001"],
            "target_weight": [1.0, 0.0],
        }
    )
    actions = pd.DataFrame(
        {
            "event_date": ["2024-01-04"],
            "symbol": ["000001"],
            "event_type": ["split"],
            "share_multiplier": [1.05],
        }
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=10_000,
        cost_model=_zero_costs(),
        corporate_actions=actions,
    )

    sell = result.trades[result.trades["side"] == "sell"].iloc[0]
    assert sell["shares"] == 1_050
    assert result.positions[result.positions["date"] == pd.Timestamp("2024-01-05")].empty


def test_portfolio_defers_individual_dividend_tax_until_sale() -> None:
    market = _single_market([10.0, 10.0, 10.0, 10.0])
    targets = pd.DataFrame(
        {
            "date": ["2024-01-02", "2024-01-04"],
            "symbol": ["000001", "000001"],
            "target_weight": [1.0, 0.0],
        }
    )
    actions = pd.DataFrame(
        {
            "event_date": ["2024-01-04"],
            "symbol": ["000001"],
            "event_type": ["dividend"],
            "cash_per_share": [1.0],
        }
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=10_000,
        cost_model=_zero_costs(),
        corporate_actions=actions,
        dividend_tax_policy="deferred_individual",
    )

    sell = result.trades[result.trades["side"] == "sell"].iloc[0]
    assert sell["dividend_tax"] == pytest.approx(200)
    assert result.total_dividend_tax == pytest.approx(200)
    assert result.final_equity == pytest.approx(10_800)


def test_portfolio_fails_closed_on_unresolved_delisting() -> None:
    actions = pd.DataFrame(
        {
            "event_date": ["2024-01-04"],
            "symbol": ["000001"],
            "event_type": ["delisting"],
            "settlement_type": ["unresolved"],
        }
    )

    with pytest.raises(BacktestError, match="结算方式 unresolved"):
        run_portfolio_backtest(
            _single_market([10.0, 10.0, 10.0]),
            _full_weight(),
            initial_cash=10_000,
            cost_model=_zero_costs(),
            corporate_actions=actions,
        )


@pytest.mark.parametrize(
    ("settlement", "event_fields", "expected_equity"),
    [
        ("cash_acquisition", {"cash_per_share": 12.0}, 12_000.0),
        ("bankruptcy", {}, 0.0),
    ],
)
def test_portfolio_settles_terminal_cash_or_writeoff(
    settlement: str, event_fields: dict[str, float], expected_equity: float
) -> None:
    actions = pd.DataFrame(
        [
            {
                "event_date": "2024-01-04",
                "symbol": "000001",
                "event_type": "delisting",
                "settlement_type": settlement,
                **event_fields,
            }
        ]
    )
    result = run_portfolio_backtest(
        _single_market([10.0, 10.0, 10.0]),
        _full_weight(),
        initial_cash=10_000,
        cost_model=_zero_costs(),
        corporate_actions=actions,
    )
    assert result.final_equity == pytest.approx(expected_equity)
    final_positions = result.positions[result.positions["date"] == pd.Timestamp("2024-01-04")]
    assert final_positions.empty


def test_portfolio_converts_absorption_merger_into_replacement_holding() -> None:
    market = _market()
    actions = pd.DataFrame(
        {
            "event_date": ["2024-01-04"],
            "symbol": ["000001"],
            "event_type": ["merger"],
            "settlement_type": ["share_exchange"],
            "replacement_symbol": ["600519"],
            "replacement_ratio": [0.5005],
        }
    )
    result = run_portfolio_backtest(
        market,
        _full_weight(),
        initial_cash=10_000,
        cost_model=_zero_costs(),
        corporate_actions=actions,
    )
    final = result.positions[result.positions["date"] == pd.Timestamp("2024-01-04")]
    assert final.iloc[0]["symbol"] == "600519"
    assert final.iloc[0]["shares"] == 500
    assert result.corporate_actions.iloc[0]["fractional_shares_discarded"] == pytest.approx(
        0.5
    )
    assert result.final_equity == pytest.approx(10_000)


def test_share_exchange_preserves_existing_replacement_tax_lots() -> None:
    market = _market()
    extra_day = market[market["date"] == pd.Timestamp("2024-01-04")].copy()
    extra_day["date"] = pd.Timestamp("2024-01-05")
    market = pd.concat([market, extra_day], ignore_index=True)
    targets = pd.DataFrame(
        {
            "date": ["2024-01-02", "2024-01-02", "2024-01-04"],
            "symbol": ["000001", "600519", "600519"],
            "target_weight": [0.5, 0.5, 0.0],
        }
    )
    actions = pd.DataFrame(
        [
            {
                "event_date": "2024-01-04",
                "symbol": symbol,
                "event_type": "dividend",
                "cash_per_share": 1.0,
            }
            for symbol in ("000001", "600519")
        ]
        + [
            {
                "event_date": "2024-01-04",
                "symbol": "000001",
                "event_type": "merger",
                "settlement_type": "share_exchange",
                "replacement_symbol": "600519",
                "replacement_ratio": 0.5,
            }
        ]
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=20_000,
        cost_model=_zero_costs(),
        corporate_actions=actions,
        dividend_tax_policy="deferred_individual",
    )

    assert result.total_dividend_tax == pytest.approx(400)


def test_portfolio_uses_point_in_time_st_limit_and_delisting_buy_eligibility() -> None:
    market = _single_market([10.0, 10.5, 10.5])
    market.loc[market["date"] >= pd.Timestamp("2024-01-03"), ["high", "low"]] = 10.5
    status = pd.DataFrame(
        {
            "symbol": ["000001"],
            "effective_from": ["2024-01-01"],
            "effective_to": [None],
            "is_tradable": [True],
            "eligible_for_buy": [True],
            "price_limit_ratio": [0.05],
        }
    )
    result = run_portfolio_backtest(
        market,
        _full_weight(),
        initial_cash=10_000,
        cost_model=_zero_costs(),
        security_status=status,
    )
    assert result.orders.iloc[0]["reason"] == "one_price_limit_board"

    status["eligible_for_buy"] = False
    result = run_portfolio_backtest(
        market,
        _full_weight(),
        initial_cash=10_000,
        cost_model=_zero_costs(),
        security_status=status,
    )
    assert result.orders.iloc[0]["reason"] == "security_not_eligible_for_buy"
    assert len(result.orders) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"is_tradable": "false"}, "布尔值"),
        ({"effective_to": "2023-12-31"}, "倒置"),
    ],
)
def test_portfolio_rejects_malformed_security_status(
    change: dict[str, object], message: str
) -> None:
    status = pd.DataFrame(
        {
            "symbol": ["000001"],
            "effective_from": ["2024-01-01"],
            "effective_to": [None],
            "is_tradable": [True],
            "eligible_for_buy": [True],
            "price_limit_ratio": [0.10],
        }
    )
    for column, value in change.items():
        if isinstance(value, str) and column in {"is_tradable", "eligible_for_buy"}:
            status[column] = status[column].astype("object")
        status.loc[0, column] = value

    with pytest.raises(BacktestError, match=message):
        run_portfolio_backtest(
            _single_market([10.0, 10.0]),
            _full_weight(),
            cost_model=_zero_costs(),
            security_status=status,
        )


def test_portfolio_rejects_overlapping_security_status_intervals() -> None:
    status = pd.DataFrame(
        {
            "symbol": ["000001", "000001"],
            "effective_from": ["2024-01-01", "2024-01-05"],
            "effective_to": ["2024-01-10", None],
            "is_tradable": [True, True],
            "eligible_for_buy": [True, True],
            "price_limit_ratio": [0.10, 0.10],
        }
    )

    with pytest.raises(BacktestError, match="不能重叠"):
        run_portfolio_backtest(
            _single_market([10.0, 10.0]),
            _full_weight(),
            cost_model=_zero_costs(),
            security_status=status,
        )


def test_portfolio_caps_volume_share_fill_using_only_prior_volume() -> None:
    market = _single_market([10.0, 10.0, 10.0, 10.0])
    market["volume"] = [10_000, 1_000_000, 1_000_000, 1_000_000]
    market["amount"] = market["volume"] * market["close"]
    costs = AShareCostModel(
        commission_rate=0,
        minimum_commission=0,
        slippage_bps=0,
        slippage_model="volume_share",
        max_participation_rate=0.025,
        volume_lookback=20,
        price_impact=0,
        stamp_duty_before_2023_08_28=0,
        stamp_duty_from_2023_08_28=0,
        transfer_fee_before_2022_04_29=0,
        transfer_fee_from_2022_04_29=0,
    )

    result = run_portfolio_backtest(
        market,
        _full_weight(),
        initial_cash=10_000,
        cost_model=costs,
    )

    first = result.orders.iloc[0]
    assert first["date"] == pd.Timestamp("2024-01-03")
    assert first["status"] == "partially_filled"
    assert first["reason"] == "participation_cap"
    assert first["average_daily_volume"] == pytest.approx(10_000)
    assert first["capacity_shares"] == 200
    assert first["filled_shares"] == 200
    assert result.capacity_constrained_order_count == 1


def test_portfolio_square_root_impact_uses_only_prior_high_low_volatility() -> None:
    market = _single_market([10.0, 10.0, 10.0, 10.0])
    targets = pd.DataFrame(
        {"date": ["2024-01-03"], "symbol": ["000001"], "target_weight": [1.0]}
    )
    costs = AShareCostModel(
        commission_rate=0,
        minimum_commission=0,
        slippage_bps=5,
        slippage_model="square_root",
        max_participation_rate=0.025,
        square_root_impact_coefficient=0.5,
        stamp_duty_before_2023_08_28=0,
        stamp_duty_from_2023_08_28=0,
        transfer_fee_before_2022_04_29=0,
        transfer_fee_from_2022_04_29=0,
    )

    result = run_portfolio_backtest(
        market,
        targets,
        initial_cash=2_000,
        cost_model=costs,
    )

    trade = result.trades.iloc[0]
    assert trade["date"] == pd.Timestamp("2024-01-04")
    assert trade["lagged_daily_volatility"] > 0
    assert trade["effective_slippage_bps"] > 5


def test_zero_price_limit_ratio_disables_one_price_board_rejection() -> None:
    market = _single_market([10.0, 15.0, 15.0])
    market.loc[market["date"] >= pd.Timestamp("2024-01-03"), ["high", "low"]] = 15.0
    status = pd.DataFrame(
        {
            "symbol": ["000001"],
            "effective_from": ["2024-01-01"],
            "effective_to": [None],
            "is_tradable": [True],
            "eligible_for_buy": [True],
            "price_limit_ratio": [0.0],
        }
    )

    result = run_portfolio_backtest(
        market,
        _full_weight(),
        initial_cash=15_000,
        cost_model=_zero_costs(),
        security_status=status,
    )

    assert result.orders.iloc[0]["status"] == "filled"


def test_portfolio_uses_side_specific_asymmetric_price_limits() -> None:
    market = _single_market([10.0, 14.4, 14.4])
    market.loc[market["date"] >= pd.Timestamp("2024-01-03"), ["high", "low"]] = 14.4
    status = pd.DataFrame(
        {
            "symbol": ["000001"],
            "effective_from": ["2024-01-01"],
            "effective_to": [None],
            "is_tradable": [True],
            "eligible_for_buy": [True],
            "price_limit_ratio": [0.44],
            "price_limit_up_ratio": [0.44],
            "price_limit_down_ratio": [0.36],
        }
    )

    result = run_portfolio_backtest(
        market,
        _full_weight(),
        initial_cash=20_000,
        cost_model=_zero_costs(),
        security_status=status,
    )

    assert result.orders.iloc[0]["reason"] == "one_price_limit_board"
