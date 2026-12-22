#!/usr/bin/env bash
# 所有操作绑定到这些脚本所在的项目；从 frontend-web 调用也保存整个项目。
set -euo pipefail
trap 'printf "操作未完成，请检查上方提示后重试。\n" >&2' ERR

if ! command -v git >/dev/null 2>&1; then
  echo "未检测到 Git。请先安装 Git；Windows 请在 Git Bash 中运行。" >&2
  exit 1
fi
project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
if ! repo_root="$(git -C "$project_root" rev-parse --show-toplevel 2>/dev/null)" ||
   [[ "$(cd "$repo_root" && pwd -P)" != "$project_root" ]]; then
  echo "这个项目还不是独立的 Git 仓库。请进入项目根目录后运行 git init。" >&2
  echo "已停止，避免误操作上一级目录里的其他项目。" >&2
  exit 1
fi
cd "$project_root"

cancel_eof() {
  echo "未收到完整输入，已取消操作。"
  exit 0
}

require_branch() {
  if ! git symbolic-ref --quiet HEAD >/dev/null; then
    echo "当前没有位于工作分支上。请先运行分支命令创建实验分支。" >&2
    exit 1
  fi
}

require_no_conflicts() {
  if [[ -n "$(git diff --name-only --diff-filter=U)" ]]; then
    echo "项目中仍有文件冲突，请先完成冲突处理，再运行这个命令。" >&2
    exit 1
  fi
}
