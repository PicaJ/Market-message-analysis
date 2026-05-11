# 模块文档：collectors/collector.py — 采集器框架

## 一句话说明

采集器框架 `BaseNewsCollector` 负责调度多个采集源、管理去重流程和控制并发。所有具体的采集调度逻辑都在此类中实现。

---

## 架构

```
BaseNewsCollector
├── storage: NewsStorage           # 内存缓存 + JSONL 输出
├── dedup: DeduplicationEngine     # 精确去重
├── quick_dedup: QuickDeduplicator # 快速去重
├── _semaphore: asyncio.Semaphore  # 并发控制
│
├── collect_source()               # 采集单源（实时）
├── collect_source_history()       # 采集单源（历史）
├── collect_all()                  # 采集全部实时源
├── collect_all_with_history()     # 采集全部（自动切换历史模式）
├── collect_group()                # 采集指定分组
└── close()                        # 关闭资源
```

---

## 初始化

```python
class BaseNewsCollector:
    def __init__(self, storage=None, dedup_engine=None, quick_dedup=None):
        self.MAX_CONCURRENT = config.get("max_concurrent", 5)
        self.HISTORY_THRESHOLD_HOURS = config.get("history_threshold_hours", 48)
        self._semaphore = asyncio.Semaphore(self.MAX_CONCURRENT)
```

---

## 实时源采集

### `collect_source()` — 采集单源

```python
async def collect_source(
    self, source_id: str,
    since: Optional[datetime] = None,
    limit: int = 100,
    save_to_db: bool = True,
    trace_id: Optional[str] = None,
) -> CollectResult:
```

**去重流程**：
1. `quick_dedup.quick_dedup()` — 快速去重
2. `dedup.deduplicate_in_memory()` — 批次内 content_hash 去重
3. `dedup.check_new_batch()` — SimHash + 标题相似度去重
4. `storage.save_batch()` — 保存新新闻
5. `quick_dedup.batch_mark_seen()` — 标记已处理

### `collect_all()` — 采集全部实时源

```python
async def collect_all(
    self, since_hours=None, limit_per_source=100,
    save_to_db=True, trace_id=None,
) -> CollectResult:
```

并行采集所有实时源（排除 AKShare 历史源），用信号量控制并发数（`MAX_CONCURRENT`）。

通过 `_is_realtime_source()` 判断是否为实时源（排除 `AsyncAkshareSource` 子类）。

---

## 历史源采集

### `collect_source_history()` — 采集单源历史

```python
async def collect_source_history(
    self, source_id: str,
    start_date: str, end_date: str,
    save_to_db=True, trace_id=None,
) -> CollectResult:
```

与 `collect_source()` 类似，但：
- 调用 `source.fetch_history()` 而非 `fetch()`
- 使用 `dedup.check_exact_only()` 而非 `check_new_batch()`（避免标题相似度误杀不同公司的公告）

### `collect_all_with_history()` — 混合采集

```python
async def collect_all_with_history(
    self, since_hours=None, limit_per_source=100,
    save_to_db=True, trace_id=None,
) -> CollectResult:
```

当 `since_hours > HISTORY_THRESHOLD_HOURS`（默认 48 小时）时，支持 `fetch_history` 的源自动切换到历史模式。

---

## 分组采集

### `collect_group()` — 采集指定分组

```python
async def collect_group(
    self, group: str,
    since_hours=None, since=None,
    limit_per_source=100, save_to_db=True, trace_id=None,
) -> CollectResult:
```

从 `SOURCE_GROUPS` 获取分组内的源列表，并行采集。

---

## 并发控制

```python
async def _bounded_collect(self, source_id, since, limit, save_to_db, trace_id):
    async with self._semaphore:  # 限制同时采集的源数量
        return await self.collect_source(...)

async def _bounded_collect_history(self, source_id, start_date, end_date, ...):
    async with self._semaphore:
        return await self.collect_source_history(...)
```

`MAX_CONCURRENT` 从 `config/settings.yaml` 的 `collector.max_concurrent` 读取，默认 5。
