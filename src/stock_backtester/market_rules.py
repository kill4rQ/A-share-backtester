"""Configurable A-share transaction-cost and execution assumptions."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Literal

from stock_backtester.exceptions import BacktestError


@dataclass(frozen=True)
class TradeCost:
    execution_price: float
    gross_value: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    slippage_cost: float

    @property
    def explicit_fees(self) -> float:
        return self.commission + self.stamp_duty + self.transfer_fee

    @property
    def total_cost(self) -> float:
        return self.explicit_fees + self.slippage_cost


@dataclass(frozen=True)
class AShareCostModel:
    """Retail-like defaults with date-aware tax and transfer-fee schedules.

    Slippage is a research assumption, not an exchange fee. The default is five
    basis points on each filled order and can be overridden per backtest.
    """

    commission_rate: float = 0.0003
    minimum_commission: float = 5.0
    slippage_bps: float = 5.0
    stamp_duty_before_2023_08_28: float = 0.001
    stamp_duty_from_2023_08_28: float = 0.0005
    transfer_fee_before_2022_04_29: float = 0.00002
    bse_transfer_fee_before_2022_04_29: float = 0.000025
    transfer_fee_from_2022_04_29: float = 0.00001

    def __post_init__(self) -> None:
        values = asdict(self)
        if any(float(value) < 0 for value in values.values()):
            raise BacktestError("交易成本参数不能为负数")

    def stamp_duty_rate(self, trade_date: date) -> float:
        if trade_date >= date(2023, 8, 28):
            return self.stamp_duty_from_2023_08_28
        return self.stamp_duty_before_2023_08_28

    def transfer_fee_rate(self, trade_date: date, symbol: str | None = None) -> float:
        if trade_date >= date(2022, 4, 29):
            return self.transfer_fee_from_2022_04_29
        if symbol is not None and str(symbol).startswith(("4", "8", "9")):
            return self.bse_transfer_fee_before_2022_04_29
        return self.transfer_fee_before_2022_04_29

    def calculate(
        self,
        *,
        side: Literal["buy", "sell"],
        market_price: float,
        shares: int,
        trade_date: date,
        symbol: str | None = None,
    ) -> TradeCost:
        if market_price <= 0 or shares <= 0:
            raise BacktestError("成交价格和数量必须大于零")

        slippage_rate = self.slippage_bps / 10_000
        direction = 1 if side == "buy" else -1
        execution_price = market_price * (1 + direction * slippage_rate)
        gross_value = execution_price * shares
        market_value = market_price * shares
        commission = round(
            max(gross_value * self.commission_rate, self.minimum_commission),
            2,
        )
        stamp_duty = (
            round(gross_value * self.stamp_duty_rate(trade_date), 2) if side == "sell" else 0.0
        )
        transfer_fee = round(gross_value * self.transfer_fee_rate(trade_date, symbol), 2)
        return TradeCost(
            execution_price=execution_price,
            gross_value=gross_value,
            commission=commission,
            stamp_duty=stamp_duty,
            transfer_fee=transfer_fee,
            slippage_cost=abs(gross_value - market_value),
        )
