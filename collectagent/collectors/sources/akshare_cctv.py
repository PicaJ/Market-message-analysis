"""
新闻联播采集器 (AKShare)

使用 akshare 获取新闻联播历史数据。
相比直连网页版本，akshare 版本更稳定，支持按日期查询。
"""

import logging
from typing import Any, Dict, List, Optional
from datetime import datetime

from .akshare_base import AsyncAkshareSource
from collectors.types import NewsItem, NewsSource, NewsCategory, SourcePriority, PolicyLevel
from config import load_config


def _get_akshare_cctv_config() -> Dict[str, Any]:
    """获取 AKShare 新闻联播配置"""
    config = load_config()
    return config.get("sources", {}).get("akshare_cctv", {})


class AkshareCCTVSource(AsyncAkshareSource):
    """
    新闻联播采集器 (AKShare 版本)

    数据源: ak.news_cctv(date)
    每日约 10-15 条，支持按日期查询历史数据。

    与直连版本 (CCTVNewsSource) 的区别:
    - 本版本: 使用 akshare，更稳定，支持任意历史日期
    - 直连版本: 直接爬网页，可能受反爬限制
    """

    name = NewsSource.AKSHARE_CCTV
    display_name = "新闻联播(AKShare)"
    default_category = NewsCategory.POLICY_RELEASE
    priority = SourcePriority.P1_OFFICIAL
    policy_level = PolicyLevel.CENTRAL

    @property
    def per_day_limit(self) -> int:
        """单日采集上限"""
        cfg = _get_akshare_cctv_config()
        return cfg.get("per_day_limit", 50)

    @property
    def day_delay(self) -> float:
        """日期间隔(秒)"""
        cfg = _get_akshare_cctv_config()
        return cfg.get("day_delay", 1.0)

    async def _fetch_one_day(self, date_str: str) -> List[NewsItem]:
        """采集单日新闻联播"""
        items = []

        try:
            # AKShare — 新闻联播接口 (AKShare 数据源，按日期查询新闻联播文字稿，返回标题和完整内容)
            ak = self._ak()
            df = await self._akcall(ak.news_cctv, date=date_str)

            if df is None or df.empty:
                self.logger.debug(f"AKShare CCTV {date_str}: 无数据")
                return items

            publish_time = datetime.strptime(date_str, "%Y%m%d")

            for _, row in df.iterrows():
                title = str(row.get("title", "")).strip()
                content = str(row.get("content", "")).strip()

                if not title:
                    continue

                # 跳过非新闻链接
                if "新闻联播" in title and len(title) < 10:
                    continue

                news_item = self.create_news_item(
                    title=self.clean_text(title),
                    content=self.clean_text(content),
                    url="",
                    publish_time=publish_time,
                    category=NewsCategory.POLICY_RELEASE,
                    source_id=f"cctv_{date_str}_{hash(title) % 100000}",
                    tags=["新闻联播", "政策"],
                )
                items.append(news_item)

            self.logger.info(f"AKShare CCTV {date_str}: {len(items)} 条")

        except Exception as e:
            self.logger.error(f"AKShare CCTV {date_str} 失败: {e}")

        return items[:self.per_day_limit]
