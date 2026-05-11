"""
百度财经数据采集器 (AKShare)

合并 4 个百度财经 API:
- ak.news_economic_baidu     — 经济数据日历 (CPI/PMI/非农等)
- ak.news_report_time_baidu  — 财报发布日程
- ak.news_trade_notify_dividend_baidu — 分红派息
- ak.news_trade_notify_suspend_baidu  — 停复牌
"""

import logging
from typing import Any, Dict, List, Optional
from datetime import datetime

from .akshare_base import AsyncAkshareSource
from collectors.types import NewsItem, NewsSource, NewsCategory, SourcePriority
from config import load_config


def _get_baidu_finance_config() -> Dict[str, Any]:
    """获取百度财经采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("baidu_finance", {})


class BaiduFinanceSource(AsyncAkshareSource):
    """
    百度财经数据采集器

    数据源: https://finance.baidu.com/calendar
    每日约 200 条数据 (经济数据 + 财报 + 停复牌 + 分红)
    """

    name = NewsSource.BAIDU_FINANCE
    display_name = "百度财经"
    default_category = NewsCategory.ECONOMIC_DATA
    priority = SourcePriority.P4_GENERAL_MEDIA

    @property
    def per_day_limit(self) -> int:
        """单日采集上限"""
        cfg = _get_baidu_finance_config()
        return cfg.get("per_day_limit", 1000)

    @property
    def day_delay(self) -> float:
        """日期间隔(秒)"""
        cfg = _get_baidu_finance_config()
        return cfg.get("day_delay", 1.5)

    async def _fetch_one_day(self, date_str: str) -> List[NewsItem]:
        """采集单日全部百度财经数据"""
        items = []

        # 1. 经济数据日历
        items.extend(await self._fetch_economic(date_str))

        # 2. 财报发布日程
        items.extend(await self._fetch_report_time(date_str))

        # 3. 停复牌
        items.extend(await self._fetch_suspend(date_str))

        # 4. 分红派息
        items.extend(await self._fetch_dividend(date_str))

        return items

    async def _fetch_economic(self, date_str: str) -> List[NewsItem]:
        """经济数据日历 (CPI/PMI/非农/利率决议等)"""
        items = []
        try:
            # AKShare — 百度财经经济数据日历 (百度财经数据源，返回 CPI/PMI/非农/利率决议等经济指标的公布值、预期值、前值)
            ak = self._ak()
            df = await self._akcall(ak.news_economic_baidu, date=date_str)
            if df is None or df.empty:
                return items

            for _, row in df.iterrows():
                region = str(row.get("地区", "")).strip()
                event = str(row.get("事件", "")).strip()
                if not event:
                    continue

                published = str(row.get("公布", "")).strip()
                expected = str(row.get("预期", "")).strip()
                previous = str(row.get("前值", "")).strip()
                importance = str(row.get("重要性", "")).strip()
                time_str = str(row.get("时间", "")).strip()

                publish_time = self._parse_date(date_str)

                title = f"[{region}] {event}"
                content_parts = [f"地区: {region}", f"事件: {event}"]
                if published and published != "nan":
                    content_parts.append(f"公布值: {published}")
                if expected and expected != "nan":
                    content_parts.append(f"预期值: {expected}")
                if previous and previous != "nan":
                    content_parts.append(f"前值: {previous}")

                news_item = self.create_news_item(
                    title=title,
                    content="; ".join(content_parts),
                    url="",
                    publish_time=publish_time,
                    category=NewsCategory.ECONOMIC_DATA,
                    source_id=f"baidu_econ_{date_str}_{hash(title) % 100000}",
                    tags=["经济数据", region],
                    extra={
                        "region": region,
                        "event": event,
                        "published": published,
                        "expected": expected,
                        "previous": previous,
                        "importance": importance,
                        "time": time_str,
                    },
                )
                items.append(news_item)

        except Exception as e:
            self.logger.error(f"百度经济数据 {date_str} 失败: {e}")

        return items

    async def _fetch_report_time(self, date_str: str) -> List[NewsItem]:
        """财报发布日程"""
        items = []
        try:
            # AKShare — 百度财经财报发布日程 (百度财经数据源，返回当日发布财报的上市公司列表及财报类型)
            ak = self._ak()
            df = await self._akcall(ak.news_report_time_baidu, date=date_str)
            if df is None or df.empty:
                return items

            for _, row in df.iterrows():
                code = str(row.get("股票代码", "")).strip()
                name = str(row.get("股票简称", "")).strip()
                report_type = str(row.get("财报类型", "")).strip()
                exchange = str(row.get("交易所", "")).strip()

                if not name:
                    continue

                title = f"{name}({code}) {report_type}"
                ts_code = self._convert_code(code, exchange)

                publish_time = self._parse_date(date_str)

                news_item = self.create_news_item(
                    title=title,
                    content=f"{name}({code}) 将发布 {report_type}",
                    url="",
                    publish_time=publish_time,
                    category=NewsCategory.TRADE_NOTIFY,
                    source_id=f"baidu_report_{code}_{date_str}",
                    ts_codes=[ts_code] if ts_code else [],
                    tags=["财报日程"],
                    extra={
                        "stock_code": code,
                        "stock_name": name,
                        "report_type": report_type,
                        "exchange": exchange,
                    },
                )
                items.append(news_item)

        except Exception as e:
            self.logger.error(f"百度财报日程 {date_str} 失败: {e}")

        return items

    async def _fetch_suspend(self, date_str: str) -> List[NewsItem]:
        """停复牌通知"""
        items = []
        try:
            # AKShare — 百度财经停复牌通知 (百度财经数据源，返回当日停牌股票及停牌原因)
            ak = self._ak()
            df = await self._akcall(ak.news_trade_notify_suspend_baidu, date=date_str)
            if df is None or df.empty:
                return items

            for _, row in df.iterrows():
                code = str(row.get("股票代码", "")).strip()
                name = str(row.get("股票简称", "")).strip()
                reason = str(row.get("停牌事项说明", "")).strip()
                exchange = str(row.get("交易所代码", "")).strip()

                if not name:
                    continue

                title = f"{name}({code}) 停牌"
                ts_code = self._convert_code(code, exchange)

                publish_time = self._parse_date(date_str)

                news_item = self.create_news_item(
                    title=title,
                    content=reason,
                    url="",
                    publish_time=publish_time,
                    category=NewsCategory.TRADE_NOTIFY,
                    source_id=f"baidu_suspend_{code}_{date_str}",
                    ts_codes=[ts_code] if ts_code else [],
                    tags=["停复牌"],
                    extra={
                        "stock_code": code,
                        "stock_name": name,
                        "reason": reason,
                    },
                )
                items.append(news_item)

        except Exception as e:
            self.logger.error(f"百度停复牌 {date_str} 失败: {e}")

        return items

    async def _fetch_dividend(self, date_str: str) -> List[NewsItem]:
        """分红派息通知"""
        items = []
        try:
            # AKShare — 百度财经分红派息通知 (百度财经数据源，返回当日分红派息股票及除权日、分红金额)
            ak = self._ak()
            df = await self._akcall(ak.news_trade_notify_dividend_baidu, date=date_str)
            if df is None or df.empty:
                return items

            for _, row in df.iterrows():
                code = str(row.get("股票代码", "")).strip()
                exchange = str(row.get("交易所", "")).strip()
                dividend = str(row.get("分红", "")).strip()
                ex_date = str(row.get("除权日", "")).strip()

                name_col = "股票简称" if "股票简称" in df.columns else "名称"
                name = str(row.get(name_col, "")).strip()

                if not code:
                    continue

                title = f"{name}({code}) 分红 {dividend}"
                ts_code = self._convert_code(code, exchange)

                publish_time = self._parse_date(ex_date) or self._parse_date(date_str)

                news_item = self.create_news_item(
                    title=title,
                    content=f"{name} 除权日 {ex_date}, 分红 {dividend}",
                    url="",
                    publish_time=publish_time,
                    category=NewsCategory.TRADE_NOTIFY,
                    source_id=f"baidu_div_{code}_{date_str}",
                    ts_codes=[ts_code] if ts_code else [],
                    tags=["分红派息"],
                    extra={
                        "stock_code": code,
                        "stock_name": name,
                        "dividend": dividend,
                        "ex_date": ex_date,
                    },
                )
                items.append(news_item)

        except Exception as e:
            self.logger.error(f"百度分红派息 {date_str} 失败: {e}")

        return items

    def _convert_code(self, code: str, exchange: str = "") -> str:
        if not code:
            return ""
        code = code.strip()
        exchange = exchange.strip().upper()
        if exchange == "SH" or code.startswith("6"):
            return f"{code}.SH"
        elif exchange == "SZ" or code.startswith(("0", "3")):
            return f"{code}.SZ"
        elif exchange == "BJ" or code.startswith(("8", "4")):
            return f"{code}.BJ"
        elif exchange == "HK":
            return f"{code}.HK"
        return code
