# 模块文档：scheduler/orchestrator.py — 调度器

## 一句话说明

调度器是最上层入口，支持单次采集、分组采集、多天采集、历史采集和守护模式。守护模式下通过独立的 `_jsonl_writer_loop` 定时写出 JSONL 文件。

---

## 架构

```
main.py                         ← 用户从这里启动
  → Orchestrator()
    ├── warmup_dedup()          ← 从 JSONL 预热去重缓存
    ├── run_once()              ← 单次全量/分组采集
    ├── run_group()             ← 分组采集快捷方式
    ├── run_days()              ← 过去 N 天（实时+历史混合）
    ├── run_historical()        ← 历史采集
    ├── run_daemon()            ← 后台持续运行
    │     └── _jsonl_writer_loop  ← 独立协程，定时写 JSONL
    └── shutdown()              ← 优雅关闭（flush 剩余数据）
      → MultiSourceCollector    ← 实际干活的
        → NewsStorage           ← 内存缓存 + JSONL
```

---

## 接口详解

### `__init__()` — 初始化

```python
class Orchestrator:
    def __init__(self):
        self.collector = MultiSourceCollector()
        self._running = False                # 守护模式运行状态
        self._stop_event = asyncio.Event()   # 用于优雅停止
```

### `warmup_dedup()` — 预热去重缓存

```python
async def warmup_dedup(self, hours: int = 48):
```

**流程**：
1. 调用 `storage.load_recent_hashes(hours=48)` 从 JSONL 文件加载 content_hash
2. 调用 `quick_dedup.seed_hashes(hashes)` 写入去重缓存

这样程序重启后不会重复采集已经抓过的新闻。

```python
# main.py 中自动调用
orch = Orchestrator()
await orch.warmup_dedup()
```

### `run_once()` — 执行一次采集

```python
async def run_once(
    self,
    group: Optional[str] = None,
    since_hours: Optional[int] = None,
) -> Dict:
```

**参数**：
| 参数 | 类型 | 说明 |
|------|------|------|
| group | str 或 None | None = 全部源，"policy" = 只采政策组 |
| since_hours | int 或 None | 回溯小时数，None 则按分组默认值 |

通过 `GROUP_LIMITS` 字典将每个分组的 `limit` 传递给 `collect_group()` 的 `limit_per_source` 参数，确保 limit 从配置读取而非硬编码。

**返回值**：
```python
{
    "total_fetched": 342,
    "new_count": 307,
    "duplicate_count": 26,
    "errors": [],
}
```

### `run_group()` — 采集指定分组

```python
async def run_group(self, group: str, since_hours: Optional[int] = None) -> Dict:
```

就是 `run_once(group)` 的快捷方式，自动使用该分组的默认 `since_hours`。

### `run_days()` — 获取过去 N 天的消息

```python
async def run_days(self, days: int) -> Dict:
```

调用 `collect_all_with_history()` —— 支持历史的源自动使用 `fetch_history()`。

### `run_historical()` — 历史数据采集

```python
async def run_historical(
    self,
    start_date: str,          # YYYYMMDD
    end_date: str,            # YYYYMMDD
    sources: Optional[List[str]] = None,
) -> Dict:
```

并行采集所有历史源，使用 `check_exact_only()` 精确去重（不做标题相似度，避免不同公司同标题误杀）。

### `run_daemon()` — 守护模式

```python
async def run_daemon(self, interval_minutes: Optional[int] = None):
```

| 方式 | 参数 | 行为 |
|------|------|------|
| 固定间隔 | `interval_minutes=60` | 所有源每 60 分钟采一次 |
| 分组间隔 | `interval_minutes=None` | 各组按 `GROUP_INTERVALS` 独立并发运行 |

**守护模式的 JSONL 写入机制**：

分组模式下，各分组的 `_run_group_loop()` 只负责采集数据到内存，不直接写 JSONL。独立的 `_jsonl_writer_loop` 按 `jsonl_interval`（默认 5 分钟）定时将内存中的累积数据写为一个 JSONL 文件。

```python
async def _jsonl_writer_loop(self, interval_minutes: int):
    """定时将内存中的采集数据写为 JSONL 文件"""
    await self._sleep_interruptible(interval_minutes * 60)
    while self._running:
        try:
            path = self.collector.storage.save_jsonl()
            if path:
                logger.info(f"JSONL 定时写入: {path}")
        except Exception as e:
            logger.error(f"JSONL writer error: {e}")
        await self._sleep_interruptible(interval_minutes * 60)
```

**退出时的数据安全**：`run_daemon()` 的 `finally` 块调用 `save_jsonl()` 将剩余数据写出：

```python
try:
    # ... daemon loops
finally:
    self._running = False
    path = self.collector.storage.save_jsonl()
    if path:
        logger.info(f"退出时写入剩余数据: {path}")
```

固定间隔模式下，每轮采集结束后直接写入（不使用 `_jsonl_writer_loop`）。

通过 `_stop_event` 实现优雅停止（Ctrl+C）。

### `shutdown()` — 关闭资源

```python
async def shutdown(self):
    self._running = False
    self._stop_event.set()          # 中断 daemon 的 sleep
    await self.collector.close()    # 关闭共享 HTTP 连接池
```

---

## trace_id 追踪

```python
trace_id = uuid.uuid4().hex[:8]  # 如 "c602df55"
```

每次采集生成唯一 ID，所有日志都带这个 ID，方便追踪同一次采集的完整流程。
