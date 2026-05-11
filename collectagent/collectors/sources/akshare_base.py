"""
AKShare 历史数据源基类

封装同步 AKShare 调用为异步，提供按日迭代的历史采集能力。
"""

import asyncio
import logging
from abc import abstractmethod
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from .base import BaseSource
from collectors.types import NewsItem
from config import load_config


def _get_akshare_config() -> Dict[str, Any]:
    """获取 AKShare 采集源配置"""
    config = load_config()
    return config.get("sources", {}).get("akshare", {})


def _check_akshare():
    """延迟检查 akshare 是否可用"""
    try:
        import akshare
        return akshare
    except ImportError:
        raise ImportError(
            "akshare 未安装，历史数据源不可用。"
            "请运行: pip install akshare pandas"
        )


class AsyncAkshareSource(BaseSource):
    """
    AKShare 异步源基类

    子类实现:
    - _fetch_one_day(date_str) -> List[NewsItem]: 采集单日数据
    - 可选覆盖 _fetch_date_range(start_date, end_date) -> List[NewsItem]: 批量日期范围

    用法:
        class MySource(AsyncAkshareSource):
            async def _fetch_one_day(self, date_str: str) -> List[NewsItem]:
                df = await self._akcall(ak.some_func, date=date_str)
                return [self._df_row_to_item(row) for _, row in df.iterrows()]
    """

    @property
    def day_delay(self) -> float:
        """每日采集之间的延迟秒数"""
        cfg = _get_akshare_config()
        # 如果子类有实例属性覆盖，优先使用实例属性
        if hasattr(self, '_day_delay_override'):
            return self._day_delay_override
        return cfg.get("day_delay", 1.0)

    @day_delay.setter
    def day_delay(self, value: float):
        """允许子类通过属性设置覆盖"""
        self._day_delay_override = value

    @property
    def per_day_limit(self) -> int:
        """单日最大采集条数"""
        cfg = _get_akshare_config()
        # 如果子类有实例属性覆盖，优先使用实例属性
        if hasattr(self, '_per_day_limit_override'):
            return self._per_day_limit_override
        return cfg.get("per_day_limit", 10000)

    @per_day_limit.setter
    def per_day_limit(self, value: int):
        """允许子类通过属性设置覆盖"""
        self._per_day_limit_override = value

    def __init__(self):
        super().__init__()
        self.logger = logging.getLogger(f"src.collector.sources.akshare.{self.name.value}")

    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """
        实时模式: 仅采集当天数据 (与 BaseSource 接口兼容)
        """
        today_str = datetime.now().strftime("%Y%m%d")
        items = await self._fetch_one_day(today_str)

        if since:
            items = [item for item in items if item.publish_time and item.publish_time > since]

        return items

    async def fetch_history(
        self,
        start_date: str,
        end_date: str,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        """
        历史模式: 按日迭代采集 [start_date, end_date] 范围内的数据

        Args:
            start_date: 起始日期 YYYYMMDD
            end_date: 结束日期 YYYYMMDD
            trace_id: 追踪 ID
        """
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
                items = await self._fetch_one_day(date_str)
                all_items.extend(items)
                self.logger.info(
                    f"[{trace_id}] {self.display_name} {date_str}: "
                    f"{len(items)} 条"
                )
            except Exception as e:
                self.logger.error(
                    f"[{trace_id}] {self.display_name} {date_str} 失败: {e}"
                )

            current += timedelta(days=1)

            # 每日之间加延迟，避免请求过快
            if current <= end and self.day_delay > 0:
                await asyncio.sleep(self.day_delay)

        self.logger.info(
            f"[{trace_id}] {self.display_name} 历史采集完成: "
            f"{start_date}~{end_date}, 共 {len(all_items)} 条"
        )
        return all_items

    @abstractmethod
    async def _fetch_one_day(self, date_str: str) -> List[NewsItem]:
        """采集单日数据，子类必须实现"""
        raise NotImplementedError

    async def _akcall(self, func: Callable, **kwargs):
        """将同步 AKShare 调用包装为异步 (AKShare 是同步库，通过 asyncio.to_thread 避免阻塞事件循环)"""
        return await asyncio.to_thread(func, **kwargs)

    @staticmethod
    def _ak():
        """延迟获取 akshare 模块"""
        return _check_akshare()

    def _parse_date(self, date_str: str) -> Optional[datetime]:
        """解析 YYYYMMDD 或 YYYY-MM-DD 格式的日期"""
        for fmt in ("%Y%m%d", "%Y-%m-%d"):
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                continue
        return None

    def _parse_datetime(self, dt_str: str) -> Optional[datetime]:
        """解析日期时间字符串"""
        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
            "%Y%m%d",
            "%Y%m%d%H%M%S",
        ):
            try:
                return datetime.strptime(str(dt_str).strip(), fmt)
            except ValueError:
                continue
        return None
