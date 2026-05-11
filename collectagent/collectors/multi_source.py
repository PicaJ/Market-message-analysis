"""
多源新闻聚合采集器

整合所有采集源，按分组差异化调度。
所有源均直连平台 API，无需 akshare。
"""

import logging
from typing import Dict, List, Type

from config import load_config

from .collector import BaseNewsCollector
from .sources.base import BaseSource
from .sources.cls import CLSSource
from .sources.eastmoney import EastMoneySource
from .sources.xueqiu import XueqiuSource
from .sources.wallstreetcn import WallstreetcnSource
from .sources.jin10 import Jin10Source
from .sources.thepaper import ThePaperSource
from .sources.gov import GovSource
from .sources.miit import MIITSource
from .sources.sina import SinaSource
from .sources.thx import ThxSource
from .sources.cninfo import CninfoSource
from .sources.notice_report import NoticeReportSource
from .sources.cctv_news import CCTVNewsSource
from .sources.akshare_cctv import AkshareCCTVSource

logger = logging.getLogger(__name__)


def _load_groups_from_config() -> tuple:
    """从 settings.yaml 读取分组配置，返回 (SOURCE_GROUPS, GROUP_INTERVALS, GROUP_SINCE_HOURS, GROUP_LIMITS)"""
    config = load_config()
    groups_cfg = config.get("groups", {})

    # 硬编码默认值（配置缺失时兜底）
    default_groups = {
        "finance_flash": {
            "sources": ["cls", "wallstreetcn", "jin10", "eastmoney", "sina", "thx"],
            "interval": 3,
            "since_hours": 1,
            "limit": 100,
        },
        "finance_discuss": {
            "sources": ["xueqiu"],
            "interval": 10,
            "since_hours": 2,
            "limit": 50,
        },
        "policy": {
            "sources": ["gov", "miit"],
            "interval": 30,
            "since_hours": 48,
            "limit": 50,
        },
        "tech_general": {
            "sources": ["thepaper"],
            "interval": 30,
            "since_hours": 2,
            "limit": 50,
        },
        "cctv_daily": {
            "sources": ["akshare_cctv"],
            "interval": 60,
            "since_hours": 24,
            "limit": 50,
        },
    }

    source_groups = {}
    intervals = {}
    since_hours = {}
    limits = {}

    for group_name, group_cfg in groups_cfg.items():
        source_groups[group_name] = group_cfg.get("sources", default_groups.get(group_name, {}).get("sources", []))
        intervals[group_name] = group_cfg.get("interval", default_groups.get(group_name, {}).get("interval", 30))
        since_hours[group_name] = group_cfg.get("since_hours", default_groups.get(group_name, {}).get("since_hours", 2))
        limits[group_name] = group_cfg.get("limit", default_groups.get(group_name, {}).get("limit", 100))

    # 确保历史源组始终存在
    source_groups.setdefault("historical", ["cninfo", "eastmoney_notice", "cctv", "akshare_cctv"])

    return source_groups, intervals, since_hours, limits


class MultiSourceCollector(BaseNewsCollector):
    SOURCE_CLASSES: Dict[str, Type[BaseSource]] = {
        # 实时快讯源
        "cls": CLSSource,
        "eastmoney": EastMoneySource,
        "xueqiu": XueqiuSource,
        "wallstreetcn": WallstreetcnSource,
        "jin10": Jin10Source,
        "thepaper": ThePaperSource,
        "gov": GovSource,
        "miit": MIITSource,
        "sina": SinaSource,
        "thx": ThxSource,
        # 直连 API 历史源 (无需 akshare)
        "cninfo": CninfoSource,
        "eastmoney_notice": NoticeReportSource,
        "cctv": CCTVNewsSource,
        # AKShare 历史源
        "akshare_cctv": AkshareCCTVSource,
    }

    # 从配置文件动态加载
    _src_groups, _intervals, _since_hours, _limits = _load_groups_from_config()

    SOURCE_GROUPS: Dict[str, List[str]] = _src_groups
    GROUP_INTERVALS: Dict[str, int] = _intervals
    GROUP_SINCE_HOURS: Dict[str, int] = _since_hours
    GROUP_LIMITS: Dict[str, int] = _limits
