"""
新浪财经采集器

适配自 ContestTrade 的 sina_news_crawl.py，统一为 BaseSource 接口。
采集内容: 滚动新闻 (多页爬取)
"""

import re
import json
import asyncio

import logging
from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory
from config import load_config


def _get_sina_config() -> Dict[str, Any]:
    """获取新浪财经采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("sina", {})


class SinaSource(BaseSource):
    """
    新浪财经采集器

    API: http://feed.mix.sina.com.cn/api/roll/get
    支持多页爬取，每页50条。
    """

    name = NewsSource.SINA
    display_name = "新浪财经"
    default_category = NewsCategory.FINANCE_FLASH

    @property
    def request_delay(self) -> float:
        """请求间隔"""
        cfg = _get_sina_config()
        return cfg.get("request_delay", 0.3)

    @property
    def BASE_URL(self) -> str:
        """API URL"""
        cfg = _get_sina_config()
        # 新浪财经 — 滚动新闻接口 (Sina Feed API，返回按页码分页的滚动新闻，每页50条)
        return cfg.get("api_url", "https://feed.mix.sina.com.cn/api/roll/get")

    @property
    def _max_pages(self) -> int:
        """最大翻页数"""
        cfg = _get_sina_config()
        return cfg.get("max_pages", 10)

    @property
    def _concurrent_pages(self) -> int:
        """并发页数限制"""
        cfg = _get_sina_config()
        return cfg.get("concurrent_pages", 3)

    @property
    def _page_size(self) -> int:
        """每页条数"""
        cfg = _get_sina_config()
        return cfg.get("page_size", 50)

    @property
    def _api_params(self) -> Dict[str, Any]:
        """API 参数"""
        cfg = _get_sina_config()
        return cfg.get("api_params", {"pageid": 384, "lid": 2519, "num": 50})

    def __init__(self, max_pages: int = 10):
        super().__init__()
        # 允许通过构造函数参数覆盖配置
        self._max_pages_override = max_pages

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        # 动态调整页数: since 越早，翻页越多
        effective_pages = self._max_pages_override if hasattr(self, '_max_pages_override') else self._max_pages
        if since:
            hours_needed = (datetime.now() - since).total_seconds() / 3600
            effective_pages = max(effective_pages, min(int(hours_needed / 2) + 5, 30))

        # 并发分页抓取 (最多并发页数限制)
        page_sem = asyncio.Semaphore(self._concurrent_pages)

        async def _bounded_fetch(page):
            async with page_sem:            #获取sem信号量
                return await self._fetch_page(page, trace_id)

        tasks = [_bounded_fetch(p) for p in range(1, effective_pages + 1)]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        items = []
        for result in results:
            if isinstance(result, Exception):
                self.logger.error(f"[{trace_id}] Sina page error: {result}")
                continue
            items.extend(result)

        # 截断警告: 并发抓取了最大页数，可能还有更多数据
        if effective_pages >= self._max_pages and len(items) >= self._page_size:
            self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={effective_pages} 上限，可能存在未获取的消息")

        if since:
            items = [i for i in items if not i.publish_time or i.publish_time > since]

        seen = set()
        unique = []
        for item in items:
            key = item.source_id or item.content_hash
            if key not in seen:
                seen.add(key)
                unique.append(item)

        self.logger.info(f"[{trace_id}] Sina fetched {len(unique)} items")
        return unique

    async def _fetch_page(self, page: int, trace_id: Optional[str] = None) -> List[NewsItem]:
        api_params = self._api_params
        params = {
            "pageid": api_params.get("pageid", 384),
            "lid": api_params.get("lid", 2519),
            "k": api_params.get("k", ""),
            "num": api_params.get("num", 50),
            "page": page,
        }
        headers = {
            "Referer": "https://news.sina.com.cn/roll/",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }

        items = []
        try:
            resp = await self.fetch_page(self.BASE_URL, params=params, headers=headers)
            if not resp:
                return items

            text = resp.text
            if not text or len(text) < 20:
                self.logger.debug(f"[{trace_id}] Sina page {page}: empty response")
                return items

            m = re.search(r'^\s*[\w$]+\((.*)\)\s*;?\s*$', text.strip(), re.S)
            json_text = m.group(1) if m else text.strip()
            data = json.loads(json_text)

            result = data.get("result", {})
            data_list = result.get("data", [])

            for raw in data_list:
                if not isinstance(raw, dict):
                    continue

                title = raw.get("title") or raw.get("stitle", "")
                if not title:
                    continue

                intro = raw.get("intro") or raw.get("summary") or raw.get("wapsummary") or ""
                url = raw.get("url") or raw.get("wapurl", "")

                publish_time = self._parse_time(raw)
                raw_id = raw.get("id")
                source_id = str(raw_id) if raw_id else (raw.get("docid", "") or raw.get("url", ""))

                news_item = self.create_news_item(
                    title=self.clean_text(title),
                    content=self.clean_text(intro),
                    url=url,
                    publish_time=publish_time,
                    category=NewsCategory.FINANCE_FLASH,
                    source_id=source_id,
                    tags=["滚动"],
                )
                items.append(news_item)

        except Exception as e:
            self.logger.error(f"[{trace_id}] Sina page {page} error: {e}")

        return items

    def _parse_time(self, raw: dict) -> Optional[datetime]:
        for key in ["ctime", "intime", "mtime", "create_time"]:
            val = raw.get(key)
            if val is None:
                continue
            try:
                ts = int(val)
                if ts > 1_000_000_000_000:
                    ts = ts // 1000
                return datetime.fromtimestamp(ts)
            except (ValueError, TypeError, OSError):
                continue
        return None
