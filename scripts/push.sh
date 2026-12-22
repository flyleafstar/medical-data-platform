#!/usr/bin/env bash
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/git-common.sh"
if ! git remote get-url origin >/dev/null 2>&1; then
  echo "还没有配置 origin，尚未执行远端备份。"
  echo "1) 打开 https://github.com/new 创建空仓库，不勾选 README、.gitignore 或许可证。"
  echo "2) 复制新仓库地址，在项目根目录运行（替换下面的用户名和仓库名）："
  echo '   git remote add origin https://github.com/你的用户名/你的仓库名.git'
  echo "3) 再运行 make backup；在 frontend-web 中可运行 npm run backup。"
  echo "Windows 请使用 Git Bash；也可用 GitHub Desktop 发布仓库。"
  exit 0
fi
require_branch
if ! git rev-parse --verify HEAD >/dev/null 2>&1; then
  echo "还没有任何存档，请先运行 make save，再运行 make backup。" >&2
  exit 1
fi
branch_name="$(git symbolic-ref --quiet --short HEAD)"
printf '正在备份当前分支：%s → origin/%s\n' "$branch_name" "$branch_name"
if ! git push -u origin "HEAD:refs/heads/$branch_name"; then
  echo "备份未完成。请检查网络、GitHub 登录权限与 origin 地址。" >&2
  echo "若远端已有更新，或回滚后提示无法推送，请保留文件并请熟悉 Git 的人协助。" >&2
  echo "本脚本不会强制覆盖远端。" >&2
  exit 1
fi
echo "备份完成。只有当前分支已存档的改动被推送；未提交改动和数据库不在其中。"
