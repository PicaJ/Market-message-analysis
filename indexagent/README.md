# indexagent — 财经新闻索引与语义检索引擎

> 从 collectagent 接收原始新闻数据，构建三层索引（SQLite + FTS5 + FAISS），提供混合检索 API 供 analyst 或其他 agent 查询。

---

## 目录

1. [全部命令速查](#一全部命令速查)
2. [系统架构](#二系统架构)
3. [配置文件](#三配置文件)
4. [与 collectagent 协作](#四与-collectagent-协作)
5. [检索模式详解](#五检索模式详解)

---

## 一、全部命令速查

### 环境准备

```bash
cd ~/github_tradingpro/trading/indexagent
pip install aiosqlite faiss-cpu sentence-transformers click loguru pyyaml numpy
```

HuggingFace 镜像在 `indexagent.yaml` 中配置，无需手动 export。

---

### 数据入库

```bash
# 一键：导入 JSONL + 构建向量索引 + 归档
python main.py run

# 仅导入到 SQLite
python main.py ingest                          # 自动扫描 data/raw/
python main.py ingest --jsonl data/news.jsonl  # 指定文件
python main.py ingest --stdin < data.jsonl     # 管道模式

# 仅构建向量索引（增量：只处理新增数据）
python main.py index

# 后台常驻：自动监控 data/raw/，发现新文件/文件更新时增量入库
python main.py watch              # 默认 30 秒扫描一次
python main.py watch --interval 60

# 后台常驻 + 每轮处理后自动生成报告到 tests/report/
python main.py watch --report
python main.py watch --interval 60 --report
```

**watch 工作原理**：
- 文件指纹（mtime + size）跟踪已处理文件，文件内容变化时自动重新处理
- SQLite `INSERT OR IGNORE`（id 主键）保证已入库数据不重复
- 只对未向量化的新记录构建 FAISS 索引
- 启动时自动恢复 `processing/` 中的遗留文件（崩溃恢复）
- 指纹文件：`data/raw/processing/processed_files.json`

---

### 数据查询

```bash
# 按日期范围查询所有消息
python main.py query --start 2026-05-01 --end 2026-05-07
python main.py query --start 2026-05-07 --source cls
python main.py query --start 2026-04-01 --end 2026-04-30 --source eastmoney

# 输出格式
python main.py query --start 2026-05-07 --format json -o data.json
python main.py query --start 2026-05-07 --format jsonl -o data.jsonl
```

| 参数 | 说明 |
|------|------|
| `--start` | 起始日期 (YYYY-MM-DD) |
| `--end` | 结束日期 (YYYY-MM-DD) |
| `--source` | 按来源过滤 |
| `--category` | 按分类过滤 |
| `--format` | 输出格式: table (默认) / json / jsonl |
| `--output` / `-o` | 输出到文件 |

---

### 数据搜索

```bash
# 混合检索（推荐，关键词 + 向量融合）
python main.py search --query "降息" --mode hybrid

# 纯语义 / 纯关键词
python main.py search --query "新能源汽车政策" --mode vector
python main.py search --query "人工智能" --mode keyword

# 带过滤
python main.py search --query "AI" --mode hybrid --source cls --top-k 50
python main.py search --query "央行" --mode hybrid --alpha 0.5
python main.py search --query "芯片" --mode time --start 2026-04-01 --end 2026-05-07

# 实体搜索
python main.py search --query "比亚迪" --mode entity --company "比亚迪"
python main.py search --query "新能源" --mode entity --sector "新能源"
```

| 参数 | 说明 |
|------|------|
| `--query` / `-q` | 搜索查询（必填） |
| `--mode` | keyword / vector / hybrid (默认) / time / entity |
| `--top-k` | 返回数量（默认 20） |
| `--alpha` | 向量权重 0~1（默认 0.7） |
| `--start` / `--end` | 时间范围 |
| `--source` | 按来源过滤 |
| `--company` / `--sector` / `--person` | 实体过滤（entity 模式） |

---

### 数据统计

```bash
python main.py stats
```

---

### 测试脚本

```bash
# 索引模式：写入少量数据到向量库 + 生成报告（~12 秒）
python tests/test_report.py --index --limit 200

# 报告模式：读取全量数据生成报告
python tests/test_report.py --report
python tests/test_report.py --report --source cls
python tests/test_report.py --report --last 7

# 日期查询模式：按日期范围读取数据 + 生成 Markdown 报告
python tests/test_report.py --query --start 2026-05-07 --end 2026-05-07
python tests/test_report.py --query --start 2026-05-01 --end 2026-05-07 --source cls
python tests/test_report.py --query --start 2026-04-01 --end 2026-04-30
```

报告输出到 `tests/report/` 目录，Markdown 格式，包含统计概览 + 来源分布 + 逐条数据列表。

---

### 命令参数总表

| 命令 | 说明 | 关键参数 |
|------|------|---------|
| `run` | 一键导入 + 向量化 + 归档 | — |
| `ingest` | 导入 JSONL 到 SQLite | `--jsonl`, `--stdin` |
| `index` | 增量构建向量索引 | — |
| `watch` | 后台常驻监控入库 | `--interval`, `--report` |
| `query` | 按日期范围查询所有消息 | `--start`, `--end`, `--source`, `--format`, `-o` |
| `search` | 搜索新闻 | `--query`, `--mode`, `--top-k`, `--alpha` |
| `stats` | 数据库统计 | — |
| `tests/test_report.py --index` | 快速索引测试 | `--limit` |
| `tests/test_report.py --report` | 全量报告 | `--source`, `--last` |
| `tests/test_report.py --query` | 日期范围报告 | `--start`, `--end`, `--source` |

---

## 二、系统架构

### 数据流

```
collectagent                    indexagent
  采集 → 去重 → JSONL ──→  data/raw/
                          (原子写入: .writing → rename)
                                    │
                          watcher 发现 collect_*.jsonl
                                    │
                          ┌─────────┼─────────┐
                          │         │         │
                      ingest    embedder  失败时保留
                        │     (bge-small-zh)  在 processing/
                        ▼         │         (下次重试)
                    ┌─────────────────┐
                    │  SQLite + FTS5  │
                    │  (结构化 + 全文) │
                    └────────┬────────┘
                             │
                        vector_store
                        (FAISS 索引)
                             │
                        移入 archive/ ← 处理成功后归档
                             │
                        hybrid_search
                     ┌───────┼───────┐
                     │       │       │
                  SQL查询  FTS5搜索  向量搜索
                     │       │       │
                     └───────┼───────┘
                     加权融合混合检索
                             │
                         analyst agent
```

### 存储设计

**SQLite (news.db)** — 主存储

| 表 | 用途 |
|---|------|
| `news_items` | 新闻主表，29 个字段 |
| `news_fts` | FTS5 全文索引（自动触发器同步） |
| `embeddings` | 向量映射表（news_id ↔ FAISS ID） |

**FAISS (vectors/news.index)** — 向量索引

| 数据量 | 策略 | 说明 |
|--------|------|------|
| < 10 万条 | IndexFlatIP | 精确搜索，内存友好 |
| >= 10 万条 | IndexIVFFlat | 近似搜索，速度提升 10x |

### 目录结构

```
indexagent/
├── main.py                    # CLI 入口
├── indexagent.yaml            # 配置文件
├── indexagent/
│   ├── config.py              # 配置管理
│   ├── schema.py              # SQLite Schema
│   ├── ingest.py              # 数据摄入（JSONL → SQLite）
│   ├── embedder.py            # 文本向量化（bge-small-zh-v1.5）
│   ├── vector_store.py        # FAISS 向量索引管理
│   ├── hybrid_search.py       # 混合检索引擎
│   ├── watcher.py             # 目录监控后台常驻
│   └── logging_config.py      # 统一日志配置
│
├── logs/                      # 运行日志（自动生成）
│   ├── run_YYYY-MM-DD.log     # 全量 DEBUG 日志，保留 7 天
│   └── error_YYYY-MM-DD.log   # WARNING+ 日志，保留 30 天
│
├── tests/                     # 测试脚本
│   ├── test_report.py         # 索引/报告/日期查询测试
│   └── report/                # 测试报告输出
│
└── README.md                  # 本文件

~/github_tradingpro/trading/data/
├── raw/                       # collectagent 输出的 JSONL
│   ├── processing/            # 正在处理的文件（中转）
│   └── archive/               # 处理完成后归档
├── news.db                    # SQLite 数据库
└── vectors/
    ├── news.index             # FAISS 向量索引
    └── id_map.json            # ID 映射
```

---

## 三、配置文件

配置文件位置：`indexagent.yaml`

```yaml
data_dir: ~/github_tradingpro/trading/data
db_path: ""                      # 留空则自动使用 data_dir/news.db
journal_mode: WAL

index_dir: ""                    # 留空则自动使用 data_dir/vectors
vector_dim: 512
batch_size: 64

embedding_model: BAAI/bge-small-zh-v1.5
embedding_device: cpu            # cpu 或 cuda
hf_endpoint: https://hf-mirror.com

default_top_k: 20
hybrid_alpha: 0.7                # 向量权重 (0=纯关键词, 1=纯向量)

watch_dir: ~/github_tradingpro/trading/data/raw
watch_interval: 30
# processing_dir: 自动派生为 watch_dir/processing
```

---

## 四、与 collectagent 协作

### 常驻模式（推荐）

```bash
# 终端 1: collectagent 持续采集
cd ~/github_tradingpro/trading/collectagent
python main.py --daemon

# 终端 2: indexagent 持续监控入库
cd ~/github_tradingpro/trading/indexagent
python main.py watch
```

### 手动批量模式

```bash
# 1. collectagent 采集
cd ~/github_tradingpro/trading/collectagent
python main.py --days 30

# 2. indexagent 一键处理
cd ~/github_tradingpro/trading/indexagent
python main.py run

# 3. 查询验证
python main.py query --start 2026-04-07 --end 2026-05-07
```

### 文件流转保证

- collectagent 原子写入（`.writing` → `os.rename()`），indexagent 只看到完整文件
- 文件指纹（mtime + size）跟踪，文件更新时自动增量同步
- `INSERT OR IGNORE`（id 主键），同一文件多次处理不产生重复数据
- 崩溃恢复：启动时自动重试 `processing/` 中遗留的文件

---

## 五、检索模式详解

| 模式 | 引擎 | 适用场景 |
|------|------|---------|
| `keyword` | FTS5 全文搜索 | 精确关键词匹配 |
| `vector` | FAISS 语义搜索 | 模糊语义、近义表达 |
| `hybrid` | 关键词 + 向量融合 | 通用场景（推荐） |
| `time` | SQL 结构化查询 | 时间范围浏览 |
| `entity` | SQL LIKE 查询 | 按公司/板块/人物 |

混合检索算法：

1. 分别获取关键词结果 R_kw 和向量结果 R_vec
2. 对每个结果做 min-max 归一化
3. 加权融合: `score = alpha * vector_score + (1-alpha) * keyword_score`
4. 应用时间/来源等结构化过滤
5. 按 score 降序返回 top_k

- `alpha=0` → 纯关键词
- `alpha=0.7` → 偏语义（默认）
- `alpha=1` → 纯向量

---

*文档版本: 2026.05.07*
*项目: TradingAgents 索引层*
