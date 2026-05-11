"""
目录监控 + 自动增量入库

监控 collectagent 输出的 JSONL 目录:
  1. 发现新文件或文件内容更新时，增量导入 SQLite
  2. 对新增记录构建 FAISS 向量索引
  3. 处理完成后归档文件

防重复机制:
  - SQLite 使用 INSERT OR IGNORE (id 主键去重)
  - 文件指纹 (mtime + size) 跟踪已处理状态
  - processing/ 目录锁防止并发处理
  - 崩溃恢复: 启动时重试 processing/ 遗留文件
"""

import asyncio
import hashlib
import json
import shutil
from pathlib import Path
from typing import Dict, Optional

from loguru import logger

from .config import IndexConfig
from .ingest import ingest_jsonl
from .schema import get_db
from .vector_store import VectorStore

# 指纹文件名（存储在 processing_dir 中）
_FINGERPRINT_FILE = "processed_files.json"


class Watcher:
    """JSONL 目录监控器 — 后台常驻，增量同步"""

    def __init__(self, config: IndexConfig, report: bool = False, report_dir: Optional[str] = None):
        self.config = config
        self.report = report
        self.report_dir = Path(report_dir) if report_dir else Path(__file__).resolve().parent.parent / "tests" / "report"
        self.watch_dir = Path(config.watch_dir) if config.watch_dir else Path(config.data_dir) / "raw"
        self.archive_dir = self.watch_dir / "archive"
        self.processing_dir = Path(config.processing_dir)
        self.interval = config.watch_interval
        self._running = False

        # 常驻向量索引（避免每轮重新加载模型）
        self._store: Optional[VectorStore] = None
        # 已处理文件指纹: {filename: {"mtime": float, "size": int}}
        self._fingerprints: Dict[str, dict] = {}
        # 本轮新增的 news_id 列表（用于生成报告）
        self._round_inserted_ids: list[str] = []

    # ── 文件指纹 ────────────────────────────────────────

    def _load_fingerprints(self):
        fp_path = self.processing_dir / _FINGERPRINT_FILE
        if fp_path.exists():
            try:
                self._fingerprints = json.loads(fp_path.read_text(encoding="utf-8"))
                logger.debug("加载文件指纹: {} 条", len(self._fingerprints))
            except (json.JSONDecodeError, OSError) as e:
                logger.warning("指纹文件损坏，重新开始: {}", e)
                self._fingerprints = {}

    def _save_fingerprints(self):
        fp_path = self.processing_dir / _FINGERPRINT_FILE
        fp_path.parent.mkdir(parents=True, exist_ok=True)
        fp_path.write_text(json.dumps(self._fingerprints, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _file_fingerprint(path: Path) -> dict:
        stat = path.stat()
        return {"mtime": stat.st_mtime, "size": stat.st_size}

    def _is_processed(self, path: Path) -> bool:
        """文件是否已处理且内容未变"""
        fp = self._fingerprints.get(path.name)
        if fp is None:
            return False
        current = self._file_fingerprint(path)
        return fp["mtime"] == current["mtime"] and fp["size"] == current["size"]

    def _mark_processed(self, path: Path):
        self._fingerprints[path.name] = self._file_fingerprint(path)
        self._save_fingerprints()

    # ── 向量索引管理 ────────────────────────────────────

    def _get_store(self) -> VectorStore:
        if self._store is None:
            self._store = VectorStore(self.config)
            self._store.load()
        return self._store

    def _release_store(self):
        if self._store is not None:
            self._store = None

    # ── 核心: 处理单个文件 ──────────────────────────────

    async def _process_file(self, jsonl_path: Path) -> int:
        """处理单个 JSONL 文件，返回新增条数"""
        logger.info("开始处理: {}", jsonl_path.name)

        # 1. 导入 SQLite (INSERT OR IGNORE 自动去重)
        result = await ingest_jsonl(
            self.config.db_path,
            str(jsonl_path),
            self.config.journal_mode,
        )
        inserted = result.get("inserted", 0)
        skipped = result.get("skipped", 0)
        logger.info("导入完成: {} | 新增={}, 跳过={}", jsonl_path.name, inserted, skipped)

        # 收集本轮实际新增的 id
        self._round_inserted_ids.extend(result.get("inserted_ids", []))

        # 2. 增量构建向量索引
        store = self._get_store()
        indexed = await store.build_index(self.config.db_path)
        if indexed > 0:
            store.save()
            logger.info("向量化完成: {} | +{} 条向量 (总: {})", jsonl_path.name, indexed, store.index.ntotal)

        # 3. 标记已处理
        self._mark_processed(jsonl_path)
        return inserted

    # ── 崩溃恢复 ────────────────────────────────────────

    async def _recover_processing(self):
        """处理上次崩溃留在 processing/ 目录中的文件"""
        stale_files = sorted(self.processing_dir.glob("collect_*.jsonl"))
        if not stale_files:
            return

        logger.warning("发现 {} 个未完成文件，开始恢复", len(stale_files))
        for f in stale_files:
            try:
                await self._process_file(f)
                # 恢复成功，移到 archive
                dest = self.archive_dir / f.name
                shutil.move(str(f), str(dest))
                logger.info("恢复归档: {} → {}", f.name, dest.name)
            except Exception as e:
                logger.error("恢复 {} 失败: {} (保留在 processing/)", f.name, e)

    # ── 扫描目录 ────────────────────────────────────────

    async def _scan_and_process(self):
        """扫描目录，处理新增/更新的文件"""
        self._round_inserted_ids = []

        # 排除 processing/ 和 archive/ 子目录中的文件
        jsonl_files = sorted(
            f for f in self.watch_dir.glob("collect_*.jsonl")
            if f.parent == self.watch_dir  # 只取顶层
        )
        if not jsonl_files:
            return

        round_inserted = 0
        for jsonl_file in jsonl_files:
            if not self._running:
                break

            # 跳过已处理且未变化的文件
            if self._is_processed(jsonl_file):
                continue

            try:
                inserted = await self._process_file(jsonl_file)
                round_inserted += inserted
                # 处理成功，归档文件
                self.archive_dir.mkdir(parents=True, exist_ok=True)
                dest = self.archive_dir / jsonl_file.name
                shutil.move(str(jsonl_file), str(dest))
                logger.info("归档: {} → {}", jsonl_file.name, dest.name)
            except Exception as e:
                logger.error("处理 {} 失败: {}", jsonl_file.name, e)

        # 生成报告
        if self.report and round_inserted > 0:
            await self._generate_report()

    async def _generate_report(self):
        """读取本轮新增数据，生成 Markdown 报告"""
        from .hybrid_search import _COLUMNS, _COL_LIST, _parse_row
        from .report import generate_report

        if not self._round_inserted_ids:
            return

        db = await get_db(self.config.db_path)
        try:
            placeholders = ",".join("?" * len(self._round_inserted_ids))
            sql = f"SELECT {_COLUMNS} FROM news_items WHERE id IN ({placeholders})"
            async with db.execute(sql, self._round_inserted_ids) as cur:
                rows = await cur.fetchall()
            items = [_parse_row(_COL_LIST, r) for r in rows]
        finally:
            await db.close()

        from datetime import datetime as _dt
        now_str = _dt.now().strftime("%Y%m%d_%H%M%S")
        filename = generate_report(
            items, self.report_dir, "watch",
            start_time=now_str[:8],
        )
        logger.info("报告已生成: tests/report/{} ({} 条)", filename, len(items))

    # ── 主循环 ──────────────────────────────────────────

    async def run(self):
        """启动监控主循环"""
        self._running = True
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.processing_dir.mkdir(parents=True, exist_ok=True)
        self._load_fingerprints()

        logger.info("=" * 50)
        logger.info("Watcher 启动")
        logger.info("  监控目录: {}", self.watch_dir)
        logger.info("  归档目录: {}", self.archive_dir)
        logger.info("  扫描间隔: {}s", self.interval)
        logger.info("  数据库: {}", self.config.db_path)
        logger.info("  自动报告: {}", "开" if self.report else "关")
        logger.info("=" * 50)

        # 启动时先恢复崩溃遗留 + 处理已有文件
        await self._recover_processing()
        await self._scan_and_process()

        # 进入轮询循环
        while self._running:
            try:
                await asyncio.sleep(self.interval)
                await self._scan_and_process()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("扫描异常: {}", e)

        self._release_store()
        logger.info("Watcher 已停止")

    def stop(self):
        logger.info("Watcher 停止中...")
        self._running = False
