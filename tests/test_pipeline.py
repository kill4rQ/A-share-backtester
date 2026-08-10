from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from stock_backtester.config import DataConfig
from stock_backtester.data.pipeline import run_download
from stock_backtester.exceptions import DataValidationError


class FakeProvider:
    provider_name = "fake"
    provider_version = "test-version"
    interface_name = "fake_daily"

    def __init__(self, data: pd.DataFrame) -> None:
        self.data = data
        self.calls: list[tuple[object, ...]] = []

    def fetch_daily(
        self, symbol: str, start_date: date, end_date: date, adjust: str
    ) -> pd.DataFrame:
        self.calls.append((symbol, start_date, end_date, adjust))
        return self.data.copy()


def _config(tmp_path: Path) -> DataConfig:
    return DataConfig(
        symbols=("000001",),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 31),
        adjust="qfq",
        output_dir=tmp_path / "data",
    )


def test_pipeline_writes_csv_parquet_and_traceable_metadata(
    tmp_path: Path, raw_daily_data: pd.DataFrame
) -> None:
    provider = FakeProvider(raw_daily_data)
    fixed_time = datetime(2024, 2, 1, 12, 30, tzinfo=UTC)

    [result] = run_download(_config(tmp_path), provider=provider, now=lambda: fixed_time)

    assert result.raw_csv.is_file()
    assert result.clean_parquet.is_file()
    assert result.metadata_json.is_file()
    assert pd.read_csv(result.raw_csv, dtype={"股票代码": "string"})["股票代码"].tolist() == [
        "000001",
        "000001",
    ]
    parquet = pd.read_parquet(result.clean_parquet)
    assert parquet["date"].is_monotonic_increasing

    metadata = json.loads(result.metadata_json.read_text(encoding="utf-8"))
    assert metadata["request"] == {
        "symbol": "000001",
        "period": "daily",
        "start_date": "2024-01-01",
        "end_date": "2024-01-31",
        "adjust": "qfq",
    }
    assert metadata["downloaded_at"] == "2024-02-01T12:30:00+00:00"
    assert metadata["provider"]["version"] == "test-version"
    assert metadata["dataset_version"].startswith("sha256:")
    assert metadata["validation"]["is_valid"] is True
    assert metadata["artifacts"]["clean_parquet_sha256"]


def test_pipeline_preserves_raw_and_metadata_when_validation_fails(
    tmp_path: Path, raw_daily_data: pd.DataFrame
) -> None:
    raw_daily_data.loc[0, "收盘"] = 0
    config = _config(tmp_path)

    with pytest.raises(DataValidationError, match="校验失败"):
        run_download(config, provider=FakeProvider(raw_daily_data))

    assert len(list((config.output_dir / "raw").glob("*.csv"))) == 1
    assert not list((config.output_dir / "processed").glob("*.parquet"))
    [metadata_path] = list((config.output_dir / "metadata").glob("*.json"))
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["validation"]["is_valid"] is False
    assert metadata["artifacts"]["clean_parquet"] is None
