from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from stock_backtester.data.migrations import (
    NEW_TENCENT_INTERFACE,
    repair_tencent_sz000_volume_units,
)


def test_repair_tencent_sz000_volume_units_is_evidence_checked_and_idempotent(
    tmp_path: Path,
) -> None:
    root = tmp_path / "data"
    frames = {
        "none": root / "raw/daily_unadjusted/provider=akshare/000001.csv",
        "qfq": root / "raw/provider=akshare/adjust=qfq/000001.csv",
    }
    for adjust, raw_path in frames.items():
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(
            {
                "日期": ["2024-01-02"],
                "股票代码": ["000001"],
                "开盘": [10.0 if adjust == "none" else 5.0],
                "最高": [10.0 if adjust == "none" else 5.0],
                "最低": [10.0 if adjust == "none" else 5.0],
                "收盘": [10.0 if adjust == "none" else 5.0],
                "成交量": [100],
                "成交额": [100_000],
            }
        ).to_csv(raw_path, index=False)
        coverage = root / f"metadata/coverage/adjust={adjust}/000001.json"
        coverage.parent.mkdir(parents=True, exist_ok=True)
        coverage.write_text(
            json.dumps({"provider": {"interface": "stock_zh_a_hist_tx_compat"}}),
            encoding="utf-8",
        )

    result = repair_tencent_sz000_volume_units(root, now=datetime(2024, 2, 1, tzinfo=UTC))

    assert result.scanned == 2
    assert result.repaired == 2
    assert pd.read_csv(frames["none"]).iloc[0]["成交量"] == 10_000
    assert pd.read_csv(frames["qfq"]).iloc[0]["成交量"] == 10_000
    for adjust in frames:
        coverage = json.loads((root / f"metadata/coverage/adjust={adjust}/000001.json").read_text())
        assert coverage["provider"]["interface"] == NEW_TENCENT_INTERFACE
    assert result.report_path.is_file()

    repeated = repair_tencent_sz000_volume_units(root, now=datetime(2024, 2, 2, tzinfo=UTC))
    assert repeated.scanned == 0
    assert pd.read_csv(frames["none"]).iloc[0]["成交量"] == 10_000
