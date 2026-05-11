"""
通过 indexagent 查询已入库的数据

用法:
    python tests/test_query_data.py                        # 查看统计
    python tests/test_query_data.py --source cls           # 按源过滤
    python tests/test_query_data.py --keyword 人工智能      # 关键词搜索
    python tests/test_query_data.py --search "降息" --mode hybrid  # 混合检索
"""

import subprocess
import sys
import os

INDEXAGENT = os.path.expanduser("~/github_tradingpro/trading/indexagent")
PYTHON = os.path.expanduser("~/github_tradingpro/venv/bin/python")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="通过 indexagent 查询数据")
    parser.add_argument("--source", help="按数据源过滤")
    parser.add_argument("--keyword", help="关键词搜索")
    parser.add_argument("--search", help="语义搜索查询")
    parser.add_argument("--mode", default="keyword", help="搜索模式: keyword/vector/hybrid")
    parser.add_argument("--limit", type=int, default=20, help="返回条数")
    parser.add_argument("--stats", action="store_true", help="只显示统计信息")
    args = parser.parse_args()

    if args.stats:
        cmd = [PYTHON, f"{INDEXAGENT}/main.py", "stats"]
    elif args.search:
        cmd = [
            PYTHON, f"{INDEXAGENT}/main.py", "search",
            "--query", args.search,
            "--mode", args.mode,
            "--top-k", str(args.limit),
        ]
        if args.source:
            cmd.extend(["--source", args.source])
    elif args.keyword:
        cmd = [
            PYTHON, f"{INDEXAGENT}/main.py", "search",
            "--query", args.keyword,
            "--mode", "keyword",
            "--top-k", str(args.limit),
        ]
        if args.source:
            cmd.extend(["--source", args.source])
    else:
        cmd = [PYTHON, f"{INDEXAGENT}/main.py", "stats"]

    env = os.environ.copy()
    env["HF_ENDPOINT"] = "https://hf-mirror.com"

    subprocess.run(cmd, cwd=INDEXAGENT, env=env)


if __name__ == "__main__":
    main()
