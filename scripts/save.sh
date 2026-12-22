#!/usr/bin/env bash
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/git-common.sh"
require_branch
require_no_conflicts

echo "当前改动预览（整个项目）："
git status --short
if [[ -z "$(git status --porcelain)" ]]; then
  echo "无改动无需提交"
  exit 0
fi

message="${*:-}"
if [[ -z "${message//[[:space:]]/}" ]]; then
  if ! read -r -p "这次改了什么？（回车使用时间说明）: " message; then
    cancel_eof
  fi
fi
if [[ -z "${message//[[:space:]]/}" ]]; then
  message="save: $(date '+%Y-%m-%d %H:%M:%S')"
fi
echo "正在存档。请确保真实患者数据、密码和密钥已排除在 Git 之外。"
if ! git add .; then
  echo "无法准备存档。请检查文件权限和上方 Git 提示；改动仍保留。" >&2
  exit 1
fi
if git diff --cached --quiet; then
  echo "无改动无需提交"
  exit 0
fi
if ! git commit -m "$message"; then
  echo "存档未完成，改动仍保留。首次使用可先设置身份：" >&2
  echo 'git config user.name "你的名字"' >&2
  echo 'git config user.email "你的邮箱"' >&2
  echo "设置后重新运行存档命令；其他问题请看上方提示。" >&2
  exit 1
fi
echo "存档完成："
git --no-pager log -1 --oneline
