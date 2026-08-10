from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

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
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"dataset_version":"sha256:test"}', encoding="utf-8")

    run_dir = save_portfolio_backtest(
        result,
        strategy_name="double-moving-average",
        strategy_parameters={"short": 20, "long": 60},
        cost_model=costs,
        output_root=tmp_path / "backtests",
        data_manifest=manifest,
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
        "trades.csv",
        "orders.csv",
        "corporate_actions.csv",
        "positions.parquet",
        "factor_daily.parquet",
        "factor_daily.csv",
        "factor_values.parquet",
        "equity_curve.png",
    }
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    assert config["dataset_version"] == "sha256:test"
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["factor"]["mean_spearman_ic"] == 0.1
    assert (run_dir / "equity_curve.png").stat().st_size > 0
