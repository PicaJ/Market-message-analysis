"""
查询 JSONL 数据文件

用法:
    python tests/test_export_data.py                     # 查看最新 JSONL
    python tests/test_export_data.py --source cls        # 按源过滤
    python tests/test_export_data.py --last 7d           # 最近7天
    python tests/test_export_data.py --keyword 人工智能   # 关键词搜索
    python tests/test_export_data.py --stats             # 仅统计
"""

import argparse
import json
import sys
import os
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def main():
    parser = argparse.ArgumentParser(description="查询 JSONL 采集数据")
    parser.add_argument("--source", help="按数据源过滤: cls/sina/akshare_cctv/...")
    parser.add_argument("--last", help="时间范围: 1d/7d/30d")
    parser.add_argument("--keyword", help="标题/内容关键词搜索")
    parser.add_argument("--limit", type=int, default=20, help="返回条数 (默认20)")
    parser.add_argument("--stats", action="store_true", help="只显示统计信息")
    parser.add_argument("--file", help="指定 JSONL 文件路径")
    args = parser.parse_args()

    # 找到 JSONL 文件
    raw_dir = Path("~/github_tradingpro/trading/data/raw").expanduser()
    archive_dir = raw_dir / "archive"

    if args.file:
        jsonl_files = [Path(args.file)]
    else:
        jsonl_files = sorted(raw_dir.glob("collect_*.jsonl"), reverse=True)
        jsonl_files += sorted(archive_dir.glob("collect_*.jsonl"), reverse=True)

    if not jsonl_files:
        print("未找到 JSONL 文件")
        return

    # 读取所有数据
    all_docs = []
    for jsonl_file in jsonl_files:
        with open(jsonl_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    all_docs.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    if not all_docs:
        print("无数据")
        return

    print(f"\n{'='*60}")
    print(f" JSONL 数据查询 (共 {len(all_docs)} 条, {len(jsonl_files)} 个文件)")
    print(f"{'='*60}")

    # 统计
    source_counts = {}
    for doc in all_docs:
        src = doc.get("source", "unknown")
        source_counts[src] = source_counts.get(src, 0) + 1

    if args.stats:
        print(f"\n  各源数据量:")
        for src, count in sorted(source_counts.items(), key=lambda x: -x[1]):
            print(f"    {src:20s} {count:>6} 条")
        return

    # 过滤
    start_time = None
    if args.last:
        days = int(args.last.replace("d", ""))
        start_time = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

    filtered = []
    for doc in all_docs:
        if args.source and doc.get("source") != args.source:
            continue
        if start_time:
            pt = doc.get("publish_time", "")
            if pt < start_time:
                continue
        if args.keyword:
            kw = args.keyword.lower()
            title = (doc.get("title") or "").lower()
            content = (doc.get("content") or "").lower()
            if kw not in title and kw not in content:
                continue
        filtered.append(doc)

    print(f"  匹配条数:   {len(filtered)} 条")

    # 按时间排序
    filtered.sort(key=lambda x: x.get("publish_time") or "", reverse=True)
    filtered = filtered[:args.limit]

    print(f"\n  最新 {len(filtered)} 条:")
    print(f"  {'-'*56}")
    for i, doc in enumerate(filtered, 1):
        pt = str(doc.get("publish_time", ""))[:16]
        title = (doc.get("title") or "")[:50]
        source = doc.get("source", "?")
        print(f"  {i:>3}. [{source:>15}] {pt} | {title}")


if __name__ == "__main__":
    main()
