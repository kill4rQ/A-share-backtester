"""Explicit validation rules for daily OHLCV data."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Literal

import pandas as pd

REQUIRED_COLUMNS = ["date", "symbol", "open", "high", "low", "close", "volume", "amount"]
PRICE_COLUMNS = ["open", "high", "low", "close"]


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    severity: Literal["error", "warning"]
    message: str
    rows: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, object]:
        result = asdict(self)
        result["rows"] = list(self.rows)
        return result


@dataclass(frozen=True)
class ValidationReport:
    issues: tuple[ValidationIssue, ...]

    @property
    def is_valid(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "warning")

    def to_dict(self) -> dict[str, object]:
        return {
            "is_valid": self.is_valid,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "issues": [issue.to_dict() for issue in self.issues],
        }


def _row_numbers(mask: pd.Series) -> tuple[int, ...]:
    return tuple(int(index) for index in mask[mask].index.tolist())


def validate_daily_data(
    data: pd.DataFrame,
    expected_symbol: str | None = None,
) -> ValidationReport:
    """Validate daily bars without modifying them."""

    issues: list[ValidationIssue] = []
    if data.empty:
        issues.append(ValidationIssue("empty_data", "error", "数据集为空"))
        return ValidationReport(tuple(issues))

    missing_columns = [column for column in REQUIRED_COLUMNS if column not in data.columns]
    if missing_columns:
        issues.append(
            ValidationIssue(
                "missing_columns",
                "error",
                f"缺少必需字段：{', '.join(missing_columns)}",
            )
        )
        return ValidationReport(tuple(issues))

    for column in data.columns:
        mask = data[column].isna()
        if mask.any():
            issues.append(
                ValidationIssue(
                    "missing_values",
                    "error",
                    f"字段 {column} 存在 {int(mask.sum())} 个缺失值",
                    _row_numbers(mask),
                )
            )

    duplicate_mask = data["date"].notna() & data["date"].duplicated(keep=False)
    if duplicate_mask.any():
        issues.append(
            ValidationIssue(
                "duplicate_dates",
                "error",
                f"存在 {int(duplicate_mask.sum())} 行重复交易日期",
                _row_numbers(duplicate_mask),
            )
        )

    for column in [*PRICE_COLUMNS, "volume", "amount"]:
        finite_mask = data[column].notna() & ~data[column].map(
            lambda value: math.isfinite(float(value))
        )
        if finite_mask.any():
            issues.append(
                ValidationIssue(
                    "non_finite_values",
                    "error",
                    f"字段 {column} 存在无穷值",
                    _row_numbers(finite_mask),
                )
            )

    for column in PRICE_COLUMNS:
        mask = data[column].notna() & (data[column] <= 0)
        if mask.any():
            issues.append(
                ValidationIssue(
                    "non_positive_price",
                    "error",
                    f"字段 {column} 存在非正价格",
                    _row_numbers(mask),
                )
            )

    negative_volume = data["volume"].notna() & (data["volume"] < 0)
    if negative_volume.any():
        issues.append(
            ValidationIssue(
                "negative_volume",
                "error",
                "成交量不能为负数",
                _row_numbers(negative_volume),
            )
        )

    zero_volume = data["volume"].notna() & (data["volume"] == 0)
    if zero_volume.any():
        issues.append(
            ValidationIssue(
                "zero_volume",
                "warning",
                "成交量为零，可能是停牌或供应商异常，请人工复核",
                _row_numbers(zero_volume),
            )
        )

    negative_amount = data["amount"].notna() & (data["amount"] < 0)
    if negative_amount.any():
        issues.append(
            ValidationIssue(
                "negative_amount",
                "error",
                "成交额不能为负数",
                _row_numbers(negative_amount),
            )
        )

    complete_prices = data[PRICE_COLUMNS].notna().all(axis=1)
    invalid_high = complete_prices & (
        data["high"] < data[["open", "close", "low"]].max(axis=1)
    )
    if invalid_high.any():
        issues.append(
            ValidationIssue(
                "invalid_high_price",
                "error",
                "最高价低于开盘价、收盘价或最低价",
                _row_numbers(invalid_high),
            )
        )

    invalid_low = complete_prices & (
        data["low"] > data[["open", "close", "high"]].min(axis=1)
    )
    if invalid_low.any():
        issues.append(
            ValidationIssue(
                "invalid_low_price",
                "error",
                "最低价高于开盘价、收盘价或最高价",
                _row_numbers(invalid_low),
            )
        )

    if expected_symbol is not None:
        mismatch = data["symbol"].notna() & (data["symbol"] != expected_symbol)
        if mismatch.any():
            issues.append(
                ValidationIssue(
                    "symbol_mismatch",
                    "error",
                    f"数据中的股票代码与请求代码 {expected_symbol} 不一致",
                    _row_numbers(mismatch),
                )
            )

    return ValidationReport(tuple(issues))
