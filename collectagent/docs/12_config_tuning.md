# 配置指南：采集分组、频率与时间窗口

## 一句话说明

这份文档说明分组频率怎么配，以及当前配置的调优建议。所有参数从 `settings.yaml` 动态加载，修改后重启即生效。

---

## 当前配置

| 分组 | 源 | 频率 | since_hours | limit | 1小时产生量 |
|------|-----|------|-------------|-------|------------|
| finance_flash | cls, wallstreetcn, jin10, eastmoney, sina, thx | 3 分钟 | 1 | 5000 | ~3000 条 |
| finance_discuss | xueqiu | 10 分钟 | 2 | 1000 | ~180 条 |
| policy | gov, miit | 30 分钟 | 48 | 500 | ~74 条 |
| tech_general | thepaper | 30 分钟 | 2 | 500 | ~64 条 |
| cctv_daily | akshare_cctv | 60 分钟 | 24 | 200 | ~9 条 |

## 配置参数详解

### `interval` — 采集频率（分钟）

多长时间触发一次采集。决定你能多快发现新消息。

```
interval = 3  →  每 3 分钟采集一次
                  盘中 4 小时 = 80 次
                  延迟上限 = 3 分钟（最坏情况）
```

**选值原则**：
- 频率越高 → 发现越快 → 但 API 压力越大，可能被封
- 频率越低 → API 安全 → 但可能错过短线机会
- 财联社/金十这类实时快讯源，3 分钟已经足够

### `since_hours` — 回溯时间窗口（小时）

每次采集时，只保留最近 N 小时内的新闻。这是一个 **事后过滤器**。

```
since_hours = 1  →  fetch 后，过滤掉发布时间 > 1 小时前的新闻
```

**作用**：防止系统停机后重启时，把大量旧新闻当作新消息处理。

**注意**：这个参数只做过滤，**不影响 API 返回多少数据**。API 返回多少取决于 API 自身。

### `limit` — 单次最多抓取条数

每个源单次采集的最大抓取条数，通过 `GROUP_LIMITS` 传递给 `collect_group()`。

**应设为远大于 API 实际返回量**，作为冗余上限防止截断。当 API 返回量达到 limit 时，框架层会打印 WARNING：

```
WARNING [abc12345] [财联社] 已达 limit=5000 上限，可能存在未获取的消息 (实际获取 5000 条)
```

各源的翻页参数（`max_pages`、`page_size`）在 `sources.{source_id}` 中单独配置，用于控制分页行为。

---

## JSONL 写入间隔

守护模式下，JSONL 文件由 `_jsonl_writer_loop` 按 `jsonl_interval`（默认 5 分钟）定时写出：

```yaml
output:
  jsonl_dir: "~/github_tradingpro/trading/data/raw"
  jsonl_interval: 5            # 每 5 分钟写一个 JSONL 文件
```

| jsonl_interval | 效果 | 适用场景 |
|----------------|------|----------|
| 1 | 每分钟一个文件，文件多但延迟低 | 需要极低入库延迟 |
| 5 | 每 5 分钟一个文件（默认） | 均衡 |
| 15 | 每 15 分钟一个文件 | 降低 indexagent 处理频率 |
| 30 | 每 30 分钟一个文件 | 非交易时段节能 |

单次采集模式（`--source`/`--group`/`--days`）不受此参数影响，采集结束后立即写入。

---

## 截断监控

系统在两个层面监控数据是否被截断：

### 1. 源级截断（max_pages）

分页源在翻页结束时检查是否达到了 `max_pages` 上限：

```
WARNING [abc12345] [同花顺] 已达 max_pages=50 上限，可能存在未获取的消息
WARNING [abc12345] [东方财富] 已达 max_pages=30 上限，可能存在未获取的消息
```

**处理**：增大 `settings.yaml` 中对应源的 `max_pages`。

### 2. 框架级截断（limit）

框架层在 `collect_source()` 中检查 API 返回量是否达到分组的 `limit`：

```
WARNING [abc12345] [财联社] 已达 limit=5000 上限，可能存在未获取的消息 (实际获取 5000 条)
```

**处理**：增大对应分组的 `limit`。

---

## 当前配置说明

### finance_flash — since_hours=1 合理

6 个源 × ~320 条/次 × 每 3 分钟一次 = 每小时 ~6400 条写入 dedup 缓存。

QuickDeduplicator 的缓存上限默认 10,000 条（`quick_dedup_max_cache`），超过后裁剪一半。`since_hours=1` 和 trim 周期接近，边界漏网概率低。

如需更保守，可将 `quick_dedup_max_cache` 提高到 50,000。

### policy — since_hours=48 已优化

Gov 返回最近 20 条（时间跨度 2 个月），MIIT 返回 17 条。`since_hours=48` 足够覆盖周末和节假日后的补采集，同时避免每次重复处理大量旧数据。

### tech_general — interval=30 已优化

澎湃 API 一次返回 ~32 条。30 分钟内通常发布 15-20 条，不会超过 API 上限。

### cctv_daily — 低频采集

新闻联播每天一期（~9 条），60 分钟采集一次足够。

### Sina 非交易时段返回少

交易时段（9:30-15:00）Sina 滚动新闻量大，非交易时段几乎没有更新。这是正常行为，无需修改配置。

---

## 会不会漏掉重要消息？

### 正常运行（不漏）

```
消息发布于 10:30:00
│
├─ finance_flash: 10:30:00 ~ 10:33:00 之间被采集到（interval=3min）
│   since_hours=1 → 10:30 的消息不会被过滤
│   QuickDedup → 全新消息，通过
│   → 保存到 JSONL（5 分钟内被 _jsonl_writer_loop 写出）
```

### 风险场景 1：系统宕机超过 since_hours

```
消息发布于 周五 20:00
系统宕机，周日才恢复
│
├─ finance_flash since_hours=1 → 过滤掉了 ❌
│   但：这是3天前的快讯，已经没有时效性，丢了可以接受
│
├─ policy since_hours=48 → 如果消息在48小时内，不会丢失 ✅
```

**缓解方案**：系统启动时做一次 `--days 1` 的全量采集（启动补偿）。

### 风险场景 2：API 返回条数有限，消息被截断

截断监控会打印 WARNING 日志，增大 `max_pages` 或 `limit` 即可解决。

---

## 配置调优速查表

| 想要... | 调什么 | 方向 |
|---------|--------|------|
| 更快发现消息 | `interval` | 减小（但注意 API 限制） |
| 防止宕机丢消息 | `since_hours` | 增大（但增加重复计算） |
| 减少内存占用 | `since_hours` 或 `quick_dedup_max_cache` | 减小 |
| 采集更多条目 | `limit` | 增大 |
| 减少 JSONL 文件数 | `jsonl_interval` | 增大 |
| 加快入库延迟 | `jsonl_interval` | 减小 |
| 盘后节能 | `interval` | 增大 |
| 防止 API 封禁 | `interval` 或 `request_delay` | 增大 |
| 增大去重缓存 | `quick_dedup_max_cache` | 增大 |
| 增大内存存储 | `storage.memory_limit` | 增大 |
| 修改 JSONL 输出目录 | `output.jsonl_dir` | 改路径 |
| 防止翻页截断 | `sources.*.max_pages` | 增大 |

---

## 相关配置项

```yaml
# 数据输出
output:
  jsonl_dir: "~/github_tradingpro/trading/data/raw"
  jsonl_interval: 5

# 分组配置
groups:
  finance_flash:
    sources: ["cls", "wallstreetcn", "jin10", "eastmoney", "sina", "thx"]
    interval: 3
    since_hours: 1
    limit: 5000
  policy:
    sources: ["gov", "miit"]
    interval: 30
    since_hours: 48
    limit: 500

# 各源独立配置
sources:
  cls:
    api_url: "https://www.cls.cn/nodeapi/updateTelegraphList"
    max_pages: 100
  thx:
    max_pages: 50
    page_size: 400
  miit:
    api_url: "https://www.miit.gov.cn/search-front-server/api/search/info"
  thepaper:
    sidebar_url: "https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar"

# 存储
storage:
  memory_limit: 200000

# 去重
dedup:
  quick_dedup_max_cache: 10000
  title_similarity_threshold: 0.85
  simhash_max_distance: 10

# 采集器
collector:
  max_concurrent: 5
  history_threshold_hours: 48

# HTTP
http:
  timeout: { connect: 10.0, read: 30.0 }
  retry: { attempts: 3, backoff: { multiplier: 0.5, min: 0.5, max: 5 } }
  connection_pool: { max_connections: 20, max_keepalive: 10 }
```

---

## 如何应用配置

所有参数通过 `_load_groups_from_config()` 从 `settings.yaml` 动态加载，修改后重启即生效：

| 配置 | 配置路径 | 说明 |
|------|----------|------|
| SOURCE_GROUPS | `groups.*.sources` | 每个分组包含的源列表 |
| GROUP_INTERVALS | `groups.*.interval` | 采集间隔（分钟） |
| GROUP_SINCE_HOURS | `groups.*.since_hours` | 回溯时间窗口（小时） |
| GROUP_LIMITS | `groups.*.limit` | 每源最大抓取条数 |
| JSONL 写入间隔 | `output.jsonl_interval` | 守护模式 JSONL 文件写入间隔 |
| HTTP 超时/重试 | `http.*` | 直接生效 |
| 去重/存储参数 | `dedup.*` / `storage.*` | 直接生效 |
| 各源 URL/翻页参数 | `sources.*` | 直接生效 |
