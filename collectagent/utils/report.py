"""
采集报告生成器

将 storage 中的原始数据按源分组输出到控制台和文件。
支持按 7 天分片生成多文件报告。
"""

import json
from pathlib import Path
from datetime import datetime, timedelta
from typing import List, Dict, Optional


REPORT_DIR = Path(__file__).resolve().parent.parent / "reports"
CHUNK_DAYS = 7


def generate_report(
    items: List[Dict],
    mode: str = "all",
    days: Optional[int] = None,
) -> str:
    """
    生成报告，返回文件路径 (多文件时逗号分隔)。

    items: storage.get_all_items() 的原始数据
    mode: 采集模式 (all/group名/source名/days)，用于报告标题
    days: 跨天数，>0 时按 7 天分片，文件名为 report_[年]_[起始月日]_[终止月日].md
    """
    if not items:
        return ""

    # 多天模式: 按 7 天分片
    if days and days > 0:
        return _generate_chunked_reports(items, mode, days)

    # 单次采集: 原有逻辑
    return _generate_single_report(items, mode)


def _generate_chunked_reports(items: List[Dict], mode: str, days: int) -> str:
    """按 7 天分片生成多文件报告"""
    now = datetime.now()
    start_date = now - timedelta(days=days)

    # 按 publish_time 分桶
    chunks: List[tuple] = []  # (chunk_start, chunk_end, items)
    chunk_start = start_date

    while chunk_start < now:
        chunk_end = min(chunk_start + timedelta(days=CHUNK_DAYS), now)
        chunk_items = []
        for item in items:
            pt = item.get("publish_time")
            if pt is None:
                continue
            # 统一为 datetime 比较
            if isinstance(pt, str):
                try:
                    pt = datetime.fromisoformat(pt[:19])
                except (ValueError, TypeError):
                    continue
            if chunk_start <= pt < chunk_end:
                chunk_items.append(item)

        if chunk_items:
            chunks.append((chunk_start, chunk_end, chunk_items))
        chunk_start = chunk_end

    # 无 publish_time 的条目归入最后一片
    no_time_items = [i for i in items if not i.get("publish_time")]
    if no_time_items and chunks:
        chunks[-1][2].extend(no_time_items)
    elif no_time_items:
        # 只有无时间条目的兜底
        chunks.append((start_date, now, no_time_items))

    if not chunks:
        return ""

    # 逐片生成
    REPORT_DIR.mkdir(exist_ok=True)
    paths = []
    for chunk_start, chunk_end, chunk_items in chunks:
        filename = (
            f"report_{chunk_start.strftime('%Y')}"
            f"_{chunk_start.strftime('%m%d')}"
            f"_{chunk_end.strftime('%m%d')}.md"
        )
        filepath = REPORT_DIR / filename

        report_text = _build_report_text(
            items=chunk_items,
            mode=mode,
            title_extra=f" | {chunk_start.strftime('%m/%d')} ~ {chunk_end.strftime('%m/%d')}",
        )
        filepath.write_text(report_text, encoding="utf-8")
        paths.append(str(filepath))
        print(f"\n{'='*60}")
        print(f" 报告: {filename} ({len(chunk_items)} 条)")

    return ",".join(paths)


def _generate_single_report(items: List[Dict], mode: str) -> str:
    """生成单个报告文件 (原有逻辑)"""
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M:%S")

    report_text = _build_report_text(items, mode)

    REPORT_DIR.mkdir(exist_ok=True)
    filename = f"report_{date_str}_{now.strftime('%H%M%S')}.md"
    filepath = REPORT_DIR / filename
    filepath.write_text(report_text, encoding="utf-8")

    print(report_text)
    return str(filepath)


def _build_report_text(
    items: List[Dict],
    mode: str,
    title_extra: str = "",
) -> str:
    """构建报告 markdown 内容"""
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M:%S")

    # 按源分组
    by_source: Dict[str, List[Dict]] = {}
    for item in items:
        src = item.get("source", "unknown")
        if isinstance(src, object) and hasattr(src, "value"):
            src = src.value
        by_source.setdefault(str(src), []).append(item)

    # 每组按时间倒序
    for src in by_source:
        by_source[src].sort(
            key=lambda x: x.get("publish_time") or "", reverse=True
        )

    lines: List[str] = []

    # ── 头部 ──
    lines.append(f"# 采集报告{title_extra} | {date_str} {time_str}")
    lines.append(f"")
    lines.append(f"- 模式: **{mode}**")
    lines.append(f"- 总条数: **{len(items)}**")
    lines.append(f"- 源数量: **{len(by_source)}**")
    lines.append("")

    # ── 消息源简报 ──
    if by_source:
        lines.append("## 消息源简报")
        lines.append("")
        lines.append("| 消息源 | 条数 | 占比 |")
        lines.append("|--------|------|------|")
        total = len(items)
        for src, src_items in sorted(by_source.items(), key=lambda x: len(x[1]), reverse=True):
            count = len(src_items)
            pct = count / total * 100 if total > 0 else 0
            lines.append(f"| {src} | {count} | {pct:.1f}% |")
        lines.append("")

    lines.append("---")
    lines.append("")

    # ── 每个源 ──
    for src, src_items in sorted(by_source.items()):
        lines.append(f"## {src} ({len(src_items)} 条)")
        lines.append("")
        for i, item in enumerate(src_items, 1):
            pub = item.get("publish_time", "")
            if pub:
                pub = str(pub)[:19]
            title = item.get("title", "")
            content = item.get("content", "")
            url = item.get("url", "")
            category = item.get("category", "")
            ts_codes = item.get("ts_codes", [])
            tags = item.get("tags", [])
            extra = item.get("extra", {})

            lines.append(f"### {i}. {title}")
            if pub:
                lines.append(f"- 时间: {pub}")
            if category:
                lines.append(f"- 分类: {category}")
            if ts_codes:
                lines.append(f"- 关联股票: {','.join(ts_codes)}")
            if tags:
                lines.append(f"- 标签: {','.join(tags)}")
            if url:
                lines.append(f"- 链接: {url}")
            if content:
                lines.append(f"")
                lines.append(content)
            if extra:
                lines.append(f"")
                lines.append(f"- extra: {json.dumps(extra, ensure_ascii=False)}")
            lines.append("")

        lines.append("---")
        lines.append("")

    return "\n".join(lines)
