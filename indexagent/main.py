"""
indexagent CLI 入口

用法:
  python main.py run                                      # 一键导入 + 向量化（从配置目录读取）
  python main.py ingest                                   # 从配置目录导入 JSONL
  python main.py ingest --jsonl data/news.jsonl           # 指定文件导入
  python main.py ingest --stdin < data.jsonl              # 管道导入
  python main.py index                                    # 构建向量索引
  python main.py watch                                    # 持续监控自动入库
  python main.py search --query "新能源汽车" --mode hybrid  # 混合搜索
  python main.py stats                                    # 数据库统计
"""

import asyncio
import json
import sys
from pathlib import Path

import click
from loguru import logger

from indexagent.config import load_config
from indexagent.logging_config import setup_logging
from indexagent.ingest import ingest_batch, ingest_jsonl, ingest_stdin, get_stats
from indexagent.vector_store import VectorStore
from indexagent.hybrid_search import HybridSearch
from indexagent.watcher import Watcher


@click.group()
@click.option("--config", "-c", default=None, help="配置文件路径 (YAML)")
@click.pass_context
def cli(ctx, config):
    """indexagent — 财经新闻索引与语义检索引擎"""
    setup_logging()
    ctx.ensure_object(dict)
    ctx.obj["config"] = load_config(config)


@cli.command()
@click.option("--jsonl", "jsonl_path", default=None, help="JSONL 文件路径（不指定则扫描配置目录）")
@click.option("--stdin", "use_stdin", is_flag=True, help="从标准输入读取")
@click.option("--db", "db_path", default=None, help="数据库路径")
@click.pass_context
def ingest(ctx, jsonl_path, use_stdin, db_path):
    """导入新闻数据到 SQLite"""
    cfg = ctx.obj["config"]
    db = db_path or cfg.db_path

    async def _run():
        if use_stdin:
            result = await ingest_stdin(db, cfg.journal_mode)
        elif jsonl_path:
            result = await ingest_jsonl(db, jsonl_path, cfg.journal_mode)
        else:
            # 从配置目录自动扫描所有 JSONL
            from pathlib import Path
            watch_dir = Path(cfg.watch_dir) if cfg.watch_dir else Path(cfg.data_dir) / "raw"
            jsonl_files = sorted(watch_dir.glob("collect_*.jsonl"))
            if not jsonl_files:
                click.echo(f"未找到 JSONL 文件: {watch_dir}")
                sys.exit(1)
            total = {"inserted": 0, "skipped": 0}
            for f in jsonl_files:
                r = await ingest_jsonl(db, str(f), cfg.journal_mode)
                total["inserted"] += r.get("inserted", 0)
                total["skipped"] += r.get("skipped", 0)
                click.echo(f"  {f.name}: inserted={r.get('inserted', 0)}, skipped={r.get('skipped', 0)}")
            result = total

        click.echo(json.dumps(result, ensure_ascii=False, indent=2))

    asyncio.run(_run())


@cli.command()
@click.option("--db", "db_path", default=None, help="数据库路径")
@click.pass_context
def index(ctx, db_path):
    """构建向量索引（增量：只处理新增数据）"""
    cfg = ctx.obj["config"]
    db = db_path or cfg.db_path

    async def _run():
        store = VectorStore(cfg)
        store.load()
        count = await store.build_index(db)
        store.save()
        click.echo(f"Indexed {count} new vectors")

    asyncio.run(_run())


@cli.command()
@click.option("--query", "-q", required=True, help="搜索查询")
@click.option("--mode", type=click.Choice(["keyword", "vector", "hybrid", "time", "entity"]),
              default="hybrid", help="搜索模式")
@click.option("--start", "start_time", default=None, help="开始时间 (ISO8601)")
@click.option("--end", "end_time", default=None, help="结束时间 (ISO8601)")
@click.option("--source", default=None, help="来源过滤")
@click.option("--category", default=None, help="分类过滤")
@click.option("--top-k", default=20, help="返回数量")
@click.option("--alpha", default=0.7, help="向量权重 (0=纯关键词, 1=纯向量)")
@click.option("--company", default=None, help="公司名 (实体搜索)")
@click.option("--sector", default=None, help="板块名 (实体搜索)")
@click.option("--person", default=None, help="人物名 (实体搜索)")
@click.option("--db", "db_path", default=None, help="数据库路径")
@click.pass_context
def search(ctx, query, mode, start_time, end_time, source, category,
           top_k, alpha, company, sector, person, db_path):
    """搜索新闻"""
    cfg = ctx.obj["config"]
    db = db_path or cfg.db_path

    async def _run():
        engine = HybridSearch(cfg)
        results = []

        if mode == "keyword":
            results = await engine.search_by_keyword(db, query, limit=top_k)
        elif mode == "vector":
            results = await engine.search_by_vector(query, top_k=top_k)
        elif mode == "hybrid":
            results = await engine.hybrid_search(
                db, query,
                start_time=start_time, end_time=end_time,
                source=source, category=category,
                top_k=top_k, alpha=alpha,
            )
        elif mode == "time":
            results = await engine.search_by_time(
                db, start_time=start_time, end_time=end_time,
                source=source, category=category,
                limit=top_k,
            )
        elif mode == "entity":
            results = await engine.search_by_entity(
                db, company=company, sector=sector, person=person,
                start_time=start_time, end_time=end_time,
                limit=top_k,
            )

        # 输出结果
        for i, item in enumerate(results, 1):
            score_fields = ["_vector_score", "_hybrid_score", "rank"]
            scores = {k: f"{v:.4f}" for k, v in item.items() if k in score_fields and v is not None}
            score_str = f" [{', '.join(f'{k}={v}' for k, v in scores.items())}]" if scores else ""
            click.echo(f"{i}. [{item.get('publish_time', '?')[:10]}] "
                       f"[{item.get('source', '?')}] "
                       f"{item.get('title', '?')[:80]}"
                       f"{score_str}")

        click.echo(f"\n共 {len(results)} 条结果")

    asyncio.run(_run())


@cli.command()
@click.option("--start", "start_time", default=None, help="开始日期 (YYYY-MM-DD)")
@click.option("--end", "end_time", default=None, help="结束日期 (YYYY-MM-DD)")
@click.option("--source", default=None, help="来源过滤")
@click.option("--category", default=None, help="分类过滤")
@click.option("--format", "output_format", type=click.Choice(["report", "table", "json", "jsonl"]),
              default="report", help="输出格式 (默认 report: 生成 Markdown 报告)")
@click.option("--output", "-o", default=None, help="输出到文件（仅 json/jsonl 格式有效）")
@click.option("--db", "db_path", default=None, help="数据库路径")
@click.pass_context
def query(ctx, start_time, end_time, source, category, output_format, output, db_path):
    """按日期范围查询所有消息，默认生成 Markdown 报告"""
    cfg = ctx.obj["config"]
    db = db_path or cfg.db_path

    if not start_time and not end_time and not source:
        click.echo("请至少指定 --start, --end 或 --source 之一")
        sys.exit(1)

    if start_time:
        start_time = start_time + " 00:00:00" if len(start_time) == 10 else start_time
    if end_time:
        end_time = end_time + " 23:59:59" if len(end_time) == 10 else end_time

    async def _run():
        engine = HybridSearch(cfg)
        items = await engine.query_by_date(
            db, start_time=start_time, end_time=end_time,
            source=source, category=category,
        )

        if output_format == "report":
            # 生成 Markdown 报告到 tests/report/
            from indexagent.report import generate_report
            report_dir = Path(__file__).parent / "tests" / "report"
            filename = generate_report(
                items, report_dir, "query",
                start_time=start_time, end_time=end_time,
                source=source,
            )
            click.echo(f"共 {len(items):,} 条, 报告: tests/report/{filename}")
            return

        # 序列化用的 key 白名单（去掉内部字段）
        dump_keys = [c for c in items[0].keys() if not c.startswith("_")] if items else []

        if output_format == "table":
            lines = []
            for i, item in enumerate(items, 1):
                lines.append(
                    f"{i}. [{item.get('publish_time', '?')[:16]}] "
                    f"[{item.get('source', '?')}] "
                    f"{item.get('title', '?')}"
                )
            text = "\n".join(lines) + f"\n\n共 {len(items)} 条"

        elif output_format == "json":
            clean = [{k: item.get(k) for k in dump_keys} for item in items]
            text = json.dumps(clean, ensure_ascii=False, indent=2)

        elif output_format == "jsonl":
            parts = []
            for item in items:
                clean = {k: item.get(k) for k in dump_keys}
                parts.append(json.dumps(clean, ensure_ascii=False))
            text = "\n".join(parts)

        if output:
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_text(text, encoding="utf-8")
            click.echo(f"已写入 {len(items)} 条到 {output}")
        else:
            click.echo(text)

    asyncio.run(_run())


@cli.command()
@click.option("--db", "db_path", default=None, help="数据库路径")
@click.pass_context
def stats(ctx, db_path):
    """数据库统计信息"""
    cfg = ctx.obj["config"]
    db = db_path or cfg.db_path

    async def _run():
        s = await get_stats(db)
        click.echo(f"总记录数: {s['total']}")
        click.echo(f"最近 7 天: {s['last_7d']}")
        click.echo(f"最近 30 天: {s['last_30d']}")
        click.echo(f"已向量化: {s['embedded']}")
        if s.get("time_range", {}).get("min"):
            click.echo(f"时间范围: {s['time_range']['min']} ~ {s['time_range']['max']}")
        click.echo("\n按来源:")
        for src, cnt in s.get("by_source", {}).items():
            click.echo(f"  {src}: {cnt}")

    asyncio.run(_run())


@cli.command()
@click.option("--interval", default=30, help="扫描间隔（秒）")
@click.option("--report", is_flag=True, help="每轮处理后自动生成 Markdown 报告")
@click.pass_context
def watch(ctx, interval, report):
    """监控目录，自动导入新 JSONL + 构建向量索引"""
    cfg = ctx.obj["config"]
    cfg.watch_interval = interval

    async def _run():
        watcher = Watcher(cfg, report=report)
        try:
            await watcher.run()
        except KeyboardInterrupt:
            watcher.stop()

    asyncio.run(_run())


@cli.command()
@click.pass_context
def run(ctx):
    """一键：导入 JSONL + 构建向量索引（从配置目录读取）"""
    cfg = ctx.obj["config"]
    from pathlib import Path as P
    import shutil

    watch_dir = P(cfg.watch_dir) if cfg.watch_dir else P(cfg.data_dir) / "raw"
    archive_dir = watch_dir / "archive"
    processing_dir = P(cfg.processing_dir)
    processing_dir.mkdir(parents=True, exist_ok=True)
    archive_dir.mkdir(parents=True, exist_ok=True)

    # 恢复 processing/ 中残留的文件 + 扫描 raw/ 中的新文件
    stale_files = sorted(processing_dir.glob("collect_*.jsonl"))
    raw_files = sorted(watch_dir.glob("collect_*.jsonl"))
    all_files = stale_files + raw_files

    if not all_files:
        click.echo(f"未找到 JSONL 文件: {watch_dir}")
        return

    async def _run():
        # 1. 将 raw/ 中的文件移入 processing/
        processing_paths = list(stale_files)
        for f in raw_files:
            dest = processing_dir / f.name
            shutil.move(str(f), str(dest))
            processing_paths.append(dest)

        # 2. Ingest
        total_inserted = 0
        for f in processing_paths:
            r = await ingest_jsonl(cfg.db_path, str(f), cfg.journal_mode)
            inserted = r.get("inserted", 0)
            total_inserted += inserted
            click.echo(f"  Ingest {f.name}: +{inserted}")

        # 3. Build index
        store = VectorStore(cfg)
        store.load()
        indexed = await store.build_index(cfg.db_path)
        store.save()
        click.echo(f"  Indexed {indexed} new vectors")

        # 4. Archive
        for f in processing_paths:
            dest = archive_dir / f.name
            shutil.move(str(f), str(dest))
            click.echo(f"  Archived {f.name}")

        click.echo(f"\n完成: 导入 {total_inserted} 条, 向量化 {indexed} 条")

    asyncio.run(_run())


if __name__ == "__main__":
    cli()
