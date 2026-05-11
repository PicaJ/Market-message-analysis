"""
快速测试 indexagent：仅向量化少量数据，验证全流程

用法:
    python tests/test_quick_index.py               # 默认 200 条
    python tests/test_quick_index.py --limit 500   # 指定条数
"""

import asyncio
import os
import sys
import time

INDEXAGENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, INDEXAGENT)

from indexagent.config import load_config
from indexagent.vector_store import VectorStore


async def main(limit: int):
    cfg = load_config()

    print(f"=== 快速测试: 向量化 {limit} 条 ===")
    print(f"数据库: {cfg.db_path}")
    print()

    store = VectorStore(cfg)
    store.load()

    t0 = time.time()
    indexed = await store.build_index(cfg.db_path, limit=limit)
    elapsed = time.time() - t0

    store.save()
    print(f"\n=== 完成 ===")
    print(f"向量化: {indexed} 条")
    print(f"耗时: {elapsed:.1f}s")
    print(f"FAISS 总向量数: {store.index.ntotal}")

    # 测试搜索
    if store.index.ntotal > 0:
        from indexagent.embedder import encode_texts
        query = "降息"
        print(f"\n=== 搜索测试: '{query}' ===")
        vec = encode_texts([query], model_name=cfg.embedding_model, device=cfg.embedding_device)
        results = store.search(vec[0], top_k=5)
        for i, (news_id, score) in enumerate(results, 1):
            print(f"  {i}. [{score:.4f}] {news_id}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=200)
    args = parser.parse_args()
    asyncio.run(main(args.limit))
