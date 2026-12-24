#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/toolchain-env.sh"
cd "$PILOT_ROOT"
umask 077
mkdir -p .runtime
PILOT_JAR="$PILOT_ROOT/backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar"
if [ -f .runtime/server.pid ]; then
  previous_pid="$(cat .runtime/server.pid)"
  # A reboot can leave a stale PID that now belongs to another program.
  if [[ "$previous_pid" =~ ^[1-9][0-9]*$ ]] && kill -0 "$previous_pid" 2>/dev/null; then
    previous_command="$(ps -p "$previous_pid" -o args= 2>/dev/null || true)"
    if [[ "$previous_command" == *" -jar $PILOT_JAR "* ]]; then
      echo '本项目服务已经在运行。使用 bash scripts/stop.sh 停止。'; exit 0
    fi
  fi
fi
[ -f "$PILOT_JAR" ] || { echo '尚未构建，请先执行 bash scripts/build.sh。'; exit 1; }
PILOT_PORT="${PILOT_PORT:-8087}"
export PILOT_DATA_DIR="${PILOT_DATA_DIR:-$PILOT_ROOT/.data}"
export PILOT_RESEARCH_ENABLED=true
if [ -f "$PILOT_ROOT/.runtime/governance-model/local.json" ]; then
  export PILOT_MAPPING_CONFIG="${PILOT_MAPPING_CONFIG-$PILOT_ROOT/.runtime/governance-model/local.json}"
fi
export PILOT_PYTHON="${PILOT_PYTHON:-$PILOT_ROOT/ai-ascend-qwen/.venv/bin/python}"
PILOT_PYTHON="$(command -v "$PILOT_PYTHON" || true)"
[ -x "$PILOT_PYTHON" ] || { echo '科研库需要项目 Python 环境，请先执行 make setup。'; exit 1; }
"$PILOT_PYTHON" -c 'import cryptography, hashlib, pydicom, tifffile, openslide, PIL, openpyxl, xlrd, pypdf, pypdfium2, rapidocr_onnxruntime, defusedxml, jpeg_ls, pylibjpeg, openjpeg; hashlib.new("sm3")' >/dev/null 2>&1 || {
  echo '科研库需要图像和文档依赖以及支持 SM3 的 Python。请先执行 make setup，并核对 PILOT_PYTHON。'
  exit 1
}
"$PILOT_PYTHON" - "$PILOT_PORT" <<'PY'
import socket, sys
try:
    port=int(sys.argv[1])
    if not 1024 <= port <= 65535: raise ValueError('端口需为 1024–65535')
    with socket.socket() as s:
        # Match Tomcat's restart behavior while closed connections are in TIME_WAIT.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(('127.0.0.1', port))
        s.listen(1)
except (OSError,ValueError) as e:
    print(f'无法使用该端口：{e}。可指定 PILOT_PORT=其他端口。',file=sys.stderr); sys.exit(1)
PY
if [ "${PILOT_FOREGROUND:-0}" = "1" ]; then
  echo "$$" > .runtime/server.pid
  echo "$PILOT_PORT" > .runtime/server.port
  echo "正在前台启动：http://127.0.0.1:$PILOT_PORT"
  echo '首次打开请创建管理员账号；启动日志见 .runtime/server.log。'
  echo '可在另一个终端执行 make stop，或按 Ctrl+C 停止。'
  exec java -jar "$PILOT_JAR" --server.address=127.0.0.1 --server.port="$PILOT_PORT" > .runtime/server.log 2>&1
fi
# A terminal or desktop command runner may end the launching process group when it exits.
PILOT_PID="$("$PILOT_PYTHON" - "$PILOT_JAR" "$PILOT_PORT" <<'PY'
import subprocess, sys
with open(".runtime/server.log", "wb") as log:
    print(subprocess.Popen(["java", "-jar", sys.argv[1], "--server.address=127.0.0.1", "--server.port="+sys.argv[2]],
          stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True).pid)
PY
)"
echo "$PILOT_PID" > .runtime/server.pid
echo "$PILOT_PORT" > .runtime/server.port
for attempt in $(seq 1 60); do
  if ! kill -0 "$PILOT_PID" 2>/dev/null; then
    echo '启动未成功，请查看 .runtime/server.log。'; rm -f .runtime/server.pid; exit 1
  fi
  if curl --noproxy '*' --max-time 3 --fail --silent "http://127.0.0.1:$PILOT_PORT/api/pilot/v1/setup/status" >/dev/null; then
    echo "已启动：http://127.0.0.1:$PILOT_PORT"
    echo '首次打开请创建管理员账号；没有默认密码。'
    echo '仅监听本机；数据保存在 PILOT_DATA_DIR 指定目录（默认 .data）。'
    exit 0
  fi
  sleep 1
done
echo '服务尚未就绪，请查看 .runtime/server.log。'; exit 1
