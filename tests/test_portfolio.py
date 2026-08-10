from __future__ import annotations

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
            "replacement_ratio": [0.5],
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
    assert result.final_equity == pytest.approx(10_000)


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
