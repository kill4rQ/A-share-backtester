"""Persist each backtest run under its strategy-specific result directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from stock_backtester.exceptions import BacktestError
from stock_backtester.market_rules import AShareCostModel
from stock_backtester.portfolio import PortfolioBacktestResult


def _safe_strategy_name(name: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip()).strip("-").lower()
    if not normalized:
        raise BacktestError("策略名称不能为空")
    return normalized


def _git_state(workdir: Path) -> dict[str, object]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=workdir,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=workdir,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        return {"commit": commit, "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )


def _load_manifest_version(manifest_path: Path | None, key: str) -> str | None:
    if manifest_path is None or not manifest_path.is_file():
        return None
    try:
        return str(json.loads(manifest_path.read_text(encoding="utf-8"))[key])
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise BacktestError(f"数据 manifest 无法读取 {key}：{exc}") from exc


def _plot_equity(
    daily: pd.DataFrame,
    path: Path,
    benchmark: pd.Series | None,
) -> None:
    try:
        matplotlib_cache = Path(tempfile.gettempdir()) / "stock-backtester-matplotlib"
        matplotlib_cache.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("MPLCONFIGDIR", str(matplotlib_cache))
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise BacktestError("生成收益图需要安装 matplotlib") from exc

    figure, (equity_axis, drawdown_axis) = plt.subplots(
        2,
        1,
        figsize=(12, 7),
        sharex=True,
        gridspec_kw={"height_ratios": [3, 1]},
    )
    normalized = daily["equity"] / float(daily["equity"].iloc[0])
    equity_axis.plot(daily["date"], normalized, label="Strategy", linewidth=1.5)
    if benchmark is not None and not benchmark.empty:
        aligned = benchmark.reindex(pd.DatetimeIndex(daily["date"])).ffill().dropna()
        if not aligned.empty:
            equity_axis.plot(
                aligned.index,
                aligned / float(aligned.iloc[0]),
                label="Benchmark",
                linewidth=1.2,
            )
    equity_axis.set_ylabel("Normalized equity")
    equity_axis.grid(alpha=0.2)
    equity_axis.legend()
    drawdown_axis.fill_between(
        daily["date"],
        daily["drawdown"],
        0,
        alpha=0.35,
        color="tab:red",
    )
    drawdown_axis.set_ylabel("Drawdown")
    drawdown_axis.set_xlabel("Date")
    drawdown_axis.grid(alpha=0.2)
    figure.tight_layout()
    figure.savefig(path, dpi=150)
    plt.close(figure)


def save_portfolio_backtest(
    result: PortfolioBacktestResult,
    *,
    strategy_name: str,
    strategy_parameters: dict[str, Any],
    cost_model: AShareCostModel,
    output_root: str | Path = "backtests",
    data_manifest: str | Path | None = None,
    research_manifest: str | Path | None = None,
    benchmark: pd.Series | None = None,
    factor_daily: pd.DataFrame | None = None,
    factor_summary: dict[str, object] | None = None,
    factor_values: pd.DataFrame | None = None,
    now: datetime | None = None,
) -> Path:
    """Save accounting, execution, optional factor diagnostics, and a PNG chart."""

    safe_name = _safe_strategy_name(strategy_name)
    timestamp = (now or datetime.now(UTC)).astimezone(UTC)
    signature = hashlib.sha256(
        json.dumps(strategy_parameters, sort_keys=True, default=str).encode()
    ).hexdigest()[:8]
    run_id = f"{timestamp.strftime('%Y%m%dT%H%M%SZ')}_{signature}"
    run_dir = Path(output_root).expanduser().resolve() / safe_name / run_id
    if run_dir.exists():
        run_dir = run_dir.with_name(f"{run_id}_{timestamp.microsecond:06d}")
    run_dir.mkdir(parents=True, exist_ok=False)

    manifest_path = Path(data_manifest).expanduser().resolve() if data_manifest else None
    dataset_version = _load_manifest_version(manifest_path, "dataset_version")
    research_manifest_path = (
        Path(research_manifest).expanduser().resolve() if research_manifest else None
    )
    research_version = _load_manifest_version(research_manifest_path, "research_version")
    daily_to_save = result.daily.copy()
    benchmark_total_return: float | None = None
    if benchmark is not None and not benchmark.empty:
        aligned = benchmark.reindex(pd.DatetimeIndex(daily_to_save["date"])).ffill()
        valid = aligned.dropna()
        if not valid.empty:
            normalized = aligned / float(valid.iloc[0])
            daily_to_save["benchmark_value"] = aligned.to_numpy()
            daily_to_save["benchmark_daily_return"] = aligned.pct_change().to_numpy()
            daily_to_save["benchmark_cumulative_return"] = (normalized - 1).to_numpy()
            benchmark_total_return = float(valid.iloc[-1] / valid.iloc[0] - 1)
    config: dict[str, object] = {
        "strategy": safe_name,
        "parameters": strategy_parameters,
        "cost_model": asdict(cost_model),
        "dataset_version": dataset_version,
        "data_manifest": str(manifest_path) if manifest_path else None,
        "research_version": research_version,
        "research_manifest": str(research_manifest_path) if research_manifest_path else None,
        "created_at": timestamp.isoformat(),
        "code": _git_state(Path.cwd()),
        "execution_model": {
            "signal_time": "close",
            "execution_time": "next_market_day_open",
            "sell_before_buy": True,
            "t_plus_one": "implicit_at_daily_frequency",
            "limit_board_model": (
                "reject one-price boards near the point-in-time security limit ratio"
            ),
            "temporary_rejection": "retry on later market days until replaced by a new target",
            "corporate_actions": "applied before the event-date open when supplied",
        },
    }
    summary: dict[str, object] = {
        "start_date": result.start_date,
        "end_date": result.end_date,
        "initial_cash": result.initial_cash,
        "final_equity": result.final_equity,
        "total_return": result.total_return,
        "annualized_return": result.annualized_return,
        "annualized_volatility": result.annualized_volatility,
        "sharpe_ratio": result.sharpe_ratio,
        "max_drawdown": result.max_drawdown,
        "trade_count": result.trade_count,
        "rejected_order_count": result.rejected_order_count,
        "corporate_action_count": len(result.corporate_actions),
        "total_explicit_fees": result.total_explicit_fees,
        "total_slippage_cost": result.total_slippage_cost,
        "benchmark_total_return": benchmark_total_return,
        "factor": factor_summary,
    }
    _write_json(run_dir / "config.json", config)
    _write_json(run_dir / "summary.json", summary)
    daily_to_save.to_parquet(run_dir / "daily.parquet", index=False, compression="zstd")
    daily_to_save.to_csv(run_dir / "daily.csv", index=False, encoding="utf-8-sig")
    result.trades.to_csv(run_dir / "trades.csv", index=False, encoding="utf-8-sig")
    result.orders.to_csv(run_dir / "orders.csv", index=False, encoding="utf-8-sig")
    result.corporate_actions.to_csv(
        run_dir / "corporate_actions.csv", index=False, encoding="utf-8-sig"
    )
    result.positions.to_parquet(run_dir / "positions.parquet", index=False, compression="zstd")
    if factor_daily is not None:
        factor_daily.to_parquet(run_dir / "factor_daily.parquet", index=False, compression="zstd")
        factor_daily.to_csv(run_dir / "factor_daily.csv", index=False, encoding="utf-8-sig")
    if factor_values is not None:
        factor_values.to_parquet(run_dir / "factor_values.parquet", index=False, compression="zstd")
    _plot_equity(daily_to_save, run_dir / "equity_curve.png", benchmark)
    return run_dir
