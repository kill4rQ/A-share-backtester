"""Market-data provider boundary.

Keeping AKShare behind this small interface makes network-free unit tests possible
and makes a future provider comparison much less invasive.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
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
    """Fetch A-share daily bars with bounded Tencent and optional Sina fallbacks."""

    provider_name = "AKShare"

    def __init__(
        self,
        request_timeout: float = 15,
        use_sina_fallback: bool = True,
        use_tencent_fallback: bool = True,
    ) -> None:
        if request_timeout <= 0:
            raise DataDownloadError("下载请求超时必须大于零")
        self.interface_name = "stock_zh_a_hist"
        self.request_timeout = request_timeout
        self.use_sina_fallback = use_sina_fallback
        self.use_tencent_fallback = use_tencent_fallback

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
        except Exception as exc:
            raise DataDownloadError(f"加载 AKShare 失败：{exc}") from exc

        eastmoney_error: Exception | None = None
        try:
            data = ak.stock_zh_a_hist(
                symbol=symbol,
                period="daily",
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
                adjust="" if adjust == "none" else adjust,
                timeout=self.request_timeout,
            )
        except Exception as exc:
            eastmoney_error = exc
        else:
            if isinstance(data, pd.DataFrame) and not data.empty:
                self.interface_name = "stock_zh_a_hist"
                return data
            eastmoney_error = ValueError("未返回数据")

        tencent_error: Exception | None = None
        market_symbol = self._market_symbol(symbol)
        if self.use_tencent_fallback and market_symbol is not None:
            try:
                tencent_data = self._fetch_tencent_compat(
                    market_symbol,
                    start_date,
                    end_date,
                    adjust,
                )
            except Exception as exc:
                tencent_error = exc
            else:
                if isinstance(tencent_data, pd.DataFrame) and not tencent_data.empty:
                    self.interface_name = "stock_zh_a_hist_tx_compat_v2"
                    return self._normalize_alternative(tencent_data, symbol, "腾讯接口")
                tencent_error = ValueError("未返回数据")

        if not self.use_sina_fallback:
            detail = f"下载 {symbol} 日线数据失败；东财接口：{eastmoney_error}"
            if tencent_error is not None:
                detail += f"；腾讯接口：{tencent_error}"
            raise DataDownloadError(detail)

        if symbol.startswith("6"):
            market_symbol = f"sh{symbol}"
        elif symbol.startswith(("0", "3")):
            market_symbol = f"sz{symbol}"
        else:
            raise DataDownloadError(
                f"下载 {symbol} 日线数据失败；东财接口：{eastmoney_error}；"
                f"腾讯接口：{tencent_error}；新浪备用接口只支持沪深 A 股代码"
            )
        try:
            sina_data = ak.stock_zh_a_daily(
                symbol=market_symbol,
                start_date=start_date.strftime("%Y%m%d"),
                end_date=end_date.strftime("%Y%m%d"),
                adjust="" if adjust == "none" else adjust,
            )
        except Exception as exc:
            raise DataDownloadError(
                f"下载 {symbol} 日线数据失败；东财接口：{eastmoney_error}；新浪备用接口：{exc}"
            ) from exc

        if not isinstance(sina_data, pd.DataFrame) or sina_data.empty:
            raise DataDownloadError(
                f"下载 {symbol} 日线数据失败；东财接口：{eastmoney_error}；新浪备用接口：未返回数据"
            )

        self.interface_name = "stock_zh_a_daily"
        return self._normalize_alternative(sina_data, symbol, "新浪备用接口")

    @staticmethod
    def _normalize_alternative(
        data: pd.DataFrame,
        symbol: str,
        interface_label: str,
    ) -> pd.DataFrame:
        required = {"date", "open", "high", "low", "close", "volume", "amount"}
        missing = sorted(required - set(data.columns))
        if missing:
            detail = f"缺少字段 {', '.join(missing)}"
            raise DataDownloadError(f"下载 {symbol} 日线数据失败；{interface_label}：{detail}")

        normalized = data.rename(
            columns={
                "date": "日期",
                "open": "开盘",
                "high": "最高",
                "low": "最低",
                "close": "收盘",
                "volume": "成交量",
                "amount": "成交额",
            }
        ).loc[:, ["日期", "开盘", "最高", "最低", "收盘", "成交量", "成交额"]]
        normalized.insert(1, "股票代码", symbol)
        return normalized

    @staticmethod
    def _market_symbol(symbol: str) -> str | None:
        if symbol.startswith("6"):
            return f"sh{symbol}"
        if symbol.startswith(("0", "3")):
            return f"sz{symbol}"
        if symbol.startswith(("4", "8", "9")):
            return f"bj{symbol}"
        return None

    def _fetch_tencent_compat(
        self,
        market_symbol: str,
        start_date: date,
        end_date: date,
        adjust: str,
    ) -> pd.DataFrame:
        """Read Tencent's 640-row pages backwards without overlapping requests."""

        import requests

        adjust_value = "" if adjust == "none" else adjust
        frames: list[pd.DataFrame] = []
        url = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
        cursor = end_date
        for page in range(20):
            params = {
                "_var": f"kline_day{adjust_value}{page}",
                "param": (
                    f"{market_symbol},day,{start_date.isoformat()},"
                    f"{cursor.isoformat()},640,{adjust_value}"
                ),
                "r": "0.8205512681390605",
            }
            response = requests.get(url, params=params, timeout=self.request_timeout)
            response.raise_for_status()
            payload = json.loads(response.text.split("=", maxsplit=1)[1])
            market_data = payload.get("data", {}).get(market_symbol, {})
            records = market_data.get(f"{adjust_value}day") or market_data.get("day") or []
            if not records:
                break
            year_data = pd.DataFrame(records)
            if year_data.shape[1] < 9:
                raise DataDownloadError("腾讯返回的日线字段数量不足")
            year_data = year_data.iloc[:, [0, 1, 2, 3, 4, 5, 7, 8]].copy()
            year_data.columns = [
                "date",
                "open",
                "close",
                "high",
                "low",
                "volume",
                "turnover",
                "amount",
            ]
            frames.append(year_data)
            page_dates = pd.to_datetime(year_data["date"], errors="coerce").dropna()
            if page_dates.empty:
                raise DataDownloadError("腾讯返回的日线日期无效")
            earliest = page_dates.min().date()
            if earliest <= start_date or len(year_data) < 640:
                break
            next_cursor = earliest - timedelta(days=1)
            if next_cursor >= cursor:
                raise DataDownloadError("腾讯日线分页日期没有向前推进")
            cursor = next_cursor
        else:
            raise DataDownloadError("腾讯日线超过 20 页，拒绝返回可能不完整的数据")

        if not frames:
            return pd.DataFrame()
        data = pd.concat(frames, ignore_index=True)
        data["date"] = pd.to_datetime(data["date"], errors="coerce")
        for column in ("open", "high", "low", "close", "volume", "amount"):
            data[column] = pd.to_numeric(data[column], errors="coerce")
        # Tencent reports Shanghai STAR/CDR volume in shares and the other stock
        # boards in lots. This provider receives stock symbols only, so sz000xxx
        # is a Shenzhen main-board stock rather than an index and must be x100.
        if not market_symbol.startswith(("sh688", "sh689")):
            data["volume"] = data["volume"] * 100
        data["amount"] = data["amount"] * 10_000
        data = data[(data["date"].dt.date >= start_date) & (data["date"].dt.date <= end_date)]
        return data.drop_duplicates("date").sort_values("date").reset_index(drop=True)
