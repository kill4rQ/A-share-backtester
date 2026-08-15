"""Persist each backtest run under its strategy-specific result directory."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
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
    git_executable = shutil.which("git")
    if git_executable is None:
        return {"commit": None, "dirty": None}
    try:
        commit = subprocess.run(
            [git_executable, "rev-parse", "HEAD"],
            cwd=workdir,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                [git_executable, "status", "--porcelain"],
                cwd=workdir,
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
        )
        return {"commit": commit, "dirty": dirty}
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return {"commit": None, "dirty": None}


def _portable_path(path: Path | None, workdir: Path) -> str | None:
    """Avoid leaking a user's home-directory name into a shared report."""

    if path is None:
        return None
    try:
        return str(path.relative_to(workdir))
    except ValueError:
        try:
            return str(Path("~") / path.relative_to(Path.home()))
        except ValueError:
            return str(path)


def _sanitize_parameter(value: object, workdir: Path, key: str = "") -> object:
    """Remove credentials and make local parameter paths portable."""

    sensitive = re.compile(r"(?:password|passwd|secret|token|api[_-]?key|private[_-]?key)", re.I)
    if sensitive.search(key):
        return "<redacted>"
    if isinstance(value, dict):
        return {
            str(item_key): _sanitize_parameter(item, workdir, str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_parameter(item, workdir) for item in value]
    if isinstance(value, Path):
        return _portable_path(value.expanduser().resolve(), workdir)
    path_key = re.compile(r"(?:path|dir|root|file|manifest|data|calendar)$", re.I)
    if isinstance(value, str) and path_key.search(key) and Path(value).expanduser().is_absolute():
        return _portable_path(Path(value).expanduser().resolve(), workdir)
    return value


def _runtime_state() -> dict[str, object]:
    """Record a portable dependency fingerprint for reproducible reports."""

    packages: dict[str, str | None] = {}
    for package in (
        "stock-backtester",
        "akshare",
        "baostock",
        "numpy",
        "pandas",
        "pyarrow",
        "PyYAML",
        "requests",
        "matplotlib",
    ):
        try:
            packages[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            packages[package] = None
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "system": platform.system(),
        "machine": platform.machine(),
        "packages": packages,
    }


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_readable_daily(daily: pd.DataFrame, path: Path) -> None:
    """Write a fixed-width view without sacrificing precision in CSV/Parquet."""

    readable = daily.copy()
    if "date" in readable:
        readable["date"] = pd.to_datetime(readable["date"], errors="coerce").dt.strftime(
            "%Y-%m-%d"
        )
    money_columns = {
        "cash",
        "market_value",
        "equity",
        "explicit_fees",
        "slippage_cost",
    }
    percentage_columns = {
        "daily_return",
        "cumulative_return",
        "strategy_cumulative_return",
        "turnover",
        "drawdown",
        "benchmark_daily_return",
        "benchmark_cumulative_return",
        "excess_daily_return",
        "excess_cumulative_return",
    }
    for column in money_columns & set(readable.columns):
        readable[column] = readable[column].map(
            lambda value: "" if pd.isna(value) else f"{float(value):,.2f}"
        )
    for column in percentage_columns & set(readable.columns):
        readable[column] = readable[column].map(
            lambda value: "" if pd.isna(value) else f"{float(value):.2%}"
        )
    if "benchmark_value" in readable:
        readable["benchmark_value"] = readable["benchmark_value"].map(
            lambda value: "" if pd.isna(value) else f"{float(value):.6f}"
        )
    path.write_text(readable.to_string(index=False, justify="right") + "\n", encoding="utf-8")


def _write_artifact_manifest(
    run_dir: Path,
    *,
    row_counts: dict[str, int | None],
) -> None:
    files: dict[str, dict[str, object]] = {}
    for path in sorted(item for item in run_dir.iterdir() if item.is_file()):
        if path.name == "artifacts.json":
            continue
        files[path.name] = {
            "bytes": path.stat().st_size,
            "rows": row_counts.get(path.name),
            "sha256": _sha256(path),
        }
    _write_json(
        run_dir / "artifacts.json",
        {
            "schema_version": 1,
            "algorithm": "sha256",
            "files": files,
        },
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
    equity_axis.plot(
        daily["date"],
        daily["strategy_cumulative_return"],
        label="Strategy return",
        linewidth=1.5,
    )
    equity_axis.plot(
        daily["date"],
        daily["benchmark_cumulative_return"],
        label="Benchmark return",
        linewidth=1.3,
    )
    equity_axis.plot(
        daily["date"],
        daily["excess_cumulative_return"],
        label="Excess return",
        linewidth=1.3,
    )
    equity_axis.axhline(0, color="black", linewidth=0.7, alpha=0.5)
    equity_axis.set_ylabel("Cumulative return")
    equity_axis.yaxis.set_major_formatter(plt.FuncFormatter(lambda value, _: f"{value:.0%}"))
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


def _attach_benchmark(
    daily: pd.DataFrame,
    benchmark: pd.Series | None,
) -> tuple[pd.DataFrame, float, float]:
    if benchmark is None or benchmark.empty:
        raise BacktestError("收益图必须提供市场基准，不能用空基准生成比较曲线")
    result = daily.copy()
    dates = pd.to_datetime(result["date"], errors="coerce").dt.normalize()
    if dates.isna().any():
        raise BacktestError("逐日账户数据存在无效日期")
    levels = pd.Series(
        pd.to_numeric(benchmark, errors="coerce").to_numpy(),
        index=pd.to_datetime(benchmark.index, errors="coerce").normalize(),
        name="benchmark",
    ).dropna()
    levels = levels[~levels.index.isna()]
    levels = levels.replace([float("inf"), float("-inf")], pd.NA).dropna()
    levels = levels[~levels.index.duplicated(keep="last")].sort_index()
    if levels.empty or (levels <= 0).any():
        raise BacktestError("市场基准必须包含至少一个有限正数净值")
    requested_dates = pd.DatetimeIndex(dates)
    if levels.index.min() > requested_dates.min() or levels.index.max() < requested_dates.max():
        raise BacktestError("市场基准必须覆盖回测的首个和最后一个交易日")
    aligned = levels.reindex(requested_dates).ffill()
    valid = aligned.dropna()
    if valid.empty:
        raise BacktestError("市场基准与回测日期没有重叠")
    benchmark_normalized = aligned / float(valid.iloc[0])
    strategy_normalized = result["equity"] / float(result["equity"].iloc[0])
    result["strategy_cumulative_return"] = strategy_normalized - 1
    result["benchmark_value"] = aligned.to_numpy()
    result["benchmark_daily_return"] = benchmark_normalized.pct_change().to_numpy()
    result["benchmark_cumulative_return"] = (benchmark_normalized - 1).to_numpy()
    result["excess_daily_return"] = (
        (1 + result["daily_return"]) / (1 + result["benchmark_daily_return"]) - 1
    )
    result["excess_cumulative_return"] = (
        strategy_normalized / benchmark_normalized.to_numpy() - 1
    )
    benchmark_total_return = float(benchmark_normalized.loc[valid.index[-1]] - 1)
    excess_total_return = float(result["excess_cumulative_return"].dropna().iloc[-1])
    return result, benchmark_total_return, excess_total_return


def save_portfolio_backtest(
    result: PortfolioBacktestResult,
    *,
    strategy_name: str,
    strategy_parameters: dict[str, Any],
    cost_model: AShareCostModel,
    output_root: str | Path = "backtests",
    data_manifest: str | Path | None = None,
    signal_data_manifest: str | Path | None = None,
    research_manifest: str | Path | None = None,
    benchmark: pd.Series | None = None,
    benchmark_name: str = "A-share observed-universe equal-weight",
    factor_daily: pd.DataFrame | None = None,
    factor_summary: dict[str, object] | None = None,
    factor_values: pd.DataFrame | None = None,
    now: datetime | None = None,
) -> Path:
    """Save accounting, execution, optional factor diagnostics, and a PNG chart."""

    safe_name = _safe_strategy_name(strategy_name)
    daily_to_save, benchmark_total_return, excess_total_return = _attach_benchmark(
        result.daily, benchmark
    )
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
    signal_manifest_path = (
        Path(signal_data_manifest).expanduser().resolve() if signal_data_manifest else None
    )
    signal_dataset_version = _load_manifest_version(signal_manifest_path, "dataset_version")
    research_manifest_path = (
        Path(research_manifest).expanduser().resolve() if research_manifest else None
    )
    research_version = _load_manifest_version(research_manifest_path, "research_version")
    workdir = Path.cwd().resolve()
    config: dict[str, object] = {
        "strategy": safe_name,
        "parameters": _sanitize_parameter(strategy_parameters, workdir),
        "cost_model": asdict(cost_model),
        "dataset_version": dataset_version,
        "data_manifest": _portable_path(manifest_path, workdir),
        "signal_dataset_version": signal_dataset_version,
        "signal_data_manifest": _portable_path(signal_manifest_path, workdir),
        "research_version": research_version,
        "research_manifest": _portable_path(research_manifest_path, workdir),
        "created_at": timestamp.isoformat(),
        "code": _git_state(workdir),
        "runtime": _runtime_state(),
        "benchmark": {
            "name": benchmark_name,
            "excess_definition": "strategy normalized equity / benchmark normalized value - 1",
        },
        "execution_model": {
            "signal_time": "close",
            "execution_time": "next_market_day_open",
            "sell_before_buy": True,
            "t_plus_one": "implicit_at_daily_frequency",
            "limit_board_model": (
                "reject one-price boards using point-in-time side-specific limit ratios"
            ),
            "temporary_rejection": "retry on later market days until replaced by a new target",
            "liquidity": (
                "capacity models use only trailing volume and volatility known before "
                "execution; residual orders retry on later market days"
            ),
            "corporate_actions": "applied before the event-date open when supplied",
            "dividend_tax": (
                "when enabled, dividends are paid gross and individual holding-period tax "
                "is withheld from cash on disposal"
            ),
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
        "capacity_constrained_order_count": result.capacity_constrained_order_count,
        "corporate_action_count": len(result.corporate_actions),
        "total_explicit_fees": result.total_explicit_fees,
        "total_dividend_tax": result.total_dividend_tax,
        "total_slippage_cost": result.total_slippage_cost,
        "benchmark_total_return": benchmark_total_return,
        "benchmark_name": benchmark_name,
        "excess_total_return": excess_total_return,
        "factor": factor_summary,
    }
    _write_json(run_dir / "config.json", config)
    _write_json(run_dir / "summary.json", summary)
    daily_to_save.to_parquet(run_dir / "daily.parquet", index=False, compression="zstd")
    daily_to_save.to_csv(run_dir / "daily.csv", index=False, encoding="utf-8-sig")
    _write_readable_daily(daily_to_save, run_dir / "daily_readable.txt")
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
    _plot_equity(daily_to_save, run_dir / "equity_curve.png")
    row_counts = {
        "daily.parquet": len(daily_to_save),
        "daily.csv": len(daily_to_save),
        "daily_readable.txt": len(daily_to_save),
        "trades.csv": len(result.trades),
        "orders.csv": len(result.orders),
        "corporate_actions.csv": len(result.corporate_actions),
        "positions.parquet": len(result.positions),
        "factor_daily.parquet": len(factor_daily) if factor_daily is not None else None,
        "factor_daily.csv": len(factor_daily) if factor_daily is not None else None,
        "factor_values.parquet": len(factor_values) if factor_values is not None else None,
    }
    _write_artifact_manifest(run_dir, row_counts=row_counts)
    return run_dir
