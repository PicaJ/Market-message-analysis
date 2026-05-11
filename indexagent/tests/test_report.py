"""
indexagent 测试 + 报告

用法:
    # 1. 快速索引模式: 导入少量数据到向量库，然后生成报告
    python tests/test_report.py --index --limit 200

    # 2. 报告模式: 读取向量库中所有数据，生成完整报告（不做写入）
    python tests/test_report.py --report
    python tests/test_report.py --report --source cls
    python tests/test_report.py --report --last 7

    # 3. 日期查询模式: 从向量库中按日期范围获取所有消息并输出报告
    python tests/test_report.py --query --start 2026-05-01 --end 2026-05-07
    python tests/test_report.py --query --start 2026-04-01 --end 2026-04-30 --source cls
    python tests/test_report.py --query --start 2026-05-07

报告输出到 tests/report/ 目录。
"""

import asyncio
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

INDEXAGENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, INDEXAGENT)

REPORT_DIR = Path(INDEXAGENT) / "tests" / "report"


# ── 数据查询（公共） ──────────────────────────────────────


async def _query_items(
    db_path: str,
    *,
    source: str | None = None,
    last_days: int | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    limit: int = 0,
) -> list[dict]:
    from indexagent.hybrid_search import _COLUMNS, _COL_LIST, _parse_row
    from indexagent.schema import get_db

    db = await get_db(db_path)
    try:
        conditions = []
        params: list = []

        if source:
            conditions.append("source = ?")
            params.append(source)
        if start_time:
            conditions.append("publish_time >= ?")
            params.append(start_time)
        if end_time:
            conditions.append("publish_time <= ?")
            params.append(end_time)
        if last_days and not start_time:
            cutoff = (datetime.now() - timedelta(days=last_days)).strftime("%Y-%m-%d")
            conditions.append("publish_time >= ?")
            params.append(cutoff)

        where = " AND ".join(conditions) if conditions else "1=1"
        sql = f"SELECT {_COLUMNS} FROM news_items WHERE {where} ORDER BY publish_time DESC"
        if limit > 0:
            sql += f" LIMIT {limit}"

        async with db.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [_parse_row(_COL_LIST, r) for r in rows]
    finally:
        await db.close()


# ── 模式 1: 快速索引 + 报告 ─────────────────────────────


async def do_index(limit: int):
    from indexagent.config import load_config
    from indexagent.vector_store import VectorStore
    from indexagent.ingest import get_stats
    from indexagent.report import generate_report

    cfg = load_config()

    print(f"=== 索引模式: 向量化 {limit} 条 ===")
    print(f"数据库: {cfg.db_path}")
    print()

    store = VectorStore(cfg)
    store.load()

    t0 = time.time()
    indexed = await store.build_index(cfg.db_path, limit=limit)
    elapsed = time.time() - t0

    store.save()
    print(f"向量化: {indexed} 条, 耗时: {elapsed:.1f}s")
    print(f"FAISS 总向量数: {store.index.ntotal}")

    stats = await get_stats(cfg.db_path)
    items = await _query_items(cfg.db_path, limit=limit)

    print()
    filename = generate_report(
        items, REPORT_DIR, "index",
        stats=stats,
        index_info={"indexed": indexed, "elapsed": elapsed},
    )
    print(f"\n完成: 索引 {indexed} 条, 报告 {filename}")


# ── 模式 2: 全量/过滤报告 ────────────────────────────────


async def do_report(source: str | None, last_days: int | None):
    from indexagent.config import load_config
    from indexagent.ingest import get_stats
    from indexagent.report import generate_report

    cfg = load_config()
    print(f"=== 报告模式 ===")
    print(f"数据库: {cfg.db_path}")
    if source:
        print(f"过滤来源: {source}")
    if last_days:
        print(f"过滤最近: {last_days} 天")
    print()

    stats = await get_stats(cfg.db_path)
    items = await _query_items(cfg.db_path, source=source, last_days=last_days)

    print(f"读取到 {len(items)} 条数据")
    filename = generate_report(
        items, REPORT_DIR, "report",
        stats=stats,
        source=source, last_days=last_days,
    )
    print(f"\n完成: 报告 {filename}")


# ── 模式 3: 日期查询 ──────────────────────────────────────


async def do_query(
    start_time: str | None,
    end_time: str | None,
    source: str | None,
):
    from indexagent.config import load_config
    from indexagent.report import generate_report

    cfg = load_config()
    print(f"=== 日期查询模式 ===")
    print(f"数据库: {cfg.db_path}")
    if start_time:
        print(f"起始: {start_time}")
    if end_time:
        print(f"结束: {end_time}")
    if source:
        print(f"来源: {source}")

    t0 = time.time()
    items = await _query_items(
        cfg.db_path,
        start_time=start_time, end_time=end_time,
        source=source,
    )
    elapsed = time.time() - t0
    print(f"查询到 {len(items):,} 条, 耗时 {elapsed:.2f}s")

    print()
    filename = generate_report(
        items, REPORT_DIR, "query",
        start_time=start_time, end_time=end_time,
        source=source,
    )
    print(f"\n完成: {len(items):,} 条, 报告 {filename}")


# ── 入口 ──────────────────────────────────────────────────


def main():
    import argparse

    parser = argparse.ArgumentParser(description="indexagent 测试 + 报告")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--index", action="store_true", help="索引模式: 写入少量数据到向量库并生成报告")
    group.add_argument("--report", action="store_true", help="报告模式: 读取向量库数据生成报告")
    group.add_argument("--query", action="store_true", help="日期查询模式: 按日期范围获取所有消息")

    parser.add_argument("--limit", type=int, default=200, help="索引模式: 向量化条数 (默认 200)")
    parser.add_argument("--source", default=None, help="按来源过滤")
    parser.add_argument("--last", type=int, default=None, dest="last_days", help="报告模式: 最近 N 天")
    parser.add_argument("--start", default=None, dest="start_time", help="日期查询: 起始日期 (YYYY-MM-DD)")
    parser.add_argument("--end", default=None, dest="end_time", help="日期查询: 结束日期 (YYYY-MM-DD)")

    args = parser.parse_args()

    if args.index:
        asyncio.run(do_index(args.limit))
    elif args.query:
        if not args.start_time and not args.end_time and not args.source:
            parser.error("日期查询模式需要至少指定 --start, --end 或 --source")
        start = args.start_time
        end = args.end_time
        if start and len(start) == 10:
            start += " 00:00:00"
        if end and len(end) == 10:
            end += " 23:59:59"
        asyncio.run(do_query(start, end, args.source))
    else:
        asyncio.run(do_report(args.source, args.last_days))


if __name__ == "__main__":
    main()
