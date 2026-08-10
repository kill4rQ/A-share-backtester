from __future__ import annotations

import pandas as pd
import pytest


@pytest.fixture
def raw_daily_data() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "日期": ["2024-01-03", "2024-01-02"],
            "股票代码": ["000001", "000001"],
            "开盘": [10.2, 10.0],
            "收盘": [10.3, 10.1],
            "最高": [10.5, 10.2],
            "最低": [10.1, 9.9],
            "成交量": [1200, 1000],
            "成交额": [12400.0, 10100.0],
            "振幅": [4.0, 3.0],
            "涨跌幅": [1.9, 1.0],
            "涨跌额": [0.2, 0.1],
            "换手率": [0.8, 0.7],
        }
    )
