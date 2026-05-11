"""
雪球采集器

采集内容:
- 热股 (热门股票涨跌)
- 7x24 快讯 (实时新闻)
"""

import re
from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory
from config import load_config


def _get_xueqiu_config() -> Dict[str, Any]:
    """获取雪球配置"""
    config = load_config()
    return config.get("sources", {}).get("xueqiu", {})


class XueqiuSource(BaseSource):
    """
    雪球采集器
    
    API:
    - 热股: https://stock.xueqiu.com/v5/stock/hot_stock/list.json
    - 7x24快讯: https://xueqiu.com/statuses/livenews/list.json
    
    注意: 需要先访问首页和行情页获取 cookie/token
    """
    
    name = NewsSource.XUEQIU
    display_name = "雪球"
    default_category = NewsCategory.FINANCE_FLASH

    def __init__(self):
        super().__init__()
        self._session_initialized = False
        # 从配置读取
        config = _get_xueqiu_config()
        # 雪球 — 热门股票排行接口 (Xueqiu Stock API，返回当日热门涨跌股票列表)
        self.HOT_STOCK_URL = config.get("hot_stock_url", "https://stock.xueqiu.com/v5/stock/hot_stock/list.json")
        # 雪球 — 7x24 快讯接口 (Xueqiu LiveNews API，返回实时快讯，支持 max_id 游标分页)
        self.LIVE_NEWS_URL = config.get("live_news_url", "https://xueqiu.com/statuses/livenews/list.json")
        self.max_pages_default = config.get("max_pages", 10)
        self.page_size = config.get("page_size", 20)
        self.hot_stock_params = config.get("hot_stock_params", {
            "_type": "10",
            "type": "10",
        })
    
    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """抓取所有类型"""
        items = []
        
        # 初始化 session (获取必要的 cookie/token)
        await self._ensure_session()
        
        # 7x24 快讯
        news_items = await self.fetch_live_news(limit=30, trace_id=trace_id, since=since)
        items.extend(news_items)
        
        # 热股
        hot_items = await self.fetch_hot_stocks(limit=20, trace_id=trace_id)
        items.extend(hot_items)
        
        if since:
            items = [item for item in items if item.publish_time and item.publish_time > since]
        
        self.logger.info(f"[{trace_id}] Xueqiu fetched {len(items)} items")
        return items
    
    async def _ensure_session(self):
        """确保 session 已初始化 (获取必要的 token)"""
        if self._session_initialized:
            return
        
        try:
            # 使用 HTML 请求头访问页面以获取完整 cookie
            html_headers = {
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            }
            
            # 雪球 — 首页 (获取基础 cookie，为后续 API 请求提供认证)
            await self.client.get("https://xueqiu.com/", headers=html_headers)

            # 雪球 — 行情页 (获取完整 token: xq_a_token 等，API 调用必需)
            await self.client.get("https://xueqiu.com/hq", headers=html_headers)
            
            self._session_initialized = True
            self.logger.debug("Xueqiu session initialized successfully")
        except Exception as e:
            self.logger.warning(f"Session init error: {e}")
    
    async def fetch_live_news(
        self,
        limit: int = 30,
        trace_id: Optional[str] = None,
        since: Optional[datetime] = None,
    ) -> List[NewsItem]:
        """抓取 7x24 快讯 (max_id 游标分页)"""
        items = []
        max_id = None

        try:
            # 动态页数: since 越早翻页越多，默认从配置读取 (~200 条)
            max_pages = self.max_pages_default
            if since:
                hours_needed = (datetime.now() - since).total_seconds() / 3600
                max_pages = max(self.max_pages_default, min(int(hours_needed / 0.5) + 5, 30))

            pages_fetched = 0
            for _ in range(max_pages):
                params = {"count": self.page_size}
                if max_id:
                    params["max_id"] = max_id

                resp = await self.client.get(self.LIVE_NEWS_URL, params=params)
                resp.raise_for_status()

                data = resp.json()
                page_items = data.get("items", [])
                if not page_items:
                    break

                for item in page_items:
                    text = item.get("text", "")

                    if not text:
                        continue

                    # 解析时间
                    created_at = item.get("created_at", 0)
                    publish_time = None
                    if created_at:
                        publish_time = datetime.fromtimestamp(created_at / 1000)

                    # 标题取前50个字符
                    title = text[:50].strip()
                    if len(text) > 50:
                        title += "..."

                    news_item = self.create_news_item(
                        title=self.clean_text(title),
                        content=self.clean_text(text),
                        url=item.get("target", f"https://xueqiu.com/"),
                        publish_time=publish_time,
                        category=NewsCategory.FINANCE_FLASH,
                        source_id=str(item.get("id", "")),
                        tags=["7x24", "快讯"],
                    )
                    items.append(news_item)

                    if since and publish_time and publish_time <= since:
                        return items

                    # 更新 max_id 游标
                    item_id = item.get("id")
                    if item_id:
                        max_id = item_id - 1

                pages_fetched += 1

            # 截断警告: 用完了所有翻页次数，可能还有更多数据
            if pages_fetched >= max_pages:
                self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={max_pages} 上限，可能存在未获取的消息")

        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch live news error: {e}")
        
        return items
    
    async def fetch_hot_stocks(
        self,
        limit: int = 20,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """抓取热股"""
        items = []
        
        try:
            params = {"size": limit, **self.hot_stock_params}
            headers = {
                "Referer": "https://xueqiu.com/hq",
                "Origin": "https://xueqiu.com",
            }
            resp = await self.client.get(self.HOT_STOCK_URL, params=params, headers=headers)
            resp.raise_for_status()
            
            data = resp.json()
            
            for item in data.get("data", {}).get("items", []):
                if item.get("ad"):
                    continue
                
                symbol = item.get("symbol", "")  # 雪球使用 symbol 而非 code
                name = item.get("name", "")
                percent = item.get("percent", 0)
                
                if not name:
                    continue
                
                # 构建标题
                title = f"{name} ({symbol}) 涨跌幅 {percent:+.2f}%"
                
                # 转换股票代码
                ts_code = self._convert_code(symbol)
                
                news_item = self.create_news_item(
                    title=title,
                    content=f"股票 {name} 当前涨跌幅 {percent:+.2f}%",
                    url=f"https://xueqiu.com/s/{symbol}",
                    category=NewsCategory.FINANCE_FLASH,
                    source_id=symbol,
                    ts_codes=[ts_code] if ts_code else [],
                    tags=["热股"],
                    extra={
                        "percent": percent,
                        "symbol": symbol,
                    },
                )
                items.append(news_item)
            
        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch hot stocks error: {e}")
        
        return items
    
    def _convert_code(self, code: str) -> str:
        """转换股票代码"""
        if not code:
            return ""
        if code.startswith("SH"):
            return f"{code[2:]}.SH"
        elif code.startswith("SZ"):
            return f"{code[2:]}.SZ"
        return ""
    