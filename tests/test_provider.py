from __future__ import annotations

import json
import sys
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from stock_backtester.data.provider import AkShareProvider
from stock_backtester.exceptions import DataDownloadError


def test_provider_maps_dates_and_none_adjustment(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_history(**kwargs: object) -> pd.DataFrame:
        captured.update(kwargs)
        return pd.DataFrame({"日期": ["2024-01-02"]})

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_zh_a_hist=fake_history),
    )

    result = AkShareProvider().fetch_daily(
        "000001",
        date(2024, 1, 2),
        date(2024, 1, 31),
        "none",
    )

    assert not result.empty
    assert captured == {
        "symbol": "000001",
        "period": "daily",
        "start_date": "20240102",
        "end_date": "20240131",
        "adjust": "",
        "timeout": 15,
    }


def test_provider_rejects_empty_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(
            stock_zh_a_hist=lambda **_: pd.DataFrame(),
            stock_zh_a_daily=lambda **_: pd.DataFrame(),
        ),
    )

    with pytest.raises(DataDownloadError, match="未返回"):
        AkShareProvider(use_tencent_fallback=False).fetch_daily(
            "000001",
            date(2024, 1, 2),
            date(2024, 1, 31),
            "qfq",
        )


def test_provider_falls_back_to_sina_and_normalizes_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_sina(**kwargs: object) -> pd.DataFrame:
        captured.update(kwargs)
        return pd.DataFrame(
            {
                "date": ["2024-01-02"],
                "open": [10.0],
                "high": [10.2],
                "low": [9.9],
                "close": [10.1],
                "volume": [1_000],
                "amount": [10_100.0],
            }
        )

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(
            stock_zh_a_hist=lambda **_: (_ for _ in ()).throw(ConnectionError("down")),
            stock_zh_a_daily=fake_sina,
        ),
    )

    provider = AkShareProvider(use_tencent_fallback=False)
    result = provider.fetch_daily(
        "000001",
        date(2024, 1, 2),
        date(2024, 1, 31),
        "qfq",
    )

    assert provider.interface_name == "stock_zh_a_daily"
    assert result.columns.tolist() == [
        "日期",
        "股票代码",
        "开盘",
        "最高",
        "最低",
        "收盘",
        "成交量",
        "成交额",
    ]
    assert captured == {
        "symbol": "sz000001",
        "start_date": "20240102",
        "end_date": "20240131",
        "adjust": "qfq",
    }


def test_provider_can_disable_unbounded_sina_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_zh_a_hist=lambda **_: pd.DataFrame()),
    )

    with pytest.raises(DataDownloadError, match="东财接口"):
        AkShareProvider(
            use_sina_fallback=False,
            use_tencent_fallback=False,
        ).fetch_daily(
            "000001",
            date(2024, 1, 2),
            date(2024, 1, 31),
            "qfq",
        )


def test_provider_uses_tencent_fallback_for_bse(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_tencent(
        _: AkShareProvider,
        market_symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame:
        captured.update(
            {
                "market_symbol": market_symbol,
                "start_date": start_date,
                "end_date": end_date,
                "adjust": adjust,
            }
        )
        return pd.DataFrame(
            {
                "date": [date(2024, 1, 2)],
                "open": [10.0],
                "high": [10.2],
                "low": [9.9],
                "close": [10.1],
                "volume": [1_000],
                "amount": [10_100.0],
            }
        )

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_zh_a_hist=lambda **_: pd.DataFrame()),
    )
    monkeypatch.setattr(AkShareProvider, "_fetch_tencent_compat", fake_tencent)

    provider = AkShareProvider(use_sina_fallback=False)
    result = provider.fetch_daily(
        "920000",
        date(2024, 1, 2),
        date(2024, 1, 31),
        "qfq",
    )

    assert provider.interface_name == "stock_zh_a_hist_tx_compat_v2"
    assert result["股票代码"].tolist() == ["920000"]
    assert captured == {
        "market_symbol": "bj920000",
        "start_date": date(2024, 1, 2),
        "end_date": date(2024, 1, 31),
        "adjust": "qfq",
    }


def test_provider_uses_tencent_qfq_for_cdr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_tencent(
        _: AkShareProvider,
        market_symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": [date(2024, 1, 2)],
                "open": [10.0],
                "high": [10.2],
                "low": [9.9],
                "close": [10.1],
                "volume": [100_000],
                "amount": [10_100.0],
            }
        )

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_zh_a_hist=lambda **_: pd.DataFrame()),
    )
    monkeypatch.setattr(AkShareProvider, "_fetch_tencent_compat", fake_tencent)

    provider = AkShareProvider(use_sina_fallback=False)
    result = provider.fetch_daily(
        "689009",
        date(2024, 1, 2),
        date(2024, 1, 31),
        "qfq",
    )

    assert provider.interface_name == "stock_zh_a_hist_tx_compat_v2"
    assert result["成交量"].tolist() == [100_000]


def test_provider_uses_tencent_fallback_for_delisted_szse_stock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[str] = []

    def fake_tencent(
        _: AkShareProvider,
        market_symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame:
        captured.append(market_symbol)
        return pd.DataFrame(
            {
                "date": [date(2023, 7, 11)],
                "open": [0.50],
                "high": [0.51],
                "low": [0.48],
                "close": [0.49],
                "volume": [1_000],
                "amount": [500.0],
            }
        )

    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_zh_a_hist=lambda **_: pd.DataFrame()),
    )
    monkeypatch.setattr(AkShareProvider, "_fetch_tencent_compat", fake_tencent)

    provider = AkShareProvider(use_sina_fallback=False)
    result = provider.fetch_daily(
        "000038",
        date(2016, 8, 10),
        date(2023, 7, 12),
        "none",
    )

    assert captured == ["sz000038"]
    assert result["股票代码"].tolist() == ["000038"]


def test_tencent_compat_paginates_backwards_without_overlapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_dates = pd.bdate_range(end="2024-01-31", periods=640)
    second_dates = pd.bdate_range(end=first_dates.min() - pd.Timedelta(days=1), periods=100)
    pages = [first_dates, second_dates]
    captured: list[dict[str, str]] = []

    class FakeResponse:
        def __init__(self, dates: pd.DatetimeIndex) -> None:
            records = [
                [day.date().isoformat(), "10", "10", "10", "10", "100", "x", "1", "2"]
                for day in dates
            ]
            self.text = "x=" + json.dumps({"data": {"sz000001": {"day": records}}})

        def raise_for_status(self) -> None:
            return None

    def fake_get(_: str, *, params: dict[str, str], timeout: float) -> FakeResponse:
        assert timeout == 15
        captured.append(params)
        return FakeResponse(pages[len(captured) - 1])

    import requests

    monkeypatch.setattr(requests, "get", fake_get)
    result = AkShareProvider()._fetch_tencent_compat(
        "sz000001", date(2020, 1, 1), date(2024, 1, 31), "none"
    )

    assert len(captured) == 2
    assert captured[0]["param"].endswith("2024-01-31,640,")
    expected_cursor = (first_dates.min() - pd.Timedelta(days=1)).date().isoformat()
    assert captured[1]["param"].endswith(f"{expected_cursor},640,")
    assert len(result) == 740
    assert not result["date"].duplicated().any()
    assert result.iloc[0]["volume"] == 10_000
