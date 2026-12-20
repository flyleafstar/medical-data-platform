#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="${1:-8080}"

if [ ! -d "$ROOT_DIR/frontend-web/dist" ]; then
  echo "[1/2] 构建前端生产包 (frontend-web)..."
  (cd "$ROOT_DIR/frontend-web" && npm ci && npm run build)
fi

echo "[2/2] 启动医生个人多模态科研数据库全栈服务: http://127.0.0.1:${PORT}"
exec python3 "$ROOT_DIR/backend-python/run_server.py" --host 127.0.0.1 --port "$PORT"
