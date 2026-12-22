#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/toolchain-env.sh"
cd "$PILOT_ROOT"
PILOT_PYTHON="$PILOT_ROOT/ai-ascend-qwen/.venv/bin/python"
[ -x "$PILOT_PYTHON" ] || { echo '请先执行 bash scripts/setup-dev.sh。'; exit 1; }
"$PILOT_PYTHON" scripts/test_git_safety.py
"$PILOT_PYTHON" -m unittest discover -s tests -p 'test_*.py' -v
"$PILOT_PYTHON" -m unittest discover -s ai-ascend-qwen/tests -v
"$PILOT_PYTHON" -m unittest discover -s backend-python/tests -v
"$PILOT_PYTHON" sql/validate_ddl.py
npm --prefix frontend-web run generate:api
npm --prefix frontend-web test
bash scripts/build.sh
"$PILOT_PYTHON" scripts/smoke-test.py
echo '所有本地检查完成；结果不代表院内数据库、真实模型或医疗数据已验收。'
