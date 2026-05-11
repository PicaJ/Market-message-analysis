"""
数据完整性测试 — 对比原始 API 数据与 collectagent 输出

原理:
    本脚本同时获取两份数据，逐条比对 ID 是否一致:

    ┌─────────────────────────────────────────────────────────────────┐
    │  路径 A: 裸 API 调用 (Raw Fetcher)                              │
    │  ─────────────────────────────────                              │
    │  用 httpx 直接 HTTP 请求各源 API 端点，不经过 collectagent      │
    │  的 BaseSource / 重试 / 去重 / 存储等任何管道环节。              │
    │  目的: 拿到 API 返回的"原始真相"作为基准。                       │
    │                                                                 │
    │  代码位置: fetch_raw_cls / fetch_raw_eastmoney / ...            │
    │  调用链:   httpx.AsyncClient.get() → API → 解析 JSON → RawItem │
    │  关键:     完全绕过 collectagent 代码，独立构造 HTTP 请求。      │
    │                                                                 │
    ├─────────────────────────────────────────────────────────────────┤
    │  路径 B: collectagent 项目接口 (Agent Fetch)                    │
    │  ─────────────────────────────────                              │
    │  通过 MultiSourceCollector 实例化源对象，调用 source.fetch()，   │
    │  走完整的 collectagent 管道: BaseSource.fetch_page() → 解析 →  │
    │  去重 → 时间过滤 → 返回 NewsItem 列表。                         │
    │                                                                 │
    │  代码位置: collect_via_agent()                                   │
    │  调用链:   MultiSourceCollector._get_source()                   │
    │            → source.fetch(since, limit)                         │
    │            → BaseSource.fetch_page() (带重试) → 解析 → 去重     │
    │            → 返回 List[NewsItem]                                │
    │  关键:     与生产环境完全相同的代码路径。                         │
    └─────────────────────────────────────────────────────────────────┘

    执行顺序: 先跑路径 A (裸 API)，再跑路径 B (collectagent)。
    这样 collectagent 请求时，裸 API 拿到的条目一定还在 API 中，
    消除了并发时序差异导致的数据不一致。

    对比逻辑: 按 source_id (唯一标识) 匹配两条路径的结果。
    - 裸 API 有、collectagent 无 → 标记 FAIL (采集丢失)
    - collectagent 有、裸 API 无 → 标记 INFO (可能是详情页补充/多页面覆盖)

用法:
    python tests/test_data_integrity.py --hours 2 --save          # 取最近2小时数据，导出到文件
    python tests/test_data_integrity.py --hours 1 --source cls    # 只测财联社，最近1小时
    python tests/test_data_integrity.py --hours 2 --save -v       # 详细输出 + 导出
"""

import asyncio
import argparse
import json
import re
import sys
import os
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 抑制 collectagent 源的日志输出
try:
    from loguru import logger
    logger.remove()
    logger.add(sys.stderr, level="CRITICAL")
except Exception:
    pass

import httpx
from config import load_config


# ── 数据结构 ──────────────────────────────────────────────────

class RawItem:
    __slots__ = ("id", "title", "time", "time_dt", "raw")

    def __init__(self, id: str, title: str, time: str = "",
                 time_dt: Optional[datetime] = None, raw: dict = None):
        self.id = str(id)
        self.title = title
        self.time = time
        self.time_dt = time_dt
        self.raw = raw or {}


class SourceResult:
    def __init__(self, source_id: str, display_name: str):
        self.source_id = source_id
        self.display_name = display_name
        self.raw_count = 0
        self.raw_count_before_dedup = 0
        self.collected_count = 0
        self.raw_ids: Dict[str, RawItem] = {}
        self.collected_ids: Set[str] = set()
        self.collected_titles: Dict[str, str] = {}
        self.status = "PASS"
        self.reasons: List[str] = []

    @property
    def missing_ids(self) -> Set[str]:
        return set(self.raw_ids.keys()) - self.collected_ids

    @property
    def extra_ids(self) -> Set[str]:
        return self.collected_ids - set(self.raw_ids.keys())


SOURCE_NAMES = {
    "cls": "财联社", "eastmoney": "东方财富", "wallstreetcn": "华尔街见闻",
    "jin10": "金十数据", "sina": "新浪财经", "thx": "同花顺",
    "xueqiu": "雪球", "thepaper": "澎湃新闻", "gov": "国务院", "miit": "工信部",
}
STATUS_COLORS = {"PASS": "\033[92m", "WARN": "\033[93m", "FAIL": "\033[91m", "SKIP": "\033[90m"}
RESET = "\033[0m"


# ── 路径 A: 裸 API 调用 (不经过 collectagent，直接 HTTP 请求各源 API) ─────
#
# 每个 fetch_raw_xxx() 函数:
#   1. 读取项目配置拿到 API URL (仅用于确定端点地址，不调用任何 collectagent 代码)
#   2. 用 httpx.AsyncClient 直接发 HTTP GET，拿到原始 JSON 响应
#   3. 手动解析 JSON，提取 id / title / time，封装为 RawItem
#
# 与 collectagent 的隔离:
#   - 不 import 任何 collectors/ 下的源类 (BaseSource, CLSSource, ...)
#   - 不使用 BaseSource.fetch_page() (没有重试、没有速率限制)
#   - 不使用 BaseSource.create_news_item() (没有 content_hash 计算)
#   - 仅用 httpx 直接请求，拿到 API 返回的原始数据

async def _get(url: str, params: dict = None, headers: dict = None) -> Optional[httpx.Response]:
    default_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        default_headers.update(headers)
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(url, params=params, headers=default_headers)
            resp.raise_for_status()
            return resp
    except Exception as e:
        print(f"  [ERROR] HTTP request failed: {e}")
        return None


def _parse_timestamp(val) -> Optional[datetime]:
    """解析时间戳: 支持 Unix 秒/毫秒、格式化字符串"""
    if val is None:
        return None
    # Unix 时间戳 (数字或数字字符串)
    try:
        ts = int(val)
        if ts > 1_000_000_000_000:
            ts = ts // 1000
        if ts > 1_000_000_000:
            return datetime.fromtimestamp(ts)
    except (ValueError, TypeError, OSError):
        pass
    # 格式化字符串
    if isinstance(val, str) and val.strip():
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                return datetime.strptime(val.strip(), fmt)
            except ValueError:
                continue
    return None


async def fetch_raw_cls() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("cls", {})
    url = cfg.get("api_url", "https://www.cls.cn/nodeapi/updateTelegraphList")
    params = cfg.get("api_params", {"app": "CailianpressWeb", "os": "web", "sv": "8.4.6"})

    items = []
    seen_ids = set()
    last_time = None
    stale_count = 0
    for _ in range(10):
        req_params = params.copy()
        if last_time:
            req_params["last_time"] = last_time
        resp = await _get(url, params=req_params)
        if not resp:
            break
        data = resp.json()
        roll_data = data.get("data", {}).get("roll_data", [])
        if not roll_data:
            break
        oldest_ctime = None
        for item in roll_data:
            if item.get("is_ad"):
                continue
            item_id = str(item.get("id", ""))
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            title = item.get("title") or item.get("brief", "")
            ctime = item.get("ctime", 0)
            dt = datetime.fromtimestamp(ctime) if ctime else None
            items.append(RawItem(id=item_id, title=title,
                                 time=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
                                 time_dt=dt, raw=item))
            if ctime and (oldest_ctime is None or ctime < oldest_ctime):
                oldest_ctime = ctime
        # 游标停滞检测
        if oldest_ctime and oldest_ctime == last_time:
            stale_count += 1
            if stale_count >= 3:
                break
        else:
            stale_count = 0
        last_time = oldest_ctime
    return items, "cls"


async def fetch_raw_eastmoney() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("eastmoney", {})
    url_tpl = cfg.get("fast_news_url",
                      "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_{page}_.html")
    items = []
    for page in range(1, 11):
        resp = await _get(url_tpl.format(page=page))
        if not resp:
            break
        text = resp.text
        json_str = re.sub(r'^var\s+\w+\s*=\s*', '', text).strip()
        data = json.loads(json_str)
        lives = data.get("LivesList", [])
        if not lives:
            break
        for item in lives:
            item_id = str(item.get("id", ""))
            title = item.get("title") or item.get("simtitle", "")
            time_str = item.get("showtime", "")
            dt = None
            if time_str:
                try:
                    dt = datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    pass
            items.append(RawItem(id=item_id, title=title, time=time_str, time_dt=dt, raw=item))
    return items, "eastmoney"


async def fetch_raw_wallstreetcn() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("wallstreetcn", {})
    lives_url = cfg.get("lives_url", "https://api-one.wallstcn.com/apiv1/content/lives")
    articles_url = cfg.get("articles_url", "https://api-one.wallstcn.com/apiv1/content/articles")
    page_size = cfg.get("lives_page_size", 50)

    seen_ids = set()
    items = []
    # 快讯
    cursor = None
    for _ in range(10):
        params = {"channel": "global-channel", "limit": page_size}
        if cursor:
            params["cursor"] = cursor
        resp = await _get(lives_url, params=params)
        if not resp:
            break
        try:
            data = resp.json().get("data", {})
        except (json.JSONDecodeError, ValueError):
            break
        for item in data.get("items", []):
            item_id = str(item.get("id", ""))
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            title = item.get("title") or item.get("content_text", "")
            ts = item.get("display_time", 0)
            dt = datetime.fromtimestamp(ts) if ts else None
            items.append(RawItem(id=item_id, title=title,
                                 time=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
                                 time_dt=dt, raw=item))
        cursor = data.get("next_cursor")
        if not cursor:
            break

    # 文章
    cursor = None
    for _ in range(5):
        params = {"limit": cfg.get("articles_page_size", 30)}
        if cursor:
            params["cursor"] = cursor
        resp = await _get(articles_url, params=params)
        if not resp:
            break
        try:
            data = resp.json().get("data", {})
        except (json.JSONDecodeError, ValueError):
            break
        for item in data.get("items", []):
            item_id = str(item.get("id", ""))
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            title = item.get("title", "")
            ts = item.get("display_time", 0)
            dt = datetime.fromtimestamp(ts) if ts else None
            items.append(RawItem(id=item_id, title=title,
                                 time=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
                                 time_dt=dt, raw=item))
        cursor = data.get("next_cursor")
        if not cursor:
            break
    return items, "wallstreetcn"


async def fetch_raw_jin10() -> Tuple[List[RawItem], str]:
    url = f"https://www.jin10.com/flash_newest.js?t={int(time.time() * 1000)}"
    resp = await _get(url)
    if not resp:
        return [], "jin10"
    json_str = re.sub(r'^var\s+newest\s*=\s*', '', resp.text).rstrip(';').strip()
    data_list = json.loads(json_str)

    items = []
    for item in data_list:
        d = item.get("data", {})
        title = d.get("title") or d.get("content", "")
        item_id = str(item.get("id", ""))
        time_str = item.get("time", "")
        dt = None
        if time_str:
            try:
                dt = datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
        items.append(RawItem(id=item_id, title=title, time=time_str, time_dt=dt, raw=item))
    return items, "jin10"


async def fetch_raw_sina() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("sina", {})
    url = cfg.get("api_url", "https://feed.mix.sina.com.cn/api/roll/get")
    api_params = cfg.get("api_params", {"pageid": 384, "lid": 2519, "num": 50})

    items = []
    for page in range(1, 11):
        resp = await _get(url, params={**api_params, "page": page},
                          headers={"Referer": "https://news.sina.com.cn/roll/"})
        if not resp:
            break
        m = re.search(r'^\s*[\w$]+\((.*)\)\s*;?\s*$', resp.text.strip(), re.S)
        json_text = m.group(1) if m else resp.text.strip()
        data = json.loads(json_text)
        data_list = data.get("result", {}).get("data", [])
        if not data_list:
            break
        for item in data_list:
            if not isinstance(item, dict):
                continue
            # ID: 优先 id，其次 docid，再其次 url
            raw_id = item.get("id")
            source_id = str(raw_id) if raw_id else (item.get("docid", "") or item.get("url", ""))
            # 时间: ctime 是字符串格式的 Unix 时间戳
            dt = _parse_timestamp(item.get("ctime"))
            title = item.get("title") or item.get("stitle", "")
            items.append(RawItem(id=source_id, title=title,
                                 time=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
                                 time_dt=dt, raw=item))
    return items, "sina"


async def fetch_raw_thx() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("thx", {})
    url = cfg.get("api_url", "https://news.10jqka.com.cn/tapp/news/push/stock/")
    page_size = cfg.get("page_size", 400)

    items = []
    for page in range(1, 5):
        resp = await _get(url, params={"page": page, "tag": "", "track": "website", "pagesize": page_size},
                          headers={"Referer": "https://news.10jqka.com.cn/realtimenews.html",
                                   "X-Requested-With": "XMLHttpRequest"})
        if not resp:
            break
        data = resp.json().get("data", {}).get("list", [])
        if not data:
            break
        for item in data:
            ctime = item.get("ctime", 0)
            dt = None
            try:
                dt = datetime.fromtimestamp(int(ctime)) if ctime else None
            except (ValueError, TypeError):
                pass
            items.append(RawItem(id=str(item.get("id", "")), title=item.get("title", ""),
                                 time=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
                                 time_dt=dt, raw=item))
    return items, "thx"


async def fetch_raw_xueqiu() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("xueqiu", {})
    url = cfg.get("live_news_url", "https://xueqiu.com/statuses/livenews/list.json")
    page_size = cfg.get("page_size", 20)

    items = []
    async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                  headers={
                                      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                                     "AppleWebKit/537.36 (KHTML, like Gecko) "
                                                     "Chrome/120.0.0.0 Safari/537.36",
                                  }) as client:
        try:
            html_headers = {
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            }
            await client.get("https://xueqiu.com/", headers=html_headers)
            await client.get("https://xueqiu.com/hq", headers=html_headers)
        except Exception:
            pass

        max_id = None
        for _ in range(10):
            params = {"count": page_size}
            if max_id:
                params["max_id"] = max_id
            try:
                resp = await client.get(url, params=params,
                                        headers={
                                            "Referer": "https://xueqiu.com/",
                                            "X-Requested-With": "XMLHttpRequest",
                                            "Origin": "https://xueqiu.com",
                                        })
                resp.raise_for_status()
                data = resp.json()
            except Exception as e:
                print(f"  [WARN] Xueqiu API 请求失败: {e}")
                break
            page_items = data.get("items", [])
            if not page_items:
                break
            for item in page_items:
                created_at = item.get("created_at", 0)
                dt = datetime.fromtimestamp(created_at / 1000) if created_at else None
                items.append(RawItem(id=str(item.get("id", "")),
                                     title=(item.get("text", "") or "")[:50],
                                     time=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
                                     time_dt=dt, raw=item))
                iid = item.get("id")
                if iid:
                    max_id = iid - 1
    return items, "xueqiu"


async def fetch_raw_thepaper() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("thepaper", {})
    config_url = cfg.get("sidebar_url", "https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar")
    cache_url = "https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar"

    for url in list(dict.fromkeys([config_url, cache_url])):
        resp = await _get(url)
        if not resp:
            continue
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError):
            continue
        items = []
        for key in ["hotNews", "financialInformationNews", "editorHandpicked"]:
            for item in data.get("data", {}).get(key, []):
                if not isinstance(item, dict):
                    continue
                cont_id = str(item.get("contId", ""))
                if not cont_id:
                    continue
                dt = None
                pub_ts = item.get("pubTimeLong")
                if pub_ts:
                    try:
                        ts = int(pub_ts)
                        if ts > 10000000000:
                            ts = ts / 1000
                        dt = datetime.fromtimestamp(ts)
                    except (ValueError, TypeError, OSError):
                        pass
                items.append(RawItem(id=cont_id, title=item.get("name", ""),
                                     time=dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
                                     time_dt=dt, raw=item))
        return items, "thepaper"
    return [], "thepaper"


async def fetch_raw_gov() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("gov", {})
    url = cfg.get("api_url", "https://sousuo.www.gov.cn/search-gov/data")

    resp = await _get(url, params={"t": "zhengcelibrary_gw", "sort": "publishDate",
                                   "sortType": "1", "pageSize": "30", "pageNum": "0"})
    if not resp:
        return [], "gov"
    items = []
    for item in resp.json().get("searchVO", {}).get("listVO", []):
        if not isinstance(item, dict):
            continue
        dt = None
        pub_str = item.get("pubtimeStr", "")
        if pub_str:
            for fmt in ["%Y.%m.%d", "%Y-%m-%d", "%Y年%m月%d日"]:
                try:
                    dt = datetime.strptime(pub_str, fmt)
                    break
                except ValueError:
                    continue
        items.append(RawItem(id=str(item.get("id", "")) or item.get("url", ""),
                             title=item.get("title", ""),
                             time=dt.strftime("%Y-%m-%d") if dt else "",
                             time_dt=dt, raw=item))
    return items, "gov"


async def fetch_raw_miit() -> Tuple[List[RawItem], str]:
    config = load_config()
    cfg = config.get("sources", {}).get("miit", {})
    config_url = cfg.get("api_url", "https://www.miit.gov.cn/search-front-server/api/search/info")
    urls_to_try = list(dict.fromkeys([config_url,
                                      "https://www.miit.gov.cn/search-front-server/api/search/info"]))
    items = []
    for url in urls_to_try:
        found = False
        for cateid in [51, 52]:
            resp = await _get(url, params={"websiteid": "110000000000000", "category": str(cateid),
                                           "cateid": str(cateid), "depth": "0", "scope": "basic",
                                           "q": "", "pg": "1", "pos": "0", "p": "1",
                                           "sortFields": "deploytime",
                                           "selectFields": "url,title_text,deploytime"})
            if not resp:
                continue
            try:
                data = resp.json()
            except (json.JSONDecodeError, ValueError):
                continue
            if not data.get("success"):
                continue
            for r in data.get("data", {}).get("searchResult", {}).get("dataResults", []):
                d = r.get("data", {})
                items.append(RawItem(id=d.get("url", ""), title=d.get("title_text", ""),
                                     time_dt=None, raw=d))
            if data.get("data", {}).get("searchResult", {}).get("dataResults"):
                found = True
        if found:
            break
    return items, "miit"


RAW_FETCHERS = {
    "cls": fetch_raw_cls, "eastmoney": fetch_raw_eastmoney,
    "wallstreetcn": fetch_raw_wallstreetcn, "jin10": fetch_raw_jin10,
    "sina": fetch_raw_sina, "thx": fetch_raw_thx,
    "xueqiu": fetch_raw_xueqiu, "thepaper": fetch_raw_thepaper,
    "gov": fetch_raw_gov, "miit": fetch_raw_miit,
}


# ── 时间过滤 ─────────────────────────────────────────────────

def filter_by_time(items: List[RawItem], since: datetime) -> List[RawItem]:
    """用统一的时间起点过滤 (since 由调用方提供，确保两条路径一致)"""
    return [item for item in items
            if item.time_dt is None or item.time_dt > since]


def dedup_raw(items: List[RawItem]) -> List[RawItem]:
    """按 ID 去重，保留首次出现的条目"""
    seen = set()
    unique = []
    for item in items:
        if not item.id or item.id in seen:
            continue
        seen.add(item.id)
        unique.append(item)
    return unique


# ── 路径 B: collectagent 项目接口 (与生产环境完全相同的代码路径) ─────
#
# collect_via_agent() 的调用链:
#   MultiSourceCollector._get_source(source_id)
#       → 实例化对应的 Source 子类 (如 CLSSource, SinaSource, ...)
#       → 该实例内部使用 BaseSource.fetch_page() 发 HTTP 请求
#           (共享连接池、自动重试、速率限制 — 全部生效)
#       → 源子类解析 API 响应，调用 BaseSource.create_news_item()
#       → 源子类内部去重、时间过滤
#       → 返回 List[NewsItem]
#
# 这条路径与生产环境的区别:
#   - 不写入 JSONL 文件 (storage 层不触发)
#   - 不经过全局去重引擎 (QuickDeduplicator)
#   - 源内部的 fetch() 去重和时间过滤会执行 (与生产一致)
#
# 确保与路径 A 的隔离:
#   - 路径 A 的裸 API 调用在路径 B 之前完成 (顺序执行)
#   - 路径 A 使用独立的 httpx.AsyncClient (每次请求新建)
#   - 路径 B 使用 BaseSource 的共享 client (连接池复用)
#   → 两条路径的 HTTP 连接、cookie、session 完全隔离

def _get_group_config(source_id: str) -> Tuple[str, int]:
    """从项目配置读 limit，返回 (group_name, limit)"""
    from collectors.multi_source import MultiSourceCollector
    c = MultiSourceCollector()
    for g, srcs in c.SOURCE_GROUPS.items():
        if source_id in srcs:
            return g, c.GROUP_LIMITS.get(g, 100)
    return "unknown", 100


async def collect_via_agent(source_id: str, since: datetime, limit: int) -> List:
    """通过 collectagent 项目接口获取数据 (路径 B)，接收外部统一的 since"""
    from collectors.multi_source import MultiSourceCollector
    c = MultiSourceCollector()
    source = c._get_source(source_id)
    if not source:
        return []
    return await source.fetch(since=since, limit=limit, trace_id="integrity_test")


# ── 对比 ─────────────────────────────────────────────────────

def compare(raw_items: List[RawItem], collected_items: list,
            source_id: str, display_name: str) -> SourceResult:
    result = SourceResult(source_id, display_name)
    result.raw_count = len(raw_items)
    result.collected_count = len(collected_items)

    if result.raw_count == 0:
        result.status = "SKIP"
        if result.collected_count > 0:
            result.reasons.append(f"原始 API 0 条，collectagent {result.collected_count} 条，无法对比")
        else:
            result.reasons.append("两边均 0 条，API 可能不可用")
        return result

    for raw in raw_items:
        if raw.id:
            result.raw_ids[raw.id] = raw
    for item in collected_items:
        sid = str(item.source_id) if item.source_id else ""
        result.collected_ids.add(sid)
        result.collected_titles[sid] = item.title

    missing = result.missing_ids
    extra = result.extra_ids

    if missing:
        if source_id == "cls":
            ad = [i for i in missing if result.raw_ids[i].raw.get("is_ad")]
            if ad:
                result.reasons.append(f"{len(ad)} 条广告已过滤")
                missing -= set(ad)
        if missing:
            result.status = "FAIL"
            result.reasons.append(f"缺失 {len(missing)} 条")

    if extra:
        # 过滤掉空 source_id 的多余条目（无法对比）
        real_extra = {eid for eid in extra if eid}
        if real_extra:
            result.reasons.append(f"collectagent 多出 {len(real_extra)} 条")

    if not missing:
        result.status = "PASS"
    return result


# ── 导出 ─────────────────────────────────────────────────────

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "integrity_output")


def save_source_data(source_id: str, hours: int, limit: int, group: str,
                     raw_items: List[RawItem], collected_items: list,
                     result: SourceResult):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    name = SOURCE_NAMES.get(source_id, source_id)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(OUTPUT_DIR, f"{ts}_{source_id}.txt")

    L = []
    L.append(f"{'='*80}")
    L.append(f"  {name} ({source_id})  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    L.append(f"  时间窗口: {hours}h  |  limit: {limit}  |  分组: {group}")
    dedup_note = f"  (去重前 {result.raw_count_before_dedup} 条)" if result.raw_count_before_dedup != result.raw_count else ""
    L.append(f"  原始 API(去重): {result.raw_count} 条{dedup_note}  |  collectagent: {result.collected_count} 条  |  {result.status}")
    for r in result.reasons:
        L.append(f"  {r}")
    L.append(f"{'='*80}")

    missing = result.missing_ids
    if missing:
        L.append(f"\n  缺失条目 ({len(missing)}):")
        for mid in sorted(missing):
            raw = result.raw_ids.get(mid)
            if raw:
                L.append(f"  [{mid}] {raw.title}  {raw.time}")

    extra = result.extra_ids
    if extra:
        real_extra = {eid for eid in extra if eid}
        if real_extra:
            L.append(f"\n  collectagent 多出 ({len(real_extra)}):")
            for eid in sorted(real_extra):
                L.append(f"  [{eid}] {result.collected_titles.get(eid, '')}")

    L.append(f"\n{'='*80}")
    L.append(f"  原始 API 数据 ({len(raw_items)} 条)")
    L.append(f"{'='*80}")
    for i, item in enumerate(raw_items, 1):
        L.append(f"  [{i}] {item.id}  {item.time}  {item.title}")

    L.append(f"\n{'='*80}")
    L.append(f"  collectagent 数据 ({len(collected_items)} 条)")
    L.append(f"{'='*80}")
    for i, item in enumerate(collected_items, 1):
        sid = str(item.source_id) if item.source_id else "(auto)"
        pt = item.publish_time.strftime("%Y-%m-%d %H:%M:%S") if item.publish_time else ""
        L.append(f"  [{i}] {sid}  {pt}  {item.title}")
        if item.url:
            L.append(f"       {item.url}")
        if item.content:
            L.append(f"       {item.content[:200].replace(chr(10), ' ')}")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print(f"  已导出: {path}")


# ── 主流程 ───────────────────────────────────────────────────

async def test_source(source_id: str, hours: int, verbose: bool, save: bool) -> SourceResult:
    name = SOURCE_NAMES.get(source_id, source_id)
    group, limit = _get_group_config(source_id)
    print(f"  {name} ({source_id}) [{hours}h, limit={limit}]...", end="", flush=True)

    fetcher = RAW_FETCHERS.get(source_id)
    if not fetcher:
        r = SourceResult(source_id, name)
        r.status = "SKIP"
        r.reasons.append("无原始 API 函数")
        print(" SKIP")
        return r

    try:
        # ★ 统一时间起点: 两条路径使用同一个 since，确保对比公平
        since = datetime.now() - timedelta(hours=hours)

        # ★ 顺序执行: 先裸 API (路径 A)，再 collectagent (路径 B)
        # 路径 A: 独立 httpx 请求，不经过任何 collectagent 代码
        raw_all, _ = await fetcher()
        # 路径 B: 走 collectagent 完整管道 (与生产一致)
        # 此时 API 中的数据只会比路径 A 更多 (新闻只增不减)，不会更少
        collected = await collect_via_agent(source_id, since, limit)
    except Exception as e:
        r = SourceResult(source_id, name)
        r.status = "FAIL"
        r.reasons.append(f"异常: {e}")
        print(f" ERROR")
        return r

    raw_filtered = filter_by_time(raw_all, since)
    raw_items = dedup_raw(raw_filtered)
    result = compare(raw_items, collected, source_id, name)
    result.raw_count_before_dedup = len(raw_filtered)

    c = STATUS_COLORS.get(result.status, "")
    dedup_info = f" (去重前{result.raw_count_before_dedup})" if result.raw_count_before_dedup != result.raw_count else ""
    print(f" 原始={result.raw_count}{dedup_info} 采集={result.collected_count} {c}{result.status}{RESET}")
    if verbose:
        if result.missing_ids:
            print(f"    缺失: {len(result.missing_ids)} 条")
            for mid in sorted(result.missing_ids)[:5]:
                raw = result.raw_ids.get(mid)
                if raw:
                    print(f"      - {mid}: {raw.title[:50]} ({raw.time})")
        if result.extra_ids:
            print(f"    多出: {len(result.extra_ids)} 条")

    if save:
        save_source_data(source_id, hours, limit, group, raw_items, collected, result)
    return result


async def main():
    parser = argparse.ArgumentParser(description="数据完整性测试")
    parser.add_argument("--hours", type=int, required=True,
                        help="时间窗口（小时），两边都用此时长取数据")
    parser.add_argument("--source", help="只测单个源")
    parser.add_argument("--verbose", "-v", action="store_true")
    parser.add_argument("--save", "-s", action="store_true",
                        help="导出完整数据到 tests/integrity_output/")
    args = parser.parse_args()

    sources = [args.source] if args.source else list(RAW_FETCHERS.keys())

    print(f"\n{'='*60}")
    print(f"  数据完整性测试  |  时间窗口: {args.hours} 小时")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}")

    results = []
    for sid in sources:
        r = await test_source(sid, args.hours, args.verbose, args.save)
        results.append(r)

    total = len(results)
    passed = sum(1 for r in results if r.status == "PASS")
    warned = sum(1 for r in results if r.status == "WARN")
    failed = sum(1 for r in results if r.status == "FAIL")
    skipped = sum(1 for r in results if r.status == "SKIP")

    print(f"\n{'='*60}")
    print(f"  汇总  PASS: {passed}  WARN: {warned}  FAIL: {failed}  SKIP: {skipped}  / {total}")
    if failed:
        for r in results:
            if r.status == "FAIL":
                print(f"    FAIL: {SOURCE_NAMES.get(r.source_id, r.source_id)} 缺失 {len(r.missing_ids)} 条")
    print()

    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
