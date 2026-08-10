"""Orchestrate download, raw preservation, cleaning, validation, and metadata."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from stock_backtester.config import DataConfig
from stock_backtester.data.cleaning import clean_daily_data
from stock_backtester.data.provider import AkShareProvider, DailyDataProvider
from stock_backtester.data.validation import ValidationReport, validate_daily_data
from stock_backtester.exceptions import DataValidationError

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class DataArtifacts:
    symbol: str
    raw_csv: Path
    clean_parquet: Path
    metadata_json: Path
    validation: ValidationReport


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_stem(config: DataConfig, symbol: str) -> str:
    return "_".join(
        (
            symbol,
            config.start_date.strftime("%Y%m%d"),
            config.end_date.strftime("%Y%m%d"),
            config.adjust,
        )
    )


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _actual_date_range(data: pd.DataFrame) -> dict[str, str | None]:
    valid_dates = data["date"].dropna()
    if valid_dates.empty:
        return {"start": None, "end": None}
    return {
        "start": valid_dates.min().date().isoformat(),
        "end": valid_dates.max().date().isoformat(),
    }


def download_symbol(
    config: DataConfig,
    symbol: str,
    provider: DailyDataProvider,
    now: Callable[[], datetime],
) -> DataArtifacts:
    """Download and persist one symbol, raising after metadata is saved on validation errors."""

    raw_dir = config.output_dir / "raw"
    clean_dir = config.output_dir / "processed"
    metadata_dir = config.output_dir / "metadata"
    for directory in (raw_dir, clean_dir, metadata_dir):
        directory.mkdir(parents=True, exist_ok=True)

    stem = _artifact_stem(config, symbol)
    raw_path = raw_dir / f"{stem}.csv"
    clean_path = clean_dir / f"{stem}.parquet"
    metadata_path = metadata_dir / f"{stem}.json"

    downloaded_at = now().astimezone(UTC).isoformat()
    raw = provider.fetch_daily(symbol, config.start_date, config.end_date, config.adjust)
    raw.to_csv(raw_path, index=False, encoding="utf-8-sig")
    raw_hash = _sha256(raw_path)

    cleaned = clean_daily_data(raw)
    report = validate_daily_data(cleaned, expected_symbol=symbol)

    metadata: dict[str, object] = {
        "metadata_schema_version": 1,
        "data_schema_version": SCHEMA_VERSION,
        "dataset_version": f"sha256:{raw_hash}",
        "provider": {
            "name": provider.provider_name,
            "version": provider.provider_version,
            "interface": provider.interface_name,
        },
        "request": {
            "symbol": symbol,
            "period": "daily",
            "start_date": config.start_date.isoformat(),
            "end_date": config.end_date.isoformat(),
            "adjust": config.adjust,
        },
        "downloaded_at": downloaded_at,
        "actual_date_range": _actual_date_range(cleaned),
        "row_count": {"raw": len(raw), "clean": len(cleaned)},
        "columns": list(cleaned.columns),
        "artifacts": {
            "raw_csv": str(raw_path.relative_to(config.output_dir)),
            "raw_csv_sha256": raw_hash,
            "clean_parquet": None,
            "clean_parquet_sha256": None,
        },
        "validation": report.to_dict(),
    }

    if not report.is_valid:
        _write_json(metadata_path, metadata)
        codes = ", ".join(issue.code for issue in report.errors)
        raise DataValidationError(
            f"{symbol} 数据校验失败（{codes}）；原始数据和校验元数据已保存"
        )

    cleaned.to_parquet(clean_path, index=False, engine="pyarrow")
    artifacts = metadata["artifacts"]
    if isinstance(artifacts, dict):
        artifacts["clean_parquet"] = str(clean_path.relative_to(config.output_dir))
        artifacts["clean_parquet_sha256"] = _sha256(clean_path)
    _write_json(metadata_path, metadata)

    return DataArtifacts(symbol, raw_path, clean_path, metadata_path, report)


def run_download(
    config: DataConfig,
    provider: DailyDataProvider | None = None,
    now: Callable[[], datetime] | None = None,
) -> list[DataArtifacts]:
    """Download every configured symbol in deterministic configuration order."""

    actual_provider = provider or AkShareProvider()
    clock = now or (lambda: datetime.now(UTC))
    return [
        download_symbol(config, symbol, actual_provider, clock) for symbol in config.symbols
    ]
