"""
东方财富采集器

采集内容:
- 财富号文章 (用户/机构发布)
- 快讯 (滚动新闻)
"""

import json
import re
from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory
from config import load_config


def _get_eastmoney_config() -> Dict[str, Any]:
    """获取东方财富配置"""
    config = load_config()
    return config.get("sources", {}).get("eastmoney", {})


class EastMoneySource(BaseSource):
    """
    东方财富采集器

    API:
    - 快讯: https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html
    - 财富号: https://caifuhao.eastmoney.com/hot
    """

    name = NewsSource.EASTMONEY
    display_name = "东方财富"
    default_category = NewsCategory.FINANCE_ARTICLE

    def __init__(self):
        super().__init__()
        # 从配置读取
        config = _get_eastmoney_config()
        # 东方财富 — 7x24 快讯接口 (EastMoney NewsAPI，JSONP 格式返回，按页码分页，每页50条)
        self.fast_news_url_tpl = config.get("fast_news_url", "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_{page}_.html")
        # 东方财富 — 财富号热门文章页面 (EastMoney Caifuhao，HTML 页面，需正则解析文章链接)
        self.caifuhao_url = config.get("caifuhao_url", "https://caifuhao.eastmoney.com/hot")
        self.max_pages = config.get("max_pages", 10)
        self.page_size = config.get("page_size", 50)

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        items = []

        # 快讯 (多页)
        flash_items = await self._fetch_fast_news_paginated(limit=limit, since=since, trace_id=trace_id)
        items.extend(flash_items)

        # 财富号热门
        hot_items = await self.fetch_caifuhao(limit=30, trace_id=trace_id)
        items.extend(hot_items)
        
        if since:
            items = [item for item in items if item.publish_time and item.publish_time > since]
        
        # 去重
        seen = set()
        unique = []
        for item in items:
            if item.content_hash not in seen:
                seen.add(item.content_hash)
                unique.append(item)
        
        self.logger.info(f"[{trace_id}] EastMoney fetched {len(unique)} items")
        return unique

    async def _fetch_fast_news_paginated(
        self, limit=100, since=None, trace_id=None,
    ) -> List[NewsItem]:
        """抓取快讯 (多页)"""
        items = []
        # 动态页数: since 越早翻页越多
        max_pages = self.max_pages
        if since:
            hours_needed = (datetime.now() - since).total_seconds() / 3600
            max_pages = max(self.max_pages, min(int(hours_needed / 1) + 5, 30))

        pages_fetched = 0
        last_page_had_items = False
        for page in range(1, max_pages + 1):
            url = self.fast_news_url_tpl.format(page=page)
            page_items = await self._fetch_fast_news_page(url, since, trace_id)
            if not page_items:
                break
            items.extend(page_items)
            pages_fetched += 1
            last_page_had_items = len(page_items) >= self.page_size

        # 截断警告: 用完了所有翻页次数且最后一页数据已满，可能还有更多数据
        if pages_fetched >= max_pages and last_page_had_items:
            self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={max_pages} 上限，可能存在未获取的消息")

        return items

    async def _fetch_fast_news_page(
        self, url: str, since=None, trace_id=None,
    ) -> List[NewsItem]:
        """抓取单页快讯"""
        items = []

        try:
            resp = await self.fetch_page(url)
            
            if not resp:
                return items
            
            text = resp.text
            
            # 解析 JSONP 格式: var ajaxResult={...} 或纯 JSON
            json_str = re.sub(r'^var\s+\w+\s*=\s*', '', text).strip()
            if not json_str:
                return items
            data = json.loads(json_str)
            
            lives_list = data.get("LivesList", [])
            
            for item in lives_list:
                content = item.get("newstext", "") or item.get("digest", "")
                title = item.get("title", "") or item.get("simtitle", "")
                
                # 如果没有标题，从内容中提取
                if not title and content:
                    # 取内容前50个字符作为标题
                    title = content[:50].strip()
                    if len(content) > 50:
                        title += "..."
                
                if not title:
                    continue
                
                # 解析时间
                show_time = item.get("showtime", "")
                publish_time = None
                if show_time:
                    try:
                        publish_time = datetime.strptime(show_time, "%Y-%m-%d %H:%M:%S")
                    except ValueError:
                        pass
                
                # 获取 URL
                url = item.get("url_w", "") or item.get("url_m", "") or item.get("url_unique", "")
                
                news_item = self.create_news_item(
                    title=self.clean_text(title),
                    content=self.clean_text(content),
                    url=url,
                    publish_time=publish_time,
                    category=NewsCategory.FINANCE_FLASH,
                    source_id=str(item.get("id", "")),
                    tags=["快讯"],
                )
                items.append(news_item)

                if since and publish_time and publish_time <= since:
                    return items
            
        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch fast news error: {e}")
        
        return items
    
    async def fetch_caifuhao(
        self,
        limit: int = 30,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """抓取财富号热门文章"""
        items = []
        
        try:
            # 通过网页抓取财富号
            url = self.caifuhao_url
            resp = await self.fetch_page(url)
            
            if not resp:
                return items
            
            html = resp.text
            
            # 匹配文章链接
            # 格式: /news/xxx
            patterns = [
                r'<a[^>]*href="(/news/\d+)"[^>]*>.*?<h3[^>]*>([^<]+)</h3>',
                r'href="(https://caifuhao\.eastmoney\.com/news/\d+)"[^>]*>([^<]+)</a>',
            ]
            
            for pattern in patterns:
                matches = re.findall(pattern, html, re.DOTALL | re.IGNORECASE)
                
                for url_path, title in matches:
                    title = title.strip()

                    if not title or len(title) < 5:
                        continue

                    if url_path.startswith("/"):
                        full_url = f"https://caifuhao.eastmoney.com{url_path}"
                    else:
                        full_url = url_path

                    news_item = self.create_news_item(
                        title=self.clean_text(title),
                        url=full_url,
                        category=NewsCategory.FINANCE_ARTICLE,
                        tags=["财富号"],
                    )
                    items.append(news_item)
                
                if items:
                    break
            
        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch caifuhao error: {e}")
        
        return items
    