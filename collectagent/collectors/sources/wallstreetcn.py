"""
华尔街见闻采集器

采集内容:
- 快讯 (实时滚动, cursor 分页)
- 文章 (深度内容, cursor 分页)
"""

from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory
from config import load_config


def _get_wallstreetcn_config() -> Dict[str, Any]:
    """获取华尔街见闻配置"""
    config = load_config()
    return config.get("sources", {}).get("wallstreetcn", {})


class WallstreetcnSource(BaseSource):
    """华尔街见闻采集器 (cursor 分页)"""

    name = NewsSource.WALLSTREETCN
    display_name = "华尔街见闻"
    default_category = NewsCategory.FINANCE_FLASH

    def __init__(self):
        super().__init__()
        # 从配置读取
        config = _get_wallstreetcn_config()
        # 华尔街见闻 — 快讯实时流接口 (Wallstreetcn API，返回实时快讯，支持 cursor 游标分页)
        self.LIVES_URL = config.get("lives_url", "https://api-one.wallstcn.com/apiv1/content/lives")
        # 华尔街见闻 — 深度文章列表接口 (Wallstreetcn API，返回深度分析文章，支持 cursor 游标分页)
        self.ARTICLES_URL = config.get("articles_url", "https://api-one.wallstcn.com/apiv1/content/articles")
        self.lives_max_pages = config.get("lives_max_pages", 10)
        self.lives_max_pages_limit = config.get("lives_max_pages_limit", 30)
        self.lives_hours_per_page = config.get("lives_hours_per_page", 1)
        self.lives_page_size = config.get("lives_page_size", 50)
        self.articles_max_pages = config.get("articles_max_pages", 5)
        self.articles_page_size = config.get("articles_page_size", 30)

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        items = []

        # 快讯 (游标分页，最多 lives_max_pages 页)
        flash_items = await self._fetch_lives_paginated(limit=limit, since=since, trace_id=trace_id)
        items.extend(flash_items)

        # 文章 (游标分页，最多 articles_max_pages 页)
        article_items = await self._fetch_articles_paginated(limit=self.articles_page_size, since=since, trace_id=trace_id)
        items.extend(article_items)

        if since:
            items = [item for item in items if item.publish_time and item.publish_time > since]

        seen = set()
        unique = []
        for item in items:
            if item.content_hash not in seen:
                seen.add(item.content_hash)
                unique.append(item)

        self.logger.info(f"[{trace_id}] Wallstreetcn fetched {len(unique)} items")
        return unique

    async def _fetch_lives_paginated(
        self, limit=100, since=None, trace_id=None,
    ) -> List[NewsItem]:
        items = []
        cursor = None

        # 动态页数: since 越早翻页越多，从配置读取默认值和上限
        max_pages = self.lives_max_pages
        if since:
            hours_needed = (datetime.now() - since).total_seconds() / 3600
            max_pages = max(self.lives_max_pages, min(int(hours_needed / self.lives_hours_per_page) + 5, self.lives_max_pages_limit))

        pages_fetched = 0
        for _ in range(max_pages):
            params = {"channel": "global-channel", "limit": self.lives_page_size}
            if cursor:
                params["cursor"] = cursor

            data = await self.fetch_json(self.LIVES_URL, params=params)
            if not data:
                break

            for item in data.get("data", {}).get("items", []):
                title = item.get("title") or item.get("content_text", "")
                content = item.get("content_text", "")
                if not title:
                    continue

                display_time = item.get("display_time", 0)
                publish_time = datetime.fromtimestamp(display_time) if display_time else None

                if since and publish_time and publish_time <= since:
                    return items

                news_item = self.create_news_item(
                    title=self.clean_text(title)[:200],
                    content=self.clean_text(content),
                    url=item.get("uri", ""),
                    publish_time=publish_time,
                    category=NewsCategory.FINANCE_FLASH,
                    source_id=str(item.get("id", "")),
                    tags=["快讯"],
                )
                items.append(news_item)

            pages_fetched += 1

            next_cursor = data.get("data", {}).get("next_cursor")
            if not next_cursor:
                break
            cursor = next_cursor

        # 截断警告: 用完了所有翻页次数，可能还有更多数据
        if pages_fetched >= max_pages:
            self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={max_pages} 上限，可能存在未获取的消息")

        return items

    async def _fetch_articles_paginated(
        self, limit=30, since=None, trace_id=None,
    ) -> List[NewsItem]:
        items = []
        cursor = None

        max_pages = self.articles_max_pages
        if since:
            hours_needed = (datetime.now() - since).total_seconds() / 3600
            max_pages = max(self.articles_max_pages, min(int(hours_needed / 2) + 3, 15))

        pages_fetched = 0
        for _ in range(max_pages):
            params = {"limit": self.articles_page_size}
            if cursor:
                params["cursor"] = cursor

            data = await self.fetch_json(self.ARTICLES_URL, params=params)
            if not data:
                break

            for item in data.get("data", {}).get("items", []):
                title = item.get("title", "")
                content = item.get("content_short", "") or item.get("content", "")
                if not title:
                    continue

                display_time = item.get("display_time", 0)
                publish_time = datetime.fromtimestamp(display_time) if display_time else None

                if since and publish_time and publish_time <= since:
                    return items

                news_item = self.create_news_item(
                    title=title,
                    content=self.clean_text(content),
                    summary=item.get("content_short", ""),
                    # 华尔街见闻 — 文章详情页 (Wallstreetcn 官网页面，按文章 ID 查看)
                    url=f"https://wallstreetcn.com/articles/{item.get('id', '')}",
                    publish_time=publish_time,
                    category=NewsCategory.FINANCE_ARTICLE,
                    source_id=str(item.get("id", "")),
                    author=item.get("author", {}).get("display_name", ""),
                    tags=["文章"],
                )
                items.append(news_item)

            pages_fetched += 1

            next_cursor = data.get("data", {}).get("next_cursor")
            if not next_cursor:
                break
            cursor = next_cursor

        # 截断警告: 用完了所有翻页次数，可能还有更多数据
        if pages_fetched >= max_pages:
            self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={max_pages} 上限，可能存在未获取的消息")

        return items
