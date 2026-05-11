"""
TradingAgents 感知层 — 入口

职责: 采集新闻 → 去重 → 输出 JSONL + Markdown 报告
向量存储和语义检索由 indexagent 负责

用法:
    python main.py                      # 采集所有源
    python main.py --group policy       # 只采集政策组
    python main.py --source cls         # 只采集财联社
    python main.py --hours 6            # 采集过去 6 小时
    python main.py --debug              # 开启 DEBUG 日志

    # 按天数获取
    python main.py --days 30

    # 后台持续运行
    python main.py --daemon
    python main.py --daemon --interval 60

    # 历史采集 (AKShare)
    python main.py --historical --start-date 20260401 --end-date 20260403
"""

import asyncio
import argparse
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from utils.logging_config import setup_logging
from utils.report import generate_report
from loguru import logger


async def main():
    parser = argparse.ArgumentParser(description="TradingAgents 感知层")
    parser.add_argument("--group", help="采集分组: finance_flash/policy/finance_discuss/tech_general/cctv_daily/historical")
    parser.add_argument("--source", help="采集单个源: cls/sina/gov/miit/akshare_cctv/...")
    parser.add_argument("--hours", type=int, default=1, help="采集过去N小时的消息")
    parser.add_argument("--debug", action="store_true", help="开启 DEBUG 级别日志")
    parser.add_argument("--days", type=int, help="获取过去N天的消息 (实时源+历史源)")
    parser.add_argument("--daemon", action="store_true", help="后台持续运行模式")
    parser.add_argument("--interval", type=int, help="daemon 模式采集间隔(分钟), 不指定则按分组配置")
    parser.add_argument("--historical", action="store_true", help="启用历史数据采集模式 (AKShare)")
    parser.add_argument("--start-date", help="历史采集起始日期 (YYYYMMDD)")
    parser.add_argument("--end-date", help="历史采集结束日期 (YYYYMMDD)")
    parser.add_argument("--sources", help="指定历史源，逗号分隔: cninfo,eastmoney_notice,cctv,baidu_finance")

    args = parser.parse_args()
    setup_logging(level="DEBUG" if args.debug else "INFO")

    from scheduler.orchestrator import Orchestrator

    orch = Orchestrator()

    # 预热去重缓存（从最近 JSONL 文件加载）
    await orch.warmup_dedup()

    try:
        if args.daemon:
            await _run_daemon(orch, args)
        elif args.days:
            await _run_days(orch, args)
        elif args.historical:
            await _run_historical(orch, args)
        elif args.source:
            await _run_source(orch, args)
        elif args.group:
            await _run_group(orch, args)
        else:
            await _run_all(orch, args)
    finally:
        await orch.shutdown()


async def _run_daemon(orch, args):
    logger.info("启动持续运行模式")
    try:
        await orch.run_daemon(interval_minutes=args.interval)
    except KeyboardInterrupt:
        logger.info("收到中断信号，正在停止...")


async def _run_days(orch, args):
    logger.info("获取过去 {} 天的消息", args.days)
    try:
        result = await orch.run_days(days=args.days)
        print_summary(f"过去 {args.days} 天", result)
    except SystemExit as e:
        logger.error("数据获取失败 (exit code {})", e.code)
        raise
    except KeyboardInterrupt:
        logger.warning("用户中断")
    finally:
        # 输出 JSONL
        jsonl_path = orch.collector.storage.save_jsonl()
        if jsonl_path:
            logger.info("JSONL: {}", jsonl_path)
        # 生成报告
        items = orch.collector.storage.get_all_items()
        if items:
            generate_report(items, mode="days", days=args.days)


async def _run_historical(orch, args):
    if not args.start_date or not args.end_date:
        logger.error("历史模式需要 --start-date 和 --end-date 参数")
        return

    sources = None
    if args.sources:
        sources = [s.strip() for s in args.sources.split(",")]

    logger.info("历史采集: {} ~ {}, sources={}", args.start_date, args.end_date, sources or "全部历史源")
    try:
        result = await orch.run_historical(
            start_date=args.start_date,
            end_date=args.end_date,
            sources=sources,
        )
        print_summary(f"历史采集: {args.start_date}~{args.end_date}", result)
    except SystemExit:
        logger.error("数据获取失败")
        raise
    except KeyboardInterrupt:
        logger.warning("用户中断")
    finally:
        jsonl_path = orch.collector.storage.save_jsonl()
        if jsonl_path:
            logger.info("JSONL: {}", jsonl_path)
        items = orch.collector.storage.get_all_items()
        if items:
            generate_report(items, mode="historical")


async def _run_source(orch, args):
    from datetime import datetime, timedelta

    logger.info("采集单个源: {}", args.source)
    since = datetime.now() - timedelta(hours=args.hours)
    result = await orch.collector.collect_source(source_id=args.source, since=since)
    print_summary(f"源: {args.source}", result)

    jsonl_path = orch.collector.storage.save_jsonl()
    if jsonl_path:
        logger.info("JSONL: {}", jsonl_path)
    items = orch.collector.storage.get_all_items()
    if items:
        generate_report(items, mode=args.source)


async def _run_group(orch, args):
    logger.info("采集分组: {}", args.group)
    result = await orch.run_group(args.group, since_hours=args.hours)
    print_summary(f"分组: {args.group}", result)

    jsonl_path = orch.collector.storage.save_jsonl()
    if jsonl_path:
        logger.info("JSONL: {}", jsonl_path)
    items = orch.collector.storage.get_all_items()
    if items:
        generate_report(items, mode=args.group)


async def _run_all(orch, args):
    logger.info("采集全部源")
    result = await orch.run_once(since_hours=args.hours)
    print_summary("全量采集", result)

    jsonl_path = orch.collector.storage.save_jsonl()
    if jsonl_path:
        logger.info("JSONL: {}", jsonl_path)
    items = orch.collector.storage.get_all_items()
    if items:
        generate_report(items, mode="all")


def print_summary(title: str, result):
    if isinstance(result, dict):
        total = result["total_fetched"]
        new = result["new_count"]
        dup = result["duplicate_count"]
        errors = result.get("errors", [])
    else:
        total = result.total_fetched
        new = result.new_count
        dup = result.duplicate_count
        errors = result.errors

    print(f"\n{'='*60}")
    print(f" {title}")
    print(f"  抓取: {total}  新增: {new}  重复: {dup}")
    if errors:
        print(f"  错误: {errors}")


if __name__ == "__main__":
    asyncio.run(main())
