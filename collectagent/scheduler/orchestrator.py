"""
调度器

基于分组驱动的采集调度，输出 JSONL 供 indexagent 消费。
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from collectors.multi_source import MultiSourceCollector
from collectors.sources.cninfo import DataFetchError
from collectors.types import CollectResult

logger = logging.getLogger("scheduler")


class Orchestrator:
    def __init__(self):
        self.collector = MultiSourceCollector()
        self._running = False
        self._stop_event = asyncio.Event()

    async def warmup_dedup(self, hours: int = 48):
        """从最近 JSONL 文件预热去重缓存"""
        recent_hashes = self.collector.storage.load_recent_hashes(hours=hours)
        if recent_hashes:
            self.collector.quick_dedup.seed_hashes(recent_hashes)
        logger.info("去重缓存预热完成: %d 条", len(recent_hashes))

    async def run_once(
        self,
        group: Optional[str] = None,
        since_hours: Optional[int] = None,
    ) -> Dict:
        trace_id = uuid.uuid4().hex[:8]
        logger.info(f"[{trace_id}] === Run once start ===")

        if group:
            if since_hours is None:
                since_hours = self.collector.GROUP_SINCE_HOURS.get(group, 1)
            limit = self.collector.GROUP_LIMITS.get(group, 100)
            result = await self.collector.collect_group(
                group=group,
                since_hours=since_hours,
                limit_per_source=limit,
                trace_id=trace_id,
            )
        else:
            if since_hours is None:
                since_hours = 1
            result = await self.collector.collect_all(
                since_hours=since_hours,
                trace_id=trace_id,
            )

        logger.info(
            f"[{trace_id}] === Run once done: "
            f"fetched={result.total_fetched}, "
            f"new={result.new_count}, "
            f"dup={result.duplicate_count} ==="
        )

        return {
            "total_fetched": result.total_fetched,
            "new_count": result.new_count,
            "duplicate_count": result.duplicate_count,
            "errors": result.errors,
        }

    async def run_group(self, group: str, since_hours: Optional[int] = None) -> Dict:
        if since_hours is None:
            since_hours = self.collector.GROUP_SINCE_HOURS.get(group, 1)
        return await self.run_once(group, since_hours=since_hours)

    async def run_historical(
        self,
        start_date: str,
        end_date: str,
        sources: Optional[List[str]] = None,
    ) -> Dict:
        trace_id = uuid.uuid4().hex[:8]
        logger.info(f"[{trace_id}] === 历史采集开始: {start_date} ~ {end_date} ===")

        if sources is None:
            sources = self.collector.SOURCE_GROUPS.get("historical", [])

        final_result = CollectResult()
        start = datetime.strptime(start_date, "%Y%m%d")
        end = datetime.strptime(end_date, "%Y%m%d")
        total_days = (end - start).days + 1

        active_sources = []
        for source_id in sources:
            source = self.collector._get_source(source_id)
            if not source:
                logger.warning(f"[{trace_id}] 未知源: {source_id}")
                continue
            if not hasattr(source, "fetch_history"):
                logger.warning(f"[{trace_id}] 源 {source_id} 不支持历史采集，跳过")
                continue
            active_sources.append(source)

        logger.info(
            f"[{trace_id}] 并行采集 {len(active_sources)} 个历史源: "
            f"{[s.display_name for s in active_sources]}"
        )

        async def _collect_one_source(source):
            logger.info(
                f"[{trace_id}] 开始采集 {source.display_name} "
                f"({start_date}~{end_date}, {total_days} 天)"
            )
            items = await source.fetch_history(
                start_date=start_date,
                end_date=end_date,
                trace_id=trace_id,
            )
            logger.info(f"[{trace_id}] {source.display_name} 采集完成: {len(items)} 条")
            return source, items

        results = await asyncio.gather(
            *[_collect_one_source(s) for s in active_sources],
            return_exceptions=True,
        )

        for result in results:
            if isinstance(result, DataFetchError):
                logger.error(f"[{trace_id}] 数据获取失败，终止: {result}")
                raise result
            if isinstance(result, Exception):
                logger.error(f"[{trace_id}] 历史源采集失败: {result}")
                final_result.errors.append(str(result))
                continue

            source, items = result
            fetched = len(items)
            final_result.total_fetched += fetched

            if items:
                quick_result = await self.collector.quick_dedup.quick_dedup(items, trace_id)
                unique_items, dup_items = self.collector.dedup.deduplicate_in_memory(quick_result.to_check)
                dedup_result = self.collector.dedup.check_exact_only(unique_items)

                new_items = dedup_result.new_items
                dup_count = (
                    quick_result.skipped_by_source
                    + quick_result.skipped_by_title
                    + len(dup_items)
                    + dedup_result.duplicate_count
                )
                final_result.duplicate_count += dup_count

                if new_items:
                    save_result = await self.collector.storage.save_batch(new_items, trace_id=trace_id)
                    final_result.new_count += save_result["new_count"]
                    final_result.new_ids.extend(save_result["new_ids"])
                    await self.collector.quick_dedup.batch_mark_seen(new_items, trace_id)

            logger.info(
                f"[{trace_id}] {source.display_name} 处理完成: "
                f"抓取 {fetched}, 新增 {final_result.new_count}"
            )

        logger.info(
            f"[{trace_id}] === 历史采集完成: "
            f"总抓取={final_result.total_fetched}, "
            f"新增={final_result.new_count}, "
            f"重复={final_result.duplicate_count} ==="
        )

        return {
            "total_fetched": final_result.total_fetched,
            "new_count": final_result.new_count,
            "duplicate_count": final_result.duplicate_count,
            "errors": final_result.errors,
        }

    async def run_daemon(self, interval_minutes: Optional[int] = None):
        """持续运行模式"""
        self._running = True
        self._stop_event.clear()

        # 从配置读取 JSONL 写入间隔
        from config import load_config
        output_cfg = load_config().get("output", {})
        jsonl_interval = output_cfg.get("jsonl_interval", 5)  # 默认5分钟

        try:
            if interval_minutes:
                since_hours = max(1, interval_minutes // 60 + 1)
                logger.info(
                    f"=== Daemon: 固定间隔 {interval_minutes} 分钟, "
                    f"since_hours={since_hours} ==="
                )
                while self._running:
                    try:
                        await self.run_once(since_hours=since_hours)
                    except Exception as e:
                        logger.error(f"Daemon cycle error: {e}")
                    await self._sleep_interruptible(interval_minutes * 60)
                # 退出前写入剩余数据
                self.collector.storage.save_jsonl()
            else:
                group_info = "\n".join(
                    f"  {g:20s} 每 {iv} 分钟 (since {self.collector.GROUP_SINCE_HOURS.get(g, '?')}h)"
                    for g, iv in self.collector.GROUP_INTERVALS.items()
                )
                logger.info(f"=== Daemon: 分组模式 ===\n{group_info}")
                logger.info(f"=== JSONL 写入间隔: {jsonl_interval} 分钟 ===")
                tasks = []
                for group, interval in self.collector.GROUP_INTERVALS.items():
                    since_hours = self.collector.GROUP_SINCE_HOURS.get(group, 1)
                    task = asyncio.create_task(
                        self._run_group_loop(group, interval, since_hours)
                    )
                    tasks.append(task)
                # 独立的 JSONL 定时写入任务
                tasks.append(asyncio.create_task(
                    self._jsonl_writer_loop(jsonl_interval)
                ))
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._running = False
            # 确保退出前写入剩余数据
            self.collector.storage.save_jsonl()
            logger.info("=== Daemon 已停止 ===")

    async def run_days(self, days: int) -> Dict:
        trace_id = uuid.uuid4().hex[:8]
        since_hours = days * 24
        end_date = datetime.now().strftime("%Y%m%d")
        start_date = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")

        logger.info(
            f"[{trace_id}] === 获取过去 {days} 天消息 "
            f"({start_date} ~ {end_date}) ==="
        )

        result = await self.collector.collect_all_with_history(
            since_hours=since_hours,
            limit_per_source=10000,
            trace_id=trace_id,
        )

        combined = {
            "total_fetched": result.total_fetched,
            "new_count": result.new_count,
            "duplicate_count": result.duplicate_count,
            "errors": result.errors,
        }
        logger.info(
            f"[{trace_id}] === 完成: 共采集 {combined['total_fetched']} 条, "
            f"新增 {combined['new_count']} 条 ==="
        )
        return combined

    async def _run_group_loop(self, group: str, interval_minutes: int, since_hours: int):
        while self._running:
            try:
                await self.run_once(group=group, since_hours=since_hours)
            except Exception as e:
                logger.error(f"Group {group} cycle error: {e}")
            await self._sleep_interruptible(interval_minutes * 60)

    async def _jsonl_writer_loop(self, interval_minutes: int):
        """独立定时写入 JSONL 文件"""
        await self._sleep_interruptible(interval_minutes * 60)
        while self._running:
            try:
                path = self.collector.storage.save_jsonl()
                if path:
                    logger.info(f"JSONL 定时写入: {path}")
                self.collector.cross_source_tracker.flush_expired()
            except Exception as e:
                logger.error(f"JSONL writer error: {e}")
            await self._sleep_interruptible(interval_minutes * 60)

    async def _sleep_interruptible(self, seconds: float):
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def shutdown(self):
        self._running = False
        self._stop_event.set()
        await self.collector.close()
        logger.info("Orchestrator shutdown complete")
