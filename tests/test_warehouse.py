from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd

from stock_backtester.data.universe import UniverseSnapshot
from stock_backtester.data.warehouse import _merge_raw, sync_daily_warehouse


class WarehouseProvider:
    provider_name = "fake"
    provider_version = "1"
    interface_name = "fake_daily"

    def fetch_daily(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame:
        if symbol == "600519":
            raise ConnectionError("simulated failure")
        return pd.DataFrame(
            {
                "日期": ["2024-01-02", "2024-01-03"],
                "股票代码": [symbol, symbol],
                "开盘": [10.0, 10.1],
                "最高": [10.2, 10.3],
                "最低": [9.9, 10.0],
                "收盘": [10.1, 10.2],
                "成交量": [1_000, 1_100],
                "成交额": [10_100, 11_220],
            }
        )


def _calendar(start_date: date, end_date: date) -> pd.DataFrame:
    return pd.DataFrame({"date": pd.date_range(start_date, end_date, freq="B")})


def test_raw_merge_normalizes_date_types_before_deduplication() -> None:
    template = {
        "股票代码": ["000001"],
        "开盘": [10.0],
        "最高": [10.1],
        "最低": [9.9],
        "收盘": [10.0],
        "成交量": [1_000],
        "成交额": [10_000],
    }
    existing = pd.DataFrame({"日期": ["2024-01-02"], **template})
    downloaded = pd.DataFrame({"日期": [pd.Timestamp("2024-01-02")], **template})

    merged = _merge_raw(existing, downloaded)

    assert len(merged) == 1
    assert merged.iloc[0]["日期"] == "2024-01-02"


def test_warehouse_continues_after_failure_and_builds_annual_parquet(tmp_path: Path) -> None:
    fixed_time = datetime(2024, 2, 1, tzinfo=UTC)

    result = sync_daily_warehouse(
        tmp_path / "data",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 3),
        symbols=["000001", "600519"],
        workers=2,
        retries=0,
        provider_factory=WarehouseProvider,
        calendar_loader=_calendar,
        now=lambda: fixed_time,
    )

    assert result.requested == 2
    assert result.succeeded == 1
    assert result.failed == 1
    assert result.failures[0].symbol == "600519"
    annual = tmp_path / "data/processed/daily/adjust=qfq/year=2024/data.parquet"
    assert annual.is_file()
    assert pd.read_parquet(annual)["symbol"].unique().tolist() == ["000001"]
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["dataset_version"].startswith("sha256:")
    validation = json.loads(result.validation_path.read_text(encoding="utf-8"))
    assert validation["failed"] == 1
    coverage_path = tmp_path / "data/metadata/coverage/adjust=qfq/000001.json"
    coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
    assert coverage["request_start_date"] == "2024-01-01"
    assert coverage["request_end_date"] == "2024-01-03"


def test_warehouse_uses_coverage_when_last_bar_precedes_request_end(tmp_path: Path) -> None:
    root = tmp_path / "data"
    first = sync_daily_warehouse(
        root,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 5),
        symbols=["000001"],
        workers=1,
        retries=0,
        provider_factory=WarehouseProvider,
        calendar_loader=_calendar,
        now=lambda: datetime(2024, 2, 1, tzinfo=UTC),
    )

    class MustNotDownloadProvider(WarehouseProvider):
        def fetch_daily(
            self,
            symbol: str,
            start_date: date,
            end_date: date,
            adjust: str,
        ) -> pd.DataFrame:
            raise AssertionError("coverage 完整时不应再次下载")

    second = sync_daily_warehouse(
        root,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 5),
        symbols=["000001"],
        workers=1,
        retries=0,
        provider_factory=MustNotDownloadProvider,
        calendar_loader=_calendar,
        now=lambda: datetime(2024, 2, 2, tzinfo=UTC),
    )

    assert first.succeeded == 1
    assert second.reused == 1
    assert second.failed == 0


def test_subset_sync_preserves_other_raw_data_and_universe(tmp_path: Path) -> None:
    root = tmp_path / "data"
    sync_daily_warehouse(
        root,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 3),
        symbols=["000001", "000002"],
        workers=1,
        retries=0,
        provider_factory=WarehouseProvider,
        calendar_loader=_calendar,
        now=lambda: datetime(2024, 2, 1, tzinfo=UTC),
    )

    result = sync_daily_warehouse(
        root,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 3),
        symbols=["000001"],
        workers=1,
        retries=0,
        provider_factory=WarehouseProvider,
        calendar_loader=_calendar,
        now=lambda: datetime(2024, 2, 2, tzinfo=UTC),
    )

    annual = root / "processed/daily/adjust=qfq/year=2024/data.parquet"
    assert sorted(pd.read_parquet(annual)["symbol"].unique()) == ["000001", "000002"]
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["universe"]["count"] == 2


def test_warehouse_uses_delisting_date_as_symbol_request_end(tmp_path: Path) -> None:
    requested_starts: list[date] = []
    requested_ends: list[date] = []

    class DelistedProvider:
        provider_name = "fake"
        provider_version = "1"
        interface_name = "fake_daily"

        def fetch_daily(
            self,
            symbol: str,
            start_date: date,
            end_date: date,
            adjust: str,
        ) -> pd.DataFrame:
            requested_starts.append(start_date)
            requested_ends.append(end_date)
            return pd.DataFrame(
                {
                    "日期": ["2024-01-02", "2024-01-03"],
                    "股票代码": [symbol, symbol],
                    "开盘": [10.0, 10.1],
                    "最高": [10.2, 10.3],
                    "最低": [9.9, 10.0],
                    "收盘": [10.1, 10.2],
                    "成交量": [1_000, 1_100],
                    "成交额": [10_100, 11_220],
                }
            )

    def load_universe(**_: object) -> UniverseSnapshot:
        return UniverseSnapshot(
            pd.DataFrame(
                {
                    "symbol": ["000001"],
                    "name": ["测试退市股"],
                    "exchange": ["SZSE"],
                    "status": ["delisted"],
                    "source": ["fake_delisted"],
                    "list_date": [date(2024, 1, 2)],
                    "delist_date": [date(2024, 1, 3)],
                }
            ),
            ("fake_delisted",),
            (),
        )

    result = sync_daily_warehouse(
        tmp_path / "data",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        workers=1,
        retries=0,
        provider_factory=DelistedProvider,
        universe_loader=load_universe,
        calendar_loader=_calendar,
        now=lambda: datetime(2024, 2, 1, tzinfo=UTC),
    )

    assert result.failed == 0
    assert requested_starts == [date(2024, 1, 2)]
    assert requested_ends == [date(2024, 1, 3)]
    validation = json.loads(result.validation_path.read_text(encoding="utf-8"))
    assert validation["provider_interfaces"] == {"fake_daily": 1}
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    assert manifest["provider"] == {"name": "fake", "version": "1"}
    assert manifest["trading_calendar"]["count"] == len(
        pd.date_range("2024-01-01", "2024-12-31", freq="B")
    )


def test_warehouse_can_filter_universe_by_delisted_status(tmp_path: Path) -> None:
    requested: list[str] = []

    class RecordingProvider(WarehouseProvider):
        def fetch_daily(
            self,
            symbol: str,
            start_date: date,
            end_date: date,
            adjust: str,
        ) -> pd.DataFrame:
            requested.append(symbol)
            return super().fetch_daily(symbol, start_date, end_date, adjust)

    def load_universe(**_: object) -> UniverseSnapshot:
        return UniverseSnapshot(
            pd.DataFrame(
                {
                    "symbol": ["000001", "000038"],
                    "name": ["上市股", "退市股"],
                    "exchange": ["SZSE", "SZSE"],
                    "status": ["listed", "delisted"],
                    "source": ["fake", "fake"],
                    "list_date": [date(2020, 1, 1), date(2020, 1, 1)],
                    "delist_date": [None, date(2024, 1, 3)],
                }
            ),
            ("fake",),
            (),
        )

    result = sync_daily_warehouse(
        tmp_path / "data",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 3),
        statuses=["delisted"],
        workers=1,
        retries=0,
        provider_factory=RecordingProvider,
        universe_loader=load_universe,
        calendar_loader=_calendar,
        now=lambda: datetime(2024, 2, 1, tzinfo=UTC),
    )

    assert requested == ["000038"]
    assert result.requested == 1


def test_unadjusted_warehouse_uses_separate_fact_layout_and_manifest(tmp_path: Path) -> None:
    result = sync_daily_warehouse(
        tmp_path / "data",
        start_date=date(2024, 1, 1),
        end_date=date(2024, 1, 3),
        adjust="none",
        symbols=["000001"],
        workers=1,
        retries=0,
        provider_factory=WarehouseProvider,
        calendar_loader=_calendar,
        now=lambda: datetime(2024, 2, 1, tzinfo=UTC),
    )

    root = tmp_path / "data"
    assert (root / "raw/daily_unadjusted/provider=akshare/000001.csv").is_file()
    assert (root / "processed/daily_unadjusted/year=2024/data.parquet").is_file()
    assert result.manifest_path == root / "metadata/manifests/daily_adjust=none.json"
