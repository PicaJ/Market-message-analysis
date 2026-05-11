# 模块文档：collectors/sources/ — 16 个数据源

## 一句话说明

16 个采集源，每个源封装一个平台的 API。分为实时源（10 个）和历史源（4 个），所有 URL 从配置文件读取。

---

## 采集源列表

### 实时快讯源

| 源 ID | 文件 | 平台 | API |
|-------|------|------|-----|
| `cls` | `cls.py` | 财联社 | `https://www.cls.cn/nodeapi/updateTelegraphList` 电报快讯 |
| `eastmoney` | `eastmoney.py` | 东方财富 | 快讯 `https://newsapi.eastmoney.com/kuaixun/v1/...` + 财富号 |
| `xueqiu` | `xueqiu.py` | 雪球 | 热股 + 7x24 快讯（需 cookie 初始化） |
| `wallstreetcn` | `wallstreetcn.py` | 华尔街见闻 | 快讯 + 文章（cursor 分页） |
| `jin10` | `jin10.py` | 金十数据 | `https://www.jin10.com/flash_newest.js` JS 格式 + 详情页补充 |
| `sina` | `sina.py` | 新浪财经 | `https://feed.mix.sina.com.cn/api/roll/get` 滚动新闻 |
| `thx` | `thx.py` | 同花顺 | `https://news.10jqka.com.cn/tapp/news/push/stock/` |
| `thepaper` | `thepaper.py` | 澎湃新闻 | `https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar` 侧边栏 |
| `gov` | `gov.py` | 国务院 | `https://sousuo.www.gov.cn/search-gov/data` 搜索 API |
| `miit` | `miit.py` | 工信部 | `https://www.miit.gov.cn/search-front-server/api/search/info` 搜索 API |

### 直连 API 历史源

| 源 ID | 文件 | 平台 | API |
|-------|------|------|-----|
| `cninfo` | `cninfo.py` | 巨潮资讯 | `http://www.cninfo.com.cn/new/hisAnnouncement/query` POST |
| `eastmoney_notice` | `notice_report.py` | 东方财富公告 | `https://np-anotice-stock.eastmoney.com/api/security/ann` GET |
| `cctv` | `cctv_news.py` | 新闻联播 | `https://tv.cctv.com/lm/xwlb/day/{date}.shtml` HTML |

### AKShare 历史源

| 源 ID | 文件 | 平台 | AKShare 函数 |
|-------|------|------|-------------|
| `akshare_cctv` | `akshare_cctv.py` | 新闻联播 | `ak.news_cctv(date)` |
| `baidu_finance` | `baidu_finance.py` | 百度财经 | 4 个函数（经济数据/财报/停复牌/分红） |

---

## 分页策略

| 策略 | 源 | 说明 |
|------|---|------|
| 游标分页（last_time） | cls | 每页 ~20 条，按 ctime 递减 |
| 游标分页（cursor） | wallstreetcn | 快讯和文章各自独立 cursor |
| 游标分页（max_id） | xueqiu | 7x24 快讯，按 id 递减 |
| 页码分页 | eastmoney, sina, thx, gov, miit | 传统 page 参数 |
| 日期分页 | cninfo, eastmoney_notice, cctv | 按日期范围查询 |
| 日期迭代 | akshare_cctv, baidu_finance | 逐日调用 AKShare |

---

## 截断监控

每个分页源在翻页结束时检查是否达到了 `max_pages` 上限。如果用完了所有翻页次数，打印 WARNING 日志：

```
WARNING [abc12345] [同花顺] 已达 max_pages=50 上限，可能存在未获取的消息
WARNING [abc12345] [东方财富] 已达 max_pages=30 上限，可能存在未获取的消息
```

框架层（`collector.py`）在 `collect_source()` 中还会检查 API 返回量是否达到 `limit` 上限：

```
WARNING [abc12345] [财联社] 已达 limit=5000 上限，可能存在未获取的消息 (实际获取 5000 条)
```

**处理方法**：增大 `settings.yaml` 中对应源的 `max_pages` 或分组的 `limit`。

---

## 详情页补充（金十数据）

金十数据的"图示/报告/数据更新"类消息（如"黄金ETF持仓报告"），标题和内容相同，没有实质数据。采集器会自动检测这类消息并抓取详情页。

### 判断逻辑

```python
@staticmethod
def _needs_detail(title: str, content: str) -> bool:
    if not content:
        return True
    preview_keywords = ["图示：", "图表：", "数据中心更新", "欢迎点击查看", "详见金十数据"]
    return any(kw in content for kw in preview_keywords)
```

当 `title ≈ content` 且内容包含上述关键词时，触发详情页抓取。

### 详情页解析

详情页使用 Nuxt.js SSR，内容内联在 HTML 的 `__NUXT__` 状态中：

1. `_fetch_detail()` 抓取详情页 HTML
2. `_parse_nuxt_detail()` 用正则提取 `flash.data.content` 和 `remark` 中的图片 URL
3. 拼接文本内容 + 图片链接作为最终 content

### 配置

无需额外配置，自动触发。仅对需要补充的条目发起额外请求，不影响普通快讯的采集速度。

---

## 重要源修复记录

### MIIT（工信部）

旧 API（`search-front/search`）返回 404。当前使用 `search-front-server/api/search/info`，通过 `cateid` 参数区分分类：
- `cateid=51`：政策文件
- `cateid=52`：通知公告
- `cateid=53`：标准规范

每次采集获取"政策"和"通知"两个分类，并通过 `fetch_detail()` 提取文章正文。

### ThePaper（澎湃新闻）

旧 URL（`thepaper.cn/rightSidebar.msp`）302 重定向到 HTML 页面。当前使用 `cache.thepaper.cn/contentapi/wwwIndex/rightSidebar` 直接返回 JSON 数据。

### EastMoney（东方财富）

JSONP 响应格式 `var ajaxResult={...}` 的解析改为更健壮的正则：`re.sub(r'^var\s+\w+\s*=\s*', '', text)`，兼容不同变量名。

### THX（同花顺）

动态翻页不再覆盖配置值：
```python
max_pages = self._max_pages  # 从配置读取（如 50）
if since:
    dynamic = min(int(hours_needed / 2) + 3, 200)
    max_pages = max(max_pages, dynamic)  # 取较大值，不覆盖配置
```

---

## 配置驱动

所有 URL 从 `config/settings.yaml` 的 `sources.{source_id}` 节读取，支持运行时修改：

```yaml
sources:
  cls:
    api_url: "https://www.cls.cn/nodeapi/updateTelegraphList"
    max_pages: 100
  eastmoney:
    fast_news_url: "https://newsapi.eastmoney.com/kuaixun/v1/..."
    max_pages: 50
  thx:
    max_pages: 50
    page_size: 400
  miit:
    api_url: "https://www.miit.gov.cn/search-front-server/api/search/info"
  thepaper:
    sidebar_url: "https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar"
```
