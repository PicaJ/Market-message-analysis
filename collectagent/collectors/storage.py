"""
存储层

职责: 内存缓存 + JSONL 原始数据输出
向量存储和语义检索已移至 indexagent
"""

import json
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

from config import load_config


class NewsStorage:
    """
    新闻存储

    内存缓存（辅助去重） + JSONL 文件输出（供 indexagent 消费）
    """

    def __init__(self, jsonl_dir: Optional[str] = None):
        config = load_config()
        storage_cfg = config.get("storage", {})
        self._memory_limit = storage_cfg.get("memory_limit", 200000)

        output_cfg = config.get("output", {})
        self._jsonl_dir = Path(
            jsonl_dir
            or output_cfg.get("jsonl_dir")
            or "~/github_tradingpro/trading/data/raw"
        ).expanduser()
        self._jsonl_dir.mkdir(parents=True, exist_ok=True)

        # 清理进程崩溃遗留的 .writing 临时文件（超过 1 小时视为残留）
        for wf in self._jsonl_dir.glob("collect_*.jsonl.writing"):
            try:
                age_hours = (time.time() - wf.stat().st_mtime) / 3600
                if age_hours > 1:
                    wf.unlink()
                    logger.warning("清理过期临时文件: {}", wf)
            except OSError:
                pass

        self._items: List[Dict] = []
        self._pending_items: List[Dict] = []  # 待写入 JSONL 的原始 items

    async def save_batch(
        self,
        items: List,
        trace_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """保存采集数据到内存 + 记录待输出"""
        result = {"new_count": len(items), "new_ids": [], "failed_count": 0}

        if not items:
            return result

        result["new_ids"] = [item.id for item in items]

        # 记录待写入 JSONL
        for item in items:
            self._pending_items.append(item.model_dump())

        # 内存缓存（辅助去重）
        self._items.extend(item.model_dump() for item in items)
        if len(self._items) > self._memory_limit:
            self._items = self._items[-self._memory_limit:]

        # 结构化日志
        for item in items:
            time_str = (
                item.publish_time.strftime("%Y-%m-%d %H:%M:%S")
                if item.publish_time
                else "?"
            )
            ts_codes = item.ts_codes or []
            code_str = ",".join(ts_codes[:5]) if ts_codes else ""
            logger.info(
                "[DATA] {} | {} | {} | {} | {} | {}",
                item.source.value,
                time_str,
                item.category.value if hasattr(item.category, "value") else item.category,
                code_str,
                (item.title or "")[:80],
                trace_id or "",
            )

        return result

    def save_jsonl(self, trace_id: Optional[str] = None) -> Optional[str]:
        """将本轮采集数据写入 JSONL 文件（原子写入）"""
        if not self._pending_items:
            return None

        now = datetime.now()
        filename = f"collect_{now.strftime('%Y%m%d_%H%M%S')}.jsonl"
        filepath = self._jsonl_dir / filename
        tmp_path = filepath.with_suffix(filepath.suffix + ".writing")

        count = 0
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                for doc in self._pending_items:
                    doc = {k: v for k, v in doc.items() if k != "vector"}
                    doc = self._serialize_doc(doc)
                    f.write(json.dumps(doc, ensure_ascii=False, default=str) + "\n")
                    count += 1
                f.flush()
                os.fsync(f.fileno())

            os.rename(tmp_path, filepath)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise

        self._pending_items.clear()

        size_kb = filepath.stat().st_size / 1024
        logger.info(
            "JSONL 输出: {} ({} 条, {:.1f} KB)",
            filepath, count, size_kb,
        )
        return str(filepath)

    def load_recent_hashes(self, hours: int = 48) -> set:
        """从最近的 JSONL 文件加载 content_hash，用于预热去重缓存"""
        hashes = set()
        cutoff = datetime.now() - timedelta(hours=hours)

        jsonl_files = sorted(
            self._jsonl_dir.glob("collect_*.jsonl"),
            reverse=True,
        )

        for jsonl_file in jsonl_files[:10]:  # 最多扫描最近 10 个文件
            try:
                file_time = datetime.strptime(
                    jsonl_file.stem, "collect_%Y%m%d_%H%M%S"
                )
                if file_time < cutoff:
                    break

                with open(jsonl_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            doc = json.loads(line)
                            h = doc.get("content_hash")
                            if h:
                                hashes.add(h)
                        except json.JSONDecodeError:
                            continue
            except (ValueError, OSError):
                continue

        if hashes:
            logger.info("从 JSONL 预热去重缓存: {} 条 content_hash", len(hashes))
        return hashes

    def get_all_items(self) -> List[Dict]:
        """获取内存中所有数据（报告生成用）"""
        return self._items

    @staticmethod
    def _serialize_doc(doc: Dict) -> Dict:
        """序列化 datetime 等类型"""
        result = {}
        for k, v in doc.items():
            if isinstance(v, datetime):
                result[k] = v.strftime("%Y-%m-%d %H:%M:%S")
            elif isinstance(v, list):
                result[k] = [
                    item.strftime("%Y-%m-%d %H:%M:%S") if isinstance(item, datetime) else item
                    for item in v
                ]
            elif v is None:
                result[k] = ""
            else:
                result[k] = v
        return result
