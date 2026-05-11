# 模块文档：collectors/multi_source.py — 多源聚合

## 一句话说明

`MultiSourceCollector` 注册所有采集源，定义分组策略和采集频率。继承 `BaseNewsCollector`，所有分组参数从 `config/settings.yaml` 动态加载。

---

## SOURCE_CLASSES — 已注册源（14 个）

```python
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
    # 直连 API 历史源
    "cninfo": CninfoSource,
    "eastmoney_notice": NoticeReportSource,
    "cctv": CCTVNewsSource,
    # AKShare 历史源
    "akshare_cctv": AkshareCCTVSource,
}
```

---

## 配置驱动加载

所有分组参数（源列表、间隔、回溯时间、limit）通过 `_load_groups_from_config()` 从 `settings.yaml` 动态加载：

```python
def _load_groups_from_config() -> Tuple[Dict, Dict, Dict, Dict]:
    """从 settings.yaml 加载分组配置，返回:
    (SOURCE_GROUPS, GROUP_INTERVALS, GROUP_SINCE_HOURS, GROUP_LIMITS)
    """
    config = load_config()
    groups_cfg = config.get("groups", {})

    SOURCE_GROUPS = {}
    GROUP_INTERVALS = {}
    GROUP_SINCE_HOURS = {}
    GROUP_LIMITS = {}

    for group_name, group_cfg in groups_cfg.items():
        SOURCE_GROUPS[group_name] = group_cfg.get("sources", [])
        GROUP_INTERVALS[group_name] = group_cfg.get("interval", 10)
        GROUP_SINCE_HOURS[group_name] = group_cfg.get("since_hours", 1)
        GROUP_LIMITS[group_name] = group_cfg.get("limit", 100)

    return SOURCE_GROUPS, GROUP_INTERVALS, GROUP_SINCE_HOURS, GROUP_LIMITS
```

如果 `settings.yaml` 中缺少某个分组或参数，使用代码中的默认值作为回退。

---

## SOURCE_GROUPS — 采集分组

| 分组 | 源 | 说明 |
|------|---|------|
| `finance_flash` | cls, wallstreetcn, jin10, eastmoney, sina, thx | 财经快讯 |
| `finance_discuss` | xueqiu | 社区讨论 |
| `policy` | gov, miit | 政策 |
| `tech_general` | thepaper | 综合新闻 |
| `cctv_daily` | akshare_cctv | 新闻联播 |
| `historical` | cninfo, eastmoney_notice, cctv, akshare_cctv | 历史采集 |

---

## GROUP_INTERVALS — 采集频率

| 分组 | 频率（分钟） | 配置路径 |
|------|------------|----------|
| `finance_flash` | 3 | `groups.finance_flash.interval` |
| `finance_discuss` | 10 | `groups.finance_discuss.interval` |
| `policy` | 30 | `groups.policy.interval` |
| `tech_general` | 30 | `groups.tech_general.interval` |
| `cctv_daily` | 60 | `groups.cctv_daily.interval` |

---

## GROUP_SINCE_HOURS — 回溯时间窗口

| 分组 | 回溯小时 | 配置路径 |
|------|---------|----------|
| `finance_flash` | 1 | `groups.finance_flash.since_hours` |
| `finance_discuss` | 2 | `groups.finance_discuss.since_hours` |
| `policy` | 48 | `groups.policy.since_hours` |
| `tech_general` | 2 | `groups.tech_general.since_hours` |
| `cctv_daily` | 24 | `groups.cctv_daily.since_hours` |

---

## GROUP_LIMITS — 每源最大抓取条数

| 分组 | limit | 配置路径 |
|------|-------|----------|
| `finance_flash` | 5000 | `groups.finance_flash.limit` |
| `finance_discuss` | 1000 | `groups.finance_discuss.limit` |
| `policy` | 500 | `groups.policy.limit` |
| `tech_general` | 500 | `groups.tech_general.limit` |
| `cctv_daily` | 200 | `groups.cctv_daily.limit` |

`limit` 应设为远大于 API 实际返回量，作为冗余上限防止截断。框架层在 `collect_source()` 中检测：如果返回量达到 limit，打印 WARNING 日志。

---

## 配置示例

```yaml
groups:
  finance_flash:
    sources: ["cls", "wallstreetcn", "jin10", "eastmoney", "sina", "thx"]
    interval: 3
    since_hours: 1
    limit: 5000

  policy:
    sources: ["gov", "miit"]
    interval: 30
    since_hours: 48
    limit: 500
```

修改 `settings.yaml` 后重启即生效，无需改代码。
