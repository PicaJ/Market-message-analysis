"""
统一日志配置

用 loguru 接管全部日志:
- console  : INFO 级别，输出运行状态
- error.log: WARNING+ 级别，持久化异常，按天轮转，保留 30 天
- run.log  : DEBUG 级别，全量运行日志，按天轮转，保留 7 天

容量控制: 日志目录上限 8GB，超出时清理最旧的 5GB 文件。
"""

import sys
import time
import logging
import threading
from pathlib import Path

from loguru import logger

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# ── 容量控制参数 ──
MAX_LOG_BYTES = 8 * 1024 ** 3   # 8 GB
CLEANUP_BYTES = 5 * 1024 ** 3   # 清理 5 GB
_CHECK_INTERVAL = 1800          # 每 30 分钟检查一次


def _cleanup_log_dir(log_dir: Path) -> None:
    """检查日志目录总大小，超限则按时间从旧到新删除，直到释放 CLEANUP_BYTES。"""
    log_files = []
    total = 0
    for f in log_dir.iterdir():
        if f.is_file():
            total += f.stat().st_size
            log_files.append((f, f.stat().st_size, f.stat().st_mtime))

    if total <= MAX_LOG_BYTES:
        return

    logger.warning(
        "日志目录超限: {:.2f}GB / {:.0f}GB，开始清理旧日志",
        total / (1024 ** 3), MAX_LOG_BYTES / (1024 ** 3),
    )
    log_files.sort(key=lambda x: x[2])

    freed = 0
    for f, size, _ in log_files:
        if freed >= CLEANUP_BYTES:
            break
        try:
            f.unlink()
            freed += size
            logger.info("删除旧日志: {} ({:.1f}MB)", f.name, size / (1024 ** 2))
        except OSError:
            pass

    logger.info("日志清理完成，释放 {:.2f}GB", freed / (1024 ** 3))


def _periodic_cleanup(log_dir: Path) -> None:
    """守护线程：定期检查日志容量。"""
    while True:
        time.sleep(_CHECK_INTERVAL)
        try:
            _cleanup_log_dir(log_dir)
        except Exception:
            pass


def _start_cleanup_thread(log_dir: Path) -> None:
    t = threading.Thread(target=_periodic_cleanup, args=(log_dir,), daemon=True)
    t.start()


class _LoguruInterceptHandler(logging.Handler):
    """将 stdlib logging 重定向到 loguru"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


def setup_logging(level: str = "INFO") -> None:
    """
    初始化全局日志

    调用一次即可，所有模块（含 stdlib logging）统一走 loguru。
    """
    LOG_DIR.mkdir(exist_ok=True)
    logger.remove()

    # --- console: 运行状态 ---
    logger.add(
        sys.stderr,
        level=level,
        format=(
            "<green>{time:HH:mm:ss}</green> | "
            "<level>{level:<7}</level> | "
            "{message}"
        ),
        colorize=True,
    )

    # --- error.log: WARNING 及以上，含完整 traceback ---
    logger.add(
        LOG_DIR / "error_{time:YYYY-MM-DD}.log",
        level="WARNING",
        format=(
            "{time:YYYY-MM-DD HH:mm:ss.SSS} | "
            "{level:<8} | "
            "{name}:{function}:{line} | "
            "{message}"
        ),
        rotation="00:00",
        retention="30 days",
        encoding="utf-8",
        backtrace=True,
        diagnose=True,
    )

    # --- 全量运行日志 (DEBUG+) ---
    logger.add(
        LOG_DIR / "run_{time:YYYY-MM-DD}.log",
        level="DEBUG",
        format=(
            "{time:YYYY-MM-DD HH:mm:ss.SSS} | "
            "{level:<8} | "
            "{name}:{function}:{line} | "
            "{message}"
        ),
        rotation="00:00",
        retention="7 days",
        encoding="utf-8",
    )

    # 将 stdlib logging 重定向到 loguru
    logging.basicConfig(handlers=[_LoguruInterceptHandler()], level=0, force=True)

    # 安静第三方库
    for noisy in ("httpx", "httpcore", "asyncio", "urllib3",
                   "pymilvus", "sentence_transformers", "faiss",
                   "transformers", "huggingface_hub", "torch", "numpy"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # ── 容量控制：启动时检查 + 后台定期检查 ──
    _cleanup_log_dir(LOG_DIR)
    _start_cleanup_thread(LOG_DIR)

    logger.info("日志系统已初始化 | level={} | dir={}", level, LOG_DIR)
