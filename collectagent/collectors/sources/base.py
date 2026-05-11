"""
采集源基类

提供:
- 共享 HTTP 客户端 (连接池复用)
- 自动重试 (tenacity 指数退避)
- 异常分类 (可重试 vs 致命)
- 速率限制 (请求间隔)
- 统一文本清理
"""

import asyncio
import html as html_module
import json
import logging
import random
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional
from datetime import datetime

import httpx
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
)

from collectors.types import (
    NewsItem,
    NewsSource,
    NewsCategory,
    SourcePriority,
    PolicyLevel,
    get_source_priority,
)
from config import load_config


def _get_http_config() -> Dict[str, Any]:
    """获取 HTTP 配置"""
    config = load_config()
    return config.get("http", {})


# ── 异常层级 ──────────────────────────────────────────────────

class FetchError(Exception):
    """所有抓取失败的基类"""
    def __init__(self, url: str, message: str = "", cause: Exception = None):
        self.url = url
        self.message = message
        self.__cause__ = cause
        super().__init__(f"{url}: {message}" if message else url)


class RetryableFetchError(FetchError):
    """可重试的瞬态错误: 超时、5xx、连接重置"""
    pass


class FatalFetchError(FetchError):
    """不可重试的永久错误: 4xx、解析失败"""
    pass


# ── 基类 ──────────────────────────────────────────────────────

class BaseSource(ABC):
    """
    采集源基类

    所有采集源继承此类，实现 fetch() 方法。

    Example:
        class MySource(BaseSource):
            name = NewsSource.OTHER
            display_name = "我的来源"

            async def fetch(self, since=None, limit=100, trace_id=None):
                ...
    """

    name: NewsSource = NewsSource.OTHER
    display_name: str = "未知来源"
    default_category: NewsCategory = NewsCategory.GENERAL
    priority: Optional[SourcePriority] = None
    policy_level: Optional[PolicyLevel] = None

    # 子类可覆盖: 每次请求之间的最小间隔秒数
    request_delay: float = 0.0

    # 共享客户端 (所有源复用同一连接池)
    _shared_client: Optional[httpx.AsyncClient] = None
    _retry_config: Dict[str, Any] = {}

    def __init__(self):
        self.logger = logging.getLogger(f"src.collector.sources.{self.name.value}")
        self.client = self.get_shared_client()
        self._last_request_time: float = 0.0

    @classmethod
    def get_shared_client(cls) -> httpx.AsyncClient:
        """获取共享 HTTP 客户端 (懒创建, 固定在 BaseSource 上)"""
        if BaseSource._shared_client is None or BaseSource._shared_client.is_closed:
            config = _get_http_config()
            timeout_cfg = config.get("timeout", {})
            retry_cfg = config.get("retry", {})
            user_agent = config.get("user_agent", (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ))
            pool_cfg = config.get("connection_pool", {})

            BaseSource._shared_client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    timeout_cfg.get("read", 30.0),
                    connect=timeout_cfg.get("connect", 10.0)
                ),
                headers={
                    "User-Agent": user_agent,
                    "Accept": "application/json, text/plain, */*",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                },
                follow_redirects=True,
                limits=httpx.Limits(
                    max_connections=pool_cfg.get("max_connections", 20),
                    max_keepalive_connections=pool_cfg.get("max_keepalive", 10),
                ),
            )
            # 保存重试配置供后续使用
            BaseSource._retry_config = retry_cfg
        return BaseSource._shared_client

    @classmethod
    async def close_shared(cls):
        """关闭共享客户端"""
        if BaseSource._shared_client and not BaseSource._shared_client.is_closed:
            await BaseSource._shared_client.aclose()
            BaseSource._shared_client = None

    async def close(self):
        """单实例 close 不再关闭客户端 (由 close_shared 统一管理)"""
        pass

    # ── 抽象方法 ──

    @abstractmethod
    async def fetch(
        self,
        since: Optional[datetime] = None,
        limit: int = 100,
        trace_id: Optional[str] = None,
    ) -> List[NewsItem]:
        raise NotImplementedError

    # ── HTTP 请求 (带重试) ──

    async def fetch_page(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[httpx.Response]:
        """
        抓取页面 (自动重试可恢复错误)

        Returns None on failure (向后兼容).
        """
        try:
            return await self._fetch_page_with_retry(url, params, headers)
        except FatalFetchError as e:
            self.logger.warning(f"Fatal fetch (not retrying): {e}")
            return None
        except RetryableFetchError as e:
            self.logger.error(f"Fetch failed after retries: {e}")
            return None

    async def fetch_json(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """抓取 JSON"""
        resp = await self.fetch_page(url, params, headers)
        if resp:
            try:
                return resp.json()
            except (json.JSONDecodeError, ValueError):
                pass
        return None

    @retry(
        stop=stop_after_attempt(_get_http_config().get("retry", {}).get("attempts", 3)),
        wait=wait_exponential(
            multiplier=_get_http_config().get("retry", {}).get("backoff", {}).get("multiplier", 0.5),
            min=_get_http_config().get("retry", {}).get("backoff", {}).get("min", 0.5),
            max=_get_http_config().get("retry", {}).get("backoff", {}).get("max", 5),
        ),
        retry=retry_if_exception_type(RetryableFetchError),
        reraise=True,
    )
    async def _fetch_page_with_retry(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> httpx.Response:
        """内部: 执行 HTTP GET + 异常分类 + 速率限制"""
        # 速率限制
        if self.request_delay > 0:
            elapsed = time.monotonic() - self._last_request_time
            if elapsed < self.request_delay:
                await asyncio.sleep(self.request_delay - elapsed + random.uniform(0, 0.3))
        self._last_request_time = time.monotonic()

        try:
            resp = await self.client.get(url, params=params, headers=headers)
            resp.raise_for_status()
            return resp
        except httpx.TimeoutException as e:
            raise RetryableFetchError(url, "timeout", e)
        except httpx.ConnectError as e:
            raise RetryableFetchError(url, "connection error", e)
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500 or e.response.status_code == 429:
                raise RetryableFetchError(url, f"server {e.response.status_code}", e)
            raise FatalFetchError(url, f"client {e.response.status_code}", e)
        except httpx.InvalidURL as e:
            raise FatalFetchError(url, "invalid url", e)
        except Exception as e:
            raise RetryableFetchError(url, f"unexpected: {type(e).__name__}", e)

    # ── 便捷方法 ──

    def create_news_item(
        self,
        title: str,
        content: str = "",
        url: str = "",
        publish_time: Optional[datetime] = None,
        category: Optional[NewsCategory] = None,
        source_id: str = "",
        extra: Optional[Dict[str, Any]] = None,
        **kwargs,
    ) -> NewsItem:
        if self.priority is not None:
            priority_value = self.priority.value
        else:
            priority_value = get_source_priority(self.name)

        unique_key = f"{self.name.value}:{source_id}" if source_id else ""

        return NewsItem(
            title=title,
            content=content,
            url=url,
            source=self.name,
            category=category or self.default_category,
            publish_time=publish_time,
            source_id=source_id,
            extra=extra or {},
            source_priority=priority_value,
            source_unique_key=unique_key,
            policy_level=self.policy_level,
            **kwargs,
        )

    @staticmethod
    def clean_text(text: str) -> str:
        """统一文本清理: 去 HTML 标签 + 反转义实体 + 压缩空白"""
        if not text:
            return ""
        import re
        text = re.sub(r'<[^>]+>', '', text)
        text = html_module.unescape(text)
        text = re.sub(r'[\r\n\t]', ' ', text)
        text = re.sub(r'\s+', ' ', text)
        return text.strip()
