from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from stock_backtester.backtest import load_processed_date_range, run_double_moving_average_backtest
from stock_backtester.exceptions import BacktestError
from stock_backtester.strategies.moving_average import (
    double_moving_average_signals,
    double_moving_average_target_weights,
)


def _sample_data() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": pd.date_range("2024-01-02", periods=6, freq="B"),
            "symbol": ["000001"] * 6,
            "open": [10.0, 10.0, 12.0, 13.0, 9.0, 8.0],
            "close": [10.0, 10.0, 12.0, 13.0, 9.0, 8.0],
        }
    )


def test_double_moving_average_signal_requires_longer_slow_window() -> None:
    with pytest.raises(BacktestError, match="短期均线"):
        double_moving_average_signals(pd.Series([1.0, 2.0, 3.0]), 3, 2)


def test_multi_symbol_moving_average_targets_are_equal_weighted() -> None:
    rows: list[dict[str, object]] = []
    for symbol, closes in (("000001", [1, 2, 3]), ("600519", [2, 3, 4])):
        for day, close in zip(pd.date_range("2024-01-02", periods=3), closes, strict=True):
            rows.append({"date": day, "symbol": symbol, "close": close})

    targets = double_moving_average_target_weights(
        pd.DataFrame(rows),
        short_window=1,
        long_window=2,
    )

    latest = targets[targets["date"] == pd.Timestamp("2024-01-03")]
    assert set(latest["symbol"]) == {"000001", "600519"}
    assert latest["target_weight"].tolist() == [0.5, 0.5]


def test_backtest_executes_close_signal_at_next_open() -> None:
    result = run_double_moving_average_backtest(
        _sample_data(),
        short_window=2,
        long_window=3,
        initial_cash=10_000,
    )

    assert result.trades["side"].tolist() == ["buy", "sell"]
    assert result.trades["date"].dt.date.tolist() == [
        date(2024, 1, 5),
        date(2024, 1, 9),
    ]
    assert result.trade_count == 2
    assert not result.open_position
    assert result.final_equity == pytest.approx(6_490.0)


def test_backtest_filters_requested_period() -> None:
    result = run_double_moving_average_backtest(
        _sample_data(),
        short_window=2,
        long_window=3,
        start_date=date(2024, 1, 3),
        end_date=date(2024, 1, 8),
    )

    assert result.start_date == date(2024, 1, 3)
    assert result.end_date == date(2024, 1, 8)


def test_backtest_rejects_multiple_symbols() -> None:
    data = _sample_data()
    data.loc[0, "symbol"] = "600519"

    with pytest.raises(BacktestError, match="一只股票"):
        run_double_moving_average_backtest(data, short_window=2, long_window=3)


def test_date_range_loader_reads_only_relevant_annual_partitions(tmp_path) -> None:
    root = tmp_path / "daily"
    for year in (2022, 2023, 2024):
        partition = root / f"year={year}"
        partition.mkdir(parents=True)
        pd.DataFrame(
            {
                "date": [pd.Timestamp(year, 1, 3)],
                "symbol": ["000001"],
                "close": [10.0],
            }
        ).to_parquet(partition / "data.parquet", index=False)

    result = load_processed_date_range(
        root,
        start_date=date(2023, 1, 1),
        end_date=date(2024, 1, 3),
        columns=["date", "symbol", "close"],
    )

    assert result["date"].dt.year.tolist() == [2023, 2024]
