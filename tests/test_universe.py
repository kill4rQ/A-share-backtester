from __future__ import annotations

from datetime import date

import pandas as pd

from stock_backtester.data.universe import _normalize_universe_frame


def test_universe_keeps_a_shares_and_excludes_shanghai_shenzhen_b_shares() -> None:
    raw = pd.DataFrame(
        {
            "公司代码": ["600001", "900901", "000003", "200003"],
            "公司简称": ["沪A", "沪B", "深A", "深B"],
            "A股上市日期": ["2020-01-02"] * 4,
        }
    )

    normalized = _normalize_universe_frame(raw, status="listed", source="test")

    assert normalized["symbol"].tolist() == ["600001", "000003"]
    assert normalized["list_date"].tolist() == [date(2020, 1, 2), date(2020, 1, 2)]
