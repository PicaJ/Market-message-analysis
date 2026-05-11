"""
同花顺采集器

适配自 ContestTrade 的 thx_news_crawl.py，统一为 BaseSource 接口。
采集内容: 快讯推送 + 公司新闻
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


def _get_thx_config() -> Dict[str, Any]:
    """获取同花顺采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("thx", {})


class ThxSource(BaseSource):
    """
    同花顺采集器

    API: https://news.10jqka.com.cn/tapp/news/push/stock/
    """

    name = NewsSource.THX
    display_name = "同花顺"
    default_category = NewsCategory.FINANCE_FLASH

    @property
    def request_delay(self) -> float:
        """请求间隔"""
        cfg = _get_thx_config()
        return cfg.get("request_delay", 0.5)

    @property
    def NEWS_URL(self) -> str:
        """API URL"""
        cfg = _get_thx_config()
        # 同花顺 — 股票快讯推送接口 (THX News API，返回实时股票相关快讯和公司新闻，支持分页)
        return cfg.get("api_url", "https://news.10jqka.com.cn/tapp/news/push/stock/")

    @property
    def _max_pages(self) -> int:
        """最大翻页数"""
        cfg = _get_thx_config()
        return cfg.get("max_pages", 5)

    @property
    def _page_size(self) -> int:
        """每页条数"""
        cfg = _get_thx_config()
        return cfg.get("page_size", 400)

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        items = []
        # 动态页数: since 越早翻页越多，但不低于配置值
        max_pages = self._max_pages
        if since:
            hours_needed = (datetime.now() - since).total_seconds() / 3600
            dynamic = min(int(hours_needed / 2) + 3, 200)
            max_pages = max(max_pages, dynamic)

        pages_fetched = 0
        for page in range(1, max_pages + 1):
            page_items = await self._fetch_page(page, trace_id)
            items.extend(page_items)
            if not page_items or len(page_items) < self._page_size // 4:
                break
            pages_fetched += 1

        # 截断警告: 用完了所有翻页次数，可能还有更多数据
        if pages_fetched >= max_pages:
            self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={max_pages} 上限，可能存在未获取的消息")

        if since:
            items = [i for i in items if i.publish_time and i.publish_time > since]

        seen = set()
        unique = []
        for item in items:
            if item.source_id not in seen:
                seen.add(item.source_id)
                unique.append(item)

        self.logger.info(f"[{trace_id}] THX fetched {len(unique)} items")
        return unique

    async def _fetch_page(self, page: int, trace_id: Optional[str] = None) -> List[NewsItem]:
        items = []
        try:
            params = {
                "page": page,
                "tag": "",
                "track": "website",
                "pagesize": self._page_size,
            }
            headers = {
                "Referer": "https://news.10jqka.com.cn/realtimenews.html",
                "Origin": "https://news.10jqka.com.cn",
                "X-Requested-With": "XMLHttpRequest",
            }

            resp = await self.fetch_page(self.NEWS_URL, params=params, headers=headers)
            if not resp:
                return items

            data = resp.json()
            news_list = data.get("data", {}).get("list", [])

            for news in news_list:
                title = news.get("title", "")
                if not title:
                    continue

                content = self.clean_text(news.get("digest", ""))
                ctime = news.get("ctime", 0)
                publish_time = datetime.fromtimestamp(int(ctime)) if ctime else None
                url = news.get("url", "")
                source_id = str(news.get("id", ""))

                news_item = self.create_news_item(
                    title=title,
                    content=content,
                    url=url,
                    publish_time=publish_time,
                    category=NewsCategory.FINANCE_FLASH,
                    source_id=source_id,
                    tags=["快讯"],
                )
                items.append(news_item)

        except Exception as e:
            self.logger.error(f"[{trace_id}] THX page {page} error: {e}")

        return items
