"""
SQLite 数据库 Schema 与管理

核心表:
  news_items   — 新闻主表，存所有结构化字段
  news_fts     — FTS5 全文索引虚拟表
  embeddings   — 向量索引映射表（FAISS ID ↔ NewsItem ID）
  source_stats — 采集统计（可选，供监控用）
"""

import aiosqlite
from pathlib import Path
from loguru import logger


SCHEMA_V1 = """
-- 新闻主表
CREATE TABLE IF NOT EXISTS news_items (
    id              TEXT PRIMARY KEY,          -- source_date_hash
    title           TEXT NOT NULL,
    content         TEXT DEFAULT '',
    summary         TEXT DEFAULT '',
    url             TEXT DEFAULT '',
    source          TEXT NOT NULL,
    category        TEXT DEFAULT 'general',
    publish_time    TEXT,                      -- ISO8601
    collect_time    TEXT NOT NULL,
    ts_codes        TEXT DEFAULT '[]',         -- JSON array
    tags            TEXT DEFAULT '[]',         -- JSON array
    keywords        TEXT DEFAULT '[]',         -- JSON array
    author          TEXT DEFAULT '',
    source_priority INTEGER DEFAULT 2,
    sentiment       TEXT,                      -- positive/negative/neutral
    sentiment_score REAL DEFAULT 0.0,
    impact_scope    TEXT,                      -- market/sector/stock
    related_sectors TEXT DEFAULT '[]',         -- JSON array
    policy_level    TEXT,
    urgency         TEXT DEFAULT 'normal',
    mentioned_companies TEXT DEFAULT '[]',
    mentioned_persons   TEXT DEFAULT '[]',
    mentioned_amounts   TEXT DEFAULT '[]',
    content_hash    TEXT NOT NULL,
    title_hash      TEXT NOT NULL,
    event_id        TEXT,
    is_primary      INTEGER DEFAULT 0,
    extra           TEXT DEFAULT '{}',         -- JSON
    indexed_at      TEXT                       -- 入库时间
);

-- 时间范围查询索引
CREATE INDEX IF NOT EXISTS idx_publish_time ON news_items(publish_time);
CREATE INDEX IF NOT EXISTS idx_source_time ON news_items(source, publish_time);
CREATE INDEX IF NOT EXISTS idx_category_time ON news_items(category, publish_time);
CREATE INDEX IF NOT EXISTS idx_content_hash ON news_items(content_hash);
CREATE INDEX IF NOT EXISTS idx_urgency ON news_items(urgency, publish_time);

-- FTS5 全文索引
CREATE VIRTUAL TABLE IF NOT EXISTS news_fts USING fts5(
    title,
    content,
    summary,
    keywords_text,   -- keywords 数组展开为空格分隔文本
    content='news_items',
    content_rowid='rowid',
    tokenize='unicode61'
);

-- FTS 触发器：插入时同步
CREATE TRIGGER IF NOT EXISTS news_items_ai AFTER INSERT ON news_items BEGIN
    INSERT INTO news_fts(rowid, title, content, summary, keywords_text)
    VALUES (new.rowid, new.title, new.content, new.summary,
            REPLACE(REPLACE(new.keywords, '[', ''), ']', ''));
END;

-- FTS 触发器：删除时同步
CREATE TRIGGER IF NOT EXISTS news_items_ad AFTER DELETE ON news_items BEGIN
    INSERT INTO news_fts(news_fts, rowid, title, content, summary, keywords_text)
    VALUES ('delete', old.rowid, old.title, old.content, old.summary,
            REPLACE(REPLACE(old.keywords, '[', ''), ']', ''));
END;

-- FTS 触发器：更新时同步
CREATE TRIGGER IF NOT EXISTS news_items_au AFTER UPDATE ON news_items BEGIN
    INSERT INTO news_fts(news_fts, rowid, title, content, summary, keywords_text)
    VALUES ('delete', old.rowid, old.title, old.content, old.summary,
            REPLACE(REPLACE(old.keywords, '[', ''), ']', ''));
    INSERT INTO news_fts(rowid, title, content, summary, keywords_text)
    VALUES (new.rowid, new.title, new.content, new.summary,
            REPLACE(REPLACE(new.keywords, '[', ''), ']', ''));
END;

-- 向量映射表
CREATE TABLE IF NOT EXISTS embeddings (
    news_id     TEXT PRIMARY KEY,
    faiss_id    INTEGER NOT NULL UNIQUE,      -- FAISS 索引中的位置
    model_name  TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_faiss_id ON embeddings(faiss_id);

-- 采集统计表（可选）
CREATE TABLE IF NOT EXISTS source_stats (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    trace_id    TEXT,
    fetched     INTEGER DEFAULT 0,
    new_count   INTEGER DEFAULT 0,
    dup_count   INTEGER DEFAULT 0,
    error_count INTEGER DEFAULT 0,
    elapsed_ms  REAL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_stats_source ON source_stats(source, created_at);

-- Schema 版本管理
CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);
"""


async def init_db(db_path: str, journal_mode: str = "WAL") -> aiosqlite.Connection:
    """初始化数据库，创建所有表和索引"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    db = await aiosqlite.connect(db_path)
    await db.execute(f"PRAGMA journal_mode={journal_mode}")
    await db.execute("PRAGMA synchronous=NORMAL")
    await db.execute("PRAGMA cache_size=-64000")  # 64MB cache
    await db.execute("PRAGMA temp_store=MEMORY")

    await db.executescript(SCHEMA_V1)

    await db.execute(
        "INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (?, datetime('now'))",
        (1,)
    )
    await db.commit()
    logger.info("Database initialized: {}", db_path)
    return db


async def get_db(db_path: str, journal_mode: str = "WAL") -> aiosqlite.Connection:
    """获取已初始化的数据库连接"""
    if not Path(db_path).exists():
        return await init_db(db_path, journal_mode)
    db = await aiosqlite.connect(db_path)
    await db.execute(f"PRAGMA journal_mode={journal_mode}")
    return db
