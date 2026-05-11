# 模块文档：collectors/types.py — 数据模型

## 一句话说明

定义所有核心数据类型：新闻源枚举、分类枚举、优先级体系、NewsItem 数据模型（Pydantic BaseModel）和采集结果 CollectResult。

---

## 源优先级体系

```python
class SourcePriority(IntEnum):
    P5_COMMUNITY = 1       # 社区讨论: 雪球
    P4_GENERAL_MEDIA = 2   # 综合媒体: 澎湃、东方财富、新浪、同花顺
    P3_PRO_MEDIA = 3       # 专业财经: 财联社、金十、华尔街见闻、财新、格隆汇
    P2_REGULATOR = 4       # 监管机构: 工信部、交易所、巨潮资讯
    P1_OFFICIAL = 5        # 官方源: 国务院、央行、证监会、财政部、新闻联播
```

数字越大优先级越高。用于跨源去重时保留高优先级源、事件聚类选主新闻、报告排序。

---

## 枚举类型

### Sentiment — 情绪判断

| 值 | 含义 |
|---|---|
| `POSITIVE` | 利好 |
| `NEGATIVE` | 利空 |
| `NEUTRAL` | 中性 |

### ImpactScope — 影响范围

| 值 | 含义 |
|---|---|
| `MARKET` | 全市场 |
| `SECTOR` | 板块级 |
| `STOCK` | 个股级 |

### PolicyLevel — 政策级别

| 值 | 含义 |
|---|---|
| `CENTRAL` | 中央/国务院 |
| `MINISTRY` | 部委级 |
| `LOCAL` | 地方级 |
| `COMPANY` | 企业级 |

### NewsCategory — 新闻分类（16 个）

| 分类 | 值 | 说明 |
|------|---|------|
| FINANCE_FLASH | `finance_flash` | 财经快讯 |
| FINANCE_ARTICLE | `finance_article` | 财经文章 |
| FINANCE_REPORT | `finance_report` | 研究报告 |
| POLICY_RELEASE | `policy_release` | 政策发布 |
| POLICY_INTERPRET | `policy_interpret` | 政策解读 |
| POLICY_NOTICE | `policy_notice` | 通知公告 |
| POLICY_STANDARD | `policy_standard` | 行业标准 |
| INTERNATIONAL | `international` | 国际大事件 |
| INTL_ECONOMY | `intl_economy` | 国际经济 |
| INTL_COMMODITY | `intl_commodity` | 国际大宗商品 |
| COMPANY_ANNOUNCE | `company_announce` | 公司公告 |
| COMPANY_NEWS | `company_news` | 公司新闻 |
| INDUSTRY_NEWS | `industry_news` | 行业新闻 |
| INDUSTRY_ANALYSIS | `industry_analysis` | 行业分析 |
| ECONOMIC_DATA | `economic_data` | 经济数据 |
| TRADE_NOTIFY | `trade_notify` | 交易提醒 |
| GENERAL | `general` | 一般新闻 |

### NewsSource — 新闻来源（28 个）

| 分类 | 源 |
|------|---|
| 财经媒体 | CLS, EASTMONEY, XUEQIU, WALLSTREETCN, JIN10, GELONGHUI, CAIXIN |
| 公告/披露 | CNINFO, EASTMONEY_NOTICE, CCTV, BAIDU_FINANCE, AKSHARE_CCTV |
| 政府机构 | MIIT, CSRC, PBC, MOF, GOV |
| 交易所 | SSE, SZSE |
| 科技/综合 | JUEJIN, THEPAPER |
| 其他 | SINA, THX, TOUTIAO, OTHER |

---

## SOURCE_PRIORITY_MAP — 优先级映射

| 优先级 | 源 |
|--------|---|
| P1 官方 | GOV, PBC, CSRC, MOF, CCTV |
| P2 监管 | MIIT, SSE, SZSE, CNINFO |
| P3 专业 | CLS, JIN10, WALLSTREETCN, CAIXIN, GELONGHUI, EASTMONEY_NOTICE |
| P4 综合 | THEPAPER, EASTMONEY, SINA, THX, TOUTIAO, JUEJIN, BAIDU_FINANCE |
| P5 社区 | XUEQIU |

```python
def get_source_priority(source: NewsSource) -> int:
    """获取来源优先级值"""
    return SOURCE_PRIORITY_MAP.get(source, SourcePriority.P4_GENERAL_MEDIA).value
```

---

## NewsItem — 新闻项（Pydantic BaseModel）

```python
class NewsItem(BaseModel):
```

### 基本信息
| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | str | 唯一标识（自动生成：source_date_hash） |
| `title` | str | 标题 |
| `content` | str | 正文内容 |
| `summary` | str | 摘要 |
| `url` | str | 原文链接 |

### 分类与时间
| 字段 | 类型 | 说明 |
|------|------|------|
| `source` | NewsSource | 来源 |
| `category` | NewsCategory | 分类 |
| `publish_time` | datetime | 发布时间 |
| `collect_time` | datetime | 采集时间 |

### 关联
| 字段 | 类型 | 说明 |
|------|------|------|
| `ts_codes` | List[str] | 关联股票代码 |
| `tags` | List[str] | 标签 |
| `keywords` | List[str] | 关键词 |

### 来源评级
| 字段 | 类型 | 说明 |
|------|------|------|
| `source_priority` | int | 来源优先级 1-5（自动填充） |
| `source_unique_key` | str | "源:原始ID" 快速去重键（自动生成） |

### 情绪与影响
| 字段 | 类型 | 说明 |
|------|------|------|
| `sentiment` | Sentiment | 情绪: 利好/利空/中性 |
| `sentiment_score` | float | 情绪分数 -1.0 ~ 1.0 |
| `impact_scope` | ImpactScope | 影响范围: 全市场/板块/个股 |
| `related_sectors` | List[str] | 关联板块 |
| `policy_level` | PolicyLevel | 政策级别（仅政策类） |
| `urgency` | str | 紧急程度: urgent/important/normal |

### 实体识别
| 字段 | 类型 | 说明 |
|------|------|------|
| `mentioned_companies` | List[str] | 提及公司名 |
| `mentioned_persons` | List[str] | 提及人物 |
| `mentioned_amounts` | List[str] | 提及金额 |

### 去重相关
| 字段 | 类型 | 说明 |
|------|------|------|
| `content_hash` | str | 内容哈希（自动生成） |
| `title_hash` | str | 标题哈希（自动生成） |

### 事件聚类
| 字段 | 类型 | 说明 |
|------|------|------|
| `event_id` | str | 关联事件ID |
| `is_primary` | bool | 是否为主新闻 |
| `clustered_at` | datetime | 聚类时间 |

### 自动生成逻辑

```python
def __init__(self, **data):
    # 1. 自动生成 content_hash（title + content 前 500 字符的 MD5）
    # 2. 自动生成 title_hash（title 的 MD5）
    # 3. 自动生成 ID（source_date_hash前12位）
    # 4. 自动填充 source_priority（从 SOURCE_PRIORITY_MAP 查找）
    # 5. 自动生成 source_unique_key（"源:原始ID" 格式）
```

哈希参数从 `config/settings.yaml` 的 `hashing` 节读取：
- `content_max_length`: 内容截取长度（默认 500）
- `id_hash_length`: ID 中哈希部分长度（默认 12）

---

## CollectResult — 采集结果（Pydantic BaseModel）

```python
class CollectResult(BaseModel):
    source: str = ""
    success: bool = True
    total_fetched: int = 0          # 抓取总数
    new_count: int = 0              # 新增数
    duplicate_count: int = 0        # 重复数（完全重复）
    similar_count: int = 0          # 相似数（跨源重复）
    failed_count: int = 0           # 失败数
    new_ids: List[str] = []
    duplicate_ids: List[str] = []
    similar_ids: List[str] = []
    errors: List[str] = []
    elapsed_ms: float = 0

    def merge(self, other: CollectResult) -> CollectResult:
        """合并两个采集结果（并行采集后汇总用）"""
```
