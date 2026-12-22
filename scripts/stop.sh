#!/usr/bin/env bash
set -euo pipefail
PILOT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PILOT_ROOT"
if [ ! -f .runtime/server.pid ]; then echo '没有本脚本启动的服务。'; exit 0; fi
PILOT_PID="$(cat .runtime/server.pid)"
case "$PILOT_PID" in ''|*[!0-9]*) echo '服务记录无效，请检查 .runtime/server.pid。'; exit 1;; esac
if ! kill -0 "$PILOT_PID" 2>/dev/null; then rm -f .runtime/server.pid; echo '服务已停止。'; exit 0; fi
PILOT_COMMAND="$(ps -p "$PILOT_PID" -o args=)"
case "$PILOT_COMMAND" in *"$PILOT_ROOT/backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar"*) ;; *) echo '记录中的进程不是本项目服务，未停止它。'; exit 1;; esac
kill "$PILOT_PID"
for attempt in $(seq 1 30); do
  if ! kill -0 "$PILOT_PID" 2>/dev/null; then rm -f .runtime/server.pid; echo '服务已安全停止。'; exit 0; fi
  sleep 1
done
echo '服务仍在退出中，请查看日志；没有强制终止，以免中断写入。'; exit 1
