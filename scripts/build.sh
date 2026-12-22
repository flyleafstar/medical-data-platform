#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/toolchain-env.sh"
cd "$PILOT_ROOT"
if [ -f .runtime/server.pid ]; then
  PILOT_BUILD_PID="$(cat .runtime/server.pid)"
  case "$PILOT_BUILD_PID" in
    ''|*[!0-9]*) ;;
    *)
      if kill -0 "$PILOT_BUILD_PID" 2>/dev/null; then
        PILOT_BUILD_COMMAND="$(ps -p "$PILOT_BUILD_PID" -o args= 2>/dev/null || true)"
        case "$PILOT_BUILD_COMMAND" in
          *"$PILOT_ROOT/backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar"*)
            echo '服务正在使用当前程序包。请先 make stop，再 make build，完成后 make start。'
            exit 1
            ;;
        esac
      fi
      ;;
  esac
fi
command -v mvn >/dev/null || { echo '请先执行 bash scripts/setup-dev.sh。'; exit 1; }
npm --prefix frontend-web run build
mvn -B -f backend-java/pom.xml clean package
echo '已构建并执行 Java 测试。可用 bash scripts/start.sh 启动。'
