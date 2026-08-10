"""Convert provider-specific columns into the project's stable daily-bar schema."""

from __future__ import annotations

import pandas as pd

from stock_backtester.exceptions import DataSchemaError

COLUMN_MAP = {
    "日期": "date",
    "股票代码": "symbol",
    "开盘": "open",
    "最高": "high",
    "最低": "low",
    "收盘": "close",
    "成交量": "volume",
    "成交额": "amount",
    "振幅": "amplitude",
    "涨跌幅": "pct_change",
    "涨跌额": "change",
    "换手率": "turnover_rate",
}

REQUIRED_SOURCE_COLUMNS = {
    "日期",
    "股票代码",
    "开盘",
    "最高",
    "最低",
    "收盘",
    "成交量",
    "成交额",
}

CORE_COLUMNS = ["date", "symbol", "open", "high", "low", "close", "volume", "amount"]
OPTIONAL_COLUMNS = ["amplitude", "pct_change", "change", "turnover_rate"]
NUMERIC_COLUMNS = [
    "open",
    "high",
    "low",
    "close",
    "volume",
    "amount",
    *OPTIONAL_COLUMNS,
]


def clean_daily_data(raw: pd.DataFrame) -> pd.DataFrame:
    """Rename, type, select, and sort an AKShare daily DataFrame.

    Invalid values are coerced to missing values instead of silently dropped, so the
    validation step can report the exact problem.
    """

    missing = sorted(REQUIRED_SOURCE_COLUMNS - set(raw.columns))
    if missing:
        raise DataSchemaError(f"AKShare 返回缺少字段：{', '.join(missing)}")

    available_columns = [column for column in COLUMN_MAP if column in raw.columns]
    cleaned = raw.loc[:, available_columns].rename(columns=COLUMN_MAP).copy()
    cleaned["date"] = pd.to_datetime(cleaned["date"], errors="coerce").dt.normalize()
    cleaned["symbol"] = cleaned["symbol"].astype("string").str.strip().str.zfill(6)

    for column in NUMERIC_COLUMNS:
        if column in cleaned.columns:
            cleaned[column] = pd.to_numeric(cleaned[column], errors="coerce")

    ordered_columns = CORE_COLUMNS + [
        column for column in OPTIONAL_COLUMNS if column in cleaned.columns
    ]
    return cleaned.loc[:, ordered_columns].sort_values("date", kind="stable").reset_index(
        drop=True
    )
