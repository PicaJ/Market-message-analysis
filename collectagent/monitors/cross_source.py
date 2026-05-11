"""
跨源事件追踪器

监听采集管道中的消息，按标题相似度聚类，
当同一事件被多个不同源报道时，输出结构化报告到 data/import/。
"""

import json
import logging
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from config import load_config

logger = logging.getLogger("monitors.cross_source")


def _normalize_title(title: str) -> str:
    # 去除平台常见前缀（财联社日期电、金十、格隆汇等）
    title = re.sub(
        r'^(财联社|金十|格隆汇|华尔街见闻|澎湃|东方财富|新浪|同花顺|雪球)'
        r'[\d年月日时分秒电讯报道：:]*[，,]?\s*',
        '', title,
    )
    title = re.sub(r'[^\w\s]', '', title)
    title = re.sub(r'\d+', '', title)
    title = re.sub(r'\s+', '', title)
    return title.lower()


@dataclass
class EventCluster:
    title: str = ""
    items: List[Any] = field(default_factory=list)
    sources: Set[str] = field(default_factory=set)
    first_seen: datetime = field(default_factory=datetime.now)
    last_seen: datetime = field(default_factory=datetime.now)
    publish_earliest: Optional[datetime] = None
    publish_latest: Optional[datetime] = None
    reported: bool = False

    @property
    def source_count(self) -> int:
        return len(self.sources)

    @property
    def source_priority_sum(self) -> int:
        return sum(
            getattr(item, 'source_priority', 2) for item in self.items
        )

    def to_report(self) -> Dict[str, Any]:
        best_title = max(
            (item.title for item in self.items), key=len
        ) if self.items else self.title

        urls = {}
        category = ""
        for item in self.items:
            src = item.source.value if hasattr(item.source, 'value') else str(item.source)
            if src not in urls and item.url:
                urls[src] = item.url
            if not category and hasattr(item, 'category'):
                category = item.category.value if hasattr(item.category, 'value') else str(item.category)

        time_span = (self.last_seen - self.first_seen).total_seconds() if self.first_seen and self.last_seen else 0

        return {
            "event_id": f"evt_{self.first_seen.strftime('%Y%m%d_%H%M')}_{hash(self.title) % 0xFFFF:04x}",
            "title": best_title,
            "source_count": self.source_count,
            "sources": sorted(self.sources),
            "source_priority_sum": self.source_priority_sum,
            "urls": urls,
            "first_seen": self.first_seen.strftime("%Y-%m-%d %H:%M:%S"),
            "last_seen": self.last_seen.strftime("%Y-%m-%d %H:%M:%S"),
            "time_span_seconds": int(time_span),
            "publish_time_earliest": self.publish_earliest.strftime("%Y-%m-%d %H:%M:%S") if self.publish_earliest else None,
            "publish_time_latest": self.publish_latest.strftime("%Y-%m-%d %H:%M:%S") if self.publish_latest else None,
            "category": category,
            "related_item_ids": [item.id for item in self.items],
        }


class CrossSourceTracker:
    def __init__(self):
        config = load_config()
        cfg = config.get("cross_source_tracker", {})

        self.enabled = cfg.get("enabled", True)
        self.min_sources = cfg.get("min_sources", 3)
        self.window_minutes = cfg.get("window_minutes", 30)
        self.similarity_threshold = cfg.get("similarity_threshold", 0.7)
        self.output_dir = Path(
            cfg.get("output_dir", "~/github_tradingpro/trading/data/import")
        ).expanduser()

        if self.enabled:
            self.output_dir.mkdir(parents=True, exist_ok=True)

        self._clusters: List[EventCluster] = []
        self._pending_reports: List[Dict] = []
        logger.info(
            "CrossSourceTracker initialized: enabled=%s, min_sources=%d, window=%dm",
            self.enabled, self.min_sources, self.window_minutes,
        )

    def feed(self, new_items: List, similar_items: List[Tuple] = None):
        if not self.enabled:
            return

        all_items = list(new_items or [])
        if similar_items:
            for tup in similar_items:
                if len(tup) >= 2:
                    all_items.append(tup[0])
                    all_items.append(tup[1])

        if not all_items:
            return

        for item in all_items:
            self._match_or_create_cluster(item)
        self._check_and_report()

    def flush_expired(self):
        if not self.enabled:
            return
        now = datetime.now()
        expired = []
        active = []
        for cluster in self._clusters:
            idle_minutes = (now - cluster.last_seen).total_seconds() / 60
            if idle_minutes >= self.window_minutes:
                expired.append(cluster)
            else:
                active.append(cluster)

        self._clusters = active

        for cluster in expired:
            if cluster.source_count >= self.min_sources and not cluster.reported:
                self._pending_reports.append(cluster.to_report())
                cluster.reported = True
                logger.info(
                    "窗口关闭输出事件: [%d源] %s",
                    cluster.source_count, cluster.title[:60],
                )

        self._write_reports()

    def _match_or_create_cluster(self, item):
        src = item.source.value if hasattr(item.source, 'value') else str(item.source)
        norm_title = _normalize_title(item.title)

        best_cluster = None
        best_sim = 0.0

        for cluster in self._clusters:
            # 跳过已包含该源的簇
            if src in cluster.sources:
                continue
            sim = SequenceMatcher(
                None,
                norm_title,
                _normalize_title(cluster.title),
            ).ratio()
            if sim >= self.similarity_threshold and sim > best_sim:
                best_cluster = cluster
                best_sim = sim

        if best_cluster:
            best_cluster.items.append(item)
            best_cluster.sources.add(src)
            best_cluster.last_seen = datetime.now()
            # 用更长的标题作为代表
            if len(item.title) > len(best_cluster.title):
                best_cluster.title = item.title
            # 更新发布时间范围
            pt = getattr(item, 'publish_time', None)
            if pt:
                if best_cluster.publish_earliest is None or pt < best_cluster.publish_earliest:
                    best_cluster.publish_earliest = pt
                if best_cluster.publish_latest is None or pt > best_cluster.publish_latest:
                    best_cluster.publish_latest = pt
        else:
            cluster = EventCluster(
                title=item.title,
                items=[item],
                sources={src},
            )
            pt = getattr(item, 'publish_time', None)
            if pt:
                cluster.publish_earliest = pt
                cluster.publish_latest = pt
            self._clusters.append(cluster)

    def _check_and_report(self):
        for cluster in self._clusters:
            if cluster.source_count >= self.min_sources and not cluster.reported:
                self._pending_reports.append(cluster.to_report())
                cluster.reported = True
                logger.info(
                    "检测到跨源事件: [%d源] %s",
                    cluster.source_count, cluster.title[:60],
                )

    def _write_reports(self):
        if not self._pending_reports:
            return

        now = datetime.now()
        filename = f"cross_source_{now.strftime('%Y%m%d_%H%M%S')}.jsonl"
        filepath = self.output_dir / filename
        tmp_path = filepath.with_suffix(filepath.suffix + ".writing")

        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                for report in self._pending_reports:
                    f.write(json.dumps(report, ensure_ascii=False, default=str) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.rename(tmp_path, filepath)
            count = len(self._pending_reports)
            self._pending_reports.clear()
            logger.info("跨源事件报告输出: %s (%d 条事件)", filepath, count)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise
