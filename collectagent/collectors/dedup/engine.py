"""
去重引擎

实现多层去重策略:
1. 内存快速去重 - content_hash + title_hash (dict 保序, FIFO 淘汰)
2. 标题相似度去重 - SimHash 预筛选 + SequenceMatcher 精确比较
3. 事件指纹去重 - policy_level + core_subject + impact_scope

支持两种模式:
- 轻量模式: 纯内存，无需 Redis/MongoDB
- 完整模式: Redis + MongoDB + Milvus
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from datetime import datetime

from config import load_config


def _get_dedup_config() -> Dict[str, Any]:
    """获取去重配置"""
    config = load_config()
    return config.get("dedup", {})


@dataclass
class DeduplicationResult:
    total: int = 0
    new_items: List[Any] = field(default_factory=list)
    duplicate_items: List[Any] = field(default_factory=list)
    similar_items: List[Tuple[Any, Any, float]] = field(default_factory=list)

    @property
    def new_count(self) -> int:
        return len(self.new_items)

    @property
    def duplicate_count(self) -> int:
        return len(self.duplicate_items)


class DeduplicationEngine:
    """
    去重引擎

    内存模式下用 set 做快速去重，不依赖外部存储。
    标题相似度检查前先用 SimHash 预筛选，降低 O(n²) 开销。
    """

    def __init__(
        self,
        title_similarity_threshold: float = None,
        simhash_max_distance: int = None,
    ):
        # 从配置读取默认值
        config = _get_dedup_config()
        self.title_threshold = title_similarity_threshold if title_similarity_threshold is not None else config.get("title_similarity_threshold", 0.85)
        self.simhash_max_distance = simhash_max_distance if simhash_max_distance is not None else config.get("simhash_max_distance", 10)
        self.logger = logging.getLogger("collectors.dedup.DeduplicationEngine")
        self._seen_hashes: set[str] = set()

    def deduplicate_in_memory(
        self,
        items: List,
    ) -> Tuple[List, List]:
        seen: set[str] = set()
        unique = []
        duplicates = []
        for item in items:
            if item.content_hash in seen:
                duplicates.append(item)
            else:
                seen.add(item.content_hash)
                unique.append(item)
        return unique, duplicates

    def check_new_batch(
        self,
        items: List,
    ) -> DeduplicationResult:
        result = DeduplicationResult(total=len(items))
        if not items:
            return result

        to_check = []
        for item in items:
            if item.content_hash in self._seen_hashes:
                result.duplicate_items.append(item)
            else:
                to_check.append(item)

        # SimHash 预筛选 + SequenceMatcher 精确比较
        new_fingerprints: list[int] = []

        for item in to_check:
            is_similar = False
            item_fp = self._simhash_fingerprint(item.title)

            for idx, existing in enumerate(result.new_items):
                # 便宜预筛选: 指纹差距大则直接跳过
                if self._hamming_distance(item_fp, new_fingerprints[idx]) > self.simhash_max_distance:
                    continue
                # 候选对: 执行精确字符串比较
                sim = self._compute_title_similarity(item.title, existing.title)
                if sim >= self.title_threshold:
                    result.similar_items.append((item, existing, sim))
                    is_similar = True
                    break

            if not is_similar:
                result.new_items.append(item)
                new_fingerprints.append(item_fp)
                self._seen_hashes.add(item.content_hash)

        self.logger.info(
            f"Dedup: {result.total} total, "
            f"{result.new_count} new, {result.duplicate_count} dup"
        )
        return result

    def mark_seen(self, items: List) -> None:
        for item in items:
            self._seen_hashes.add(item.content_hash)

    def check_exact_only(
        self,
        items: List,
    ) -> DeduplicationResult:
        """精确去重: 只检查 content_hash, 不做标题相似度比较

        适用于有唯一 ID 的历史源 (如公告), 避免相似标题误杀。
        """
        result = DeduplicationResult(total=len(items))
        if not items:
            return result

        for item in items:
            if item.content_hash in self._seen_hashes:
                result.duplicate_items.append(item)
            else:
                result.new_items.append(item)
                self._seen_hashes.add(item.content_hash)

        self.logger.info(
            f"Dedup (exact): {result.total} total, "
            f"{result.new_count} new, {result.duplicate_count} dup"
        )
        return result

    def _compute_title_similarity(self, t1: str, t2: str) -> float:
        t1 = self._normalize(t1)
        t2 = self._normalize(t2)
        if not t1 or not t2:
            return 0.0
        return SequenceMatcher(None, t1, t2).ratio()

    def _normalize(self, title: str) -> str:
        title = re.sub(r'[^\w\s]', '', title)
        title = re.sub(r'\d+', '', title)
        title = re.sub(r'\s+', '', title)
        return title.lower()

    @staticmethod
    def _simhash_fingerprint(text: str, hash_bits: int = 64) -> int:
        """基于字符 trigram 的 SimHash 指纹 (便宜的距离度量)"""
        normalized = re.sub(r'[^\w]', '', text.lower())
        if len(normalized) < 3:
            return hash(normalized)
        v = [0] * hash_bits
        for i in range(len(normalized) - 2):
            h = hash(normalized[i:i+3])
            for j in range(hash_bits):
                v[j] += 1 if h & (1 << j) else -1
        fingerprint = 0
        for j in range(hash_bits):
            if v[j] > 0:
                fingerprint |= (1 << j)
        return fingerprint

    @staticmethod
    def _hamming_distance(h1: int, h2: int) -> int:
        return bin(h1 ^ h2).count('1')


class QuickDeduplicator:
    """
    快速去重器 (内存版)

    Layer 1: source_unique_key (O(1))
    Layer 2: title_hash (O(1))
    Layer 3: 事件指纹 (可选)

    使用 dict 保序实现 FIFO 淘汰。
    """

    def __init__(self, memory_cache_max: int = None):
        # 从配置读取默认值
        config = _get_dedup_config()
        self.memory_cache_max = memory_cache_max if memory_cache_max is not None else config.get("quick_dedup_max_cache", 10000)

        self.logger = logging.getLogger("collectors.dedup.QuickDeduplicator")
        # dict 保序 (Python 3.7+): 先插入的 key 在前, 可做 FIFO 淘汰
        self._source_keys: dict[str, None] = {}
        self._title_hashes: dict[str, None] = {}

    async def quick_dedup(self, items: List, trace_id: str = None) -> "QuickDedupResult":
        result = QuickDedupResult()
        if not items:
            return result

        for item in items:
            if item.source_unique_key:
                # 有 source_unique_key 的条目 (如公告) 只按 key 去重
                # 不同公司可以有相同标题, title_hash 不可靠
                if item.source_unique_key in self._source_keys:
                    result.skipped_by_source += 1
                    continue
                result.to_check.append(item)
                self._source_keys[item.source_unique_key] = None
            else:
                # 无 source_unique_key 的条目 (如快讯) 按 title_hash 去重
                if item.title_hash in self._title_hashes:
                    result.skipped_by_title += 1
                    continue
                result.to_check.append(item)
                self._title_hashes[item.title_hash] = None

            if len(self._title_hashes) > self.memory_cache_max:
                self._trim()

        self.logger.debug(
            f"[{trace_id}] QuickDedup: {len(items)} -> "
            f"src_skip={result.skipped_by_source}, "
            f"title_skip={result.skipped_by_title}, "
            f"to_check={len(result.to_check)}"
        )
        return result

    async def batch_mark_seen(self, items: List, trace_id: str = None) -> int:
        count = 0
        for item in items:
            if item.source_unique_key:
                self._source_keys[item.source_unique_key] = None
            self._title_hashes[item.title_hash] = None
            count += 1
        return count

    def _trim(self):
        """FIFO 淘汰: 删除最早插入的一半"""
        cutoff = len(self._title_hashes) // 2
        keys_to_del = list(self._title_hashes.keys())[:cutoff]
        for k in keys_to_del:
            del self._title_hashes[k]

        src_cutoff = len(self._source_keys) // 2
        src_to_del = list(self._source_keys.keys())[:src_cutoff]
        for k in src_to_del:
            del self._source_keys[k]

    async def get_stats(self) -> Dict[str, Any]:
        return {
            "source_keys": len(self._source_keys),
            "title_hashes": len(self._title_hashes),
        }

    def seed_hashes(self, content_hashes: set) -> int:
        """用已有的 content_hash 集合预热去重缓存（启动时从 MongoDB 加载）"""
        count = 0
        for h in content_hashes:
            self._title_hashes[h] = None
            count += 1
        return count


@dataclass
class QuickDedupResult:
    to_check: List[Any] = field(default_factory=list)
    skipped_by_source: int = 0
    skipped_by_title: int = 0
