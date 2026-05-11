"""
文本向量化模块

使用 sentence-transformers 生成中文新闻文本的 embedding。
默认模型: BAAI/bge-small-zh-v1.1 (维度 512, 速度快, 中文效果好)
可选模型: BAAI/bge-large-zh-v1.1 (维度 1024, 效果更好但更慢)
"""

import json
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

import aiosqlite
import numpy as np
from loguru import logger

from .config import IndexConfig
from .schema import get_db


def _get_embedding_model(model_name: str, device: str = "cpu"):
    """延迟加载 sentence-transformers 模型"""
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(model_name, device=device)
    logger.info("Loaded embedding model: {} (dim={})", model_name, model.get_sentence_embedding_dimension())
    return model


def encode_texts(
    texts: List[str],
    model_name: str = "BAAI/bge-small-zh-v1.1",
    device: str = "cpu",
    batch_size: int = 64,
    show_progress: bool = False,
) -> np.ndarray:
    """批量文本向量化"""
    model = _get_embedding_model(model_name, device)
    embeddings = model.encode(
        texts,
        batch_size=batch_size,
        show_progress_bar=show_progress,
        normalize_embeddings=True,
    )
    return embeddings.astype(np.float32)


def get_text_for_embedding(row: dict) -> str:
    """从数据库行生成用于 embedding 的文本"""
    parts = [row.get("title", "")]
    summary = row.get("summary", "")
    if summary:
        parts.append(summary)
    content = row.get("content", "")
    if content:
        parts.append(content[:500])
    # 展开 keywords
    keywords_raw = row.get("keywords", "[]")
    try:
        kw = json.loads(keywords_raw) if isinstance(keywords_raw, str) else keywords_raw
        if kw:
            parts.append(" ".join(kw))
    except (json.JSONDecodeError, TypeError):
        pass
    return "\n".join(parts)
