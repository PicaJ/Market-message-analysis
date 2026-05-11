"""
归档匹配率测试 — 裸 API 获取数据，与 data/raw/archive 中的 JSONL 对比

原理:
    1. 用裸 API (httpx 直接请求) 获取各源的消息
    2. 读取 data/raw/archive/ 下的 JSONL 文件，提取已归档的消息
    3. 用 content 字段做模糊匹配 (取前 60 字符去空格后比较)
    4. 输出每条裸 API 数据是否在归档中找到，统计匹配成功率

用法:
    python tests/test_archive_match.py --hours 1                 # 最近1小时裸API vs 归档
    python tests/test_archive_match.py --hours 2 --source cls    # 只测财联社
    python tests/test_archive_match.py --hours 1 --save          # 导出详细结果到文件
"""

import asyncio
import argparse
import json
import re
import sys
import os
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from loguru import logger
    logger.remove()
    logger.add(sys.stderr, level="CRITICAL")
except Exception:
    pass

import httpx
from config import load_config

# 从 test_data_integrity.py 复用裸 API 调用和时间解析
from test_data_integrity import (
    RAW_FETCHERS,
    SOURCE_NAMES,
    _parse_timestamp,
    RawItem,
    dedup_raw,
)


# ── 配置 ─────────────────────────────────────────────────────

ARCHIVE_DIR = os.path.expanduser("~/github_tradingpro/trading/data/raw/archive")
OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "archive_match_output")

STATUS_COLORS = {"PASS": "\033[92m", "WARN": "\033[93m", "FAIL": "\033[91m", "SKIP": "\033[90m"}
RESET = "\033[0m"


# ── 归档加载 ─────────────────────────────────────────────────

def load_archive(since: datetime) -> Dict[str, List[dict]]:
    """
    加载 archive 目录中 since 之后的 JSONL 文件。
    返回 {source: [item_dict, ...]}，按 source 分组。

    文件名格式: collect_YYYYMMDD_HHMMSS.jsonl
    """
    source_items: Dict[str, List[dict]] = {}

    if not os.path.isdir(ARCHIVE_DIR):
        print(f"  [ERROR] 归档目录不存在: {ARCHIVE_DIR}")
        return source_items

    for fname in os.listdir(ARCHIVE_DIR):
        if not fname.startswith("collect_") or not fname.endswith(".jsonl"):
            continue
        # 从文件名提取时间: collect_20260509_202454.jsonl → 2026-05-09 20:24:54
        m = re.match(r"collect_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})\.jsonl", fname)
        if not m:
            continue
        file_dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                           int(m.group(4)), int(m.group(5)), int(m.group(6)))
        # 只读 since 之后的文件 (留 1 小时余量，因为文件是批量写入的)
        if file_dt < since - timedelta(hours=1):
            continue

        fpath = os.path.join(ARCHIVE_DIR, fname)
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    src = item.get("source", "")
                    if src not in source_items:
                        source_items[src] = []
                    source_items[src].append(item)
        except Exception:
            continue

    return source_items


def compute_archive_cutoffs(archive_all: Dict[str, List[dict]]) -> Dict[str, datetime]:
    """
    计算每个源归档中最新的 publish_time，作为"已采集截止时间"。
    裸 API 中 publish_time 晚于此截止时间的消息尚未被采集，不纳入匹配统计。
    """
    cutoffs: Dict[str, datetime] = {}
    for source, items in archive_all.items():
        latest = None
        for item in items:
            pt = item.get("publish_time", "")
            if not pt:
                continue
            try:
                dt = datetime.strptime(pt, "%Y-%m-%d %H:%M:%S")
            except (ValueError, TypeError):
                continue
            if latest is None or dt > latest:
                latest = dt
        if latest:
            cutoffs[source] = latest
    return cutoffs


def get_global_cutoff(cutoffs: Dict[str, datetime]) -> Optional[datetime]:
    """取所有源中最晚的截止时间，作为全局截止（跨源匹配用）"""
    if not cutoffs:
        return None
    return max(cutoffs.values())


def normalize(text: str) -> str:
    """去空格、去标点、小写，用于模糊匹配"""
    text = re.sub(r'[\s　【】\[\]（）\(\)"\'""'']', '', text)
    return text.strip().lower()


def build_archive_keys(items: List[dict]) -> List[str]:
    """
    为归档条目构建可匹配的 key 列表。
    每条提取 title (去【】后) 和 content (去【标题】前缀后) 的归一化字符串。
    """
    keys = []
    for item in items:
        title = item.get("title", "")
        content = item.get("content", "") or item.get("summary", "")
        # title: 直接归一化
        if title:
            keys.append(normalize(title))
        # content: 去掉开头的 【标题】 前缀
        if content:
            stripped = re.sub(r'^【[^】]*】\s*', '', content)
            keys.append(normalize(stripped))
    return keys


def _substr_match(text_a: str, text_b: str, min_len: int = 6) -> bool:
    """
    子串匹配: 从 text_a 中取不同长度的滑动窗口，检查是否出现在 text_b 中。
    同时做反向检查 (text_b 的窗口在 text_a 中)。
    min_len: 最短匹配子串长度。
    """
    for window_len in [min(min_len, len(text_a)), 10, 15, 20]:
        if window_len < min_len:
            continue
        # 正向: text_a 的各窗口是否在 text_b 中
        if len(text_a) >= window_len:
            for start in range(0, len(text_a) - window_len + 1, max(1, window_len // 2)):
                chunk = text_a[start:start + window_len]
                if chunk in text_b:
                    return True
        # 反向: text_b 的各窗口是否在 text_a 中
        if len(text_b) >= window_len:
            for start in range(0, len(text_b) - window_len + 1, max(1, window_len // 2)):
                chunk = text_b[start:start + window_len]
                if chunk in text_a:
                    return True
    return False


def match_raw_to_archive(raw_items: List[RawItem],
                         archive_keys: List[str]) -> Tuple[int, int, List[dict]]:
    """
    逐条匹配裸 API 数据与归档 key 列表。
    匹配策略:
      1. 前缀匹配: 取标题前 N 字符归一化后做子串检查
      2. 子串匹配: 从标题中间取滑动窗口，检查是否出现在另一标题中
    """
    results = []
    matched = 0
    for raw in raw_items:
        # 构建裸数据的候选文本
        raw_texts = []
        if raw.title:
            raw_texts.append(raw.title)
        if isinstance(raw.raw, dict):
            ct = (raw.raw.get("content", "") or raw.raw.get("newstext", "")
                  or raw.raw.get("digest", "") or raw.raw.get("text", ""))
            if ct:
                # 去掉 【标题】 前缀
                stripped = re.sub(r'^【[^】]*】\s*', '', ct)
                raw_texts.append(stripped)

        found = False
        match_method = ""
        for rt in raw_texts:
            if not rt:
                continue
            rt_norm = normalize(rt)
            if len(rt_norm) < 4:
                continue
            for ak in archive_keys:
                if not ak or len(ak) < 4:
                    continue
                # 策略1: 前缀匹配 (快速路径)
                prefix_hit = False
                for prefix_len in [20, 15, 10, 6]:
                    ak_prefix = ak[:prefix_len]
                    rt_prefix = rt_norm[:prefix_len]
                    if len(ak_prefix) < min(prefix_len, 4) or len(rt_prefix) < min(prefix_len, 4):
                        continue
                    if ak_prefix in rt_norm or rt_prefix in ak:
                        prefix_hit = True
                        break
                if prefix_hit:
                    found = True
                    match_method = "title" if rt == raw.title else "content"
                    break

                # 策略2: 子串匹配 (处理不同标题格式，如 "中铝集团副总经理田永忠出任..." vs "田永忠任...")
                if _substr_match(rt_norm, ak, min_len=8):
                    found = True
                    match_method = "title" if rt == raw.title else "content"
                    break
            if found:
                break

        if found:
            matched += 1
        results.append({
            "id": raw.id,
            "title": raw.title[:80],
            "time": raw.time,
            "found": found,
            "method": match_method,
        })

    return matched, len(raw_items), results


# ── 导出 ─────────────────────────────────────────────────────

def save_results(source_id: str, hours: int, since: datetime,
                 raw_items: List[RawItem], match_results: List[dict],
                 matched: int, total: int, archive_count: int):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(OUTPUT_DIR, f"{ts}_{source_id}.txt")

    name = SOURCE_NAMES.get(source_id, source_id)
    rate = f"{matched/total*100:.1f}%" if total > 0 else "N/A"

    L = []
    L.append(f"{'='*80}")
    L.append(f"  {name} ({source_id})  归档匹配测试")
    L.append(f"  时间窗口: {hours}h (since {since.strftime('%Y-%m-%d %H:%M:%S')})")
    L.append(f"  裸 API 条数: {total}  |  归档条数: {archive_count}")
    L.append(f"  匹配成功: {matched}  |  匹配率: {rate}")
    L.append(f"{'='*80}")

    L.append(f"\n  {'ID':<25} {'时间':<20} {'匹配':<6} {'方式':<8} 标题")
    L.append(f"  {'-'*25} {'-'*20} {'-'*6} {'-'*8} {'-'*30}")

    for r in match_results:
        found_mark = "YES" if r["found"] else "NO"
        L.append(f"  {r['id']:<25} {r['time']:<20} {found_mark:<6} {r['method']:<8} {r['title'][:40]}")

    L.append(f"\n  未匹配条目详情:")
    for r in match_results:
        if not r["found"]:
            L.append(f"    [{r['id']}] {r['time']}  {r['title']}")

    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    print(f"    已导出: {path}")


# ── 主流程 ───────────────────────────────────────────────────

async def test_source_archive(source_id: str, hours: int, since: datetime,
                              all_archive_keys: List[str], all_archive_count: int,
                              source_archive_count: int,
                              global_cutoff: Optional[datetime],
                              save: bool) -> Optional[dict]:
    name = SOURCE_NAMES.get(source_id, source_id)
    fetcher = RAW_FETCHERS.get(source_id)
    if not fetcher:
        return None

    # 1. 裸 API 获取数据
    raw_all, _ = await fetcher()
    # 时间过滤 + 去重
    filtered = [item for item in raw_all
                if item.time_dt is None or item.time_dt > since]
    raw_items = dedup_raw(filtered)
    if not raw_items:
        print(f"  {name} ({source_id}): 裸API 0 条  {STATUS_COLORS['SKIP']}SKIP{RESET}")
        return {"source": source_id, "name": name, "total": 0, "matched": 0,
                "pending": 0, "rate": "N/A", "status": "SKIP"}

    # 2. 分离"已过采集截止时间"和"尚未采集"的消息
    #    global_cutoff = 归档中最新的 publish_time，晚于此时间的消息采集周期还没到
    testable = raw_items
    pending = 0
    if global_cutoff:
        testable_list = []
        for item in raw_items:
            if item.time_dt and item.time_dt > global_cutoff:
                pending += 1
            else:
                testable_list.append(item)
        testable = testable_list

    # 3. 用全源归档索引匹配 (同一条新闻可能被不同源采集)
    matched, total, results = match_raw_to_archive(testable, all_archive_keys)
    rate = matched / total * 100 if total > 0 else 0

    color = STATUS_COLORS["PASS"] if rate >= 90 else (STATUS_COLORS["WARN"] if rate >= 70 else STATUS_COLORS["FAIL"])
    status = "PASS" if rate >= 90 else ("WARN" if rate >= 70 else "FAIL")
    pending_str = f" 待采={pending}" if pending > 0 else ""
    print(f"  {name} ({source_id}): 可测={total} 归档={source_archive_count}/{all_archive_count} "
          f"匹配={matched}/{total}{pending_str} {color}{rate:.1f}%{RESET}")

    if save:
        save_results(source_id, hours, since, testable, results,
                     matched, total, all_archive_count)

    return {"source": source_id, "name": name, "total": total,
            "matched": matched, "pending": pending,
            "rate": f"{rate:.1f}%", "status": status}


async def main():
    parser = argparse.ArgumentParser(description="归档匹配率测试")
    parser.add_argument("--hours", type=int, required=True,
                        help="时间窗口（小时）")
    parser.add_argument("--source", help="只测单个源")
    parser.add_argument("--save", "-s", action="store_true",
                        help="导出详细结果到 tests/archive_match_output/")
    args = parser.parse_args()

    since = datetime.now() - timedelta(hours=args.hours)
    sources = [args.source] if args.source else list(RAW_FETCHERS.keys())

    # 一次性加载全部归档并构建全源索引
    archive_all = load_archive(since)
    all_items = []
    for items in archive_all.values():
        all_items.extend(items)
    all_archive_keys = build_archive_keys(all_items)
    all_archive_count = len(all_items)

    # 计算全局采集截止时间: 归档中最新的 publish_time
    archive_cutoffs = compute_archive_cutoffs(archive_all)
    global_cutoff = get_global_cutoff(archive_cutoffs)
    cutoff_str = global_cutoff.strftime('%Y-%m-%d %H:%M:%S') if global_cutoff else "N/A"

    print(f"  归档加载: {sum(len(v) for v in archive_all.values())} 条 "
          f"(来自 {len(archive_all)} 个源), "
          f"索引 key: {len(all_archive_keys)} 个")
    print(f"  采集截止: {cutoff_str} (晚于此时间的裸API数据标记为待采，不纳入匹配)")

    print(f"\n{'='*60}")
    print(f"  归档匹配率测试  |  时间窗口: {args.hours} 小时")
    print(f"  since: {since.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  归档目录: {ARCHIVE_DIR}")
    print(f"{'='*60}")

    results = []
    for sid in sources:
        source_count = len(archive_all.get(sid, []))
        r = await test_source_archive(sid, args.hours, since,
                                      all_archive_keys, all_archive_count,
                                      source_count, global_cutoff, args.save)
        if r:
            results.append(r)

    # 汇总
    print(f"\n{'='*60}")
    print(f"  汇总")
    print(f"{'='*60}")
    total_api = sum(r["total"] for r in results)
    total_matched = sum(r["matched"] for r in results)
    overall = total_matched / total_api * 100 if total_api > 0 else 0

    for r in results:
        color = STATUS_COLORS.get(r.get("status", "PASS"), "")
        name = r.get("name", r.get("source", "?"))
        pending_str = f" (+{r['pending']}待采)" if r.get("pending", 0) > 0 else ""
        print(f"    {name:<10} {r['matched']:>3}/{r['total']:<3} {color}{r['rate']}{RESET}{pending_str}")

    print(f"    {'─'*30}")
    overall_color = STATUS_COLORS["PASS"] if overall >= 90 else (STATUS_COLORS["WARN"] if overall >= 70 else STATUS_COLORS["FAIL"])
    print(f"    {'总计':<10} {total_matched:>3}/{total_api:<3} {overall_color}{overall:.1f}%{RESET}")
    print()


if __name__ == "__main__":
    asyncio.run(main())
