"""
金十数据采集器

采集内容:
- 快讯 (实时滚动)
"""

import re
import json
import time
from typing import Any, Dict, List, Optional
from datetime import datetime

from .base import BaseSource
from collectors.types import NewsItem, NewsSource, NewsCategory
from config import load_config


def _get_jin10_config() -> Dict[str, Any]:
    """获取金十数据采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("jin10", {})


class Jin10Source(BaseSource):
    """
    金十数据采集器

    API: https://www.jin10.com/flash_newest.js
    """

    name = NewsSource.JIN10
    display_name = "金十数据"
    default_category = NewsCategory.FINANCE_FLASH

    @property
    def FLASH_URL(self) -> str:
        cfg = _get_jin10_config()
        return cfg.get("api_url", "https://www.jin10.com/flash_newest.js")

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        items = []

        try:
            timestamp = int(time.time() * 1000)
            url = f"{self.FLASH_URL}?t={timestamp}"

            resp = await self.fetch_page(url)
            if not resp:
                return items

            raw_data = resp.text
            json_str = re.sub(r'^var\s+newest\s*=\s*', '', raw_data).rstrip(';').strip()
            if not json_str:
                self.logger.warning(f"[{trace_id}] Jin10: empty response after JS parse")
                return items
            data_list = json.loads(json_str)

            for item in data_list[:limit]:
                data = item.get("data", {})
                title = data.get("title") or data.get("content", "")

                if not title:
                    continue

                title = re.sub(r"</?b>", "", title)

                match = re.match(r"^【([^】]*)】(.*)$", title)
                if match:
                    main_title = match.group(1)
                    content = match.group(2)
                else:
                    main_title = title[:50]
                    content = title

                time_str = item.get("time", "")
                publish_time = None
                if time_str:
                    try:
                        publish_time = datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")
                    except ValueError:
                        pass

                is_important = bool(item.get("important"))

                news_item = self.create_news_item(
                    title=main_title,
                    content=content,
                    url=f"https://flash.jin10.com/detail/{item.get('id', '')}",
                    publish_time=publish_time,
                    category=NewsCategory.FINANCE_FLASH,
                    source_id=str(item.get("id", "")),
                    tags=["快讯"] + (["重要"] if is_important else []),
                    extra={"important": is_important},
                )
                items.append(news_item)

            # 对 title ≈ content 的条目，抓取详情页补充内容
            items = await self._enrich_thin_items(items, trace_id)

            if since:
                items = [item for item in items if item.publish_time and item.publish_time > since]

            self.logger.info(f"[{trace_id}] Jin10 fetched {len(items)} items")

        except Exception as e:
            self.logger.error(f"[{trace_id}] Fetch error: {e}")

        return items[:limit]

    async def _enrich_thin_items(self, items: List[NewsItem], trace_id: Optional[str] = None) -> List[NewsItem]:
        """对需要详情页补充的条目，抓取并补充内容"""
        for item in items:
            if self._needs_detail(item.title, item.content):
                try:
                    detail = await self._fetch_detail(item.url, trace_id)
                    if detail:
                        item.content = detail
                except Exception as e:
                    self.logger.debug(f"[{trace_id}] Jin10 detail fetch error for {item.source_id}: {e}")
        return items

    @staticmethod
    def _needs_detail(title: str, content: str) -> bool:
        """判断是否需要从详情页获取更多内容

        只对明确的"预告/指引"类消息返回 True:
        - 图示/图表类: "金十图示：黄金ETF持仓报告"
        - 数据更新类: "xxx报告已在金十数据中心更新"
        """
        if not content:
            return True
        c = content.strip()
        preview_keywords = ["图示：", "图表：", "数据中心更新", "欢迎点击查看", "详见金十数据"]
        return any(kw in c for kw in preview_keywords)

    async def _fetch_detail(self, url: str, trace_id: Optional[str] = None) -> Optional[str]:
        """抓取 Jin10 详情页，从内嵌 NUXT 状态提取完整内容"""
        try:
            resp = await self.fetch_page(url)
            if not resp:
                return None

            html = resp.text
            return self._parse_nuxt_detail(html)
        except Exception:
            return None

    @staticmethod
    def _parse_nuxt_detail(html: str) -> Optional[str]:
        """从 Jin10 详情页 HTML 的 NUXT 内联状态中提取内容"""
        # 提取 flash.data.content
        match = re.search(
            r'flash:\{[^}]*content:"((?:[^"\\]|\\.)*)"(?:,|})',
            html, re.DOTALL,
        )
        if not match:
            return None

        content = match.group(1)
        content = content.replace('\\u002F', '/').replace('\\n', '\n').replace('\\"', '"')

        # 提取 remark 中的图片（报告类消息的实际数据在图片中）
        remark_match = re.search(r'remark:\[(.*?)\]', html, re.DOTALL)
        images = []
        if remark_match:
            remark_raw = remark_match.group(1)
            # 提取 thumb 图片 URL
            thumbs = re.findall(r'thumb:"([^"]+)"', remark_raw)
            for thumb in thumbs:
                img_url = thumb.replace('\\u002F', '/')
                if img_url and img_url not in images:
                    images.append(img_url)

        # 如果 content 只是标题且有图片，拼接图片信息
        parts = []
        if content:
            parts.append(content)
        if images:
            parts.append("\n[图片报告]")
            for img in images:
                parts.append(f"图片: {img}")

        result = "\n".join(parts) if parts else None
        return result if result and len(result) > 5 else None
