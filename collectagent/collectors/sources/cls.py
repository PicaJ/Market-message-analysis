"""
财联社采集器

采集内容: 电报快讯 (实时滚动)
支持 last_time 游标分页，按 since 时间回溯。

注意: roll_news (404) 和 heads (502) API 已失效，仅使用 telegraph。
"""

import re
from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory, SourcePriority
from config import load_config


def _get_cls_config() -> Dict[str, Any]:
    """获取财联社配置"""
    config = load_config()
    return config.get("sources", {}).get("cls", {})


class CLSSource(BaseSource):
    """财联社采集器 (电报 API + last_time 游标分页)"""

    name = NewsSource.CLS
    display_name = "财联社"
    default_category = NewsCategory.FINANCE_FLASH
    priority = SourcePriority.P3_PRO_MEDIA

    def __init__(self):
        super().__init__()
        # 从配置读取
        config = _get_cls_config()
        # 财联社 — 电报快讯列表接口 (CLS 官网，返回实时滚动电报，支持 last_time 游标分页)
        self.TELEGRAPH_URL = config.get("api_url", "https://www.cls.cn/nodeapi/updateTelegraphList")
        self.max_pages_default = config.get("max_pages", 20)
        self.max_pages_limit = config.get("max_pages_limit", 60)
        self.hours_per_page = config.get("hours_per_page", 0.5)
        self.api_params = config.get("api_params", {
            "app": "CailianpressWeb",
            "os": "web",
            "sv": "8.4.6",
        })

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        items = []
        last_time = None

        # 动态游标分页: 每页 ~20 条
        # since 越早翻页越多，从配置读取默认值和上限
        max_pages = self.max_pages_default
        if since:
            hours_needed = (datetime.now() - since).total_seconds() / 3600
            max_pages = max(self.max_pages_default, min(int(hours_needed / self.hours_per_page) + 5, self.max_pages_limit))
        pages_fetched = 0
        stale_pages = 0
        for page in range(max_pages):
            page_items, oldest_ctime = await self._fetch_telegraph_page(
                last_time=last_time, trace_id=trace_id,
            )
            if not page_items:
                break

            items.extend(page_items)
            pages_fetched += 1

            # 如果最早的条目时间已早于 since，停止翻页
            if since and oldest_ctime:
                oldest_dt = datetime.fromtimestamp(oldest_ctime)
                if oldest_dt <= since:
                    break

            # 游标没有前进（API 返回重复数据），连续 3 次则退出
            if oldest_ctime and oldest_ctime == last_time:
                stale_pages += 1
                if stale_pages >= 3:
                    self.logger.warning(f"[{trace_id}] [{self.display_name}] 游标停滞，提前退出")
                    break
            else:
                stale_pages = 0

            last_time = oldest_ctime

        # 截断警告: 用完了所有翻页次数，可能还有更多数据
        if pages_fetched >= max_pages:
            self.logger.warning(f"[{trace_id}] [{self.display_name}] 已达 max_pages={max_pages} 上限，可能存在未获取的消息")

        # 时间过滤
        if since:
            items = [item for item in items if item.publish_time and item.publish_time > since]

        # 去重
        seen = set()
        unique = []
        for item in items:
            if item.content_hash not in seen:
                seen.add(item.content_hash)
                unique.append(item)

        self.logger.info(f"[{trace_id}] CLS fetched {len(unique)} items")
        return unique

    async def _fetch_telegraph_page(
        self,
        last_time: Optional[int] = None,
        trace_id: Optional[str] = None,
    ) -> tuple[List[NewsItem], Optional[int]]:
        """抓取单页电报，返回 (items, 最旧的 ctime)"""
        items = []
        oldest_ctime = None

        try:
            params = self.api_params.copy()
            if last_time:
                params["last_time"] = last_time

            data = await self.fetch_json(self.TELEGRAPH_URL, params=params)
            if not data:
                return items, None

            roll_data = data.get("data", {}).get("roll_data", [])
            if not roll_data:
                return items, None

            for item in roll_data:
                if item.get("is_ad"):
                    continue

                title = item.get("title") or item.get("brief", "")
                content = item.get("content", "") or item.get("brief", "")
                if not title:
                    continue

                ctime = item.get("ctime", 0)
                publish_time = datetime.fromtimestamp(ctime) if ctime else None

                # 跟踪最旧时间
                if ctime and (oldest_ctime is None or ctime < oldest_ctime):
                    oldest_ctime = ctime

                ts_codes = self._extract_stocks(item.get("subjects", []))
                is_important = bool(item.get("important"))

                news_item = self.create_news_item(
                    title=self.clean_text(title),
                    content=self.clean_text(content),
                    # 财联社 — 电报详情页 (CLS 官网页面，按电报 ID 查看完整内容)
                    url=f"https://www.cls.cn/detail/{item.get('id', '')}",
                    publish_time=publish_time,
                    category=NewsCategory.FINANCE_FLASH,
                    source_id=str(item.get("id", "")),
                    ts_codes=ts_codes,
                    tags=["电报"] + (["重要"] if is_important else []),
                    extra={"important": is_important, "level": item.get("level", 0)},
                )
                items.append(news_item)

        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch telegraph page error: {e}")

        return items, oldest_ctime

    def _extract_stocks(self, subjects: List[Dict[str, Any]]) -> List[str]:
        ts_codes = []
        if not subjects:
            return ts_codes
        for subject in subjects:
            code = subject.get("code", "")
            if not code:
                continue
            if code.startswith("SH") or code.startswith("SZ"):
                ts_codes.append(f"{code[2:]}.{code[:2]}")
            elif "." in code:
                ts_codes.append(code)
            elif code.startswith("6"):
                ts_codes.append(f"{code}.SH")
            else:
                ts_codes.append(f"{code}.SZ")
        return ts_codes
