# TradingAgents 感知层 - 使用手册

> TradingAgents Perception Layer - 大A全市场消息采集系统
> 向量存储和语义检索由 indexagent 负责

---

## 目录

1. [快速开始](#一快速开始)
2. [系统架构](#二系统架构)
3. [配置文件详解](#三配置文件详解)
4. [CLI 命令手册](#四cli-命令手册)
5. [数据源列表](#五数据源列表)
6. [与 indexagent 协作](#六与-indexagent-协作)
7. [故障排查](#七故障排查)
8. [数据源 API 参考](#八数据源-api-参考)

---

## 一、快速开始

### 1.1 环境准备

```bash
cd ~/github_tradingpro/trading/collectagent

# 核心依赖
pip install httpx pydantic pyyaml loguru

# AKShare 历史采集（可选）
pip install akshare pandas
```

### 1.2 快速上手

```bash
# 采集全部源，输出 JSONL + 报告
python main.py
```

更多命令见 [四、CLI 命令手册](#四cli-命令手册)。

---

## 二、系统架构

### 2.1 数据流

```
采集新闻 → 去重 → save_batch() → 内存缓存（等待定时写入）
                                          │
                                    jsonl_writer_loop
                                    每 N 分钟触发一次
                                          │
                                    save_jsonl() 原子写入
                                          │
                                  data/raw/*.jsonl
                                          │
                                  ┌───────┴───────┐
                                  │   indexagent    │
                                  │   watch 模式    │
                                  │   检测新文件    │
                                  │   → ingest      │
                                  │   → FAISS 索引  │
                                  │   → 移入 archive/│
                                  └───────────────┘
```

### 2.2 职责分离

| 组件 | 职责 |
|------|------|
| **collectagent** | 采集 → 去重 → JSONL + 报告 |
| **indexagent** | 导入 → 向量化 → 索引 → 检索 → 报告 |

collectagent 是纯 I/O，不受 embedding 阻塞，采集 20 条只需 **2 秒**。

### 2.3 JSONL 批量写入

守护模式下，采集数据先缓存在内存，由独立的 `_jsonl_writer_loop` 定时写入（默认每 5 分钟），避免产生大量碎片文件。通过 `output.jsonl_interval` 配置。

单次采集模式（`--source`/`--group`/`--days`）则在采集结束后立即写入。

### 2.4 数据截断监控

当某个源的 API 返回数据达到 `limit` 或 `max_pages` 上限时，会自动打印 WARNING 日志：

```
WARNING [abc12345] [同花顺] 已达 max_pages=50 上限，可能存在未获取的消息
WARNING [abc12345] [财联社] 已达 limit=5000 上限，可能存在未获取的消息 (实际获取 5000 条)
```

### 2.5 金十详情页补充

金十数据的"图示/报告/数据更新"类消息（如"黄金ETF持仓报告"），标题和内容相同，没有实质数据。采集器会自动检测这类消息并抓取详情页，从内嵌的 Nuxt.js 状态中提取完整内容和图片 URL。

### 2.6 存储设计

**JSONL 文件**（唯一输出，供 indexagent 消费）

| 字段 | 说明 |
|------|------|
| `id` | 主键（source_date_hash） |
| `title` | 标题 |
| `content` | 正文 |
| `source` | 数据源 |
| `publish_time` | 发布时间 |
| `content_hash` | 去重哈希 |
| `ts_codes` / `tags` / `keywords` | 关联股票、标签、关键词 |
| 其余 20+ 字段 | 完整 NewsItem |

输出目录：`~/github_tradingpro/trading/data/raw/`
文件命名：`collect_YYYYMMDD_HHMMSS.jsonl`

**原子写入**：`save_jsonl()` 先写 `.writing` 临时文件，完成后 `os.rename()` 原子重命名。indexagent 只能看到写入完成的文件，不会读到不完整数据。启动时自动清理超过 1 小时的 `.writing` 残留文件。

---

## 三、配置文件详解

配置文件位置：`config/settings.yaml`

**所有分组和采集参数均从配置文件动态读取**，修改后重启即生效，无需改代码。

### 3.1 输出配置

```yaml
output:
  jsonl_dir: "~/github_tradingpro/trading/data/raw"
  jsonl_interval: 5            # JSONL 文件写入间隔（分钟），采集数据先缓存在内存，定时批量写出
```

- `jsonl_dir`: JSONL 文件输出目录
- `jsonl_interval`: 守护模式下，每 N 分钟将内存中累积的数据写为一个 JSONL 文件。值越大文件越少但延迟越高

### 3.2 采集器全局配置

```yaml
collector:
  max_concurrent: 5                    # 并发采集源的最大数量
  history_threshold_hours: 48          # 触发历史采集的时间阈值(小时)
```

### 3.3 HTTP 客户端配置

```yaml
http:
  timeout:
    connect: 10.0
    read: 30.0
  retry:
    attempts: 3
  connection_pool:
    max_connections: 20
    max_keepalive: 10
```

### 3.4 分组采集配置

所有参数均从 `settings.yaml` 动态加载，支持运行时调整：

```yaml
groups:
  finance_flash:                      # 财经快讯
    sources: ["cls", "wallstreetcn", "jin10", "eastmoney", "sina", "thx"]
    interval: 3          # 采集间隔（分钟）
    since_hours: 1       # 回溯时间窗口（小时）
    limit: 5000          # 每源单次最大抓取条数（冗余上限，确保不截断）

  finance_discuss:                    # 社区讨论
    sources: ["xueqiu"]
    interval: 10
    since_hours: 2
    limit: 1000

  policy:                             # 政策发布
    sources: ["gov", "miit"]
    interval: 30
    since_hours: 48
    limit: 500

  tech_general:                       # 综合新闻
    sources: ["thepaper"]
    interval: 30
    since_hours: 2
    limit: 500

  cctv_daily:                         # 新闻联播
    sources: ["akshare_cctv"]
    interval: 60
    since_hours: 24
    limit: 200
```

参数说明：

| 参数 | 说明 |
|------|------|
| `sources` | 该分组包含的采集源列表 |
| `interval` | 采集间隔（分钟），守护模式下各组按此频率独立运行 |
| `since_hours` | 回溯时间窗口（小时），只保留最近 N 小时内的新闻 |
| `limit` | 每个源单次最大抓取条数，应设为远大于 API 实际返回量，避免截断 |

### 3.5 各源独立配置

每个源可单独配置 API URL、翻页参数等：

```yaml
sources:
  cls:
    api_url: "https://www.cls.cn/nodeapi/updateTelegraphList"
    max_pages: 100              # 最大翻页数
  eastmoney:
    fast_news_url: "https://newsapi.eastmoney.com/kuaixun/v1/..."
    max_pages: 50
  thx:
    max_pages: 50               # 同花顺翻页上限（从配置读取，不被代码覆盖）
    page_size: 400
  miit:
    api_url: "https://www.miit.gov.cn/search-front-server/api/search/info"
  thepaper:
    sidebar_url: "https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar"
```

---

## 四、CLI 命令手册

```bash
# ── 单次采集（执行一次退出）──

python main.py                                          # 采集全部源（默认过去1小时）
python main.py --source cls --hours 6                   # 采集单个源
python main.py --source akshare_cctv --hours 24
python main.py --group policy                           # 采集指定分组
python main.py --group finance_flash
python main.py --days 7                                 # 按天数（实时+历史自动切换）
python main.py --days 30
python main.py --days 180                               # 半年
python main.py --historical --start-date 20260401 --end-date 20260403  # 历史精确日期
python main.py --historical --start-date 20241107 --end-date 20260507 --sources cninfo,cctv
python main.py --source cls --debug                     # 调试模式

# ── 守护模式（持续运行）──

python main.py --daemon                                 # 分组模式：5组按各自间隔并行
python main.py --daemon --interval 60                   # 固定间隔：所有源每60分钟采一次
```

守护模式下数据写入机制：
- 分组模式：各分组按 `interval` 独立运行，JSONL 文件由独立的 `_jsonl_writer_loop` 按 `jsonl_interval`（默认 5 分钟）定时写出
- 固定间隔模式：每轮采集结束后写入
- 退出时自动将内存中剩余数据写出

分组模式下各分组并行运行：

| 分组 | 源 | 间隔 | 说明 |
|------|-----|------|------|
| finance_flash | cls, wallstreetcn, jin10, eastmoney, sina, thx | 3 分钟 | 财经快讯 |
| finance_discuss | xueqiu | 10 分钟 | 社区讨论 |
| policy | gov, miit | 30 分钟 | 政策发布 |
| tech_general | thepaper | 30 分钟 | 综合新闻 |
| cctv_daily | akshare_cctv | 60 分钟 | 新闻联播 |

### 参数说明

| 参数 | 说明 |
|------|------|
| `--source <源ID>` | 采集单个源 |
| `--group <分组>` | 采集指定分组: finance_flash / finance_discuss / policy / tech_general / cctv_daily |
| `--hours <N>` | 回溯 N 小时（默认 1） |
| `--days <N>` | 回溯 N 天（1~365），实时源 + 历史源自动切换 |
| `--daemon` | 守护模式，持续运行 |
| `--interval <N>` | 守护模式固定间隔（分钟），不指定则按分组各自间隔并行 |
| `--historical` | 历史采集模式，需配合 `--start-date` / `--end-date` |
| `--start-date <YYYYMMDD>` | 历史采集起始日期 |
| `--end-date <YYYYMMDD>` | 历史采集结束日期 |
| `--sources <源1,源2>` | 指定历史源（逗号分隔） |
| `--debug` | 调试模式，输出详细日志 |

---

## 五、数据源列表

| 源 ID | 名称 | 优先级 | 类型 | 支持历史 | API |
|-------|------|--------|------|---------|-----|
| `cls` | 财联社 | P3 | 快讯 | - | 电报快讯 API |
| `eastmoney` | 东方财富 | P4 | 快讯+文章 | - | JSONP 快讯 + 财富号 |
| `wallstreetcn` | 华尔街见闻 | P3 | 快讯+文章 | - | cursor 分页 |
| `jin10` | 金十数据 | P3 | 快讯 | - | JS 格式 + 详情页补充 |
| `sina` | 新浪财经 | P4 | 滚动新闻 | - | 滚动 API |
| `thx` | 同花顺 | P4 | 快讯 | - | 分页 API |
| `xueqiu` | 雪球 | P5 | 社区讨论 | - | 热股 + 快讯 |
| `thepaper` | 澎湃新闻 | P4 | 综合新闻 | - | 侧边栏聚合 API |
| `gov` | 国务院 | P1 | 政策 | - | 搜索引擎 API |
| `miit` | 工信部 | P2 | 政策 | - | search-front-server API |
| `cninfo` | 巨潮资讯 | P2 | 公告 | Yes | POST API |
| `eastmoney_notice` | 东方财富公告 | P3 | 公告 | Yes | GET API |
| `cctv` | 新闻联播(直连) | P1 | 政策 | Yes | HTML 页面 |
| `akshare_cctv` | 新闻联播(AKShare) | P1 | 政策 | Yes | AKShare |

---

## 六、与 indexagent 协作

### 6.1 systemd 服务（推荐生产部署）

```bash
# 安装服务
sudo ln -s ~/github_tradingpro/trading/collectagent/collectagent.service /etc/systemd/system/
sudo ln -s ~/github_tradingpro/trading/indexagent/indexagent.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable collectagent indexagent

# 启动
sudo systemctl start collectagent indexagent

# 查看状态
sudo systemctl status collectagent
sudo systemctl status indexagent

# 查看日志
journalctl -u collectagent -f
journalctl -u indexagent -f
```

### 6.2 手动运行

```bash
# 终端 1: collectagent 持续采集
cd ~/github_tradingpro/trading/collectagent
python main.py --daemon

# 终端 2: indexagent 持续监控入库 + 自动报告
cd ~/github_tradingpro/trading/indexagent
python main.py watch --interval 60 --report
```

### 6.3 手动批量采集 + 入库

```bash
# 1. collectagent 采集
python main.py --days 30

# 2. indexagent 一键导入 + 向量化
cd ~/github_tradingpro/trading/indexagent
python main.py run

# 3. 搜索
python main.py search --query "降息" --mode hybrid
```

---

## 七、故障排查

### 7.1 采集数据量为 0

```bash
python main.py --source cls --debug --hours 24
```

### 7.2 JSONL 文件未生成

检查 `config/settings.yaml` 的 `output.jsonl_dir` 路径是否正确，目录是否有写权限。

### 7.3 indexagent 找不到 JSONL

确认 collectagent 和 indexagent 的 `data_dir` 配置指向同一目录。

### 7.4 数据被截断（日志出现 WARNING）

```
WARNING [同花顺] 已达 max_pages=50 上限，可能存在未获取的消息
```

解决：增大 `settings.yaml` 中对应源的 `max_pages` 或分组的 `limit`。

### 7.5 raw/ 目录为空

这是正常行为。collectagent 写入 JSONL 后，indexagent 的 watcher 会自动检测新文件、导入 SQLite + FAISS，然后移到 `archive/`。文件在 `raw/` 里只是短暂中转。

---

## 八、数据源 API 参考

### 8.1 HTTP 公共基础设施

所有 HTTP 源共享以下基础设施（`collectors/sources/base.py`）：

- **HTTP 客户端**：`httpx.AsyncClient`，所有 14 个源共享同一连接池实例
- **连接池**：`max_connections=20`，`max_keepalive=10`
- **超时**：`connect=10s`，`read=30s`
- **重试**：最多 3 次，指数退避（0.5s ~ 5s），仅重试超时/5xx/429
- **User-Agent**：`Chrome/120.0.0.0`
- **跟随重定向**：`follow_redirects=True`

异常分类：
- `RetryableFetchError`：超时、连接错误、5xx、429 → 自动重试
- `FatalFetchError`：4xx（非 429）、无效 URL → 不重试

---

### 8.2 实时快讯源

#### cls — 财联社

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/cls.py` |
| 优先级 | P3 |
| API | `GET https://www.cls.cn/nodeapi/updateTelegraphList` |
| 分页 | 游标分页（`last_time`，Unix 时间戳） |
| 每页 | ~20 条 |
| 响应 | JSON |

请求参数：
```python
params = {
    "app": "CailianpressWeb",
    "os": "web",
    "sv": "8.4.6",
    "last_time": "<上一页最旧的 ctime>"  # 可选
}
```

响应结构：
```json
{
  "data": {
    "roll_data": [
      {
        "id": 123456,
        "title": "标题",
        "brief": "摘要",
        "content": "完整内容（HTML）",
        "ctime": 1715234567,
        "important": false,
        "subjects": [{"code": "SH600519", "name": "贵州茅台"}],
        "is_ad": false
      }
    ]
  }
}
```

特殊处理：过滤广告（`is_ad`），股票代码转换 `SH600519` → `600519.SH`，详情页 `https://www.cls.cn/detail/{id}`

配置项：`api_url`、`max_pages`（默认 20）、`max_pages_limit`（默认 60）

---

#### eastmoney — 东方财富

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/eastmoney.py` |
| 优先级 | P4 |
| API 1 | `GET https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_{page}_.html` |
| API 2 | `GET https://caifuhao.eastmoney.com/hot` |
| 分页 | 页码分页（快讯，每页 50 条），无分页（财富号） |
| 响应 | JSONP（快讯），HTML（财富号） |

快讯响应（JSONP `var ajaxResult={...}`）：
```json
{
  "LivesList": [
    {
      "id": 12345,
      "title": "标题",
      "newstext": "内容（HTML）",
      "digest": "摘要",
      "showtime": "2026-05-09 14:30:00",
      "url_w": "https://..."
    }
  ]
}
```

特殊处理：JSONP 解析 `re.sub(r'^var\s+\w+\s*=\s*', '', text)`，财富号 HTML 正则提取文章链接

配置项：`fast_news_url`、`caifuhao_url`、`max_pages`（默认 10）

---

#### wallstreetcn — 华尔街见闻

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/wallstreetcn.py` |
| 优先级 | P3 |
| API 1 | `GET https://api-one.wallstcn.com/apiv1/content/lives` |
| API 2 | `GET https://api-one.wallstcn.com/apiv1/content/articles` |
| 分页 | 游标分页（`cursor` / `next_cursor`） |
| 每页 | 50 条（快讯），30 条（文章） |
| 响应 | JSON |

请求参数：
```python
# 快讯
params = {"channel": "global-channel", "limit": 50, "cursor": "<next_cursor>"}
# 文章
params = {"limit": 30, "cursor": "<next_cursor>"}
```

响应结构：
```json
{
  "data": {
    "items": [
      {"id": 12345, "title": "标题", "content_text": "正文",
       "display_time": 1715234567, "uri": "https://..."}
    ],
    "next_cursor": "MTcxNTIzNDU2Nw=="
  }
}
```

配置项：`lives_url`、`articles_url`、`lives_max_pages`（默认 10）、`articles_max_pages`（默认 5）

---

#### jin10 — 金十数据

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/jin10.py` |
| 优先级 | P3 |
| API | `GET https://www.jin10.com/flash_newest.js?t={timestamp_ms}` |
| 分页 | 无分页（单次全量） |
| 响应 | JavaScript `var newest = [...]` |

响应结构（JS，需手动解析）：
```javascript
var newest = [
  {
    "id": 12345,
    "time": "2026-05-09 14:30:00",
    "data": {"title": "【美国总统】特朗普表示...", "content": "..."},
    "important": true
  }
];
```

特殊处理：
- JS 解析：去掉 `var newest =` 和末尾 `;`
- 标题 `【分类】内容` 正则拆分
- 详情页补充：`title ≈ content` 且含关键词（`图示：`/`图表：`/`数据中心更新`等）时，抓取 `https://flash.jin10.com/detail/{id}`，从 Nuxt.js 内联状态提取完整内容+图片

---

#### sina — 新浪财经

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/sina.py` |
| 优先级 | P4 |
| API | `GET https://feed.mix.sina.com.cn/api/roll/get` |
| 分页 | 页码分页（并发请求，每页 50 条） |
| 响应 | JSONP |

请求参数：
```python
params = {"pageid": 384, "lid": 2519, "k": "", "num": 50, "page": 1}
headers = {"Referer": "https://news.sina.com.cn/roll/"}
```

响应结构（JSONP `jQuery_callback({...})`）：
```json
{
  "result": {
    "data": [
      {"id": 12345, "title": "标题", "intro": "摘要",
       "url": "https://...", "ctime": 1715234567}
    ]
  }
}
```

特殊处理：JSONP 回调解包，并发翻页（`Semaphore(3)`），请求间隔 0.3s

配置项：`api_url`、`max_pages`（默认 10）、`concurrent_pages`（默认 3）

---

#### thx — 同花顺

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/thx.py` |
| 优先级 | P4 |
| API | `GET https://news.10jqka.com.cn/tapp/news/push/stock/` |
| 分页 | 页码分页（每页 400 条） |
| 响应 | JSON |

请求参数：
```python
params = {"page": 1, "tag": "", "track": "website", "pagesize": 400}
headers = {
    "Referer": "https://news.10jqka.com.cn/realtimenews.html",
    "Origin": "https://news.10jqka.com.cn",
    "X-Requested-With": "XMLHttpRequest",
}
```

响应结构：
```json
{"data": {"list": [{"id": 12345, "title": "标题", "digest": "摘要", "ctime": 1715234567}]}}
```

特殊处理：动态翻页 `max_pages = max(config, dynamic)`，配置值不被覆盖

配置项：`max_pages`（默认 5，建议 50）、`page_size`（默认 400）

---

#### xueqiu — 雪球

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/xueqiu.py` |
| 优先级 | P5 |
| API 1 | `GET https://xueqiu.com/statuses/livenews/list.json`（7x24 快讯） |
| API 2 | `GET https://stock.xueqiu.com/v5/stock/hot_stock/list.json`（热股） |
| 分页 | `max_id` 游标分页（快讯，每页 20 条），无分页（热股） |
| 响应 | JSON |

Session 初始化（必须先获取 cookie）：
```
GET https://xueqiu.com/       → 基础 cookie
GET https://xueqiu.com/hq     → xq_a_token（API 必需）
```

快讯响应：
```json
{"items": [{"id": 123456789, "text": "正文", "created_at": 1715234567000}]}
```

热股响应：
```json
{"data": {"items": [{"symbol": "SH600519", "name": "贵州茅台", "percent": 2.35}]}}
```

配置项：`live_news_url`、`hot_stock_url`、`max_pages`（默认 10）

---

#### thepaper — 澎湃新闻

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/thepaper.py` |
| 优先级 | P4 |
| API | `GET https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar` |
| 分页 | 无分页（单次返回 3 个列表） |
| 响应 | JSON |

响应结构：
```json
{
  "resultCode": 1,
  "data": {
    "hotNews": [...],                      // 热榜
    "financialInformationNews": [...],      // 财经资讯
    "editorHandpicked": [...]               // 编辑推荐
  }
}
```

每条字段：`name`（标题）、`contId`、`pubTimeLong`（毫秒时间戳）、`summary`/`intro`

特殊处理：摘要不足 50 字时抓取详情页 `https://www.thepaper.cn/newsDetail_forward_{contId}`，提取 `<p>` 标签

配置项：`sidebar_url`、`detail_url`

---

### 8.3 政策源

#### gov — 国务院

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/gov.py` |
| 优先级 | P1（最高） |
| API | `GET https://sousuo.www.gov.cn/search-gov/data` |
| 分页 | 页码分页（`pageNum` 从 0 开始，每页 30 条） |
| 响应 | JSON |

请求参数：
```python
params = {
    "t": "zhengcelibrary_gw",
    "sort": "publishDate",
    "sortType": "1",
    "pageSize": "30",
    "pageNum": "0",
    "beginTime": "2026-05-01"  # 可选
}
```

响应结构：
```json
{
  "searchVO": {
    "listVO": [
      {"title": "国务院关于...的通知", "url": "https://www.gov.cn/...",
       "summary": "摘要", "ptime": 1715234567000, "pubtimeStr": "2026.05.09"}
    ]
  }
}
```

特殊处理：摘要不足 50 字时抓取详情页（`pages_content`/`UCAP-CONTENT` div），自动分类（解读/通知）

配置项：`api_url`、`max_pages`（默认 5）

---

#### miit — 工信部

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/miit.py` |
| 优先级 | P2 |
| API | `GET https://www.miit.gov.cn/search-front-server/api/search/info` |
| 分页 | 页码分页（`p` 从 1 开始） |
| 响应 | JSON |

请求参数：
```python
params = {
    "websiteid": "110000000000000",
    "category": "51",       # 分类 ID
    "cateid": "51",
    "depth": "0",
    "scope": "basic",
    "q": "",
    "pg": "1", "pos": "0",
    "p": "1",                # 页码
    "sortFields": "deploytime",
    "selectFields": "url,title_text,deploytime"
}
```

分类 ID：`51`=政策文件，`52`=政策解读，`53`=意见征集。默认采集 51 和 52。

响应结构：
```json
{
  "success": true,
  "data": {"searchResult": {"total": 100, "dataResults": [
    {"data": {"title_text": "...", "url": "/zwgk/...", "jsearch_date": "2026-05-09"}}
  ]}}
}
```

特殊处理：URL 以 `/` 开头拼 `https://www.miit.gov.cn`，每条抓详情页提取正文

配置项：`api_url`、`base_url`、`max_pages`（默认 3）

---

### 8.4 历史源

#### cninfo — 巨潮资讯

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/cninfo.py` |
| 优先级 | P2 |
| API | `POST http://www.cninfo.com.cn/new/hisAnnouncement/query` |
| 分页 | 页码分页（`pageNum`，每页 50 条），支持日期范围 |
| 响应 | JSON |
| 历史模式 | 支持，按天分块并行 |

请求参数（POST form-data）：
```python
payload = {
    "pageNum": "1", "pageSize": "50",
    "column": "szse", "tabName": "fulltext",
    "seDate": "2026-05-01~2026-05-09",
    "isHLtitle": "true",
}
headers = {
    "Content-Type": "application/x-www-form-urlencoded",
    "Referer": "http://www.cninfo.com.cn/new/disclosure",
}
```

响应结构：
```json
{
  "announcements": [
    {"announcementTitle": "...", "announcementTime": 1715234567,
     "secCode": "600519", "secName": "贵州茅台", "announcementId": "xxx"}
  ],
  "totalAnnouncement": 100
}
```

特殊处理：历史模式按天分块并行（`concurrent_chunks=3`），重试耗尽抛 `DataFetchError` 终止

配置项：`api_url`、`chunk_days`（默认 3）、`concurrent_chunks`（默认 3）、`max_retries`（默认 3）

---

#### eastmoney_notice — 东方财富公告

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/notice_report.py` |
| 优先级 | P3 |
| API | `GET https://np-anotice-stock.eastmoney.com/api/security/ann` |
| 分页 | 页码分页（每页 100 条），支持日期范围 |
| 响应 | JSON |
| 历史模式 | 支持，按天并行 |

请求参数：
```python
params = {
    "sr": "-1", "page_size": "100", "page_index": "1",
    "ann_type": "A", "client_source": "web",
    "begin_time": "2026-05-01", "end_time": "2026-05-09",
}
```

响应结构：
```json
{
  "data": {
    "list": [
      {"title": "...", "art_code": "xxx", "notice_date": "2026-05-09",
       "codes": [{"stock_code": "600519", "short_name": "贵州茅台"}],
       "columns": [{"column_name": "定期报告"}]}
    ],
    "total_hits": 1000
  }
}
```

配置项：`api_url`、`page_size`（默认 100）、`concurrent_days`（默认 3）

---

#### cctv — 新闻联播（直连）

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/cctv_news.py` |
| 优先级 | P1 |
| API | `GET https://tv.cctv.com/lm/xwlb/day/{date}.shtml` |
| 分页 | 无分页（按日期，每日一页 HTML） |
| 历史模式 | 支持，按日迭代 |

解析流程：
1. 目录页提取文章链接：`<a href="...VIDE...shtml" title="标题">`
2. 每篇文章抓详情页，从 `cnt_bd`/`content_area` div 提取正文
3. 后备：提取所有 `<p>` 标签

配置项：`day_url`、`realtime_days`（默认 2）、`max_retries`（默认 3）

---

#### akshare_cctv — 新闻联播（AKShare）

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/akshare_cctv.py` |
| 优先级 | P1 |
| 数据源 | `ak.news_cctv(date)` |
| 历史模式 | 支持，按日迭代 |

调用方式：
```python
df = await asyncio.to_thread(ak.news_cctv, date="20260509")
# DataFrame columns: title, content
```

AKShare 是同步库，通过 `asyncio.to_thread()` 在线程池运行，不阻塞事件循环。

配置项：`per_day_limit`（默认 50）、`day_delay`（默认 1s）

---

#### baidu_finance — 百度财经（AKShare）

| 项目 | 说明 |
|------|------|
| 文件 | `collectors/sources/baidu_finance.py` |
| 优先级 | P4 |
| 数据源 | AKShare 4 个函数 |
| 历史模式 | 支持，按日迭代 |

4 个 AKShare 函数：

| 函数 | 内容 | 关键字段 |
|------|------|----------|
| `ak.news_economic_baidu(date)` | 经济数据日历 | 地区、事件、公布值、预期值、前值 |
| `ak.news_report_time_baidu(date)` | 财报发布日程 | 股票代码、股票简称、财报类型 |
| `ak.news_trade_notify_suspend_baidu(date)` | 停复牌通知 | 股票代码、股票简称、停牌事项说明 |
| `ak.news_trade_notify_dividend_baidu(date)` | 分红派息 | 股票代码、名称、分红、除权日 |

配置项：`per_day_limit`（默认 1000）、`day_delay`（默认 1.5s）

---

### 8.5 HTTP 请求路径总结

```
httpx.AsyncClient.get()  （13 个源共用）
├── cls                   游标分页（last_time）
├── eastmoney             页码分页（URL 模板）+ HTML（财富号）
├── wallstreetcn          游标分页（cursor）
├── jin10                 无分页 + 详情页补充（Nuxt.js）
├── sina                  页码分页（并发）
├── thx                   页码分页
├── xueqiu                游标分页（max_id）+ 无分页（热股）
├── thepaper              无分页（多列表）+ 详情页（<p> 提取）
├── gov                   页码分页 + 详情页（div 提取）
├── miit                  页码分页（多分类）+ 详情页（div 提取）
├── eastmoney_notice      页码分页 + 日期范围
└── cctv                  按日期 HTML + 详情页（div 提取）

httpx.AsyncClient.post()  （1 个源）
└── cninfo                页码分页（form-data）+ 日期范围

asyncio.to_thread()  （2 个 AKShare 源）
├── akshare_cctv          ak.news_cctv(date)
└── baidu_finance         4 个 ak.news_* 函数
```

---

## 附录

### 文件清单

```
collectagent/
├── main.py                    # CLI 入口
├── collectagent.service       # systemd 服务文件
│
├── config/
│   └── settings.yaml          # 配置文件（所有参数集中管理）
│
├── collectors/
│   ├── types.py               # 数据模型 (NewsItem)
│   ├── storage.py             # 存储层（内存缓存 + JSONL 输出）
│   ├── collector.py           # 采集器框架（含截断监控）
│   ├── multi_source.py        # 多源聚合 + 分组（从配置动态加载）
│   ├── dedup/engine.py        # 去重引擎
│   └── sources/               # 14 个数据源
│       ├── base.py            # 基类（HTTP 客户端、重试、异常分类）
│       ├── akshare_base.py    # AKShare 异步基类
│       ├── cls.py             # 财联社
│       ├── eastmoney.py       # 东方财富
│       ├── wallstreetcn.py    # 华尔街见闻
│       ├── jin10.py           # 金十数据
│       ├── sina.py            # 新浪财经
│       ├── thx.py             # 同花顺
│       ├── xueqiu.py          # 雪球
│       ├── thepaper.py        # 澎湃新闻
│       ├── gov.py             # 国务院
│       ├── miit.py            # 工信部
│       ├── cninfo.py          # 巨潮资讯
│       ├── notice_report.py   # 东方财富公告
│       ├── cctv_news.py       # 新闻联播（直连）
│       ├── akshare_cctv.py    # 新闻联播（AKShare）
│       └── baidu_finance.py   # 百度财经（AKShare）
│
├── scheduler/
│   └── orchestrator.py        # 调度器（含 JSONL 定时写入）
│
├── utils/
│   ├── logging_config.py      # 日志
│   └── report.py              # Markdown 报告生成
│
├── docs/                      # 模块文档
├── reports/                   # Markdown 报告
└── tests/                     # 测试脚本
```

---

*文档版本: 2026.05.09*
*项目: TradingAgents 感知层*
