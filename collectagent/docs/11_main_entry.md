# 模块文档：main.py — 入口程序

## 一句话说明

整个项目的启动入口，通过命令行参数控制采集模式和时间范围。每次采集后自动输出 JSONL 文件和 Markdown 报告。

---

## 用法

```bash
# 全量采集（所有实时源）
python main.py

# 只采集财联社
python main.py --source cls

# 只采集政策组（国务院 + 工信部）
python main.py --group policy

# 采集过去 6 小时的新闻
python main.py --hours 6

# 开启 DEBUG 日志
python main.py --source cls --debug

# 按天数获取（实时源 + 历史源）
python main.py --days 30

# 后台持续运行（按分组配置间隔）
python main.py --daemon

# 固定每 60 分钟采集一次
python main.py --daemon --interval 60

# 历史采集（AKShare）
python main.py --historical --start-date 20260401 --end-date 20260403

# 指定历史源
python main.py --historical --start-date 20260401 --end-date 20260403 \
    --sources cninfo,eastmoney_notice,cctv

# 单源采集（含 AKShare 源）
python main.py --source akshare_cctv --hours 24
```

---

## 参数说明

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `--source` | str | 无 | 采集单个源 |
| `--group` | str | 无 | 采集分组 |
| `--hours` | int | 1 | 采集过去 N 小时 |
| `--debug` | flag | False | DEBUG 级别日志 |
| `--days` | int | 无 | 获取过去 N 天 |
| `--daemon` | flag | False | 守护模式 |
| `--interval` | int | 无 | daemon 间隔（分钟） |
| `--historical` | flag | False | 历史采集模式 |
| `--start-date` | str | 无 | 起始日期 YYYYMMDD |
| `--end-date` | str | 无 | 结束日期 YYYYMMDD |
| `--sources` | str | 无 | 指定历史源，逗号分隔 |

---

## 执行流程

```
python main.py
    │
    ▼
1. setup_logging("INFO" 或 "DEBUG")
    │ 初始化 loguru 日志系统
    │
    ▼
2. Orchestrator()
    │ 创建 MultiSourceCollector（注册14个源）
    │
    ▼
3. orch.warmup_dedup()
    │ 从 JSONL 文件预热去重缓存
    │
    ▼
4. 根据参数选择采集模式
    │
    ├── --daemon     → _run_daemon()         持续运行
    ├── --days N     → _run_days()           多天采集
    ├── --historical → _run_historical()     历史采集
    ├── --source     → _run_source()         单源采集
    ├── --group      → _run_group()          分组采集
    └── (无参数)      → _run_all()           全量采集
    │
    ▼
5. storage.save_jsonl()   ← 每个模式结束后写入 JSONL
6. generate_report()      ← 生成 Markdown 报告
    │
    ▼
7. orch.shutdown()         ← 关闭 HTTP 连接池
```

---

## 六种采集模式

每个模式的统一流程：采集 → print_summary → save_jsonl → generate_report。

### 1. 全量采集（无参数）
```python
result = await orch.run_once(since_hours=args.hours)
```

### 2. 单源采集（--source）
```python
result = await orch.collector.collect_source(source_id=args.source, since=since)
```

### 3. 分组采集（--group）
```python
result = await orch.run_group(args.group, since_hours=args.hours)
```

### 4. 按天数采集（--days）
```python
result = await orch.run_days(days=args.days)
# 实时源：通过 fetch() 获取
# 历史源：超过阈值自动切换 fetch_history()
```

### 5. 守护模式（--daemon）
```python
await orch.run_daemon(interval_minutes=args.interval)
# 按分组独立间隔运行，Ctrl+C 优雅退出
# JSONL 文件由独立的 _jsonl_writer_loop 定时写出（默认每 5 分钟）
# 退出时自动将内存中剩余数据写出
```

守护模式的 JSONL 写入机制：
- **分组模式**（不指定 `--interval`）：各分组按配置的 `interval` 独立运行，JSONL 文件由 `_jsonl_writer_loop` 按 `jsonl_interval`（默认 5 分钟）定时写出
- **固定间隔模式**（指定 `--interval`）：每轮采集结束后写入

### 6. 历史采集（--historical）
```python
result = await orch.run_historical(
    start_date=args.start_date, end_date=args.end_date, sources=sources,
)
```

---

## 代码结构

```python
async def main():
    orch = Orchestrator()
    await orch.warmup_dedup()

    try:
        if args.daemon:       await _run_daemon(orch, args)
        elif args.days:       await _run_days(orch, args)
        elif args.historical: await _run_historical(orch, args)
        elif args.source:     await _run_source(orch, args)
        elif args.group:      await _run_group(orch, args)
        else:                 await _run_all(orch, args)
    finally:
        await orch.shutdown()
```

每个 `_run_xxx()` 函数末尾统一执行：
```python
jsonl_path = orch.collector.storage.save_jsonl()  # 同步方法
items = orch.collector.storage.get_all_items()     # 同步方法
if items:
    generate_report(items, mode=...)
```
