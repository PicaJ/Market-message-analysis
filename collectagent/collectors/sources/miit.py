"""
工信部采集器

采集内容:
1. 政策文件 - 重要政策文件
2. 政策解读 - 政策解释说明
3. 意见征集 - 征求意见稿

使用 search-front-server API 获取数据
"""

import re
from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory, SourcePriority, PolicyLevel
from config import load_config


def _get_miit_config() -> Dict[str, Any]:
    config = load_config()
    return config.get("sources", {}).get("miit", {})


class MIITSource(BaseSource):
    """
    工信部采集器

    API: https://www.miit.gov.cn/search-front-server/api/search/info
    """

    name = NewsSource.MIIT
    display_name = "工信部"
    default_category = NewsCategory.POLICY_RELEASE

    priority = SourcePriority.P2_REGULATOR
    policy_level = PolicyLevel.MINISTRY

    @property
    def BASE_URL(self) -> str:
        cfg = _get_miit_config()
        return cfg.get("base_url", "https://www.miit.gov.cn")

    @property
    def API_URL(self) -> str:
        cfg = _get_miit_config()
        return cfg.get("api_url", "https://www.miit.gov.cn/search-front-server/api/search/info")

    @property
    def _max_pages(self) -> int:
        cfg = _get_miit_config()
        return cfg.get("max_pages", 3)

    @property
    def CATEGORIES(self) -> Dict[str, Any]:
        cfg = _get_miit_config()
        categories_cfg = cfg.get("categories", {})
        defaults = {
            "policy": {
                "name": "政策文件",
                "cateid": 51,
                "category": NewsCategory.POLICY_RELEASE,
            },
            "notice": {
                "name": "政策解读",
                "cateid": 52,
                "category": NewsCategory.POLICY_INTERPRET,
            },
            "standard": {
                "name": "意见征集",
                "cateid": 53,
                "category": NewsCategory.POLICY_NOTICE,
            },
        }
        if categories_cfg:
            for key in defaults:
                if key in categories_cfg:
                    name = categories_cfg[key].get("name")
                    if name:
                        defaults[key]["name"] = name
                    cateid = categories_cfg[key].get("cateid")
                    if cateid is not None:
                        defaults[key]["cateid"] = cateid
        return defaults

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        items = []

        for cat_id in ["policy", "notice", "standard"]:
            try:
                cat_items = await self._fetch_category(
                    cat_id=cat_id,
                    limit=limit,
                    since=since,
                    trace_id=trace_id,
                )
                items.extend(cat_items)
            except Exception as e:
                self.logger.error(f"[{trace_id}] Fetch {cat_id} error: {e}")

        self.logger.info(f"[{trace_id}] MIIT fetched {len(items)} items")
        return items

    async def _fetch_category(
        self,
        cat_id: str,
        limit: int = 30,
        since: Optional[datetime] = None,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        items = []
        cat_info = self.CATEGORIES.get(cat_id)
        if not cat_info:
            return items

        try:
            for page in range(1, self._max_pages + 1):
                params = {
                    "websiteid": "110000000000000",
                    "category": str(cat_info["cateid"]),
                    "cateid": str(cat_info["cateid"]),
                    "depth": "0",
                    "scope": "basic",
                    "q": "",
                    "pg": "1",
                    "pos": "0",
                    "p": str(page),
                    "sortFields": "deploytime",
                    "selectFields": "url,title_text,deploytime",
                }

                resp = await self.client.get(self.API_URL, params=params)
                if resp.status_code == 404:
                    self.logger.warning(f"[{trace_id}] MIIT {cat_id} API 404")
                    break
                resp.raise_for_status()
                data = resp.json()

                if not data.get("success"):
                    self.logger.warning(f"[{trace_id}] MIIT API failed: {data.get('message')}")
                    break

                search_result = data.get("data", {}).get("searchResult", {})
                results = search_result.get("dataResults", [])
                total = search_result.get("total", 0)

                if not results:
                    break

                page_items = []
                for result in results:
                    try:
                        item_data = result.get("data", {})
                        title = item_data.get("title_text", "") or item_data.get("title", "")
                        url_path = item_data.get("url", "")
                        date_str = item_data.get("jsearch_date", "")

                        if not title or len(title) < 5:
                            continue

                        publish_time = None
                        if date_str:
                            try:
                                publish_time = datetime.strptime(date_str, "%Y-%m-%d")
                            except ValueError:
                                pass

                        # Also check cdate timestamp
                        if not publish_time:
                            cdate = item_data.get("cdate")
                            if cdate:
                                try:
                                    ts = int(cdate)
                                    if ts > 10000000000:
                                        ts = ts / 1000
                                    publish_time = datetime.fromtimestamp(ts)
                                except (ValueError, TypeError, OSError):
                                    pass

                        if since and publish_time and publish_time < since:
                            continue

                        full_url = url_path
                        if url_path and url_path.startswith("/"):
                            full_url = f"{self.BASE_URL}{url_path}"

                        content = await self.fetch_detail(full_url, trace_id=trace_id)

                        news_item = self.create_news_item(
                            title=self.clean_text(title),
                            content=content or "",
                            url=full_url,
                            publish_time=publish_time,
                            category=cat_info["category"],
                            source_id=url_path,
                            tags=[cat_info["name"], "工信部"],
                        )
                        page_items.append(news_item)
                    except Exception as e:
                        self.logger.debug(f"MIIT parse item error: {e}")
                        continue

                items.extend(page_items)
                if len(results) >= total:
                    break

        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch category {cat_id} error: {e}", exc_info=True)

        return items

    async def fetch_detail(self, url: str, trace_id: Optional[str] = None) -> Optional[str]:
        try:
            resp = await self.client.get(url, timeout=10)
            if resp.status_code != 200:
                return None
            html = resp.text
            return self._extract_content(html)
        except Exception:
            return None

    def _extract_content(self, html: str) -> str:
        patterns = [
            r'<div[^>]*class="[^"]*article-content[^"]*"[^>]*>(.*?)</div>',
            r'<div[^>]*class="[^"]*content[^"]*"[^>]*>(.*?)</div>',
            r'<div[^>]*class="[^"]*TRS_Editor[^"]*"[^>]*>(.*?)</div>',
            r'<div[^>]*id="[^"]*content[^"]*"[^>]*>(.*?)</div>',
        ]
        for pattern in patterns:
            match = re.search(pattern, html, re.DOTALL | re.IGNORECASE)
            if match:
                return self.clean_text(match.group(1))
        return ""
