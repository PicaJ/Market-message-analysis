"""
新闻采集器框架

基于 StockAgent 的 BaseNewsCollector，调整为独立运行（无 StockAgent 依赖）。
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional, Type
from datetime import datetime, timedelta

from config import load_config

from .types import NewsItem, NewsSource, CollectResult
from .dedup.engine import DeduplicationEngine, QuickDeduplicator
from .storage import NewsStorage
from .sources.base import BaseSource
from monitors.cross_source import CrossSourceTracker


def _is_realtime_source(source_class):
    """判断是否为实时源 (排除需要 akshare 的历史源)"""
    try:
        from .sources.akshare_base import AsyncAkshareSource
        return not issubclass(source_class, AsyncAkshareSource)
    except ImportError:
        return True


class BaseNewsCollector:
    SOURCE_CLASSES: Dict[str, Type[BaseSource]] = {}
    SOURCE_GROUPS: Dict[str, List[str]] = {}

    def __init__(
        self,
        storage: Optional[NewsStorage] = None,
        dedup_engine: Optional[DeduplicationEngine] = None,
        quick_dedup: Optional[QuickDeduplicator] = None,
    ):
        # 从配置读取
        config = load_config()
        collector_cfg = config.get("collector", {})
        self.MAX_CONCURRENT = collector_cfg.get("max_concurrent", 5)
        self.HISTORY_THRESHOLD_HOURS = collector_cfg.get("history_threshold_hours", 48)

        self.storage = storage or NewsStorage()
        self.dedup = dedup_engine or DeduplicationEngine()
        self.quick_dedup = quick_dedup or QuickDeduplicator()
        self.cross_source_tracker = CrossSourceTracker()
        self.logger = logging.getLogger(f"collector.{self.__class__.__name__}")
        self._sources: Dict[str, BaseSource] = {}
        self._semaphore = asyncio.Semaphore(self.MAX_CONCURRENT)

    def _get_source(self, source_id: str) -> Optional[BaseSource]:
        if source_id not in self._sources:
            source_class = self.SOURCE_CLASSES.get(source_id)
            if source_class:
                self._sources[source_id] = source_class()
        return self._sources.get(source_id)

    async def _bounded_collect(
        self,
        source_id: str,
        since: Optional[datetime],
        limit: int,
        save_to_db: bool,
        trace_id: Optional[str],
    ) -> CollectResult:
        """受信号量约束的采集 (限制并发度)"""
        async with self._semaphore:
            return await self.collect_source(
                source_id=source_id,
                since=since,
                limit=limit,
                save_to_db=save_to_db,
                trace_id=trace_id,
            )

    async def collect_all(
        self,
        since_hours: Optional[int] = None,
        limit_per_source: int = 100,
        save_to_db: bool = True,
        trace_id: Optional[str] = None,
    ) -> CollectResult:
        self.logger.info(f"[{trace_id}] Starting collect all sources...")
        start_time = datetime.now()

        since = None
        if since_hours:
            since = datetime.now() - timedelta(hours=since_hours)

        tasks = []
        for source_id, source_class in self.SOURCE_CLASSES.items():
            if not _is_realtime_source(source_class):
                continue
            tasks.append(self._bounded_collect(
                source_id=source_id,
                since=since,
                limit=limit_per_source,
                save_to_db=save_to_db,
                trace_id=trace_id,
            ))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        final_result = CollectResult()
        for result in results:
            if isinstance(result, Exception):
                self.logger.error(f"[{trace_id}] Source error: {result}")
                final_result.errors.append(str(result))
            elif isinstance(result, CollectResult):
                final_result = final_result.merge(result)

        elapsed = (datetime.now() - start_time).total_seconds() * 1000
        final_result.elapsed_ms = elapsed

        self.logger.info(
            f"[{trace_id}] Collect all done: "
            f"fetched={final_result.total_fetched}, "
            f"new={final_result.new_count}, "
            f"dup={final_result.duplicate_count}, "
            f"time={elapsed:.0f}ms"
        )
        return final_result

    async def collect_all_with_history(
        self,
        since_hours: Optional[int] = None,
        limit_per_source: int = 100,
        save_to_db: bool = True,
        trace_id: Optional[str] = None,
    ) -> CollectResult:
        """
        采集所有源，对于支持 fetch_history 的源使用历史模式获取完整数据

        当 since_hours 较大（> 48小时）时，支持 fetch_history 的源会调用历史接口
        获取完整的历史数据，而不是仅通过 fetch() 获取最近的数据
        """
        self.logger.info(f"[{trace_id}] Starting collect all with history support...")
        start_time = datetime.now()

        since = None
        if since_hours:
            since = datetime.now() - timedelta(hours=since_hours)

        # 判断是否需要进行历史采集（超过阈值）
        need_history = since_hours and since_hours > self.HISTORY_THRESHOLD_HOURS
        if need_history:
            end_date = datetime.now().strftime("%Y%m%d")
            start_date = (datetime.now() - timedelta(hours=since_hours)).strftime("%Y%m%d")
            self.logger.info(f"[{trace_id}] History mode: {start_date} ~ {end_date}")

        tasks = []
        for source_id, source_class in self.SOURCE_CLASSES.items():
            if not _is_realtime_source(source_class):
                continue

            source = self._get_source(source_id)
            if not source:
                continue

            # 如果支持 fetch_history 且需要历史数据，使用历史模式
            if need_history and hasattr(source, "fetch_history"):
                tasks.append(self._bounded_collect_history(
                    source_id=source_id,
                    start_date=start_date,
                    end_date=end_date,
                    save_to_db=save_to_db,
                    trace_id=trace_id,
                ))
            else:
                tasks.append(self._bounded_collect(
                    source_id=source_id,
                    since=since,
                    limit=limit_per_source,
                    save_to_db=save_to_db,
                    trace_id=trace_id,
                ))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        final_result = CollectResult()
        for result in results:
            if isinstance(result, Exception):
                self.logger.error(f"[{trace_id}] Source error: {result}")
                final_result.errors.append(str(result))
            elif isinstance(result, CollectResult):
                final_result = final_result.merge(result)

        elapsed = (datetime.now() - start_time).total_seconds() * 1000
        final_result.elapsed_ms = elapsed

        self.logger.info(
            f"[{trace_id}] Collect all with history done: "
            f"fetched={final_result.total_fetched}, "
            f"new={final_result.new_count}, "
            f"dup={final_result.duplicate_count}, "
            f"time={elapsed:.0f}ms"
        )
        return final_result

    async def _bounded_collect_history(
        self,
        source_id: str,
        start_date: str,
        end_date: str,
        save_to_db: bool,
        trace_id: Optional[str],
    ) -> CollectResult:
        """受信号量约束的历史采集"""
        async with self._semaphore:
            return await self.collect_source_history(
                source_id=source_id,
                start_date=start_date,
                end_date=end_date,
                save_to_db=save_to_db,
                trace_id=trace_id,
            )

    async def collect_source_history(
        self,
        source_id: str,
        start_date: str,
        end_date: str,
        save_to_db: bool = True,
        trace_id: Optional[str] = None,
    ) -> CollectResult:
        """采集单个源的历史数据"""
        result = CollectResult(source=source_id)
        start_time = datetime.now()

        source = self._get_source(source_id)
        if not source:
            result.success = False
            result.errors.append(f"Unknown source: {source_id}")
            return result

        if not hasattr(source, "fetch_history"):
            result.success = False
            result.errors.append(f"Source {source_id} does not support fetch_history")
            return result

        try:
            items = await source.fetch_history(
                start_date=start_date,
                end_date=end_date,
                trace_id=trace_id,
            )
            result.total_fetched = len(items)

            if not items:
                return result

            # 快速去重
            quick_result = await self.quick_dedup.quick_dedup(items, trace_id)
            items_to_check = quick_result.to_check

            # 内存去重
            unique_items, dup_items = self.dedup.deduplicate_in_memory(items_to_check)

            # 历史源使用精确去重（避免标题相似度去重误杀不同公司的相似标题）
            dedup_result = self.dedup.check_exact_only(unique_items)

            result.duplicate_count = (
                quick_result.skipped_by_source
                + quick_result.skipped_by_title
                + len(dup_items)
                + dedup_result.duplicate_count
            )

            new_items = dedup_result.new_items

            if save_to_db and new_items:
                save_result = await self.storage.save_batch(
                    new_items, trace_id=trace_id
                )
                result.new_count = save_result["new_count"]
                result.new_ids = save_result["new_ids"]
                await self.quick_dedup.batch_mark_seen(new_items, trace_id)
            else:
                result.new_count = len(new_items)

            result.elapsed_ms = (datetime.now() - start_time).total_seconds() * 1000

        except Exception as e:
            self.logger.error(f"[{trace_id}] Collect history {source_id} error: {e}")
            result.success = False
            result.errors.append(str(e))

        return result

    async def collect_source(
        self,
        source_id: str,
        since: Optional[datetime] = None,
        limit: int = 100,
        save_to_db: bool = True,
        trace_id: Optional[str] = None,
    ) -> CollectResult:
        result = CollectResult(source=source_id)
        start_time = datetime.now()

        source = self._get_source(source_id)
        if not source:
            result.success = False
            result.errors.append(f"Unknown source: {source_id}")
            return result

        try:
            items = await source.fetch(since=since, limit=limit, trace_id=trace_id)
            result.total_fetched = len(items)

            if len(items) >= limit:
                self.logger.warning(
                    f"[{trace_id}] [{source.display_name}] 已达 limit={limit} 上限，"
                    f"可能存在未获取的消息 (实际获取 {len(items)} 条)"
                )

            if not items:
                return result

            # 快速去重
            quick_result = await self.quick_dedup.quick_dedup(items, trace_id)
            items_to_check = quick_result.to_check

            # 内存去重
            unique_items, dup_items = self.dedup.deduplicate_in_memory(items_to_check)

            # 标题相似度去重
            dedup_result = self.dedup.check_new_batch(unique_items)

            result.duplicate_count = (
                quick_result.skipped_by_source
                + quick_result.skipped_by_title
                + len(dup_items)
                + dedup_result.duplicate_count
            )
            result.similar_count = len(dedup_result.similar_items)

            new_items = dedup_result.new_items

            self.cross_source_tracker.feed(new_items, dedup_result.similar_items)

            if save_to_db and new_items:
                save_result = await self.storage.save_batch(
                    new_items, trace_id=trace_id
                )
                result.new_count = save_result["new_count"]
                result.new_ids = save_result["new_ids"]
                await self.quick_dedup.batch_mark_seen(new_items, trace_id)
            else:
                result.new_count = len(new_items)

            result.elapsed_ms = (datetime.now() - start_time).total_seconds() * 1000

        except Exception as e:
            self.logger.error(f"[{trace_id}] Collect {source_id} error: {e}")
            result.success = False
            result.errors.append(str(e))

        return result

    async def collect_group(
        self,
        group: str,
        since_hours: Optional[int] = None,
        since: Optional[datetime] = None,
        limit_per_source: int = 100,
        save_to_db: bool = True,
        trace_id: Optional[str] = None,
    ) -> CollectResult:
        source_ids = self.SOURCE_GROUPS.get(group, [])
        if not source_ids:
            result = CollectResult(source=group, success=False)
            result.errors.append(f"Unknown group: {group}")
            return result

        if since is None and since_hours:
            since = datetime.now() - timedelta(hours=since_hours)

        tasks = []
        for source_id in source_ids:
            tasks.append(self._bounded_collect(
                source_id=source_id,
                since=since,
                limit=limit_per_source,
                save_to_db=save_to_db,
                trace_id=trace_id,
            ))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        final_result = CollectResult(source=group)
        for result in results:
            if isinstance(result, Exception):
                final_result.errors.append(str(result))
            elif isinstance(result, CollectResult):
                final_result = final_result.merge(result)
        return final_result

    async def close(self):
        for source in self._sources.values():
            await source.close()
        self._sources.clear()
        await BaseSource.close_shared()
