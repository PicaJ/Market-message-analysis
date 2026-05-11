"""
巨潮资讯采集器 (直连 API)

直接调用 cninfo.com REST API 获取公告，无需 akshare。
支持按日期范围查询，分块并行获取。

数据完整性保证:
- 重试耗尽直接终止程序，不返回残缺数据
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime, timedelta

from .base import BaseSource
from collectors.types import (
    NewsItem,
    NewsSource,
    NewsCategory,
    SourcePriority,
)
from config import load_config


def _get_cninfo_config() -> Dict[str, Any]:
    """获取巨潮资讯采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("cninfo", {})


class DataFetchError(SystemExit):
    """数据获取失败，程序应终止"""
    pass


class CninfoSource(BaseSource):
    """
    巨潮资讯公告采集器

    API: POST http://www.cninfo.com.cn/new/hisAnnouncement/query
    """

    name = NewsSource.CNINFO
    display_name = "巨潮资讯"
    default_category = NewsCategory.COMPANY_ANNOUNCE
    priority = SourcePriority.P2_REGULATOR

    @property
    def API_URL(self) -> str:
        """API URL"""
        cfg = _get_cninfo_config()
        # 巨潮资讯 — 历史公告查询接口 (Cninfo REST API，POST 请求，支持日期范围和分页查询上市公司公告)
        return cfg.get("api_url", "http://www.cninfo.com.cn/new/hisAnnouncement/query")

    @property
    def DETAIL_URL(self) -> str:
        """详情页 URL"""
        cfg = _get_cninfo_config()
        # 巨潮资讯 — 公告详情页 (Cninfo 官网页面，按公告 ID 和机构 ID 查看公告详情)
        return cfg.get("detail_url", "http://www.cninfo.com.cn/new/disclosure/detail")

    @property
    def _chunk_days(self) -> int:
        """历史采集分块天数"""
        cfg = _get_cninfo_config()
        return cfg.get("chunk_days", 3)

    @property
    def _max_concurrent_chunks(self) -> int:
        """并行块数"""
        cfg = _get_cninfo_config()
        return cfg.get("concurrent_chunks", 3)

    @property
    def _page_size(self) -> int:
        """每页条数"""
        cfg = _get_cninfo_config()
        return cfg.get("page_size", 50)

    @property
    def _max_retries(self) -> int:
        """最大重试次数"""
        cfg = _get_cninfo_config()
        return cfg.get("max_retries", 3)

    @property
    def _retry_backoff_multiplier(self) -> int:
        """重试退避乘数"""
        cfg = _get_cninfo_config()
        return cfg.get("retry_backoff_multiplier", 5)

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """实时模式: 采集今天和昨天的公告"""
        today = datetime.now().strftime("%Y-%m-%d")
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        items = await self._fetch_date_range(yesterday, today, limit, trace_id)

        if since:
            items = [i for i in items if i.publish_time and i.publish_time > since]

        self.logger.info(f"[{trace_id}] Cninfo fetched {len(items)} items")
        return items

    async def fetch_history(
        self,
        start_date: str,
        end_date: str,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """历史模式: 分块并行查询"""
        start = datetime.strptime(start_date, "%Y%m%d")
        end = datetime.strptime(end_date, "%Y%m%d")
        total_days = (end - start).days + 1

        # 切分所有块
        chunks: List[Tuple[str, str]] = []
        current = start
        while current <= end:
            chunk_end = min(current + timedelta(days=self._chunk_days - 1), end)
            chunks.append((
                current.strftime("%Y-%m-%d"),
                chunk_end.strftime("%Y-%m-%d"),
            ))
            current = chunk_end + timedelta(days=1)

        total_chunks = len(chunks)
        self.logger.info(
            f"[{trace_id}] {self.display_name} 共 {total_chunks} 块, "
            f"并行度 {self._max_concurrent_chunks}"
        )

        sem = asyncio.Semaphore(self._max_concurrent_chunks)

        async def _process_chunk(idx: int, cs: str, ce: str) -> List[NewsItem]:
            async with sem:
                self.logger.info(
                    f"[{trace_id}] {self.display_name} 采集 {cs}~{ce} ({idx+1}/{total_chunks})"
                )
                items = await self._fetch_date_range(cs, ce, 10000, trace_id)
                self.logger.info(
                    f"[{trace_id}] {self.display_name} {cs}~{ce}: {len(items)} 条"
                )
                return items

        tasks = [_process_chunk(i, cs, ce) for i, (cs, ce) in enumerate(chunks)]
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
        page = 1
        page_size = self._page_size
        max_retries = self._max_retries

        while True:
            payload = {
                "pageNum": str(page),
                "pageSize": str(page_size),
                "column": "szse",
                "tabName": "fulltext",
                "plate": "",
                "stock": "",
                "searchkey": "",
                "secid": "",
                "category": "",
                "trade": "",
                "seDate": f"{start_date}~{end_date}",
                "sortName": "",
                "sortType": "",
                "isHLtitle": "true",
            }
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": "http://www.cninfo.com.cn/new/disclosure",
            }

            data = None
            last_error = None
            for attempt in range(max_retries):
                try:
                    resp = await self.client.post(
                        self.API_URL, data=payload, headers=headers,
                    )
                    # 404 = 无数据, 不重试
                    if resp.status_code == 404:
                        return items
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except Exception as e:
                    last_error = e
                    if attempt < max_retries - 1:
                        wait = (attempt + 1) * self._retry_backoff_multiplier
                        self.logger.warning(
                            f"[{trace_id}] Cninfo {start_date}~{end_date} "
                            f"page {page} 失败, "
                            f"{wait}s 后重试 ({attempt+1}/{max_retries}): {e}"
                        )
                        await asyncio.sleep(wait)

            if data is None:
                msg = (
                    f"[数据异常] {self.display_name} "
                    f"{start_date}~{end_date} page {page} "
                    f"重试 {max_retries} 次均失败: {last_error}"
                )
                self.logger.error(msg)
                raise DataFetchError(msg)

            announcements = data.get("announcements") or []
            if not announcements:
                break

            for ann in announcements:
                if not isinstance(ann, dict):
                    continue

                code = str(ann.get("secCode", "")).strip()
                name = str(ann.get("secName", "")).strip()
                title = str(ann.get("announcementTitle", "")).strip()
                ann_time = ann.get("announcementTime", 0)

                if not title:
                    continue

                publish_time = None
                if ann_time:
                    try:
                        ts = int(ann_time)
                        if ts > 1_000_000_000_000:
                            ts = ts // 1000
                        publish_time = datetime.fromtimestamp(ts)
                    except (ValueError, TypeError, OSError):
                        pass

                url = ""
                ann_id = ann.get("announcementId", "")
                org_id = ann.get("orgId", "")
                if ann_id:
                    url = (
                        f"{self.DETAIL_URL}"
                        f"?stockCode={code}"
                        f"&announcementId={ann_id}"
                        f"&orgId={org_id}"
                    )
                else:
                    adjunct_url = str(ann.get("adjunctUrl", "")).strip()
                    if adjunct_url:
                        # 巨潮资讯 — 静态公告文件 (Cninfo CDN，PDF/附件直链)
                        url = f"http://static.cninfo.com.cn{adjunct_url}"

                ts_code = self._convert_code(code) if code else ""

                news_item = self.create_news_item(
                    title=title,
                    content=f"{name}({code}) - {title}",
                    url=url,
                    publish_time=publish_time,
                    category=NewsCategory.COMPANY_ANNOUNCE,
                    source_id=f"cninfo_{code}_{ann_id}",
                    ts_codes=[ts_code] if ts_code else [],
                    tags=["公告", "巨潮资讯"],
                    extra={"stock_code": code, "stock_name": name},
                )
                items.append(news_item)

            total_ann = data.get("totalAnnouncement", 0)
            if page * page_size >= total_ann:
                break

            page += 1
            await asyncio.sleep(0.1)

        return items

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
