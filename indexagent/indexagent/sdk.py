"""
indexagent Python SDK — 供 analyst 等外部模块调用

封装 HybridSearch 提供统一搜索接口，支持:
  - 向量语义搜索
  - FTS5 关键词搜索
  - 混合检索 (向量 + 关键词加权融合)
  - 结构化查询 (时间/来源/分类)
  - 实体检索 (公司/板块/人物)

用法:
    from indexagent.sdk import IndexAgent

    agent = IndexAgent(data_dir="/path/to/data")
    results = await agent.search("比亚迪新能源销量", mode="hybrid", top_k=20)
    entities = await agent.search_by_entity(company="比亚迪", days=90)
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite
from loguru import logger

from .config import IndexConfig
from .schema import get_db


class IndexAgent:
    """indexagent 搜索接口

    懒加载 FAISS 索引和 Embedding 模型，首次调用搜索时才初始化。
    """

    def __init__(self, data_dir: str | None = None, config: IndexConfig | None = None):
        if config is None:
            config = IndexConfig(
                data_dir=Path(data_dir) if data_dir else None
            )
        self.config = config
        self._search = None

    @property
    def search_engine(self):
        if self._search is None:
            from .hybrid_search import HybridSearch
            self._search = HybridSearch(self.config)
        return self._search

    # ── 统一搜索 ──

    async def search(
        self,
        query: str,
        mode: str = "hybrid",
        top_k: int = 20,
        start_time: str | None = None,
        end_time: str | None = None,
        source: str | None = None,
        category: str | None = None,
        alpha: float | None = None,
    ) -> List[Dict[str, Any]]:
        """统一搜索接口

        mode: keyword / vector / hybrid
        alpha: 向量权重 (0=纯关键词, 1=纯向量, 0.7=混合默认)
        """
        if alpha is None:
            alpha = self.config.hybrid_alpha

        if mode == "vector":
            return await self.search_engine.search_by_vector(query, top_k=top_k)
        elif mode == "keyword":
            return await self.search_engine.search_by_keyword(
                self.config.db_path, query, limit=top_k
            )
        else:  # hybrid
            return await self.search_engine.hybrid_search(
                self.config.db_path, query,
                start_time=start_time, end_time=end_time,
                source=source, category=category,
                top_k=top_k, alpha=alpha,
            )

    # ── 结构化查询 ──

    async def search_by_time(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
        source: str | None = None,
        category: str | None = None,
        urgency: str | None = None,
        ts_code: str | None = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """按时间范围 + 结构化过滤查询"""
        return await self.search_engine.search_by_time(
            self.config.db_path,
            start_time=start_time, end_time=end_time,
            source=source, category=category,
            urgency=urgency, ts_code=ts_code,
            limit=limit,
        )

    async def search_by_entity(
        self,
        company: str | None = None,
        sector: str | None = None,
        person: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """按实体 (公司/板块/人物) 查询"""
        return await self.search_engine.search_by_entity(
            self.config.db_path,
            company=company, sector=sector, person=person,
            start_time=start_time, end_time=end_time,
            limit=limit,
        )

    async def get_by_ids(self, news_ids: List[str]) -> List[Dict[str, Any]]:
        """按 ID 批量获取完整记录"""
        from .hybrid_search import _COLUMNS, _COL_LIST, _parse_row
        db = await get_db(self.config.db_path)
        try:
            placeholders = ",".join("?" * len(news_ids))
            sql = f"SELECT {_COLUMNS} FROM news_items WHERE id IN ({placeholders})"
            async with db.execute(sql, news_ids) as cur:
                rows = await cur.fetchall()
            return [_parse_row(_COL_LIST, r) for r in rows]
        finally:
            await db.close()

    async def get_urgent(
        self,
        days: int = 7,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """获取近期高优先级/紧急新闻"""
        from .hybrid_search import _COLUMNS, _COL_LIST, _parse_row
        db = await get_db(self.config.db_path)
        try:
            sql = f"""
                SELECT {_COLUMNS} FROM news_items
                WHERE publish_time >= datetime('now', '-{days} days')
                  AND (urgency = 'urgent' OR urgency = 'important' OR source_priority >= 4)
                ORDER BY source_priority DESC, publish_time DESC
                LIMIT ?
            """
            async with db.execute(sql, (limit,)) as cur:
                rows = await cur.fetchall()
            return [_parse_row(_COL_LIST, r) for r in rows]
        finally:
            await db.close()

    async def get_timeline(
        self,
        keywords: List[str] | None = None,
        ts_code: str | None = None,
        days: int = 90,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """获取某个主题的时间线 (用于线索链构建)"""
        from .hybrid_search import _COLUMNS, _COL_LIST, _parse_row
        db = await get_db(self.config.db_path)
        try:
            conditions = [f"publish_time >= datetime('now', '-{days} days')"]
            params: list = []
            if keywords:
                kw_conditions = []
                for kw in keywords:
                    kw_conditions.append("title LIKE ?")
                    params.append(f"%{kw}%")
                conditions.append(f"({' OR '.join(kw_conditions)})")
            if ts_code:
                conditions.append("ts_codes LIKE ?")
                params.append(f"%{ts_code}%")
            where = " AND ".join(conditions)
            sql = f"SELECT {_COLUMNS} FROM news_items WHERE {where} ORDER BY publish_time ASC LIMIT ?"
            params.append(limit)
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
            return [_parse_row(_COL_LIST, r) for r in rows]
        finally:
            await db.close()
