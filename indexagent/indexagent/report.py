"""
Markdown 报告生成

供 main.py query 和 tests/test_report.py 共用。
"""

from datetime import datetime
from pathlib import Path
from typing import Optional


def generate_report(
    items: list[dict],
    output_dir: Path,
    mode: str,
    *,
    stats: dict | None = None,
    source: str | None = None,
    last_days: int | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    index_info: dict | None = None,
) -> str:
    """生成 Markdown 报告并写入 output_dir，返回文件名"""

    tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stats = stats or {}

    lines = [
        f"# indexagent 数据报告",
        f"",
        f"- 生成时间: {now_str}",
        f"- 模式: {mode}",
    ]
    if source:
        lines.append(f"- 过滤来源: {source}")
    if last_days:
        lines.append(f"- 过滤最近: {last_days} 天")
    if start_time:
        lines.append(f"- 起始日期: {start_time}")
    if end_time:
        lines.append(f"- 结束日期: {end_time}")
    if index_info:
        lines.append(f"- 向量化条数: {index_info.get('indexed', 0)}")
        lines.append(f"- 向量化耗时: {index_info.get('elapsed', 0):.1f}s")

    # ── 统计概览 ──
    if mode == "query" and items:
        times = [it.get("publish_time", "") for it in items if it.get("publish_time")]
        q_min = min(times)[:19] if times else "?"
        q_max = max(times)[:19] if times else "?"
        lines += [
            "",
            "---",
            "",
            "## 统计概览",
            "",
            f"| 指标 | 值 |",
            f"|------|-----|",
            f"| 查询范围 | {start_time or q_min} ~ {end_time or q_max} |",
            f"| 结果条数 | {len(items):,} |",
        ]
    else:
        lines += [
            "",
            "---",
            "",
            "## 统计概览",
            "",
            f"| 指标 | 值 |",
            f"|------|-----|",
            f"| 总记录数 | {stats.get('total', 0):,} |",
            f"| 最近 7 天 | {stats.get('last_7d', 0):,} |",
            f"| 最近 30 天 | {stats.get('last_30d', 0):,} |",
            f"| 已向量化 | {stats.get('embedded', 0):,} |",
        ]
        tr = stats.get("time_range", {})
        if tr.get("min"):
            lines.append(f"| 时间范围 | {tr['min']} ~ {tr['max']} |")
        lines.append(f"| 本次查询 | {len(items):,} 条 |")

    # ── 按来源统计 ──
    by_source = stats.get("by_source", {})
    if by_source:
        lines += ["", "## 按来源统计", "", "| 来源 | 条数 |", "|------|------|"]
        for src, cnt in by_source.items():
            lines.append(f"| {src} | {cnt:,} |")

    # 本次查询的来源分布
    if items:
        query_by_source: dict[str, int] = {}
        for item in items:
            src = item.get("source", "?")
            query_by_source[src] = query_by_source.get(src, 0) + 1
        lines += ["", "## 本次查询来源分布", "", "| 来源 | 条数 |", "|------|------|"]
        for src, cnt in sorted(query_by_source.items(), key=lambda x: -x[1]):
            lines.append(f"| {src} | {cnt:,} |")

    # ── 数据列表 ──
    if items:
        lines += ["", "---", "", f"## 数据列表 ({len(items):,} 条)", ""]
        for i, item in enumerate(items, 1):
            lines.append(f"### {i}. {item.get('title', '?')}")
            lines.append("")
            meta_parts = [
                f"来源: `{item.get('source', '?')}`",
                f"时间: {item.get('publish_time', '?')[:19] if item.get('publish_time') else '?'}",
                f"分类: {item.get('category', '-')}",
                f"紧急度: {item.get('urgency', '-')}",
            ]
            lines.append("> " + " | ".join(meta_parts))
            lines.append("")

            content = item.get("content", "")
            if content:
                show = content[:300].replace("\n", " ")
                lines.append(show + ("..." if len(content) > 300 else ""))
                lines.append("")

            tags = item.get("tags", [])
            keywords = item.get("keywords", [])
            sectors = item.get("related_sectors", [])
            companies = item.get("mentioned_companies", [])
            if tags:
                lines.append(f"标签: {', '.join(str(t) for t in tags)}")
            if keywords:
                lines.append(f"关键词: {', '.join(str(k) for k in keywords)}")
            if sectors:
                lines.append(f"板块: {', '.join(str(s) for s in sectors)}")
            if companies:
                lines.append(f"公司: {', '.join(str(c) for c in companies)}")
            if tags or keywords or sectors or companies:
                lines.append("")
            lines.append("---")
            lines.append("")

    # 写入文件
    suffix = []
    if start_time:
        suffix.append(start_time[:10])
    if end_time:
        suffix.append(end_time[:10])
    if source:
        suffix.append(source)
    if last_days:
        suffix.append(f"{last_days}d")
    suffix_str = f"_{'_'.join(suffix)}" if suffix else ""
    filename = f"{mode}{suffix_str}_{tag}.md"

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / filename).write_text("\n".join(lines), encoding="utf-8")
    return filename
