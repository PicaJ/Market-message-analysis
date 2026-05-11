"""
国务院采集器

采集内容:
- 政策文库 (重要政策文件)
- 政策解读
"""

import re
from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory, SourcePriority, PolicyLevel
from config import load_config


def _get_gov_config() -> Dict[str, Any]:
    """获取国务院采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("gov", {})


class GovSource(BaseSource):
    """
    国务院采集器
    
    API: https://sousuo.www.gov.cn/search-gov/data
    
    使用搜索 API 获取政策数据
    """
    
    name = NewsSource.GOV
    display_name = "国务院"
    default_category = NewsCategory.POLICY_RELEASE
    
    # 官方源 - 最高优先级
    priority = SourcePriority.P1_OFFICIAL
    policy_level = PolicyLevel.CENTRAL
    
    @property
    def SEARCH_URL(self) -> str:
        """搜索 API URL"""
        cfg = _get_gov_config()
        # 国务院 — 政策搜索引擎接口 (Gov.cn SearchAPI，搜索政策文库，支持分页和时间范围过滤)
        return cfg.get("api_url", "https://sousuo.www.gov.cn/search-gov/data")

    @property
    def _max_pages(self) -> int:
        """最大翻页数"""
        cfg = _get_gov_config()
        return cfg.get("max_pages", 5)

    @property
    def _page_size(self) -> int:
        """每页条数"""
        cfg = _get_gov_config()
        return cfg.get("page_size", 30)

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """抓取政策 (多页, 支持 since 时间过滤)"""
        items = []

        # 动态调整页数: since 越早，翻页越多
        max_pages = self._max_pages
        if since:
            hours_needed = (datetime.now() - since).total_seconds() / 3600
            max_pages = max(5, min(int(hours_needed / 24) + 5, 20))

        pages_fetched = 0
        for page_num in range(max_pages):
            page_items = await self._fetch_policy_page(
                page_num=page_num,
                since=since,
                trace_id=trace_id,
            )
            if not page_items:
                break
            items.extend(page_items)
            pages_fetched += 1

        # 截断警告: 用完了所有翻页次数，可能还有更多数据
        if pages_fetched >= max_pages:
            self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={max_pages} 上限，可能存在未获取的消息")

        self.logger.info(f"[{trace_id}] Gov fetched {len(items)} items")
        return items
    
    async def _fetch_policy_page(
        self,
        page_num: int = 0,
        since: Optional[datetime] = None,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """抓取单页政策"""
        items = []

        try:
            params = {
                "t": "zhengcelibrary_gw",
                "sort": "publishDate",
                "sortType": "1",
                "pageSize": str(self._page_size),
                "pageNum": str(page_num),
            }

            # 搜索 API 支持时间范围参数
            if since:
                since_str = since.strftime("%Y-%m-%d")
                params["beginTime"] = since_str
            
            # 直接使用 client 请求，而非 fetch_json
            resp = await self.client.get(self.SEARCH_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
            
            if not data or not isinstance(data, dict):
                self.logger.warning(f"[{trace_id}] Gov API returned invalid data")
                return items
            
            search_vo = data.get("searchVO")
            if not search_vo or not isinstance(search_vo, dict):
                self.logger.warning(f"[{trace_id}] Gov searchVO is empty or invalid")
                return items
            
            list_vo = search_vo.get("listVO")
            if not list_vo or not isinstance(list_vo, list):
                self.logger.warning(f"[{trace_id}] Gov listVO is empty or invalid")
                return items
            
            self.logger.debug(f"[{trace_id}] Gov listVO has {len(list_vo)} items")

            for item in list_vo[:self._page_size]:
                try:
                    if not isinstance(item, dict):
                        continue
                    
                    title = item.get("title", "")
                    url = item.get("url", "")
                    
                    if not title or not url:
                        continue
                    
                    # 清理标题中的 HTML
                    title = self.clean_text(title)
                    
                    # 解析日期 - 支持多种格式
                    publish_time = None
                    
                    # 优先使用时间戳
                    ptime = item.get("ptime") or item.get("pubtime")
                    if ptime:
                        try:
                            ts = int(ptime)
                            if ts > 10000000000:
                                ts = ts / 1000
                            publish_time = datetime.fromtimestamp(ts)
                        except (ValueError, TypeError, OSError):
                            pass
                    
                    # 如果没有时间戳，尝试字符串
                    if not publish_time:
                        pub_time_str = item.get("pubtimeStr", "")
                        if pub_time_str:
                            for fmt in ["%Y.%m.%d", "%Y-%m-%d", "%Y年%m月%d日"]:
                                try:
                                    publish_time = datetime.strptime(pub_time_str, fmt)
                                    break
                                except ValueError:
                                    continue
                    
                    # since 过滤: 政策日期早于 since 则跳过
                    if since and publish_time and publish_time < since:
                        continue

                    # 判断类型
                    category = NewsCategory.POLICY_RELEASE
                    tags = ["政策", "国务院"]
                    
                    child_type = item.get("childtype", "")
                    if "解读" in title or "解读" in str(child_type):
                        category = NewsCategory.POLICY_INTERPRET
                        tags.append("解读")
                    elif "通知" in title or "公告" in title:
                        category = NewsCategory.POLICY_NOTICE
                        tags.append("通知")
                    
                    # 获取摘要
                    summary = item.get("summary", "")
                    
                    # 如果摘要为空或太短，尝试获取详情页
                    content = self.clean_text(summary)
                    if len(content) < 50 and url:
                        detail_content = await self._fetch_detail(url, trace_id)
                        if detail_content:
                            content = detail_content
                    
                    news_item = self.create_news_item(
                        title=title,
                        content=content,
                        url=url,
                        publish_time=publish_time,
                        category=category,
                        source_id=str(item.get("id", "")),
                        tags=tags,
                    )
                    items.append(news_item)
                
                except Exception as e:
                    self.logger.debug(f"[{trace_id}] Parse item error: {e}")
                    continue
        
        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch policy library error: {e}", exc_info=True)
        
        return items
    
    async def _fetch_detail(self, url: str, trace_id: Optional[str] = None) -> Optional[str]:
        """获取详情页内容 (静默处理错误)"""
        try:
            resp = await self.client.get(url, timeout=10)
            
            # 非 200 静默返回
            if resp.status_code != 200:
                return None
            
            html = resp.text
            
            # 尝试提取正文
            patterns = [
                r'<div[^>]*class="[^"]*pages_content[^"]*"[^>]*>(.*?)</div>',
                r'<div[^>]*class="[^"]*article[^"]*"[^>]*>(.*?)</div>',
                r'<div[^>]*class="[^"]*content[^"]*"[^>]*>(.*?)</div>',
                r'<div[^>]*id="[^"]*UCAP-CONTENT[^"]*"[^>]*>(.*?)</div>',
            ]
            
            for pattern in patterns:
                match = re.search(pattern, html, re.DOTALL | re.IGNORECASE)
                if match:
                    content = match.group(1)
                    content = self.clean_text(content)
                    if len(content) > 50:
                        return content[:2000]
            
            # 后备：提取所有 <p> 标签
            p_tags = re.findall(r'<p[^>]*>(.*?)</p>', html, re.DOTALL)
            if p_tags:
                content = ' '.join(p_tags)
                content = self.clean_text(content)
                if len(content) > 50:
                    return content[:2000]
            
            return None
        except Exception as e:
            self.logger.debug(f"[{trace_id}] Fetch detail error: {e}")
            return None
    