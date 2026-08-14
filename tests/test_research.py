from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from stock_backtester.data.research import (
    _overlay_security_flags,
    audit_research_data,
    build_adjustment_factors,
    build_delisting_events,
    build_security_status,
    index_members_as_of,
    load_corporate_actions,
    sync_dividend_and_split_events,
    sync_historical_index_membership,
    sync_historical_security_flags,
    sync_rights_events,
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


def test_research_audit_records_missing_facts_as_blocking_issues(tmp_path: Path) -> None:
    root = tmp_path / "data"

    result = audit_research_data(root)

    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert result.blocking_issues
    assert not report["passed"]
    assert any("证券状态" in issue for issue in result.blocking_issues)
    assert any("复权因子" in issue for issue in result.blocking_issues)


def test_research_builds_adjustment_factor_and_forced_delisting_transfer(
    tmp_path: Path,
) -> None:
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
    assert delistings.iloc[0]["settlement_type"] == "transfer_board"
    assert "NEEQ delisting board" in delistings.iloc[0]["source"]


def test_research_applies_audited_share_exchange_delisting_override(tmp_path: Path) -> None:
    root = tmp_path / "data"
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["000418"],
            "name": ["小天鹅A"],
            "status": ["delisted"],
            "source": ["test"],
            "list_date": ["1997-03-28"],
            "delist_date": ["2019-06-21"],
            "exchange": ["SZSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}),
        encoding="utf-8",
    )

    event = build_delisting_events(root).iloc[0]

    assert event["settlement_type"] == "share_exchange"
    assert event["replacement_symbol"] == "000333"
    assert event["replacement_ratio"] == pytest.approx(1.15144821)
    assert "szse.cn" in event["source"].lower()


def test_research_applies_audited_cash_option_delisting_override(tmp_path: Path) -> None:
    root = tmp_path / "data"
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["600705"],
            "name": ["退市海越"],
            "status": ["delisted"],
            "source": ["test"],
            "list_date": ["1996-02-26"],
            "delist_date": ["2025-05-09"],
            "exchange": ["SSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}),
        encoding="utf-8",
    )

    event = build_delisting_events(root).iloc[0]

    assert event["settlement_type"] == "cash_acquisition"
    assert event["cash_per_share"] == pytest.approx(3.54)
    assert "exercises all shares" in event["source"]


def test_research_applies_newly_audited_jingwei_cash_option(tmp_path: Path) -> None:
    root = tmp_path / "data"
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["000666"],
            "name": ["经纬纺机"],
            "status": ["delisted"],
            "source": ["test"],
            "list_date": ["1996-12-10"],
            "delist_date": ["2023-10-26"],
            "exchange": ["SZSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}),
        encoding="utf-8",
    )

    event = build_delisting_events(root).iloc[0]

    assert event["settlement_type"] == "cash_acquisition"
    assert event["cash_per_share"] == pytest.approx(9.24)
    assert "2023 Jingwei Textile" in event["source"]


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

    status = build_security_status(
        root,
        changes,
        trading_calendar=pd.bdate_range("2022-05-30", "2022-06-30"),
    )

    st = status[(status["symbol"] == "000038") & status["is_st"]].iloc[0]
    terminal = status[(status["symbol"] == "000038") & status["is_delisting_period"]].iloc[0]
    assert st["price_limit_ratio"] == pytest.approx(0.05)
    assert st["history_complete"]
    assert not terminal["eligible_for_buy"]
    assert terminal["price_limit_ratio"] == 0
    assert terminal["price_limit_reason"] == "delisting_first_day_no_price_limit"


def test_research_marks_first_five_registration_ipo_sessions_without_price_limit(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["301999"],
            "name": ["测试股份"],
            "status": ["listed"],
            "source": ["test"],
            "list_date": ["2024-01-02"],
            "delist_date": [None],
            "exchange": ["SZSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}),
        encoding="utf-8",
    )
    changes = pd.DataFrame(
        columns=["变更日期", "证券代码", "证券简称", "变更前简称", "变更后简称"]
    )

    status = build_security_status(
        root,
        changes,
        trading_calendar=pd.bdate_range("2024-01-02", "2024-01-12"),
    )

    no_limit = status[status["price_limit_reason"] == "ipo_no_price_limit"].iloc[0]
    after = status[status["effective_from"] == date(2024, 1, 9)].iloc[0]
    assert no_limit["effective_from"] == date(2024, 1, 2)
    assert no_limit["effective_to"] == date(2024, 1, 8)
    assert no_limit["price_limit_ratio"] == 0
    assert after["price_limit_ratio"] == pytest.approx(0.20)


def test_research_marks_legacy_main_board_ipo_asymmetric_first_day_limits(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["603999"],
            "name": ["测试股份"],
            "status": ["listed"],
            "source": ["test"],
            "list_date": ["2020-01-02"],
            "delist_date": [None],
            "exchange": ["SSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}),
        encoding="utf-8",
    )
    changes = pd.DataFrame(
        columns=["变更日期", "证券代码", "证券简称", "变更前简称", "变更后简称"]
    )

    status = build_security_status(
        root,
        changes,
        trading_calendar=pd.bdate_range("2020-01-02", "2020-01-06"),
    )

    first_day = status.iloc[0]
    assert first_day["effective_from"] == date(2020, 1, 2)
    assert first_day["effective_to"] == date(2020, 1, 2)
    assert first_day["price_limit_up_ratio"] == pytest.approx(0.44)
    assert first_day["price_limit_down_ratio"] == pytest.approx(0.36)
    assert first_day["price_limit_reason"] == "legacy_main_board_ipo_44_up_36_down"


def test_research_does_not_move_an_old_ipo_exception_to_calendar_coverage_start(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["603999"],
            "name": ["测试股份"],
            "status": ["listed"],
            "source": ["test"],
            "list_date": ["2015-01-05"],
            "delist_date": [None],
            "exchange": ["SSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}),
        encoding="utf-8",
    )
    changes = pd.DataFrame(
        columns=["变更日期", "证券代码", "证券简称", "变更前简称", "变更后简称"]
    )

    status = build_security_status(
        root,
        changes,
        trading_calendar=pd.bdate_range("2020-01-02", "2020-01-06"),
    )

    assert not status["price_limit_reason"].eq(
        "legacy_main_board_ipo_44_up_36_down"
    ).any()


def test_historical_flags_override_st_and_suspension_without_losing_rules(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    _write_universe(root)
    changes = pd.DataFrame(
        columns=["变更日期", "证券代码", "证券简称", "变更前简称", "变更后简称"]
    )
    build_security_status(
        root,
        changes,
        trading_calendar=pd.bdate_range("2020-01-02", "2020-01-06"),
    )

    def loader(_: str, __: date, ___: date) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": ["2020-01-02", "2020-01-03", "2020-01-06"],
                "tradestatus": ["1", "0", "1"],
                "isST": ["0", "1", "1"],
            }
        )

    result = sync_historical_security_flags(
        root,
        start_date=date(2020, 1, 2),
        end_date=date(2020, 1, 6),
        loader=loader,
    )

    assert result.failed == 0
    status = pd.read_parquet(root / "security_status/history.parquet")
    suspended = status[
        (status["symbol"] == "000001")
        & (status["effective_from"] == date(2020, 1, 3))
    ].iloc[0]
    assert suspended["is_st"]
    assert not suspended["is_tradable"]
    assert suspended["price_limit_ratio"] == pytest.approx(0.05)
    assert suspended["history_complete"]


def test_historical_flag_overlay_is_idempotent_for_asymmetric_ipo_limits(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    path = root / "metadata/universe/test.csv"
    path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["603999"],
            "name": ["测试股份"],
            "status": ["listed"],
            "source": ["test"],
            "list_date": ["2020-01-02"],
            "delist_date": [None],
            "exchange": ["SSE"],
        }
    ).to_csv(path, index=False)
    (root / "metadata/manifest.json").write_text(
        json.dumps({"universe": {"path": "metadata/universe/test.csv"}}),
        encoding="utf-8",
    )
    flags_path = root / "security_status/baostock_flags.parquet"
    flags_path.parent.mkdir(parents=True)
    pd.DataFrame(
        {
            "symbol": ["603999"],
            "effective_from": ["2020-01-02"],
            "effective_to": ["2020-01-06"],
            "is_st": [False],
            "is_tradable": [True],
        }
    ).to_parquet(flags_path, index=False)
    changes = pd.DataFrame(
        columns=["变更日期", "证券代码", "证券简称", "变更前简称", "变更后简称"]
    )

    first = build_security_status(
        root,
        changes,
        trading_calendar=pd.bdate_range("2020-01-02", "2020-01-06"),
    )
    second = _overlay_security_flags(first, pd.read_parquet(flags_path))

    for status in (first, second):
        ipo = status.iloc[0]
        assert ipo["price_limit_up_ratio"] == pytest.approx(0.44)
        assert ipo["price_limit_down_ratio"] == pytest.approx(0.36)
        assert ipo["price_limit_reason"] == "legacy_main_board_ipo_44_up_36_down"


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


def test_research_normalizes_bulk_rights_issue_history(tmp_path: Path) -> None:
    root = tmp_path / "data"
    source = pd.DataFrame(
        {
            "股票代码": ["600030", "000001"],
            "配股比例": ["10配1.5", "10配3"],
            "配股价": [13.46, 8.0],
            "股权登记日": ["2022-01-18", "2015-01-01"],
            "缴款起始日期": ["2022-01-19", "2015-01-02"],
            "缴款截止日期": ["2022-01-25", "2015-01-08"],
            "上市日": ["2022-02-15", "2015-01-20"],
        }
    )

    rights = sync_rights_events(
        root,
        start_date=date(2020, 1, 1),
        end_date=date(2024, 12, 31),
        loader=lambda: source,
    )

    assert len(rights) == 1
    assert rights.iloc[0]["symbol"] == "600030"
    assert rights.iloc[0]["rights_per_share"] == pytest.approx(0.15)
    actions = load_corporate_actions(root)
    assert actions.iloc[0]["event_type"] == "rights"
    assert actions.iloc[0]["event_date"] == pd.Timestamp("2022-01-18")
    assert actions.iloc[0]["listing_date"] == pd.Timestamp("2022-02-15")


def test_historical_index_sync_writes_monthly_as_of_snapshots_without_lookahead(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    calendar_path = root / "metadata/trading_calendar.parquet"
    calendar_path.parent.mkdir(parents=True)
    pd.DataFrame(
        {"date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-02-01"])}
    ).to_parquet(calendar_path, index=False)

    def loader(code: str, query_date: date) -> pd.DataFrame:
        assert code == "000300"
        member = "sh.600000" if query_date.month == 1 else "sz.000001"
        return pd.DataFrame({"updateDate": [query_date.isoformat()], "code": [member]})

    result = sync_historical_index_membership(
        root,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 2, 29),
        index_codes=["000300"],
        loader=loader,
        now=datetime(2024, 3, 1, tzinfo=UTC),
    )

    assert result.requested_snapshots == 2
    assert result.failed_snapshots == 0
    january = index_members_as_of(root, "000300", date(2024, 1, 31))
    february = index_members_as_of(root, "000300", date(2024, 2, 1))
    assert january["symbol"].tolist() == ["600000"]
    assert february["symbol"].tolist() == ["000001"]
    assert not january["history_complete"].any()
    with pytest.raises(DataDownloadError, match="禁止使用未来成分"):
        index_members_as_of(root, "000300", date(2024, 1, 1))
