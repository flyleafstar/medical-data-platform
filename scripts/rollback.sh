#!/usr/bin/env bash
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/git-common.sh"
require_branch
if [[ $# -gt 1 ]]; then
  echo "一次只接受一个回滚目标，默认回到上一个存档 HEAD~1。" >&2
  exit 1
fi
target="${1:-HEAD~1}"
if ! current_sha="$(git rev-parse --verify HEAD 2>/dev/null)" ||
   ! target_sha="$(git rev-parse --verify --end-of-options "${target}^{commit}" 2>/dev/null)"; then
  echo "找不到回滚目标，没有修改任何文件。默认回滚至少需要两次存档。" >&2
  if [[ "$(git rev-parse --is-shallow-repository)" == "true" ]]; then
    echo "当前只下载了部分历史。需要先补齐历史：git fetch --unshallow origin" >&2
    echo "补齐后再核对目标并运行回滚命令。" >&2
  fi
  exit 1
fi
printf '将回滚到 %s（%s）。请先暂停 AI 和其他正在改文件的程序。\n' "$target" "$target_sha"
echo "危险操作：将执行 git reset --hard，丢弃已跟踪文件中所有未提交改动（包括已暂存改动）。"
echo "默认 HEAD~1 还会撤销最近一次提交，回到它之前的存档；不是只撤销本轮未保存修改。"
echo "未跟踪文件通常保留，但挡住目标文件的未跟踪文件或目录也可能被删除。"
echo "远端备份不会跟着回滚。请确认目标存档确实稳定。"
git status --short
if ! read -r -p "第一次确认：输入 YES 继续，其他输入取消: " confirm1; then
  cancel_eof
fi
if [[ "$confirm1" != "YES" ]]; then
  echo "已取消回滚，没有修改文件。"
  exit 0
fi
if ! read -r -p "第二次确认：确认愿意丢弃改动，输入 ROLLBACK 执行: " confirm2; then
  cancel_eof
fi
if [[ "$confirm2" != "ROLLBACK" ]]; then
  echo "已取消回滚，没有修改文件。"
  exit 0
fi
if [[ "$(git rev-parse HEAD)" != "$current_sha" ]]; then
  echo "确认期间存档位置发生了变化，已停止。请重新检查后再操作。" >&2
  exit 1
fi
# 将默认 HEAD~1 固定为刚才展示的提交，避免确认期间目标悄悄改变。
if ! git reset --hard "$target_sha"; then
  echo "回滚未完成，请检查上方提示和当前文件状态。" >&2
  exit 1
fi
echo "回滚完成，当前存档："
git --no-pager log -1 --oneline
