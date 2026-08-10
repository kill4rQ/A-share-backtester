from __future__ import annotations

from datetime import date

import pytest

from stock_backtester.market_rules import AShareCostModel


def test_cost_model_applies_historical_stamp_and_transfer_fee_rates() -> None:
    model = AShareCostModel(commission_rate=0.0003, minimum_commission=5, slippage_bps=0)

    old = model.calculate(
        side="sell",
        market_price=10,
        shares=100,
        trade_date=date(2021, 1, 4),
    )
    new = model.calculate(
        side="sell",
        market_price=10,
        shares=100,
        trade_date=date(2024, 1, 4),
    )

    assert old.commission == pytest.approx(5)
    assert old.stamp_duty == pytest.approx(1)
    assert old.transfer_fee == pytest.approx(0.02)
    assert new.stamp_duty == pytest.approx(0.5)
    assert new.transfer_fee == pytest.approx(0.01)


def test_cost_model_applies_slippage_against_the_trader() -> None:
    model = AShareCostModel(
        commission_rate=0,
        minimum_commission=0,
        slippage_bps=5,
        stamp_duty_before_2023_08_28=0,
        stamp_duty_from_2023_08_28=0,
        transfer_fee_before_2022_04_29=0,
        transfer_fee_from_2022_04_29=0,
    )

    buy = model.calculate(
        side="buy",
        market_price=10,
        shares=100,
        trade_date=date(2024, 1, 4),
    )
    sell = model.calculate(
        side="sell",
        market_price=10,
        shares=100,
        trade_date=date(2024, 1, 4),
    )

    assert buy.execution_price == pytest.approx(10.005)
    assert sell.execution_price == pytest.approx(9.995)
    assert buy.slippage_cost == pytest.approx(0.5)
    assert sell.slippage_cost == pytest.approx(0.5)


def test_cost_model_uses_historical_beijing_transfer_fee() -> None:
    model = AShareCostModel(commission_rate=0, minimum_commission=0, slippage_bps=0)

    trade = model.calculate(
        side="buy",
        market_price=10,
        shares=100,
        trade_date=date(2021, 11, 15),
        symbol="830799",
    )

    assert trade.transfer_fee == pytest.approx(0.03)
