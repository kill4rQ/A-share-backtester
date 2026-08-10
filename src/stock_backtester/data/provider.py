"""Market-data provider boundary.

Keeping AKShare behind this small interface makes network-free unit tests possible
and makes a future provider comparison much less invasive.
"""

from __future__ import annotations

from datetime import date
from importlib.metadata import PackageNotFoundError, version
from typing import Protocol

import pandas as pd

from stock_backtester.exceptions import DataDownloadError


class DailyDataProvider(Protocol):
    provider_name: str
    provider_version: str
    interface_name: str

    def fetch_daily(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame: ...


class AkShareProvider:
    """Fetch A-share daily bars from AKShare's Eastmoney interface."""

    provider_name = "AKShare"
    interface_name = "stock_zh_a_hist"

    @property
    def provider_version(self) -> str:
        try:
            return version("akshare")
        except PackageNotFoundError:
            return "unknown"

    def fetch_daily(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame:
        try:
            import akshare as ak

            data = ak.stock_zh_a_hist(
                symbol=symbol,
                period="daily",
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
                adjust="" if adjust == "none" else adjust,
            )
        except Exception as exc:
            raise DataDownloadError(f"下载 {symbol} 日线数据失败：{exc}") from exc

        if not isinstance(data, pd.DataFrame) or data.empty:
            raise DataDownloadError(f"AKShare 未返回 {symbol} 在指定日期范围内的数据")
        return data
