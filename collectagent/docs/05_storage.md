# 模块文档：collectors/storage.py — 存储层

## 一句话说明

存储层负责把去重后的新闻保存到内存缓存和 JSONL 文件。内存缓存辅助去重和报告生成，JSONL 文件是唯一持久输出，供 indexagent 消费。

---

## 架构

```
NewsStorage
├── 内存缓存 (_items: List[Dict])
│   └── 辅助去重、报告生成
│
├── 待输出列表 (_pending_items: List[Dict])
│   └── 等待写入 JSONL 的原始数据
│
└── JSONL 文件输出
    └── ~/github_tradingpro/trading/data/raw/collect_YYYYMMDD_HHMMSS.jsonl
        └── 供 indexagent 导入、向量化、索引
```

---

## 接口详解

### `__init__()` — 初始化

```python
class NewsStorage:
    def __init__(self, jsonl_dir: Optional[str] = None):
        self._memory_limit = storage_cfg.get("memory_limit", 200000)
        self._jsonl_dir = Path(jsonl_dir or output_cfg.get("jsonl_dir") or "~/github_tradingpro/trading/data/raw").expanduser()
        self._items: List[Dict] = []            # 内存缓存
        self._pending_items: List[Dict] = []    # 待写入 JSONL
```

从 `config/settings.yaml` 读取 `storage.memory_limit` 和 `output.jsonl_dir`。

启动时自动清理超过 1 小时的 `.writing` 残留文件（进程崩溃遗留）。

### `save_batch()` — 批量保存

```python
async def save_batch(
    self,
    items: List,                   # NewsItem 列表
    trace_id: Optional[str] = None,
) -> Dict[str, Any]:
```

**工作流程**：

```
1. 记录到 _pending_items（等待 save_jsonl() 写入文件）
2. 写入 _items 内存缓存（辅助去重和报告生成）
3. 内存缓存超限自动裁剪（保留最近 memory_limit 条）
4. 打印结构化日志 [DATA]
```

**返回值**：
```python
{
    "new_count": 20,
    "new_ids": ["cls_20260507_a3f8b2c1"],
    "failed_count": 0,
}
```

### `save_jsonl()` — 写入 JSONL 文件（原子写入）

```python
def save_jsonl(self, trace_id: Optional[str] = None) -> Optional[str]:
```

将 `_pending_items` 写入 JSONL 文件，每行一条 JSON 记录。写入后清空 `_pending_items`。

- 文件名：`collect_YYYYMMDD_HHMMSS.jsonl`
- 输出目录：`output.jsonl_dir` 配置的路径
- 写入前去掉 `vector` 字段（indexagent 会自己生成）
- 序列化 datetime 为字符串

**原子写入流程**（防止 indexagent 读到不完整文件）：

```
1. 写入 collect_*.jsonl.writing 临时文件
2. flush() + os.fsync() 确保数据落盘
3. os.rename() 原子重命名为 .jsonl（Linux 保证同文件系统 rename 原子性）
4. 失败时自动清理 .writing 临时文件
```

indexagent 的 glob 模式 `collect_*.jsonl` 不会匹配 `.writing` 文件，因此只会看到写入完成的文件。

**返回值**：文件路径（str）或 None（无待输出数据时）

### JSONL 定时写入（守护模式）

守护模式下，JSONL 文件由独立的 `_jsonl_writer_loop` 定时写出，而不是每次采集后立即写出。

**写入间隔**由 `output.jsonl_interval` 控制（默认 5 分钟）：

```yaml
output:
  jsonl_dir: "~/github_tradingpro/trading/data/raw"
  jsonl_interval: 5            # 每 5 分钟写一个 JSONL 文件
```

**设计原因**：
- 守护模式下各分组每 3~60 分钟采集一次，如果每次采集都写一个文件，会产生大量碎片文件
- 定时批量写入减少文件数量，降低 indexagent 的处理压力
- 单次采集模式（`--source`/`--group`/`--days`）不受此影响，采集结束后立即写入

**数据安全**：
- `_pending_items` 存储在内存中，如果进程崩溃会丢失未写入的数据
- 守护模式退出时（Ctrl+C）会在 `finally` 块中调用 `save_jsonl()` 将剩余数据写出
- `jsonl_interval` 越小，数据丢失风险越低，但文件越多

### `load_recent_hashes()` — 预热去重缓存

```python
def load_recent_hashes(self, hours: int = 48) -> set:
```

从最近的 JSONL 文件加载 `content_hash`，用于启动时预热去重缓存。同步方法（不是 async）。

- 扫描最近 10 个 JSONL 文件
- 只读取文件时间在 `hours` 小时内的
- 返回 `content_hash` 的 set

### `get_all_items()` — 获取全部数据

```python
def get_all_items(self) -> List[Dict]:
```

同步方法，返回内存中所有数据。报告生成器使用此方法。

---

## 数据流转

```
采集器抓取 100 条新闻
    ↓ 去重后剩 50 条
    ↓
storage.save_batch(50条)
    ↓
├─ _pending_items: 记录 50 条（等待写入 JSONL）
├─ _items: 缓存 50 条（辅助去重和报告）
└─ 日志: [DATA] cls | 2026-05-07 21:34 | ...

守护模式: _jsonl_writer_loop 每 5 分钟触发
单次模式: main.py 直接调用
    ↓
storage.save_jsonl()
    ↓
写入 collect_20260507_213400.jsonl.writing（临时文件）
    ↓ flush + fsync 确保落盘
    ↓ os.rename() 原子重命名
    ↓
~/github_tradingpro/trading/data/raw/collect_20260507_213400.jsonl
    ↓
清空 _pending_items

报告生成
    ↓
storage.get_all_items()  → 返回 _items
    ↓
generate_report(items)  → 写入 reports/*.md

预热去重缓存（下次启动时）
    ↓
storage.load_recent_hashes(hours=48)  → 从 JSONL 文件读取 content_hash
    ↓
quick_dedup.seed_hashes(hashes)
```
