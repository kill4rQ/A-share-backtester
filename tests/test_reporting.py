from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from stock_backtester.exceptions import BacktestError
from stock_backtester.market_rules import AShareCostModel
from stock_backtester.portfolio import run_portfolio_backtest
from stock_backtester.reporting import save_portfolio_backtest


def test_reporting_saves_isolated_auditable_run(tmp_path: Path) -> None:
    market = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-02", periods=3, freq="B"),
            "symbol": ["000001"] * 3,
            "open": [10.0, 10.0, 10.5],
            "high": [10.1, 10.1, 10.6],
            "low": [9.9, 9.9, 10.4],
            "close": [10.0, 10.0, 10.5],
            "volume": [10_000] * 3,
            "amount": [100_000] * 3,
        }
    )
    targets = pd.DataFrame({"date": ["2024-01-02"], "symbol": ["000001"], "target_weight": [1.0]})
    costs = AShareCostModel(slippage_bps=0)
    result = run_portfolio_backtest(market, targets, initial_cash=10_000, cost_model=costs)
    benchmark = pd.Series([1.0, 1.01, 1.02], index=pd.DatetimeIndex(market["date"]))
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"dataset_version":"sha256:test"}', encoding="utf-8")

    run_dir = save_portfolio_backtest(
        result,
        strategy_name="double-moving-average",
        strategy_parameters={
            "short": 20,
            "long": 60,
            "api_token": "do-not-persist",
            "signal_data": str(Path.home() / "private/data"),
        },
        cost_model=costs,
        output_root=tmp_path / "backtests",
        data_manifest=manifest,
        benchmark=benchmark,
        benchmark_name="test-market",
        factor_daily=pd.DataFrame({"date": [pd.Timestamp("2024-01-02")], "spearman_ic": [0.1]}),
        factor_summary={"mean_spearman_ic": 0.1},
        factor_values=pd.DataFrame(
            {"date": [pd.Timestamp("2024-01-02")], "symbol": ["000001"], "alpha001": [0.2]}
        ),
        now=datetime(2024, 2, 1, tzinfo=UTC),
    )

    assert run_dir.parent.name == "double-moving-average"
    assert {path.name for path in run_dir.iterdir()} == {
        "config.json",
        "summary.json",
        "daily.parquet",
        "daily.csv",
        "daily_readable.txt",
        "trades.csv",
        "orders.csv",
        "corporate_actions.csv",
        "positions.parquet",
        "factor_daily.parquet",
        "factor_daily.csv",
        "factor_values.parquet",
        "equity_curve.png",
        "artifacts.json",
    }
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    assert config["dataset_version"] == "sha256:test"
    assert config["parameters"]["api_token"] == "<redacted>"
    assert config["parameters"]["signal_data"] == "~/private/data"
    assert config["runtime"]["python"]
    assert config["runtime"]["packages"]["pandas"] == pd.__version__
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["factor"]["mean_spearman_ic"] == 0.1
    assert summary["benchmark_name"] == "test-market"
    assert summary["benchmark_total_return"] == pytest.approx(0.02)
    daily = pd.read_parquet(run_dir / "daily.parquet")
    assert {
        "strategy_cumulative_return",
        "benchmark_cumulative_return",
        "excess_cumulative_return",
    } <= set(daily.columns)
    assert (run_dir / "equity_curve.png").stat().st_size > 0
    readable = (run_dir / "daily_readable.txt").read_text(encoding="utf-8")
    assert "daily_return" in readable
    assert "0.00%" in readable
    artifacts = json.loads((run_dir / "artifacts.json").read_text(encoding="utf-8"))
    assert artifacts["algorithm"] == "sha256"
    assert artifacts["files"]["daily.csv"]["rows"] == 3
    assert len(artifacts["files"]["equity_curve.png"]["sha256"]) == 64


def test_reporting_refuses_to_draw_a_fake_market_line(tmp_path: Path) -> None:
    market = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-02", periods=2, freq="B"),
            "symbol": ["000001"] * 2,
            "open": [10.0, 10.0],
            "high": [10.0, 10.0],
            "low": [10.0, 10.0],
            "close": [10.0, 10.0],
            "volume": [10_000] * 2,
            "amount": [100_000] * 2,
        }
    )
    targets = pd.DataFrame(
        {"date": ["2024-01-02"], "symbol": ["000001"], "target_weight": [1.0]}
    )
    costs = AShareCostModel(slippage_bps=0)
    result = run_portfolio_backtest(market, targets, initial_cash=10_000, cost_model=costs)

    with pytest.raises(BacktestError, match="必须提供市场基准"):
        save_portfolio_backtest(
            result,
            strategy_name="missing-benchmark",
            strategy_parameters={},
            cost_model=costs,
            output_root=tmp_path,
        )

    assert not (tmp_path / "missing-benchmark").exists()


def test_reporting_requires_benchmark_end_to_end_coverage(tmp_path: Path) -> None:
    market = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-02", periods=3, freq="B"),
            "symbol": ["000001"] * 3,
            "open": [10.0] * 3,
            "high": [10.1] * 3,
            "low": [9.9] * 3,
            "close": [10.0] * 3,
            "volume": [10_000] * 3,
            "amount": [100_000] * 3,
        }
    )
    targets = pd.DataFrame(
        {"date": ["2024-01-02"], "symbol": ["000001"], "target_weight": [1.0]}
    )
    costs = AShareCostModel(slippage_bps=0)
    result = run_portfolio_backtest(market, targets, initial_cash=10_000, cost_model=costs)
    incomplete = pd.Series([1.0, 1.01], index=pd.DatetimeIndex(market["date"][:2]))

    with pytest.raises(BacktestError, match="首个和最后一个交易日"):
        save_portfolio_backtest(
            result,
            strategy_name="incomplete-benchmark",
            strategy_parameters={},
            cost_model=costs,
            output_root=tmp_path,
            benchmark=incomplete,
        )

    assert not (tmp_path / "incomplete-benchmark").exists()
