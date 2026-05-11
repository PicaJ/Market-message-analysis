# 模块文档：utils/logging_config.py — 日志系统

## 一句话说明

基于 loguru 的统一日志系统，接管全部日志输出。3 个输出通道：控制台（彩色）、错误日志文件（WARNING+）、全量运行日志（DEBUG+）。

---

## 架构

```
所有模块 (stdlib logging + loguru)
    │
    ▼
_LoguruInterceptHandler    ← 将 stdlib logging 重定向到 loguru
    │
    ▼
loguru.logger
    ├── console (stderr)     INFO+   彩色格式
    ├── error_{date}.log     WARNING+  每日轮转，保留 30 天
    └── run_{date}.log       DEBUG+    每日轮转，保留 7 天
```

---

## setup_logging()

```python
def setup_logging(level: str = "INFO") -> None:
```

调用一次即可，所有模块统一走 loguru。

**参数**：`level` — 控制台日志级别（默认 INFO），传入 `"DEBUG"` 可看采集细节。

---

## 三个输出通道

### 1. 控制台（stderr）

```
21:39:43 | INFO    | 持久存储已就绪
21:39:44 | INFO    | [DATA] cls | 2026-05-07 21:37:54 | finance_flash | ...
```

彩色格式，只显示 INFO 及以上。

### 2. 错误日志 — `logs/error_{YYYY-MM-DD}.log`

- 级别：WARNING 及以上
- 包含完整 traceback（`backtrace=True, diagnose=True`）
- 每日轮转，保留 30 天
- 格式：`时间 | 级别 | 模块:函数:行号 | 消息`

### 3. 运行日志 — `logs/run_{YYYY-MM-DD}.log`

- 级别：DEBUG 及以上（全量）
- 每日轮转，保留 7 天
- 方便排查问题

---

## 日志重定向

```python
class _LoguruInterceptHandler(logging.Handler):
    """将 stdlib logging 的记录转发给 loguru"""
```

所有使用 `logging.getLogger()` 的第三方库（httpx、tenacity 等）的日志也走 loguru 输出。

**安静第三方库**：httpx、httpcore、asyncio、urllib3 设为 WARNING 级别，避免刷屏。

---

## 使用方式

```python
from utils.logging_config import setup_logging
setup_logging(level="DEBUG")  # 或 "INFO"

from loguru import logger
logger.info("采集完成")
```
