"""Trading strategies used by the learning backtester."""

from stock_backtester.strategies.alpha101 import (
    alpha001_scores,
    alpha001_target_weights,
    apply_point_in_time_eligibility,
    evaluate_alpha001,
)
from stock_backtester.strategies.moving_average import (
    double_moving_average_signals,
    double_moving_average_target_weights,
)

__all__ = [
    "alpha001_scores",
    "alpha001_target_weights",
    "apply_point_in_time_eligibility",
    "double_moving_average_signals",
    "double_moving_average_target_weights",
    "evaluate_alpha001",
]
