from __future__ import annotations

import pandas as pd
import pytest

from stock_backtester.data.cleaning import clean_daily_data
from stock_backtester.exceptions import DataSchemaError


def test_clean_daily_data_renames_types_and_sorts(raw_daily_data: pd.DataFrame) -> None:
    cleaned = clean_daily_data(raw_daily_data)

    assert list(cleaned.columns) == [
        "date",
        "symbol",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "amount",
        "amplitude",
        "pct_change",
        "change",
        "turnover_rate",
    ]
    assert cleaned["date"].tolist() == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")]
    assert cleaned["symbol"].tolist() == ["000001", "000001"]
    assert cleaned.loc[0, "close"] == pytest.approx(10.1)


def test_clean_daily_data_keeps_invalid_numeric_value_for_validation(
    raw_daily_data: pd.DataFrame,
) -> None:
    raw_daily_data["收盘"] = raw_daily_data["收盘"].astype("object")
    raw_daily_data.loc[0, "收盘"] = "not-a-number"

    cleaned = clean_daily_data(raw_daily_data)

    assert pd.isna(cleaned.loc[1, "close"])


def test_clean_daily_data_rejects_missing_source_column(raw_daily_data: pd.DataFrame) -> None:
    raw_daily_data = raw_daily_data.drop(columns="成交量")

    with pytest.raises(DataSchemaError, match="成交量"):
        clean_daily_data(raw_daily_data)
