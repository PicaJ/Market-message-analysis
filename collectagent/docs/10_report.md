# 模块文档：utils/report.py — 报告生成器

## 一句话说明

将 storage 中的原始数据按源分组输出到控制台和 Markdown 文件。支持按 7 天分片生成多文件报告。

---

## 输出位置

```
reports/
├── report_2026-05-07_213944.md          # 单次采集
└── report_2026_0501_0507.md             # 分片报告（多天模式）
```

---

## generate_report()

```python
def generate_report(
    items: List[Dict],
    mode: str = "all",
    days: Optional[int] = None,
) -> str:
```

| 参数 | 类型 | 说明 |
|------|------|------|
| `items` | List[Dict] | `storage.get_all_items()` 返回的数据 |
| `mode` | str | 采集模式（"all" / 分组名 / 源名 / "days" / "historical"） |
| `days` | int | 跨天数。> 0 时按 7 天分片 |

**返回值**：文件路径（str），多文件时逗号分隔。无数据时返回空字符串。

---

## 报告格式

```markdown
# 采集报告 | 2026-05-07 21:39:44

- 模式: **all**
- 总条数: **342**
- 源数量: **10**

## 消息源简报

| 消息源 | 条数 | 占比 |
|--------|------|------|
| cls    | 120  | 35.1% |
| jin10  | 95   | 27.8% |

---

## cls (120 条)

### 1. 美联储宣布加息25个基点
- 时间: 2026-05-07 21:37:54
- 分类: finance_flash
- 关联股票: 600000.SH
- 标签: 电报,重要
- 链接: https://www.cls.cn/detail/1234567

美联储宣布将联邦基金利率目标区间上调25个基点...

---
```

---

## 分片报告

当 `days > 0` 时，按 7 天（`CHUNK_DAYS`）分片：

```python
# 例如 --days 30：
# report_2026_0407_0413.md    (第 1-7 天)
# report_2026_0414_0420.md    (第 8-14 天)
# report_2026_0421_0427.md    (第 15-21 天)
# report_2026_0428_0507.md    (第 22-30 天)
```

每片独立生成，按 `publish_time` 分桶。无 `publish_time` 的条目归入最后一片。

---

## 调用方式

在 main.py 中，每个采集模式结束后调用：

```python
from utils.report import generate_report

items = orch.collector.storage.get_all_items()  # 同步方法
if items:
    generate_report(items, mode="all")
```
