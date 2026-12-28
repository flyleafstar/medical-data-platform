#!/usr/bin/env bash
# Keep optional Playwright dependencies separate from the pilot.
set -euo pipefail
source "$(dirname "$0")/toolchain-env.sh"
cd "$PILOT_ROOT"
py=ai-ascend-qwen/.venv/bin/python
if ! "$py" -c 'import playwright.sync_api' 2>/dev/null; then
  if ! command -v uv >/dev/null; then
    echo "请先在项目 Python 环境安装 playwright，或安装 uv。" >&2
    exit 1
  fi
  lib="$(uv run --no-project --python "$py" --with playwright==1.66.1 python -c \
    'import pathlib,playwright; print(pathlib.Path(playwright.__file__).parents[1])')"
  export PYTHONPATH="$lib${PYTHONPATH:+:$PYTHONPATH}"
fi
if [ "${1:-}" = "batches" ]; then
  exec "$py" -u scripts/batch_browser.py
fi
if [ "${1:-}" = "continuity" ]; then
  exec "$py" -B -u scripts/continuity_browser.py
fi
if [ "${1:-}" = "loinc" ]; then
  exec "$py" -B -u scripts/loinc_browser.py
fi
if [ "${1:-}" = "records" ]; then
  exec "$py" -u scripts/records_browser.py
fi
if [ "${1:-}" = "api-check" ]; then
  exec "$py" -u scripts/mapping_api_check.py
fi
if [ "${1:-}" = "learning" ]; then
  exec "$py" -B -u scripts/learning_check.py
fi
if [ "${1:-}" = "variables" ]; then
  exec "$py" -B -u scripts/variable_check.py --browser
fi
if [ "${1:-}" = "spaces" ]; then
  exec "$py" -u scripts/project_spaces_browser.py
fi
if [ "${1:-}" = "projects" ]; then
  exec "$py" -u scripts/project_browser.py
fi
exec "$py" -u scripts/oncology_check.py --browser --study "${1:-both}"
