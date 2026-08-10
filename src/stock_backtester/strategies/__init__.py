"""Trading strategies used by the learning backtester."""

from stock_backtester.strategies.moving_average import (
    double_moving_average_signals,
    double_moving_average_target_weights,
)

__all__ = ["double_moving_average_signals", "double_moving_average_target_weights"]
