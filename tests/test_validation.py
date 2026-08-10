from __future__ import annotations

import pandas as pd

from stock_backtester.data.cleaning import clean_daily_data
from stock_backtester.data.validation import ValidationReport, validate_daily_data


def _issue_codes(report: ValidationReport) -> set[str]:
    return {issue.code for issue in report.issues}


def test_valid_data_has_no_issues(raw_daily_data: pd.DataFrame) -> None:
    report = validate_daily_data(clean_daily_data(raw_daily_data), expected_symbol="000001")

    assert report.is_valid
    assert report.issues == ()


def test_duplicate_dates_are_errors(raw_daily_data: pd.DataFrame) -> None:
    raw_daily_data.loc[1, "日期"] = raw_daily_data.loc[0, "日期"]

    report = validate_daily_data(clean_daily_data(raw_daily_data))

    assert not report.is_valid
    assert "duplicate_dates" in _issue_codes(report)


def test_missing_and_non_positive_prices_are_errors(raw_daily_data: pd.DataFrame) -> None:
    raw_daily_data.loc[0, "开盘"] = None
    raw_daily_data.loc[1, "收盘"] = 0

    report = validate_daily_data(clean_daily_data(raw_daily_data))

    assert not report.is_valid
    assert {"missing_values", "non_positive_price"} <= _issue_codes(report)


def test_missing_optional_market_field_is_an_error(raw_daily_data: pd.DataFrame) -> None:
    raw_daily_data.loc[0, "换手率"] = None

    report = validate_daily_data(clean_daily_data(raw_daily_data))

    assert not report.is_valid
    assert any("turnover_rate" in issue.message for issue in report.errors)


def test_negative_volume_is_error_and_zero_volume_is_warning(
    raw_daily_data: pd.DataFrame,
) -> None:
    raw_daily_data.loc[0, "成交量"] = -1
    raw_daily_data.loc[1, "成交量"] = 0

    report = validate_daily_data(clean_daily_data(raw_daily_data))

    assert not report.is_valid
    assert "negative_volume" in {issue.code for issue in report.errors}
    assert "zero_volume" in {issue.code for issue in report.warnings}


def test_invalid_ohlc_relationship_is_error(raw_daily_data: pd.DataFrame) -> None:
    raw_daily_data.loc[0, "最高"] = 9.0
    raw_daily_data.loc[1, "最低"] = 11.0

    report = validate_daily_data(clean_daily_data(raw_daily_data))

    assert {"invalid_high_price", "invalid_low_price"} <= _issue_codes(report)
