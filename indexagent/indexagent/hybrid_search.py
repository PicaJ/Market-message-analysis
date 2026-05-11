"""
混合检索引擎

三种检索方式:
  1. SQL 结构化查询 — 时间范围 + 来源 + 分类 + 紧急度
  2. FTS5 全文搜索 — 关键词匹配
  3. FAISS 语义搜索 — 向量相似度

混合检索 = SQL 过滤 + (FTS5 × α + FAISS × (1-α)) 加权融合
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite
import numpy as np
from loguru import logger

from .config import IndexConfig
from .schema import get_db


def _parse_row(columns: List[str], row: tuple) -> Dict[str, Any]:
    """将数据库行转为字典，解析 JSON 字段"""
    d = dict(zip(columns, row))
    for f in ("ts_codes", "tags", "keywords", "related_sectors",
              "mentioned_companies", "mentioned_persons", "mentioned_amounts"):
        if f in d and isinstance(d[f], str):
            try:
                d[f] = json.loads(d[f])
            except json.JSONDecodeError:
                d[f] = []
    if "extra" in d and isinstance(d["extra"], str):
        try:
            d["extra"] = json.loads(d["extra"])
        except json.JSONDecodeError:
            d["extra"] = {}
    if "is_primary" in d:
        d["is_primary"] = bool(d["is_primary"])
    return d


_COLUMNS = """
    id, title, content, summary, url, source, category,
    publish_time, collect_time, ts_codes, tags, keywords,
    author, source_priority, sentiment, sentiment_score,
    impact_scope, related_sectors, policy_level, urgency,
    mentioned_companies, mentioned_persons, mentioned_amounts,
    content_hash, title_hash, event_id, is_primary, extra
"""

_COL_LIST = [c.strip() for c in _COLUMNS.split(",") if c.strip()]


class HybridSearch:
    """混合检索引擎"""

    def __init__(self, config: IndexConfig):
        self.config = config
        self._vector_store: Optional[VectorStore] = None

    @property
    def vector_store(self):
        if self._vector_store is None:
            from .vector_store import VectorStore
            self._vector_store = VectorStore(self.config)
            self._vector_store.load()
        return self._vector_store

    async def search_by_time(
        self,
        db_path: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        source: Optional[str] = None,
        category: Optional[str] = None,
        urgency: Optional[str] = None,
        ts_code: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """结构化查询 — 时间范围 + 各种过滤条件"""
        logger.debug("时间查询 | start={} end={} source={} limit={}", start_time, end_time, source, limit)
        db = await get_db(db_path)
        try:
            conditions = []
            params: list = []

            if start_time:
                conditions.append("publish_time >= ?")
                params.append(start_time)
            if end_time:
                conditions.append("publish_time <= ?")
                params.append(end_time)
            if source:
                conditions.append("source = ?")
                params.append(source)
            if category:
                conditions.append("category = ?")
                params.append(category)
            if urgency:
                conditions.append("urgency = ?")
                params.append(urgency)
            if ts_code:
                conditions.append("ts_codes LIKE ?")
                params.append(f"%{ts_code}%")

            where = " AND ".join(conditions) if conditions else "1=1"
            sql = f"SELECT {_COLUMNS} FROM news_items WHERE {where} ORDER BY publish_time DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])

            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
            logger.debug("时间查询返回 {} 条", len(rows))
            return [_parse_row(_COL_LIST, r) for r in rows]
        finally:
            await db.close()

    async def search_by_keyword(
        self,
        db_path: str,
        query: str,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """FTS5 全文搜索"""
        logger.debug("FTS5 搜索 | query={} limit={}", query, limit)
        db = await get_db(db_path)
        try:
            # FTS5 搜索 — 列名加 news_items. 前缀避免歧义
            fts_columns = ", ".join(f"news_items.{c}" for c in _COL_LIST)
            sql = f"""
                SELECT {fts_columns}, rank
                FROM news_items
                JOIN news_fts ON news_items.rowid = news_fts.rowid
                WHERE news_fts MATCH ?
                ORDER BY rank
                LIMIT ?
            """
            async with db.execute(sql, (query, limit)) as cur:
                rows = await cur.fetchall()
            cols = _COL_LIST + ["rank"]
            return [_parse_row(cols, r) for r in rows]
        finally:
            await db.close()

    async def search_by_vector(
        self,
        query: str,
        top_k: int = 20,
    ) -> List[Dict[str, Any]]:
        """语义向量搜索"""
        logger.debug("向量搜索 | query={} top_k={}", query, top_k)
        from .embedder import encode_texts
        query_vec = encode_texts(
            [query],
            model_name=self.config.embedding_model,
            device=self.config.embedding_device,
        )
        results = self.vector_store.search(query_vec[0], top_k=top_k)
        if not results:
            logger.debug("向量搜索无结果")
            return []

        # 从 SQLite 取完整记录
        news_ids = [r[0] for r in results]
        scores = {r[0]: r[1] for r in results}

        db_path = self.config.db_path
        db = await get_db(db_path)
        try:
            placeholders = ",".join("?" * len(news_ids))
            sql = f"SELECT {_COLUMNS} FROM news_items WHERE id IN ({placeholders})"
            async with db.execute(sql, news_ids) as cur:
                rows = await cur.fetchall()
        finally:
            await db.close()

        items = []
        for r in rows:
            item = _parse_row(_COL_LIST, r)
            item["_vector_score"] = scores.get(item["id"], 0.0)
            items.append(item)

        items.sort(key=lambda x: x.get("_vector_score", 0), reverse=True)
        return items

    async def hybrid_search(
        self,
        db_path: str,
        query: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        source: Optional[str] = None,
        category: Optional[str] = None,
        top_k: int = 20,
        alpha: float = 0.0,  # 0=纯关键词, 1=纯向量, 0.5=混合
    ) -> List[Dict[str, Any]]:
        """混合检索: 关键词 + 向量 + 结构化过滤

        算法:
          1. 分别获取关键词结果和向量结果
          2. 对每个结果的 score 做 min-max 归一化
          3. 加权融合: final_score = α × vector_score + (1-α) × keyword_score
          4. 应用时间/来源等过滤
        """
        logger.info("混合检索 | query={} alpha={} top_k={}", query, alpha, top_k)
        if alpha >= 1.0:
            # 纯向量搜索
            items = await self.search_by_vector(query, top_k=top_k * 2)
        elif alpha <= 0.0:
            # 纯关键词搜索
            items = await self.search_by_keyword(db_path, query, limit=top_k * 2)
        else:
            # 混合
            kw_items = await self.search_by_keyword(db_path, query, limit=top_k * 2)
            vec_items = await self.search_by_vector(query, top_k=top_k * 2)

            # 构建分数映射
            id_scores: Dict[str, float] = {}

            # 归一化关键词分数 (rank 越小越好, 取反)
            kw_ranks = [abs(it.get("rank", 0)) for it in kw_items if it.get("rank") is not None]
            kw_max = max(kw_ranks) if kw_ranks else 1.0
            for it in kw_items:
                nid = it["id"]
                score = 1.0 - min(abs(it.get("rank", 0)) / kw_max, 1.0) if kw_max > 0 else 0.5
                id_scores[nid] = (1 - alpha) * score

            # 归一化向量分数
            vec_scores = [it.get("_vector_score", 0) for it in vec_items]
            vec_max = max(vec_scores) if vec_scores else 1.0
            for it in vec_items:
                nid = it["id"]
                score = it.get("_vector_score", 0) / vec_max if vec_max > 0 else 0.0
                id_scores[nid] = id_scores.get(nid, 0) + alpha * score

            # 合并记录
            all_items = {it["id"]: it for it in kw_items + vec_items}
            for nid, sc in id_scores.items():
                if nid in all_items:
                    all_items[nid]["_hybrid_score"] = sc

            items = sorted(all_items.values(), key=lambda x: x.get("_hybrid_score", 0), reverse=True)

        # 应用结构化过滤
        if start_time or end_time or source or category:
            filtered = []
            for it in items:
                pt = it.get("publish_time", "")
                if start_time and pt < start_time:
                    continue
                if end_time and pt > end_time:
                    continue
                if source and it.get("source") != source:
                    continue
                if category and it.get("category") != category:
                    continue
                filtered.append(it)
            items = filtered

        logger.debug("混合检索返回 {} 条", len(items[:top_k]))
        return items[:top_k]

    async def query_by_date(
        self,
        db_path: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        source: Optional[str] = None,
        category: Optional[str] = None,
        urgency: Optional[str] = None,
        ts_code: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """按日期范围查询全部消息（无条数限制），用于导出/报告"""
        logger.info("日期查询 | start={} end={} source={}", start_time, end_time, source)
        db = await get_db(db_path)
        try:
            conditions = []
            params: list = []

            if start_time:
                conditions.append("publish_time >= ?")
                params.append(start_time)
            if end_time:
                conditions.append("publish_time <= ?")
                params.append(end_time)
            if source:
                conditions.append("source = ?")
                params.append(source)
            if category:
                conditions.append("category = ?")
                params.append(category)
            if urgency:
                conditions.append("urgency = ?")
                params.append(urgency)
            if ts_code:
                conditions.append("ts_codes LIKE ?")
                params.append(f"%{ts_code}%")

            where = " AND ".join(conditions) if conditions else "1=1"
            sql = f"SELECT {_COLUMNS} FROM news_items WHERE {where} ORDER BY publish_time DESC"

            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
            logger.info("日期查询返回 {} 条", len(rows))
            return [_parse_row(_COL_LIST, r) for r in rows]
        finally:
            await db.close()

    async def search_by_entity(
        self,
        db_path: str,
        company: Optional[str] = None,
        sector: Optional[str] = None,
        person: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """实体检索 — 按公司/板块/人物搜索"""
        logger.debug("实体检索 | company={} sector={} person={}", company, sector, person)
        db = await get_db(db_path)
        try:
            conditions = []
            params: list = []

            if company:
                conditions.append("mentioned_companies LIKE ?")
                params.append(f"%{company}%")
            if sector:
                conditions.append("related_sectors LIKE ?")
                params.append(f"%{sector}%")
            if person:
                conditions.append("mentioned_persons LIKE ?")
                params.append(f"%{person}%")
            if start_time:
                conditions.append("publish_time >= ?")
                params.append(start_time)
            if end_time:
                conditions.append("publish_time <= ?")
                params.append(end_time)

            where = " AND ".join(conditions) if conditions else "1=1"
            sql = f"SELECT {_COLUMNS} FROM news_items WHERE {where} ORDER BY publish_time DESC LIMIT ?"
            params.append(limit)

            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
            return [_parse_row(_COL_LIST, r) for r in rows]
        finally:
            await db.close()
