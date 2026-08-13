from __future__ import annotations

import pandas as pd
import pytest

from stock_backtester.strategies.benchmarks import equal_weight_market_benchmark


def test_equal_weight_market_benchmark_compounds_daily_cross_sectional_returns() -> None:
    dates = pd.date_range("2024-01-02", periods=3, freq="B")
    data = pd.DataFrame(
        {
            "date": list(dates) * 2,
            "symbol": ["000001"] * 3 + ["600000"] * 3,
            "close": [10.0, 11.0, 12.1, 20.0, 18.0, 19.8],
        }
    )

    benchmark = equal_weight_market_benchmark(data)

    assert benchmark.index.tolist() == dates.tolist()
    assert benchmark.tolist() == pytest.approx([1.0, 1.0, 1.1])
