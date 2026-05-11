"""
东方财富公告大全采集器 (直连 API)

直接调用 eastmoney REST API 获取全市场公告，无需 akshare。
按日并行查询。

数据完整性保证:
- 重试耗尽直接终止程序，不返回残缺数据
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta

from .base import BaseSource
from .cninfo import DataFetchError
from collectors.types import NewsItem, NewsSource, NewsCategory, SourcePriority
from config import load_config


def _get_eastmoney_notice_config() -> Dict[str, Any]:
    """获取东方财富公告采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("eastmoney_notice", {})


class NoticeReportSource(BaseSource):
    """
    东方财富公告大全采集器

    API: GET https://np-anotice-stock.eastmoney.com/api/security/ann
    """

    name = NewsSource.EASTMONEY_NOTICE
    display_name = "东方财富公告大全"
    default_category = NewsCategory.COMPANY_ANNOUNCE
    priority = SourcePriority.P3_PRO_MEDIA

    @property
    def API_URL(self) -> str:
        """API URL"""
        cfg = _get_eastmoney_notice_config()
        # 东方财富 — 全市场公告查询接口 (EastMoney Notice API，GET 请求，支持日期范围和分页查询上市公司公告)
        return cfg.get("api_url", "https://np-anotice-stock.eastmoney.com/api/security/ann")

    @property
    def DETAIL_URL(self) -> str:
        """详情页 URL"""
        cfg = _get_eastmoney_notice_config()
        # 东方财富 — 公告详情页 (EastMoney Data 页面，按股票代码和公告编号查看详情)
        return cfg.get("detail_url", "https://data.eastmoney.com/notices/detail")

    @property
    def _max_concurrent_days(self) -> int:
        """并行天数"""
        cfg = _get_eastmoney_notice_config()
        return cfg.get("concurrent_days", 3)

    @property
    def _page_size(self) -> int:
        """每页条数"""
        cfg = _get_eastmoney_notice_config()
        return cfg.get("page_size", 100)

    @property
    def _max_retries(self) -> int:
        """最大重试次数"""
        cfg = _get_eastmoney_notice_config()
        return cfg.get("max_retries", 3)

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        end_date = datetime.now().strftime("%Y-%m-%d")
        start_date = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
        items = await self._fetch_date_range(start_date, end_date, limit, trace_id)

        if since:
            items = [i for i in items if i.publish_time and i.publish_time > since]

        self.logger.info(f"[{trace_id}] EM Notice fetched {len(items)} items")
        return items

    async def fetch_history(
        self,
        start_date: str,
        end_date: str,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """历史模式: 按日并行查询"""
        start = datetime.strptime(start_date, "%Y%m%d")
        end = datetime.strptime(end_date, "%Y%m%d")
        total_days = (end - start).days + 1

        days = []
        current = start
        while current <= end:
            days.append(current.strftime("%Y-%m-%d"))
            current += timedelta(days=1)

        self.logger.info(
            f"[{trace_id}] {self.display_name} 共 {total_days} 天, "
            f"并行度 {self._max_concurrent_days}"
        )

        sem = asyncio.Semaphore(self._max_concurrent_days)

        async def _process_day(idx: int, date_str: str) -> List[NewsItem]:
            async with sem:
                self.logger.info(
                    f"[{trace_id}] {self.display_name} {date_str} ({idx+1}/{total_days})"
                )
                items = await self._fetch_date_range(date_str, date_str, 10000, trace_id)
                self.logger.info(
                    f"[{trace_id}] {self.display_name} {date_str}: {len(items)} 条"
                )
                return items

        tasks = [_process_day(i, d) for i, d in enumerate(days)]
        results = await asyncio.gather(*tasks)

        all_items: List[NewsItem] = []
        for items in results:
            all_items.extend(items)

        self.logger.info(
            f"[{trace_id}] {self.display_name} 历史采集完成: "
            f"{start_date}~{end_date}, 共 {len(all_items)} 条"
        )
        return all_items

    async def _fetch_date_range(
        self,
        start_date: str,
        end_date: str,
        limit: int,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """查询日期范围内的公告 (自动分页，带重试)"""
        items = []
        page_index = 1
        page_size = self._page_size
        max_retries = self._max_retries

        while True:
            params = {
                "sr": "-1",
                "page_size": str(page_size),
                "page_index": str(page_index),
                "ann_type": "A",
                "client_source": "web",
                "f_node": "0",
                "s_node": "0",
                "begin_time": start_date,
                "end_time": end_date,
            }
            headers = {"Referer": "https://data.eastmoney.com/"}

            data = None
            last_error = None
            for attempt in range(max_retries):
                try:
                    resp = await self.fetch_page(self.API_URL, params=params, headers=headers)
                    if resp is None:
                        # 404/4xx 由 fetch_page 返回 None, 不视为服务器错误
                        return items
                    data = resp.json()
                    break
                except Exception as e:
                    last_error = e
                    if attempt < max_retries - 1:
                        wait = (attempt + 1) * 5
                        self.logger.warning(
                            f"[{trace_id}] EM Notice {start_date} page {page_index} "
                            f"失败, {wait}s 后重试 ({attempt+1}/{max_retries}): {e}"
                        )
                        await asyncio.sleep(wait)

            if data is None:
                msg = (
                    f"[数据异常] {self.display_name} "
                    f"{start_date}~{end_date} page {page_index} "
                    f"重试 {max_retries} 次均失败: {last_error}"
                )
                self.logger.error(msg)
                raise DataFetchError(msg)

            if not isinstance(data, dict):
                break

            data_inner = data.get("data")
            if not data_inner or not isinstance(data_inner, dict):
                break

            notice_list = data_inner.get("list") or []
            if not notice_list:
                break

            for notice in notice_list:
                if not isinstance(notice, dict):
                    continue

                title = str(notice.get("title", "")).strip()
                if not title:
                    continue

                art_code = str(notice.get("art_code", "")).strip()
                notice_date = str(notice.get("notice_date", "")).strip()

                publish_time = None
                if notice_date:
                    publish_time = self._parse_datetime(notice_date)

                codes_list = notice.get("codes") or []
                code = ""
                name = ""
                ts_code = ""
                if codes_list and isinstance(codes_list, list):
                    first = codes_list[0] if isinstance(codes_list[0], dict) else {}
                    code = str(first.get("stock_code", "")).strip()
                    name = str(first.get("short_name", "")).strip()
                    ts_code = self._convert_code(code) if code else ""

                columns = notice.get("columns") or []
                notice_type = ""
                if columns and isinstance(columns, list):
                    first_col = columns[0] if isinstance(columns[0], dict) else {}
                    notice_type = str(first_col.get("column_name", "")).strip()

                detail_url = ""
                if art_code and code:
                    detail_url = f"{self.DETAIL_URL}/{code}/{art_code}.html"

                tags = ["公告"]
                if notice_type:
                    tags.append(notice_type)

                news_item = self.create_news_item(
                    title=title,
                    content=f"{name}({code}) [{notice_type}] {title}",
                    url=detail_url,
                    publish_time=publish_time,
                    category=NewsCategory.COMPANY_ANNOUNCE,
                    source_id=f"em_notice_{code}_{art_code}",
                    ts_codes=[ts_code] if ts_code else [],
                    tags=tags,
                    extra={
                        "stock_code": code,
                        "stock_name": name,
                        "notice_type": notice_type,
                        "art_code": art_code,
                    },
                )
                items.append(news_item)

            total_hits = data_inner.get("total_hits", 0)
            if page_index * page_size >= total_hits:
                break

            page_index += 1
            await asyncio.sleep(0.1)

        return items

    def _parse_datetime(self, dt_str: str) -> Optional[datetime]:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y%m%d"):
            try:
                return datetime.strptime(str(dt_str).strip(), fmt)
            except ValueError:
                continue
        return None

    @staticmethod
    def _convert_code(code: str) -> str:
        if not code:
            return ""
        code = code.strip()
        if code.startswith("6"):
            return f"{code}.SH"
        elif code.startswith("0") or code.startswith("3"):
            return f"{code}.SZ"
        elif code.startswith("8") or code.startswith("4"):
            return f"{code}.BJ"
        return code
