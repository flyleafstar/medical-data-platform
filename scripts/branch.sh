#!/usr/bin/env bash
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/git-common.sh"
require_no_conflicts
if [[ $# -gt 1 ]]; then
  echo "一次只输入一个分支名，例如 feature/new-page。" >&2
  exit 1
fi
if ! git rev-parse --verify HEAD >/dev/null 2>&1; then
  echo "项目还没有存档。请先运行 make save，再开实验分支。" >&2
  exit 1
fi
branch_name="${1:-}"
if [[ $# -eq 0 ]]; then
  if ! read -r -p "给实验起个名字（例如 feature/new-page，回车自动生成）: " branch_name; then
    cancel_eof
  fi
fi
if [[ -z "${branch_name//[[:space:]]/}" ]]; then
  branch_name="feature/$(date '+%Y%m%d-%H%M%S')"
fi
if [[ "$branch_name" == -* || "$branch_name" == "HEAD" ]] ||
   ! git check-ref-format "refs/heads/$branch_name" >/dev/null 2>&1; then
  echo "名称无效。请用 feature/new-page 这样的名字，不含空格，不以 - 开头。" >&2
  exit 1
fi
if git show-ref --verify --quiet "refs/heads/$branch_name"; then
  printf '分支 %s 已存在，请换一个名字；当前分支未切换。\n' "$branch_name" >&2
  exit 1
fi
if ! git checkout -b "$branch_name"; then
  echo "实验分支创建失败，请检查上方提示后重试。" >&2
  exit 1
fi
printf '已进入实验分支：%s\n' "$branch_name"
echo "未存档改动也会跟随到新分支。实验完成后先存档，再按指南合并。"
