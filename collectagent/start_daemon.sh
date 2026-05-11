#!/bin/bash
# TradingAgents 采集器后台启动脚本
#
# 用法:
#   ./start_daemon.sh              # 启动守护进程
#   ./start_daemon.sh --debug      # 调试模式

PROJECT_DIR="/home/lfx/github_tradingpro/trading/collectagent"
LOG_DIR="$PROJECT_DIR/logs"
PID_FILE="$PROJECT_DIR/collectagent.pid"
PYTHON="/home/lfx/github_tradingpro/venv/bin/python"

DAEMON_ARGS="--daemon"

for arg in "$@"; do
    case $arg in
        --debug)
            DAEMON_ARGS="$DAEMON_ARGS --debug"
            ;;
        *)
            echo "未知参数: $arg"
            echo "用法: $0 [--debug]"
            exit 1
            ;;
    esac
done

mkdir -p "$LOG_DIR"

if [ -f "$PID_FILE" ]; then
    PID=$(cat "$PID_FILE")
    if ps -p "$PID" > /dev/null 2>&1; then
        echo "采集器已在运行 (PID: $PID)"
        echo "如需重启，请先运行: ./stop_daemon.sh"
        exit 1
    fi
    rm -f "$PID_FILE"
fi

echo "启动 TradingAgents 采集器..."
echo "  参数: $DAEMON_ARGS"

nohup $PYTHON "$PROJECT_DIR/main.py" $DAEMON_ARGS >> "$LOG_DIR/daemon.out" 2>&1 &

echo $! > "$PID_FILE"

echo "采集器已启动 (PID: $!)"
echo "  日志: $LOG_DIR/daemon.out"
echo "  停止: ./stop_daemon.sh"
echo "  状态: tail -f $LOG_DIR/daemon.out"
