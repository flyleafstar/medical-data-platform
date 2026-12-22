#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PILOT_PORT=8087
export PILOT_FOREGROUND=0
base="http://127.0.0.1:$PILOT_PORT"

ready() {
  curl --noproxy '*' --silent --fail --max-time 3 "$base/api/pilot/v1/setup/status" |
    grep -Eq '"setupRequired"[[:space:]]*:[[:space:]]*(true|false)'
}

if ! ready; then
  echo '正在启动医疗数据平台，请稍候…'
  if [[ -f backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar ]]; then
    bash scripts/start.sh
  else
    bash start_local.sh "$PILOT_PORT"
  fi
fi
for attempt in {1..30}; do
  if ready && curl --noproxy '*' --silent --fail --max-time 3 "$base/research/" >/dev/null; then
    echo "科研库已就绪，访问 $base/research/"
    open "$base/research/"
    exit 0
  fi
  sleep 1
done
echo '科研库未就绪，请检查 .runtime/server.log 和 8087 端口。' >&2
exit 1
