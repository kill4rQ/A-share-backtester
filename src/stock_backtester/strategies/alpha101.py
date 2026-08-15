"""Point-in-time implementation and evaluation helpers for Alpha101 Alpha#1."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from stock_backtester.exceptions import BacktestError


@dataclass(frozen=True)
class CrossSectionalEvaluation:
    daily: pd.DataFrame
    summary: dict[str, float | int]


def _prepare_close(data: pd.DataFrame) -> pd.DataFrame:
    required = {"date", "symbol", "close"}
    missing = sorted(required - set(data.columns))
    if missing:
        raise BacktestError(f"Alpha#1 数据缺少字段：{', '.join(missing)}")
    prepared = data.loc[:, ["date", "symbol", "close"]].copy()
    prepared["date"] = pd.to_datetime(prepared["date"], errors="coerce").dt.normalize()
    prepared["symbol"] = prepared["symbol"].astype("string").str.zfill(6)
    prepared["close"] = pd.to_numeric(prepared["close"], errors="coerce")
    if prepared.empty or prepared.isna().any().any():
        raise BacktestError("Alpha#1 数据为空或存在缺失值")
    if prepared.duplicated(["date", "symbol"]).any():
        raise BacktestError("Alpha#1 数据存在重复的日期和股票")
    if (prepared["close"] <= 0).any():
        raise BacktestError("Alpha#1 收盘价必须为正数")
    return prepared.sort_values(["symbol", "date"]).reset_index(drop=True)


def _rolling_argmax(values: np.ndarray) -> float:
    return float(np.argmax(values) + 1)


def alpha001_scores(data: pd.DataFrame) -> pd.DataFrame:
    """Compute the paper's Alpha#1 without using future observations.

    Formula:
    rank(Ts_ArgMax(SignedPower((returns < 0 ? stddev(returns, 20) : close), 2), 5)) - 0.5
    """

    prepared = _prepare_close(data)
    frames: list[pd.DataFrame] = []
    for symbol, group in prepared.groupby("symbol", sort=False):
        close = group["close"].reset_index(drop=True)
        returns = close.pct_change(fill_method=None)
        volatility = returns.rolling(20, min_periods=20).std(ddof=1)
        conditional = pd.Series(
            np.where(returns < 0, volatility, close),
            index=close.index,
            dtype="float64",
        )
        signed_power = np.sign(conditional) * conditional.abs().pow(2)
        ts_argmax = signed_power.rolling(5, min_periods=5).apply(
            _rolling_argmax,
            raw=True,
        )
        frames.append(
            pd.DataFrame(
                {
                    "date": group["date"].to_numpy(),
                    "symbol": str(symbol),
                    "alpha001_raw": ts_argmax.to_numpy(),
                }
            )
        )

    scores = pd.concat(frames, ignore_index=True).dropna(subset=["alpha001_raw"])
    scores = scores.sort_values(["date", "symbol"]).reset_index(drop=True)
    ranks = scores.groupby("date", sort=False)["alpha001_raw"].rank(method="average")
    counts = scores.groupby("date", sort=False)["alpha001_raw"].transform("count")
    scores["alpha001"] = np.where(counts > 1, (ranks - 1) / (counts - 1) - 0.5, 0.0)
    return scores[["date", "symbol", "alpha001_raw", "alpha001"]]


def apply_point_in_time_eligibility(
    scores: pd.DataFrame,
    security_status: pd.DataFrame,
) -> pd.DataFrame:
    """Attach tradable/buy eligibility using effective-date status intervals."""

    score_required = {"date", "symbol"}
    missing_scores = sorted(score_required - set(scores.columns))
    if missing_scores:
        raise BacktestError(f"Alpha 分数缺少字段：{', '.join(missing_scores)}")
    required = {
        "symbol",
        "effective_from",
        "effective_to",
        "is_tradable",
        "eligible_for_buy",
    }
    missing = sorted(required - set(security_status.columns))
    if missing:
        raise BacktestError(f"证券状态缺少字段：{', '.join(missing)}")
    result = scores.copy().reset_index(drop=True)
    result["date"] = pd.to_datetime(result["date"], errors="coerce").dt.normalize()
    result["symbol"] = result["symbol"].astype("string").str.zfill(6)
    if result[["date", "symbol"]].isna().any().any() or not result[
        "symbol"
    ].str.fullmatch(r"\d{6}").all():
        raise BacktestError("Alpha 分数存在无效日期或股票代码")
    status = security_status.copy()
    status["symbol"] = status["symbol"].astype("string").str.zfill(6)
    status["effective_from"] = pd.to_datetime(status["effective_from"], errors="coerce")
    status["effective_to"] = pd.to_datetime(status["effective_to"], errors="coerce")
    if status["symbol"].str.fullmatch(r"\d{6}").ne(True).any() or status[
        "effective_from"
    ].isna().any():
        raise BacktestError("证券状态存在无效代码或生效日期")
    if (
        status["effective_to"].notna()
        & (status["effective_to"] < status["effective_from"])
    ).any():
        raise BacktestError("证券状态存在倒置的有效期")
    for column in ("is_tradable", "eligible_for_buy"):
        if not status[column].map(lambda value: isinstance(value, (bool, np.bool_))).all():
            raise BacktestError(f"证券状态 {column} 必须是布尔值")
    ordered = status.sort_values(["symbol", "effective_from", "effective_to"])
    previous_end = ordered.groupby("symbol", sort=False)["effective_to"].shift()
    next_start = ordered.groupby("symbol", sort=False)["effective_from"].shift(-1)
    if (
        (previous_end.notna() & (ordered["effective_from"] <= previous_end)).any()
        or (ordered["effective_to"].isna() & next_start.notna()).any()
    ):
        raise BacktestError("同一证券的状态有效期不能重叠")
    eligible = np.zeros(len(result), dtype=bool)
    result_groups = result.groupby("symbol", sort=False).indices
    for symbol, intervals in status.groupby("symbol", sort=False):
        positions = result_groups.get(str(symbol))
        if positions is None:
            continue
        dates = result.loc[positions, "date"]
        symbol_eligible = np.zeros(len(positions), dtype=bool)
        for interval in intervals.itertuples(index=False):
            end = interval.effective_to
            within = dates.ge(interval.effective_from).to_numpy(copy=True)
            if not pd.isna(end):
                within &= dates.le(end).to_numpy()
            if bool(interval.is_tradable) and bool(interval.eligible_for_buy):
                symbol_eligible |= within
        eligible[positions] = symbol_eligible
    result["eligible"] = eligible
    return result


def alpha001_target_weights(
    scores: pd.DataFrame,
    *,
    top_fraction: float = 0.10,
    minimum_universe: int = 50,
) -> pd.DataFrame:
    """Select the highest Alpha#1 fraction each day into an equal-weight long book."""

    if not 0 < top_fraction <= 1:
        raise BacktestError("top_fraction 必须在 0 到 1 之间")
    if minimum_universe <= 0:
        raise BacktestError("minimum_universe 必须大于零")
    required = {"date", "symbol", "alpha001"}
    missing = sorted(required - set(scores.columns))
    if missing:
        raise BacktestError(f"Alpha#1 分数缺少字段：{', '.join(missing)}")
    prepared = scores.copy()
    if "eligible" in prepared.columns:
        prepared = prepared[prepared["eligible"]]
    prepared = prepared.dropna(subset=["date", "symbol", "alpha001"])
    targets: list[pd.DataFrame] = []
    for signal_date, cross_section in prepared.groupby("date", sort=True):
        if len(cross_section) < minimum_universe:
            continue
        threshold = cross_section["alpha001"].quantile(
            1 - top_fraction,
            interpolation="lower",
        )
        selected = cross_section[cross_section["alpha001"] >= threshold].sort_values("symbol")
        count = len(selected)
        target = selected[["symbol"]].copy()
        target.insert(0, "date", signal_date)
        target["target_weight"] = 1 / count
        targets.append(target)
    if not targets:
        raise BacktestError("Alpha#1 没有产生满足最小股票数的目标组合")
    return pd.concat(targets, ignore_index=True)


def evaluate_alpha001(
    scores: pd.DataFrame,
    adjusted_close: pd.DataFrame,
    *,
    quantile_fraction: float = 0.10,
) -> CrossSectionalEvaluation:
    """Calculate daily Spearman IC and top-minus-bottom next-close spread."""

    if not 0 < quantile_fraction <= 0.5:
        raise BacktestError("quantile_fraction 必须在 0 到 0.5 之间")
    close = _prepare_close(adjusted_close)
    close["forward_return"] = (
        close.groupby("symbol", sort=False)["close"].shift(-1) / close["close"] - 1
    )
    values = scores.copy()
    if "eligible" in values.columns:
        values = values[values["eligible"]]
    values = values.merge(
        close[["date", "symbol", "forward_return"]],
        on=["date", "symbol"],
        how="left",
    )
    rows: list[dict[str, object]] = []
    for signal_date, cross_section in values.groupby("date", sort=True):
        valid = cross_section.dropna(subset=["alpha001", "forward_return"])
        if len(valid) < 3:
            continue
        bottom_threshold = valid["alpha001"].quantile(
            quantile_fraction,
            interpolation="higher",
        )
        top_threshold = valid["alpha001"].quantile(
            1 - quantile_fraction,
            interpolation="lower",
        )
        bottom_return = float(
            valid.loc[valid["alpha001"] <= bottom_threshold, "forward_return"].mean()
        )
        top_return = float(valid.loc[valid["alpha001"] >= top_threshold, "forward_return"].mean())
        score_rank = valid["alpha001"].rank(method="average")
        return_rank = valid["forward_return"].rank(method="average")
        rows.append(
            {
                "date": signal_date,
                "universe_size": len(valid),
                "spearman_ic": float(score_rank.corr(return_rank)),
                "top_forward_return": top_return,
                "bottom_forward_return": bottom_return,
                "long_short_spread": top_return - bottom_return,
                "universe_forward_return": float(valid["forward_return"].mean()),
            }
        )
    daily = pd.DataFrame(rows)
    if daily.empty:
        raise BacktestError("Alpha#1 没有足够的次日收益用于横截面评价")
    ic_std = float(daily["spearman_ic"].std(ddof=1))
    mean_ic = float(daily["spearman_ic"].mean())
    spread_growth = float((1 + daily["long_short_spread"]).prod())
    summary: dict[str, float | int] = {
        "days": len(daily),
        "mean_universe_size": float(daily["universe_size"].mean()),
        "mean_spearman_ic": mean_ic,
        "ic_positive_rate": float((daily["spearman_ic"] > 0).mean()),
        "annualized_icir": mean_ic / ic_std * math.sqrt(252) if ic_std > 0 else 0.0,
        "mean_daily_long_short_spread": float(daily["long_short_spread"].mean()),
        "cumulative_long_short_spread": spread_growth - 1,
    }
    return CrossSectionalEvaluation(daily=daily, summary=summary)


def equal_weight_universe_benchmark(evaluation: CrossSectionalEvaluation) -> pd.Series:
    """Create a synthetic daily-rebalanced equal-weight observed-universe index."""

    daily = evaluation.daily.sort_values("date")
    values = (1 + daily["universe_forward_return"].fillna(0)).cumprod()
    next_dates = daily["date"].shift(-1)
    future = pd.Series(values.to_numpy(), index=pd.DatetimeIndex(next_dates), name="benchmark")
    future = future[~future.index.isna()]
    initial = pd.Series(
        [1.0],
        index=pd.DatetimeIndex([daily["date"].iloc[0]]),
        name="benchmark",
    )
    return pd.concat([initial, future]).sort_index()
