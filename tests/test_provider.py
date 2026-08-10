from __future__ import annotations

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
    }


def test_provider_rejects_empty_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        sys.modules,
        "akshare",
        SimpleNamespace(stock_zh_a_hist=lambda **_: pd.DataFrame()),
    )

    with pytest.raises(DataDownloadError, match="未返回"):
        AkShareProvider().fetch_daily(
            "000001",
            date(2024, 1, 2),
            date(2024, 1, 31),
            "qfq",
        )
