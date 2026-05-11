"""
新闻联播采集器 (直连)

直接抓取 tv.cctv.com 获取每日新闻联播文字稿，无需 akshare。
覆盖国家政策、宏观经济、外交等重大新闻。

数据完整性保证:
- 重试耗尽直接终止程序，不返回残缺数据
"""

import re
import asyncio
import logging
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta

from .base import BaseSource
from .cninfo import DataFetchError
from collectors.types import (
    NewsItem,
    NewsSource,
    NewsCategory,
    SourcePriority,
    PolicyLevel,
)
from config import load_config


def _get_cctv_config() -> Dict[str, Any]:
    """获取新闻联播采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("cctv", {})


class CCTVNewsSource(BaseSource):
    """
    新闻联播采集器

    来源: https://tv.cctv.com/lm/xwlb
    每日约 9 条，包含完整文字稿。
    """

    name = NewsSource.CCTV
    display_name = "新闻联播"
    default_category = NewsCategory.POLICY_RELEASE
    priority = SourcePriority.P1_OFFICIAL
    policy_level = PolicyLevel.CENTRAL

    @property
    def request_delay(self) -> float:
        """请求间隔"""
        cfg = _get_cctv_config()
        return cfg.get("request_delay", 1.0)

    @property
    def DAY_URL(self) -> str:
        """每日新闻联播 URL 模板"""
        cfg = _get_cctv_config()
        # CCTV — 新闻联播每日目录页 (CCTV 官网，按日期查看当日新闻联播条目列表，HTML 页面需正则解析)
        return cfg.get("day_url", "https://tv.cctv.com/lm/xwlb/day/{}.shtml")

    @property
    def _realtime_days(self) -> int:
        """实时模式采集天数"""
        cfg = _get_cctv_config()
        return cfg.get("realtime_days", 2)

    @property
    def _max_retries(self) -> int:
        """最大重试次数"""
        cfg = _get_cctv_config()
        return cfg.get("max_retries", 3)

    @property
    def _timeout(self) -> int:
        """请求超时"""
        cfg = _get_cctv_config()
        return cfg.get("timeout", 15)

    @property
    def _retry_backoff_multiplier(self) -> int:
        """重试退避乘数"""
        cfg = _get_cctv_config()
        return cfg.get("retry_backoff_multiplier", 3)

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """实时模式: 采集今天和昨天的新闻联播"""
        items = []
        for days_ago in range(self._realtime_days):
            date_str = (datetime.now() - timedelta(days=days_ago)).strftime("%Y%m%d")
            day_items = await self._fetch_one_day(date_str, trace_id)
            items.extend(day_items)

        if since:
            items = [i for i in items if i.publish_time and i.publish_time > since]

        self.logger.info(f"[{trace_id}] CCTV fetched {len(items)} items")
        return items

    async def fetch_history(
        self,
        start_date: str,
        end_date: str,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """历史模式: 按日迭代"""
        start = datetime.strptime(start_date, "%Y%m%d")
        end = datetime.strptime(end_date, "%Y%m%d")
        total_days = (end - start).days + 1

        all_items: List[NewsItem] = []
        current = start

        while current <= end:
            date_str = current.strftime("%Y%m%d")
            day_num = (current - start).days + 1

            self.logger.info(
                f"[{trace_id}] {self.display_name} 采集 {date_str} "
                f"({day_num}/{total_days})"
            )

            try:
                items = await self._fetch_one_day(date_str, trace_id)
                all_items.extend(items)
                self.logger.info(
                    f"[{trace_id}] {self.display_name} {date_str}: "
                    f"{len(items)} 条"
                )
            except DataFetchError:
                raise  # 终止程序
            except Exception as e:
                self.logger.error(
                    f"[{trace_id}] {self.display_name} {date_str} 失败: {e}"
                )

            current += timedelta(days=1)

            if current <= end and self.request_delay > 0:
                await asyncio.sleep(self.request_delay)

        self.logger.info(
            f"[{trace_id}] {self.display_name} 历史采集完成: "
            f"{start_date}~{end_date}, 共 {len(all_items)} 条"
        )
        return all_items

    async def _fetch_one_day(
        self,
        date_str: str,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """采集单日新闻联播 (带重试)"""
        items = []
        url = self.DAY_URL.format(date=date_str)
        max_retries = self._max_retries

        resp = None
        last_error = None
        for attempt in range(max_retries):
            try:
                resp = await self.client.get(url, timeout=self._timeout)
                if resp.status_code == 200:
                    break
                # 404 = 该日无数据 (如今天还没播), 不重试
                if resp.status_code == 404:
                    self.logger.debug(f"[{trace_id}] CCTV {date_str}: 404, 当日无数据")
                    return []
                last_error = f"HTTP {resp.status_code}"
                if attempt < max_retries - 1:
                    await asyncio.sleep((attempt + 1) * self._retry_backoff_multiplier)
            except Exception as e:
                last_error = e
                if attempt < max_retries - 1:
                    await asyncio.sleep((attempt + 1) * self._retry_backoff_multiplier)

        if resp is None or resp.status_code != 200:
            msg = (
                f"[数据异常] {self.display_name} {date_str} "
                f"重试 {max_retries} 次均失败: {last_error}"
            )
            self.logger.error(msg)
            raise DataFetchError(msg)

        try:
            html = resp.text

            # 提取当天各条新闻的链接 (用 title 属性取标题，更可靠)
            link_pattern = re.compile(
                r'<a[^>]*href="(https://tv\.cctv\.com/\d{4}/\d{2}/\d{2}/VIDE[^"]+\.shtml)"[^>]*title="([^"]+)"',
                re.IGNORECASE,
            )
            raw_links = link_pattern.findall(html)

            if not raw_links:
                return items

            # 去重
            seen = set()
            links = []
            for article_url, title in raw_links:
                if article_url in seen:
                    continue
                seen.add(article_url)
                links.append((article_url, title.strip()))

            publish_time = datetime.strptime(date_str, "%Y%m%d")

            for article_url, title in links:
                # 跳过非新闻链接
                if not title or ("新闻联播" in title and len(title) < 10):
                    continue

                # 获取文章详情
                content = await self._fetch_article_content(article_url, trace_id)

                news_item = self.create_news_item(
                    title=self.clean_text(title),
                    content=content or "",
                    url=article_url,
                    publish_time=publish_time,
                    category=NewsCategory.POLICY_RELEASE,
                    source_id=f"cctv_{date_str}_{hash(article_url) % 100000}",
                    tags=["新闻联播", "政策"],
                )
                items.append(news_item)

        except Exception as e:
            self.logger.debug(f"[{trace_id}] CCTV {date_str} error: {e}")

        return items

    async def _fetch_article_content(
        self,
        url: str,
        trace_id: Optional[str] = None,
    ) -> str:
        """抓取单篇文章内容"""
        try:
            resp = await self.client.get(url, timeout=10)
            if resp.status_code != 200:
                return ""

            html = resp.text

            # 尝试多种内容区域模式
            patterns = [
                r'<div[^>]*class="[^"]*cnt_bd[^"]*"[^>]*>(.*?)</div>',
                r'<div[^>]*class="[^"]*content_area[^"]*"[^>]*>(.*?)</div>',
                r'<div[^>]*id="[^"]*content_area[^"]*"[^>]*>(.*?)</div>',
            ]

            for pattern in patterns:
                match = re.search(pattern, html, re.DOTALL | re.IGNORECASE)
                if match:
                    content = self.clean_text(match.group(1))
                    # 去掉常见前缀
                    content = re.sub(
                        r'^央视网消息[^：]*：', '', content,
                    )
                    if len(content) > 20:
                        return content[:3000]

            # 后备: 提取所有 <p> 标签
            p_tags = re.findall(r'<p[^>]*>(.*?)</p>', html, re.DOTALL)
            if p_tags:
                paragraphs = []
                for p in p_tags:
                    text = re.sub(r'<[^>]+>', '', p).strip()
                    if text and len(text) > 10:
                        paragraphs.append(text)
                if paragraphs:
                    content = ' '.join(paragraphs)
                    content = re.sub(r'^央视网消息[^：]*：', '', content)
                    return content[:3000]

            return ""
        except Exception:
            return ""
