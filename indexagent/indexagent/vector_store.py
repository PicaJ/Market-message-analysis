"""
FAISS 向量索引管理

功能:
  - 从 SQLite 读取未向量化新闻 → 生成 embedding → 写入 FAISS
  - 向量相似度检索（余弦相似度）
  - 增量更新：只处理新增的新闻
  - 索引持久化到磁盘

索引策略:
  - <10万条: IndexFlatIP（精确搜索，内存友好）
  - ≥10万条: IndexIVFFlat（近似搜索，更快）
"""

import json
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

import aiosqlite
import numpy as np
from loguru import logger

from .config import IndexConfig
from .embedder import encode_texts, get_text_for_embedding
from .schema import get_db


def _load_faiss():
    """延迟导入 faiss"""
    import faiss
    return faiss


class VectorStore:
    """FAISS 向量索引管理器"""

    def __init__(self, config: IndexConfig):
        self.config = config
        self.index = None
        self.id_map: List[str] = []  # faiss_id → news_id 映射
        self._faiss = _load_faiss()

    @property
    def index_path(self) -> Path:
        return Path(self.config.index_dir) / "news.index"

    @property
    def id_map_path(self) -> Path:
        return Path(self.config.index_dir) / "id_map.json"

    def _create_index(self, dim: int) -> object:
        """创建 FAISS 索引"""
        if self.config.use_ivf:
            quantizer = self._faiss.IndexFlatIP(dim)
            index = self._faiss.IndexIVFFlat(quantizer, dim, self.config.nlist)
            index.nprobe = 10
        else:
            index = self._faiss.IndexFlatIP(dim)
        return index

    def load(self) -> bool:
        """从磁盘加载索引"""
        if self.index_path.exists():
            self.index = self._faiss.read_index(str(self.index_path))
            logger.info("Loaded FAISS index: {} vectors", self.index.ntotal)
        else:
            self.index = self._create_index(self.config.vector_dim)
            logger.info("Created new FAISS index (dim={})", self.config.vector_dim)

        if self.id_map_path.exists():
            with open(self.id_map_path, "r") as f:
                self.id_map = json.load(f)
        return True

    def save(self):
        """持久化索引到磁盘"""
        if self.index is None:
            return
        self._faiss.write_index(self.index, str(self.index_path))
        with open(self.id_map_path, "w") as f:
            json.dump(self.id_map, f)
        logger.info("Saved FAISS index: {} vectors", self.index.ntotal)

    async def build_index(self, db_path: str, limit: int = 0):
        """增量构建向量索引：处理未向量化的新闻

        Args:
            db_path: SQLite 数据库路径
            limit: 最大处理条数，0 表示不限制
        """
        if self.index is None:
            self.load()

        db = await get_db(db_path)
        try:
            sql = """
                SELECT id, title, content, summary, keywords
                FROM news_items
                WHERE id NOT IN (SELECT news_id FROM embeddings)
                ORDER BY publish_time ASC
            """
            if limit > 0:
                sql += f" LIMIT {limit}"
            async with db.execute(sql) as cur:
                rows = await cur.fetchall()
        finally:
            await db.close()

        if not rows:
            logger.info("No new items to embed")
            return 0

        columns = ["id", "title", "content", "summary", "keywords"]
        items = [dict(zip(columns, row)) for row in rows]
        texts = [get_text_for_embedding(item) for item in items]
        news_ids = [item["id"] for item in items]

        logger.info("Embedding {} items...", len(texts))
        embeddings = encode_texts(
            texts,
            model_name=self.config.embedding_model,
            device=self.config.embedding_device,
            batch_size=self.config.batch_size,
            show_progress=True,
        )

        # 实际维度可能与配置不同（取决于模型）
        actual_dim = embeddings.shape[1]
        if self.index.ntotal == 0 and actual_dim != self.config.vector_dim:
            logger.info("Adjusting vector dim: {} → {}", self.config.vector_dim, actual_dim)
            self.index = self._create_index(actual_dim)

        # IVF 索引需要训练
        if self.config.use_ivf and not self.index.is_trained:
            self.index.train(embeddings)

        # 写入 FAISS
        start_id = len(self.id_map)
        self.index.add(embeddings)
        for i, nid in enumerate(news_ids):
            self.id_map.append(nid)

        # 写入映射表
        db = await get_db(db_path)
        try:
            now = datetime.utcnow().isoformat()
            for i, nid in enumerate(news_ids):
                await db.execute(
                    "INSERT OR IGNORE INTO embeddings (news_id, faiss_id, model_name, created_at) VALUES (?, ?, ?, ?)",
                    (nid, start_id + i, self.config.embedding_model, now),
                )
            await db.commit()
        finally:
            await db.close()

        self.save()
        logger.info("Indexed {} new vectors (total: {})", len(news_ids), self.index.ntotal)
        return len(news_ids)

    def search(
        self,
        query_vector: np.ndarray,
        top_k: int = 20,
    ) -> List[Tuple[str, float]]:
        """向量相似度搜索

        返回: [(news_id, score), ...]
        """
        if self.index is None or self.index.ntotal == 0:
            return []

        if query_vector.ndim == 1:
            query_vector = query_vector.reshape(1, -1)

        scores, indices = self.index.search(query_vector, min(top_k, self.index.ntotal))

        results = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < 0 or idx >= len(self.id_map):
                continue
            results.append((self.id_map[idx], float(score)))
        return results
