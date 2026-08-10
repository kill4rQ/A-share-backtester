from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from stock_backtester.strategies.alpha101 import (
    alpha001_scores,
    alpha001_target_weights,
    apply_point_in_time_eligibility,
    evaluate_alpha001,
)


def _close_panel(periods: int = 30) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    dates = pd.date_range("2024-01-02", periods=periods, freq="B")
    for offset, symbol in enumerate(("000001", "000002", "000003")):
        for index, day in enumerate(dates):
            rows.append(
                {
                    "date": day,
                    "symbol": symbol,
                    "close": 10 + offset + index * (offset + 1) / 100,
                }
            )
    return pd.DataFrame(rows)


def test_alpha001_scores_are_cross_sectionally_ranked_without_future_data() -> None:
    panel = _close_panel()
    scores = alpha001_scores(panel)

    assert set(scores.columns) == {"date", "symbol", "alpha001_raw", "alpha001"}
    assert scores["alpha001"].between(-0.5, 0.5).all()
    cutoff = pd.Timestamp("2024-02-01")
    before = alpha001_scores(panel[panel["date"] <= cutoff])
    expected = scores[scores["date"] <= cutoff].reset_index(drop=True)
    pd.testing.assert_frame_equal(before.reset_index(drop=True), expected)


def test_point_in_time_eligibility_respects_status_intervals() -> None:
    scores = pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-02", "2024-01-03"]),
            "symbol": ["000001", "000001"],
            "alpha001": [0.1, 0.2],
        }
    )
    status = pd.DataFrame(
        {
            "symbol": ["000001", "000001"],
            "effective_from": pd.to_datetime(["2024-01-02", "2024-01-03"]),
            "effective_to": pd.to_datetime(["2024-01-02", None]),
            "is_tradable": [True, True],
            "eligible_for_buy": [True, False],
        }
    )

    result = apply_point_in_time_eligibility(scores, status)

    assert result["eligible"].tolist() == [True, False]


def test_target_weights_include_all_ties_at_the_quantile_boundary() -> None:
    scores = pd.DataFrame(
        {
            "date": [pd.Timestamp("2024-01-02")] * 5,
            "symbol": [f"00000{index}" for index in range(1, 6)],
            "alpha001": [0.5, 0.5, 0.5, 0.0, -0.5],
            "eligible": [True] * 5,
        }
    )

    targets = alpha001_target_weights(scores, top_fraction=0.2, minimum_universe=5)

    assert targets["symbol"].tolist() == ["000001", "000002", "000003"]
    assert targets["target_weight"].sum() == pytest.approx(1.0)


def test_evaluation_detects_positive_cross_sectional_relation() -> None:
    dates = pd.date_range("2024-01-02", periods=3, freq="B")
    symbols = [f"0000{index:02d}" for index in range(1, 11)]
    rows: list[dict[str, object]] = []
    score_rows: list[dict[str, object]] = []
    for rank, symbol in enumerate(symbols):
        rows.extend(
            {
                "date": day,
                "symbol": symbol,
                "close": 10 * (1 + rank / 100) ** day_index,
            }
            for day_index, day in enumerate(dates)
        )
        score_rows.extend(
            {"date": day, "symbol": symbol, "alpha001": float(rank), "eligible": True}
            for day in dates[:-1]
        )

    evaluation = evaluate_alpha001(
        pd.DataFrame(score_rows),
        pd.DataFrame(rows),
        quantile_fraction=0.1,
    )

    assert evaluation.summary["mean_spearman_ic"] == pytest.approx(1.0)
    assert evaluation.summary["mean_daily_long_short_spread"] > 0
    assert np.isfinite(evaluation.daily["long_short_spread"]).all()
