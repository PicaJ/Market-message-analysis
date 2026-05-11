# 模块文档：collectors/dedup/engine.py — 去重引擎

## 一句话说明

去重引擎负责过滤重复新闻。两层去重：QuickDeduplicator 做快速 O(1) 过滤，DeduplicationEngine 做精确的标题相似度比较（SimHash 预筛选 + SequenceMatcher 精确比较）。所有默认值均从配置文件读取（config-driven）。

---

## 为什么需要去重？

同一条新闻可能被多个源报道（如"美联储加息"在财联社、金十、华尔街见闻都有），也可能同一源重复推送。不去重的话，后续分析会看到大量重复内容。

---

## 架构

```
原始新闻列表 (100条)
    │
    ▼
┌──────────────────────┐
│ QuickDeduplicator    │  第一层：O(1) 快速过滤
│ · source_unique_key  │  → 有源ID的条目只按 key 去重 (dict 保序)
│ · title_hash         │  → 无源ID的条目按 title_hash 去重 (dict 保序)
│ · FIFO 淘汰          │  → 超 memory_cache_max 时裁剪前半
│ · seed_hashes()      │  → 启动时从 JSONL 文件预热缓存
└──────────────────────┘
    │ 过滤后 (60条)
    ▼
┌──────────────────────┐
│ DeduplicationEngine  │  第二层：精确去重
│ · content_hash Set   │  → 内容哈希去重
│ · SimHash 预筛选     │  → 字符 trigram SimHash 指纹，O(1) 距离比较
│ · SequenceMatcher    │  → 候选对精确标题相似度 (阈值 0.85)
│ · check_exact_only() │  → 精确去重模式（历史源用，不做标题相似度）
└──────────────────────┘
    │ 最终结果 (50条)
    ▼
  new_items → 保存到存储
```

---

## 配置驱动

所有默认参数从 `config/settings.yaml` 的 `dedup` 节读取：

```yaml
dedup:
  quick_dedup_max_cache: 10000         # QuickDeduplicator 内存缓存上限
  title_similarity_threshold: 0.85     # 标题相似度阈值
  simhash_max_distance: 10             # SimHash 最大距离（预筛选用）
```

模块级函数 `_get_dedup_config()` 负责加载配置。

---

## 接口详解

### 1. QuickDeduplicator（快速去重器）

使用 `dict[str, None]` 保序，支持 FIFO 淘汰。两条路径：
- 有 `source_unique_key`（如公告）→ 按 key 去重，避免不同公司同标题误杀
- 无 `source_unique_key`（如快讯）→ 按 title_hash 去重

#### `quick_dedup()` — 快速去重
```python
async def quick_dedup(self, items: List, trace_id: str = None) -> QuickDedupResult
```

#### `batch_mark_seen()` — 批量标记已见
```python
async def batch_mark_seen(self, items: List, trace_id=None) -> int
```
保存新闻后调用，把新新闻的 key 和 hash 加入缓存。

#### `seed_hashes()` — 预热去重缓存
```python
def seed_hashes(self, content_hashes: set) -> int
```
启动时从 JSONL 文件加载最近 N 小时的 `content_hash`，写入缓存。

#### `_trim()` — FIFO 淘汰
超过 `memory_cache_max` 时裁剪最早插入的一半。

### 2. DeduplicationEngine（精确去重引擎）

#### `deduplicate_in_memory()` — 批次内去重
```python
def deduplicate_in_memory(self, items: List) -> Tuple[List, List]
```
按 `content_hash` 去重。

#### `check_new_batch()` — SimHash 预筛选 + 标题相似度
```python
def check_new_batch(self, items: List) -> DeduplicationResult
```
先用 SimHash O(1) 距离排除不相似标题对，再用 SequenceMatcher 精确比较（阈值 0.85）。

#### `check_exact_only()` — 精确去重（历史源专用）
```python
def check_exact_only(self, items: List) -> DeduplicationResult
```
只检查 content_hash，不做标题相似度。避免不同公司同标题公告误杀。

---

## 完整去重流程（在 collector.py 中串联）

```python
# collector.py 的 collect_source() 方法（实时源）：

# 第1步: QuickDedup
quick_result = await self.quick_dedup.quick_dedup(items)
items_to_check = quick_result.to_check

# 第2步: 批次内 content_hash 去重
unique_items, dup_items = self.dedup.deduplicate_in_memory(items_to_check)

# 第3步: SimHash 预筛选 + 标题相似度去重
dedup_result = self.dedup.check_new_batch(unique_items)

# 第4步: 保存新新闻
new_items = dedup_result.new_items
await self.storage.save_batch(new_items)

# 第5步: 标记已处理
await self.quick_dedup.batch_mark_seen(new_items)

# --- 历史源的 collect_source_history() 用不同的第3步: ---
dedup_result = self.dedup.check_exact_only(unique_items)  # 不做标题相似度
```
