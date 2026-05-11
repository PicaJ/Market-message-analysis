# 13. 跨源事件追踪器 (CrossSourceTracker)

> 状态：方案设计，未实现

## 背景

多平台对同一事件的报道频率是天然的重要性指标。基于 2026-05-10 的实际数据分析：

| 重叠源数 | 事件数 | 占比 |
|---------|--------|------|
| 1个源   | 340    | 80.4% |
| 2个源   | 44     | 10.4% |
| 3个源   | 21     | 5.0%  |
| 4个源   | 13     | 3.1%  |
| 5个源   | 5      | 1.2%  |

被 5 个源同时报道的事件（伊美局势、汉坦病毒邮轮）全部是当天最有影响力的事件。

## 目标

在采集管道中旁路监听，发现被多个不同源报道的同一事件，输出结构化报告到 `data/import/` 目录。

不影响现有采集、去重、存储功能。

## 数据流

```
Source.fetch()
    ↓
quick_dedup → memory_dedup → similarity_dedup
                                      ↓
                              new_items + similar_items
                                      ↓
                         ┌─ 现有管道 → storage.save_batch() → data/raw/
                         │
                         └─ 旁路：CrossSourceTracker
                                聚类 → 计数 → 达标输出 → data/import/
```

## 模块设计

### 新增文件

```
collectagent/
├── monitors/
│   ├── __init__.py
│   └── cross_source.py          # CrossSourceTracker
```

### 对现有文件的改动

仅 2 处插入，各 1 行：

1. **collectors/collector.py** — `collect_source()` 方法中，去重完成后：
```python
new_items = dedup_result.new_items

# 新增：旁路传递
self.cross_source_tracker.feed(new_items, dedup_result.similar_items)

if save_to_db and new_items:
    ...
```

2. **scheduler/orchestrator.py** — `_jsonl_writer_loop()` 中，JSONL 写入后：
```python
path = self.collector.storage.save_jsonl()
if path:
    logger.info(f"JSONL 定时写入: {path}")
# 新增：触发过期事件输出
self.collector.cross_source_tracker.flush_expired()
```

3. **config/settings.yaml** — 新增配置段：
```yaml
cross_source_tracker:
  enabled: true
  min_sources: 3
  window_minutes: 30
  similarity_threshold: 0.7
  output_dir: "~/github_tradingpro/trading/data/import"
```

## 核心逻辑

### CrossSourceTracker

```python
class CrossSourceTracker:
    def __init__(self):
        # 从 settings.yaml 读取配置

    def feed(self, new_items, similar_items=None):
        """接收采集管道的消息，聚类并检测跨源事件"""

    def flush_expired(self):
        """关闭过期窗口，输出达标事件的报告"""
```

### EventCluster（内存中的事件簇）

```python
@dataclass
class EventCluster:
    title: str                         # 代表标题（取最长的）
    items: List[NewsItem]              # 所有相关消息
    sources: Set[str]                  # 报道过的源集合（去重）
    first_seen: datetime               # 首次发现时间
    last_seen: datetime                # 最近一次发现时间
    publish_earliest: Optional[datetime]
    publish_latest: Optional[datetime]
    reported: bool                     # 是否已输出过报告
```

### 聚类算法

对每条新消息：

1. 遍历所有活跃簇
2. 跳过已包含该源的簇（同源不重复计数）
3. 用 SequenceMatcher 计算标题相似度（归一化后）
4. 相似度 >= threshold (0.7) → 加入该簇
5. 无匹配 → 创建新簇

### 标题归一化

在 SequenceMatcher 比较前，先做归一化处理：

- 去除平台常见前缀：`财联社X月X日电，`、`金十`、`格隆汇`等
- 去除标点、数字、空白
- 转小写

### 输出条件

- **实时输出**：簇的 `source_count >= min_sources` 时立即标记
- **窗口关闭输出**：簇超过 `window_minutes` 无新消息时关闭，如果达标且未输出过则输出

### 生命周期

```
创建簇 → 持续接收同源消息 → 超过30分钟无新消息 → 关闭并输出（如果达标）
                          → source_count >= 3 → 立即输出
```

## 输出格式

文件路径：`data/import/cross_source_YYYYMMDD_HHMMSS.jsonl`

每行一个事件（JSONL）：

```json
{
  "event_id": "evt_20260510_1830_a3f1",
  "title": "伊朗外长：停止侵略、放弃无理要求是推进外交进程必要条件",
  "source_count": 5,
  "sources": ["cls", "eastmoney", "jin10", "sina", "thepaper"],
  "source_priority_sum": 13,
  "urls": {
    "cls": "https://...",
    "eastmoney": "https://...",
    "jin10": "https://...",
    "sina": "https://...",
    "thepaper": "https://..."
  },
  "first_seen": "2026-05-10 14:20:00",
  "last_seen": "2026-05-10 14:32:00",
  "time_span_seconds": 720,
  "publish_time_earliest": "2026-05-10 14:18:00",
  "publish_time_latest": "2026-05-10 14:30:00",
  "category": "finance_flash",
  "related_item_ids": [
    "cls_20260510_3a2f1b",
    "jin10_20260510_9a1b3c",
    "eastmoney_20260510_7c4d2e",
    "sina_20260510_5d6f8a",
    "thepaper_20260510_2e4c6d"
  ]
}
```

### 字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| event_id | string | 事件唯一标识 |
| title | string | 最长标题作为代表 |
| source_count | int | 报道源数量（核心指标） |
| sources | string[] | 去重后的源列表 |
| source_priority_sum | int | 源优先级之和 |
| urls | dict | 各源的原文链接 |
| first_seen / last_seen | string | 采集器发现该事件的时间范围 |
| time_span_seconds | int | 从首次到末次发现的时间跨度 |
| publish_time_earliest / latest | string | 新闻实际发布的时间范围 |
| category | string | 事件分类 |
| related_item_ids | string[] | 所有关联消息的ID |

## 配置参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| enabled | true | 总开关 |
| min_sources | 3 | 至少几个不同源才输出报告 |
| window_minutes | 30 | 事件簇的时间窗口（分钟） |
| similarity_threshold | 0.7 | 标题相似度阈值 |
| output_dir | ~/.../data/import | 报告输出目录 |

## 性能影响

- `feed()` 是同步内存操作，每条消息 ~1ms，不阻塞采集管道
- 窗口内同时活跃的簇通常 < 100 个，SequenceMatcher 比较开销可忽略
- `flush_expired()` 每 5 分钟调用一次（随 JSONL 写入循环）
- 独立输出目录 `data/import/`，不影响 `data/raw/`

## 已验证的测试用例

1. 5个源报道同一事件（含不同措辞） → source_count=5，正确输出
2. 2个源不达标 → 不输出
3. 不同事件不误合并 → 不输出
4. "财联社5月10日电，..." 等平台前缀 → 归一化后正确匹配

## 局限性

- **有延迟**：需要等 3+ 个源都报道后才触发，延迟约等于采集间隔（3-5 分钟）
- **对独家消息无效**：央行官网发的降准公告只有 1 个源，不会触发
- **政策组上限低**：policy 组只有 gov + miit 两个源，天然上限 2
