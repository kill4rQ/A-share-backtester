from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from stock_backtester.data.research import (
    build_adjustment_factors,
    build_delisting_events,
    build_security_status,
    index_members_as_of,
    load_corporate_actions,
    sync_dividend_and_split_events,
    write_index_snapshot,
)
from stock_backtester.exceptions import DataDownloadError


def _write_universe(root: Path) -> None:
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["000001", "000038"],
            "name": ["平安银行", "深大通"],
            "status": ["listed", "delisted"],
            "source": ["test", "test"],
            "list_date": ["1991-04-03", "1994-08-08"],
            "delist_date": [None, "2022-06-30"],
            "exchange": ["SZSE", "SZSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}), encoding="utf-8"
    )


def _daily_raw(symbol: str, close: float) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "日期": ["2022-06-29"],
            "股票代码": [symbol],
            "开盘": [close],
            "最高": [close],
            "最低": [close],
            "收盘": [close],
            "成交量": [100],
            "成交额": [close * 100],
        }
    )


def test_research_builds_adjustment_factor_and_unresolved_delisting(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _write_universe(root)
    raw_path = root / "raw/daily_unadjusted/provider=akshare/000038.csv"
    qfq_path = root / "raw/provider=akshare/adjust=qfq/000038.csv"
    raw_path.parent.mkdir(parents=True)
    qfq_path.parent.mkdir(parents=True)
    _daily_raw("000038", 10).to_csv(raw_path, index=False)
    _daily_raw("000038", 5).to_csv(qfq_path, index=False)

    artifacts, rows = build_adjustment_factors(root)
    delistings = build_delisting_events(root)

    factors = pd.read_parquet(root / "factors/adjustment/year=2022/data.parquet")
    assert rows == 1
    assert artifacts["2022"]["rows"] == 1
    assert factors.iloc[0]["qfq_factor"] == pytest.approx(0.5)
    assert delistings.iloc[0]["last_trading_date"] == date(2022, 6, 29)
    assert delistings.iloc[0]["settlement_type"] == "unresolved"


def test_research_builds_dated_szse_st_and_delisting_intervals(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _write_universe(root)
    changes = pd.DataFrame(
        {
            "变更日期": ["2020-01-02", "2021-01-04", "2022-05-30"],
            "证券代码": ["000038"] * 3,
            "证券简称": ["ST大通", "深大通", "深大通退"],
            "变更前简称": ["深大通", "ST大通", "深大通"],
            "变更后简称": ["ST大通", "深大通", "深大通退"],
        }
    )

    status = build_security_status(root, changes)

    st = status[(status["symbol"] == "000038") & status["is_st"]].iloc[0]
    terminal = status[(status["symbol"] == "000038") & status["is_delisting_period"]].iloc[0]
    assert st["price_limit_ratio"] == pytest.approx(0.05)
    assert st["history_complete"]
    assert not terminal["eligible_for_buy"]


def test_research_normalizes_dividends_splits_and_prevents_future_index_leakage(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    calls = 0

    def distribution_loader(_: str) -> pd.DataFrame:
        nonlocal calls
        calls += 1
        if calls > 1:
            return pd.DataFrame()
        return pd.DataFrame(
            {
                "代码": ["000001"],
                "方案进度": ["实施方案"],
                "除权除息日": ["2024-06-20"],
                "股权登记日": ["2024-06-19"],
                "最新公告日期": ["2024-06-10"],
                "现金分红-现金分红比例": [1.0],
                "送转股份-送转比例": [2.0],
                "送转股份-转股比例": [3.0],
            }
        )

    dividends, splits = sync_dividend_and_split_events(
        root,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 12, 31),
        loader=distribution_loader,
    )
    assert dividends.iloc[0]["cash_per_share"] == pytest.approx(0.1)
    assert splits.iloc[0]["share_multiplier"] == pytest.approx(1.5)

    snapshot = pd.DataFrame(
        {
            "日期": ["2024-01-31"],
            "指数代码": ["000300"],
            "成分券代码": ["000001"],
            "权重": [2.5],
        }
    )
    write_index_snapshot(root, "000300", snapshot, observed_at=datetime(2024, 2, 1, tzinfo=UTC))
    unchanged = write_index_snapshot(
        root, "000300", snapshot, observed_at=datetime(2024, 2, 2, tzinfo=UTC)
    )
    assert unchanged.iloc[0]["observed_at"] == pd.Timestamp("2024-02-01", tz="UTC")
    with pytest.raises(DataDownloadError, match="禁止使用未来成分"):
        index_members_as_of(root, "000300", date(2023, 12, 31))
    members = index_members_as_of(root, "000300", date(2024, 2, 1))
    assert members.iloc[0]["weight"] == pytest.approx(0.025)

    actions = load_corporate_actions(root)
    assert set(actions["event_type"]) == {"dividend", "split"}
