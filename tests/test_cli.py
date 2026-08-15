from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from stock_backtester.cli import main


def test_moving_average_cli_separates_adjusted_signal_and_unadjusted_execution(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    adjusted_root = root / "processed/daily/adjust=qfq/year=2024"
    unadjusted_root = root / "processed/daily_unadjusted/year=2024"
    adjusted_root.mkdir(parents=True)
    unadjusted_root.mkdir(parents=True)
    dates = pd.date_range("2024-01-02", periods=6, freq="B")
    adjusted = pd.DataFrame(
        {
            "date": dates,
            "symbol": ["000001"] * 6,
            "close": [1.0, 2.0, 3.0, 4.0, 3.0, 2.0],
        }
    )
    adjusted.to_parquet(adjusted_root / "data.parquet", index=False)
    unadjusted = pd.DataFrame(
        {
            "date": dates,
            "symbol": ["000001"] * 6,
            "open": [10.0] * 6,
            "high": [10.1] * 6,
            "low": [9.9] * 6,
            "close": [10.0] * 6,
            "volume": [10_000.0] * 6,
            "amount": [100_000.0] * 6,
        }
    )
    unadjusted.to_parquet(unadjusted_root / "data.parquet", index=False)
    metadata_root = root / "metadata"
    metadata_root.mkdir()
    pd.DataFrame({"date": dates}).to_parquet(
        metadata_root / "trading_calendar.parquet", index=False
    )
    actions_root = root / "corporate_actions"
    actions_root.mkdir()
    pd.DataFrame(
        {
            "ex_date": [dates[0]],
            "symbol": ["600000"],
            "cash_per_share": [0.1],
            "source": ["test"],
        }
    ).to_parquet(actions_root / "dividends.parquet", index=False)
    status_root = root / "security_status"
    status_root.mkdir()
    pd.DataFrame(
        {
            "symbol": ["000001"],
            "effective_from": [dates[0]],
            "effective_to": [dates[-1]],
            "is_tradable": [True],
            "eligible_for_buy": [True],
            "price_limit_ratio": [0.10],
        }
    ).to_parquet(status_root / "history.parquet", index=False)

    output_root = tmp_path / "backtests"
    exit_code = main(
        [
            "backtest-ma",
            "--adjusted-data",
            str(root / "processed/daily/adjust=qfq"),
            "--unadjusted-data",
            str(root / "processed/daily_unadjusted"),
            "--start-date",
            "2024-01-02",
            "--end-date",
            "2024-01-09",
            "--short-window",
            "1",
            "--long-window",
            "2",
            "--research-root",
            str(root),
            "--trading-calendar",
            str(metadata_root / "trading_calendar.parquet"),
            "--output-root",
            str(output_root),
        ]
    )

    assert exit_code == 0
    [run_dir] = list((output_root / "double-moving-average").iterdir())
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    assert config["parameters"]["price_mode"] == "qfq signal, unadjusted execution"
    assert config["parameters"]["signal_data"].endswith("daily/adjust=qfq")
    trades = pd.read_csv(run_dir / "trades.csv")
    assert trades["market_price"].eq(10.0).all()
    assert (run_dir / "daily_readable.txt").is_file()
    assert (run_dir / "artifacts.json").is_file()
