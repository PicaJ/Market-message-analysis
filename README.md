# Trading — 大A全市场新闻采集、索引与分析系统

本仓库包含三个协作的子项目，构成完整的财经新闻采集→索引→分析流水线：

```
collectagent (采集)  →  indexagent (索引/检索)  →  analyst (深度分析)
```

仅在分析模块，需要配置大模型的keyapi

## 项目概览

| 项目 | 功能 | 语言 |
|------|------|------|
| **collectagent** | 全市场财经新闻采集，去重，输出 JSONL | Python |
| **indexagent** | 新闻数据导入，构建 SQLite + FTS5 + FAISS 三层索引，提供混合检索 | Python |
| **analyst** | 从索引库检索新闻，构建线索链，LLM 驱动深度分析与荐股 | Python |

此外还包含：
- **data/** — 三个项目共享的数据目录（数据库、向量索引、缓存、报告）
- **test_all.py** — 覆盖 indexagent + analyst 核心功能的端到端测试

市场消息源：
包含东方财富、金十数据、新浪财经等十几个财经消息源平台

---

## 一、collectagent — 全市场新闻采集系统

### 功能

大A全市场消息采集系统（感知层）。从多个财经数据源（财联社、东方财富等）采集新闻，自动去重后输出 JSONL 文件和 Markdown 采集报告。

### 快速使用

```bash
cd collectagent

# 安装依赖
pip install httpx pydantic pyyaml loguru

# 可选：AKShare 历史采集
pip install akshare pandas

# 采集所有源
python main.py

# 只采集特定源 / 组
python main.py --source cls
python main.py --group policy

# 按时间范围采集
python main.py --hours 6
python main.py --days 30

# 后台守护进程模式
python main.py --daemon
python main.py --daemon --interval 60

# 历史数据采集 (AKShare)
python main.py --historical --start-date 20260401 --end-date 20260403
```

### 数据流

采集的新闻经去重后，以 JSONL 格式写入 `data/raw/` 目录，供 indexagent 的 watch 模式自动检测并导入。

---

## 二、indexagent — 财经新闻索引与语义检索引擎

### 功能

从 collectagent 接收原始新闻数据，构建三层索引（SQLite 结构化存储 + FTS5 全文检索 + FAISS 向量索引），提供混合检索 API 供 analyst 或其他服务查询。

### 快速使用

```bash
cd indexagent

# 安装依赖
pip install aiosqlite faiss-cpu sentence-transformers click loguru pyyaml numpy

# 一键：导入 JSONL + 构建向量索引
python main.py run

# 仅导入到 SQLite
python main.py ingest
python main.py ingest --jsonl data/news.jsonl
python main.py ingest --stdin < data.jsonl

# 仅构建向量索引（增量）
python main.py index

# 后台常驻：自动监控新文件并增量入库
python main.py watch
python main.py watch --interval 60
python main.py watch --report

# 数据查询
python main.py query --start 2026-05-01 --end 2026-05-07
python main.py query --start 2026-05-07 --source cls

# 语义搜索
python main.py search --query "新能源汽车" --mode hybrid

# 数据库统计
python main.py stats
```

### 检索模式

- **hybrid** — 向量 + 关键词混合检索（默认推荐）
- **vector** — 纯向量语义检索
- **keyword** — FTS5 全文关键词检索

---

## 三、analyst — 财经新闻深度分析引擎

### 功能

从 indexagent 构建的向量库中检索财经新闻，通过算法构建四种线索链（时间线、板块、异常、实体交叉），交给 LLM 分析推导隐蔽信息。自动评估输出质量，不达标则自我修正并重试，直到生成高质量的分析报告。

### 闭环流程

```
Plan → Execute → Evaluate → (通过) → 生成报告
                         → (未通过) → 定位最弱维度 → 修正策略 → 回到 Execute
```

### 快速使用

```bash
cd analyst

# 安装依赖
pip install aiosqlite pydantic numpy faiss-cpu httpx loguru click pyyaml jinja2

# 安装 LLM SDK（任选其一）
pip install openai>=1.0       # OpenAI / DeepSeek / GLM
pip install anthropic>=0.30   # Anthropic

# 配置 LLM：编辑 analyst.yaml 中的 llm_provider / llm_model / llm_base_url

# 闭环 Agent 分析（推荐）
python main.py run --entity "比亚迪" --days 90
python main.py run --keywords "芯片,制裁" --days 60
python main.py run --auto --days 30

# 仅构建线索链（不需要 LLM）
python main.py chain timeline --entity "比亚迪" --days 90
python main.py chain sector --keywords "新能源,补贴"
python main.py chain anomaly --days 30
python main.py chain cross --days 60

# 生命周期管理
python main.py status              # 查看运行状态
python main.py resume <run_id>     # 恢复中断的运行
python main.py runs                # 列出所有运行记录
```

---

## 四、数据目录 (data/)

三个项目共享的数据存储目录，包含：

| 路径 | 说明 |
|------|------|
| `data/news.db` | SQLite 数据库，存储所有新闻条目 |
| `data/vectors/` | FAISS 向量索引文件 |
| `data/raw/` | collectagent 输出的原始 JSONL 文件 |
| `data/import/` | indexagent 导入处理目录 |
| `data/cache/` | 缓存数据 |
| `data/reports/` | analyst 生成的分析报告 |
| `data/*.json` | 各类缓存（龙虎榜、行业分类、行情、股东等） |

---

## 五、完整工作流

```bash

analyst.yaml：配置大模型的url、keyapi

# 1. 采集新闻
cd collectagent && python main.py

# 2. 构建索引（自动检测新文件）
cd ../indexagent && python main.py watch

# 3. 运行分析
cd ../analyst && python main.py run --auto --days 30
```


ps：
欢迎各位对这个项目提出宝贵的建议，欢迎各位与我交流技术、市场方面的知识

微信号：AntonyP32

![lfx](lfx.jpg)
