#!/bin/bash
# TradingAgents 采集器停止脚本

PROJECT_DIR="/home/lfx/github_tradingpro/trading/collectagent"
PID_FILE="$PROJECT_DIR/collectagent.pid"

if [ ! -f "$PID_FILE" ]; then
    echo "采集器未在运行 (无 PID 文件)"
    exit 0
fi

PID=$(cat "$PID_FILE")

if ! ps -p "$PID" > /dev/null 2>&1; then
    echo "采集器进程不存在 (PID: $PID)，清理 PID 文件"
    rm -f "$PID_FILE"
    exit 0
fi

echo "停止采集器 (PID: $PID)..."
kill "$PID"

# 等待进程退出 (最多 10 秒)
for i in $(seq 1 10); do
    if ! ps -p "$PID" > /dev/null 2>&1; then
        echo "采集器已停止"
        rm -f "$PID_FILE"
        exit 0
    fi
    sleep 1
done

# 超时后强制终止
echo "正常停止超时，强制终止..."
kill -9 "$PID" 2>/dev/null
rm -f "$PID_FILE"
echo "采集器已强制停止"
