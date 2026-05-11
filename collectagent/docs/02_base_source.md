# 模块文档：collectors/sources/base.py — 采集源基类

## 一句话说明

所有采集源的基类，提供共享 HTTP 客户端（连接池复用）、自动重试（tenacity 指数退避）、异常分类、速率限制和统一文本清理。

---

## 共享 HTTP 客户端

所有源复用同一个 `httpx.AsyncClient` 实例（连接池），避免每个源创建独立连接。

```python
class BaseSource(ABC):
    _shared_client: Optional[httpx.AsyncClient] = None

    @classmethod
    def get_shared_client(cls) -> httpx.AsyncClient:
        # 懒创建，所有源复用
        # 配置: timeout (connect=10s, read=30s)
        #        connection_pool (max=20, keepalive=10)
        #        User-Agent, follow_redirects
```

通过 `close_shared()` 统一关闭。

---

## 异常层级

```
FetchError                          # 所有抓取失败的基类
├── RetryableFetchError             # 可重试: 超时、5xx、429、连接重置
└── FatalFetchError                 # 不可重试: 4xx、URL 无效
```

重试策略（tenacity）：
- 最多 3 次（`retry.attempts`）
- 指数退避：0.5s → 1s → 2s（`retry.backoff`）
- 只重试 `RetryableFetchError`

---

## 速率限制

```python
# 子类可覆盖
request_delay: float = 0.0   # 两次请求之间的最小间隔（秒）
```

在 `_fetch_page_with_retry()` 中实现：如果距离上次请求不到 `request_delay`，自动等待。

---

## HTTP 请求方法

### `fetch_page()` — 抓取页面

```python
async def fetch_page(
    self,
    url: str,
    params: Optional[Dict] = None,
    headers: Optional[Dict] = None,
) -> Optional[httpx.Response]:
```

自动重试可恢复错误，失败返回 None（向后兼容）。

### `fetch_json()` — 抓取 JSON

```python
async def fetch_json(
    self,
    url: str,
    params: Optional[Dict] = None,
    headers: Optional[Dict] = None,
) -> Optional[Dict[str, Any]]:
```

`fetch_page()` + `resp.json()`，解析失败返回 None。

---

## 便捷方法

### `create_news_item()` — 创建新闻项

```python
def create_news_item(
    self, title, content="", url="", publish_time=None,
    category=None, source_id="", extra=None, **kwargs,
) -> NewsItem:
```

自动填充 `source`、`source_priority`（从映射表）、`source_unique_key`（"源:ID"）。

### `clean_text()` — 统一文本清理

```python
@staticmethod
def clean_text(text: str) -> str:
    # 1. 去 HTML 标签
    # 2. 反转义 HTML 实体（&amp; → &）
    # 3. 压缩空白
```

---

## 配置驱动

HTTP 相关参数从 `config/settings.yaml` 的 `http` 节读取：

```yaml
http:
  timeout: { connect: 10.0, read: 30.0 }
  retry: { attempts: 3, backoff: { multiplier: 0.5, min: 0.5, max: 5 } }
  user_agent: "Mozilla/5.0 ..."
  connection_pool: { max_connections: 20, max_keepalive: 10 }
```

各源特有配置（URL、请求间隔等）从 `sources.{source_id}` 节读取。
