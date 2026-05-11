"""
数据摄入模块

支持多种数据源:
  1. JSONL 文件（collectagent 输出的 JSON Lines）
  2. Python dict 列表（直接调用）
  3. 标准输入（管道模式）

数据流: collectagent → JSONL → indexagent ingest → SQLite
"""

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite
from loguru import logger

from .schema import get_db


# 需要存为 JSON 的数组字段
_JSON_FIELDS = [
    "ts_codes", "tags", "keywords",
    "related_sectors", "mentioned_companies",
    "mentioned_persons", "mentioned_amounts",
]

# 需要存为 JSON 的 dict 字段
_DICT_FIELDS = ["extra"]


def _normalize_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """将原始数据行规范化为数据库格式"""
    now = datetime.utcnow().isoformat()

    # 处理数组字段 → JSON 字符串
    for f in _JSON_FIELDS:
        val = row.get(f, [])
        if isinstance(val, list):
            row[f] = json.dumps(val, ensure_ascii=False)
        elif isinstance(val, str) and not val.startswith("["):
            row[f] = json.dumps([val], ensure_ascii=False)

    # 处理 dict 字段
    for f in _DICT_FIELDS:
        val = row.get(f, {})
        if isinstance(val, dict):
            row[f] = json.dumps(val, ensure_ascii=False)

    # 处理时间字段
    if "publish_time" in row and row["publish_time"]:
        pt = row["publish_time"]
        if isinstance(pt, datetime):
            row["publish_time"] = pt.isoformat()
    else:
        row["publish_time"] = None

    if "collect_time" in row and row["collect_time"]:
        ct = row["collect_time"]
        if isinstance(ct, datetime):
            row["collect_time"] = ct.isoformat()
    else:
        row["collect_time"] = now

    # 布尔字段
    row["is_primary"] = 1 if row.get("is_primary") else 0

    # 确保所有 INSERT 需要的字段都有值
    defaults = {
        "content": "", "summary": "", "url": "",
        "author": "", "source_priority": 2,
        "sentiment": None, "sentiment_score": 0.0,
        "impact_scope": None, "policy_level": None,
        "urgency": "normal",
        "event_id": None, "extra": "{}",
    }
    for k, v in defaults.items():
        row.setdefault(k, v)

    # 入库时间
    row["indexed_at"] = now

    return row


_INSERT_SQL = """
INSERT OR IGNORE INTO news_items (
    id, title, content, summary, url, source, category,
    publish_time, collect_time, ts_codes, tags, keywords,
    author, source_priority, sentiment, sentiment_score,
    impact_scope, related_sectors, policy_level, urgency,
    mentioned_companies, mentioned_persons, mentioned_amounts,
    content_hash, title_hash, event_id, is_primary, extra, indexed_at
) VALUES (
    :id, :title, :content, :summary, :url, :source, :category,
    :publish_time, :collect_time, :ts_codes, :tags, :keywords,
    :author, :source_priority, :sentiment, :sentiment_score,
    :impact_scope, :related_sectors, :policy_level, :urgency,
    :mentioned_companies, :mentioned_persons, :mentioned_amounts,
    :content_hash, :title_hash, :event_id, :is_primary, :extra, :indexed_at
)
"""


async def ingest_batch(
    db_path: str,
    items: List[Dict[str, Any]],
    journal_mode: str = "WAL",
) -> Dict[str, Any]:
    """批量摄入数据到 SQLite"""
    db = await get_db(db_path, journal_mode)
    try:
        inserted = 0
        skipped = 0
        inserted_ids: List[str] = []
        for raw in items:
            row = _normalize_row(raw)
            if not row.get("id") or not row.get("title"):
                skipped += 1
                continue
            cursor = await db.execute(_INSERT_SQL, row)
            if cursor.rowcount > 0:
                inserted += 1
                inserted_ids.append(row["id"])
            else:
                skipped += 1
        await db.commit()
        logger.info("Ingest batch: inserted={}, skipped={}", inserted, skipped)
        return {"inserted": inserted, "skipped": skipped, "inserted_ids": inserted_ids}
    finally:
        await db.close()


async def ingest_jsonl(
    db_path: str,
    jsonl_path: str,
    journal_mode: str = "WAL",
) -> Dict[str, int]:
    """从 JSONL 文件摄入数据"""
    path = Path(jsonl_path)
    if not path.exists():
        logger.error("JSONL file not found: {}", jsonl_path)
        return {"inserted": 0, "skipped": 0, "error": "file not found"}

    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as e:
                logger.warning("JSONL parse error line {}: {}", line_no, e)

    logger.info("Loaded {} items from {}", len(items), jsonl_path)
    return await ingest_batch(db_path, items, journal_mode)


async def ingest_stdin(db_path: str, journal_mode: str = "WAL") -> Dict[str, int]:
    """从标准输入摄入（管道模式）"""
    items = []
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError as e:
            logger.warning("Stdin parse error: {}", e)
    return await ingest_batch(db_path, items, journal_mode)


async def get_stats(db_path: str) -> Dict[str, Any]:
    """获取数据库统计信息"""
    db = await get_db(db_path)
    try:
        stats = {}
        async with db.execute("SELECT COUNT(*) FROM news_items") as cur:
            row = await cur.fetchone()
            stats["total"] = row[0]

        async with db.execute(
            "SELECT source, COUNT(*) FROM news_items GROUP BY source ORDER BY COUNT(*) DESC"
        ) as cur:
            stats["by_source"] = dict(await cur.fetchall())

        async with db.execute(
            "SELECT COUNT(*) FROM news_items WHERE publish_time >= datetime('now', '-7 days')"
        ) as cur:
            row = await cur.fetchone()
            stats["last_7d"] = row[0]

        async with db.execute(
            "SELECT COUNT(*) FROM news_items WHERE publish_time >= datetime('now', '-30 days')"
        ) as cur:
            row = await cur.fetchone()
            stats["last_30d"] = row[0]

        async with db.execute(
            "SELECT MIN(publish_time), MAX(publish_time) FROM news_items"
        ) as cur:
            row = await cur.fetchone()
            stats["time_range"] = {"min": row[0], "max": row[1]}

        async with db.execute("SELECT COUNT(*) FROM embeddings") as cur:
            row = await cur.fetchone()
            stats["embedded"] = row[0]

        return stats
    finally:
        await db.close()
