# Vibe Coding 安全带：只记住“存档”和“备份”

把 Git 当成项目的相册：`save` 拍一张本地快照，`backup` 把已经拍好的快照放到 GitHub。

**每天最常用的只有两条命令：**

```bash
make save
make backup
```

本项目根目录没有 `package.json`，所以根目录使用 `make`。如果你在 `frontend-web` 目录工作，也可以用 `npm run save` 和 `npm run backup`。无论在哪个子目录调用，这些脚本都操作本项目的整个代码仓库。

## 四个按钮

| 想做什么 | 项目根目录（macOS / Linux） | `frontend-web` 目录（含 Windows Git Bash） |
| --- | --- | --- |
| AI 改完一轮，保存进度 | `make save` | `npm run save` |
| 大改前开一个实验分支 | `make branch` | `npm run branch` |
| 撤销最近一次存档，并丢弃未提交改动 | `make rollback` | `npm run rollback` |
| 每天结束，推送当前分支的存档 | `make backup` | `npm run backup` |

没有安装 `make` 时，macOS、Linux、Windows Git Bash 都可以在项目根目录用：

```bash
bash scripts/save.sh
bash scripts/branch.sh
bash scripts/rollback.sh
bash scripts/push.sh
```

Windows 请用 **Git Bash** 打开项目目录；这些 Bash 命令不要直接复制到普通 CMD。喜欢图形界面也可以用 GitHub Desktop 完成 Commit、创建分支和 Push。

## 开始前，只设置一次

如果项目已经从 GitHub 下载，通常已有仓库和 `origin`。在根目录运行 `git remote -v` 查看；已绑定就直接进入日常工作，不必重新创建。

对于一个全新、还没有 Git 的项目，先进入项目根目录，再执行以下步骤。macOS / Linux 终端和 Windows Git Bash 中的 Git 命令相同。

```bash
git init
git config user.name "你的名字"
git config user.email "你的邮箱"
```

打开 [GitHub 新建仓库页面](https://github.com/new)，创建一个空仓库，不勾选 README、`.gitignore` 或许可证。复制自己的仓库地址，替换下面的示例：

```bash
git remote add origin https://github.com/你的用户名/你的仓库名.git
bash scripts/save.sh "第一次存档"
git branch -M main
git push -u origin main
```

GitHub 如果要求登录，按 Git 的登录窗口操作，也可使用 GitHub Desktop 登录并发布仓库。不要把登录凭证写进代码或文档。

如果提示 `origin` 已存在，先用 `git remote -v` 检查已有地址，不要重复添加。

## 每次让 AI 改完一轮

先运行项目检查，确认效果符合预期，再存档：

```bash
make save
```

按提示写一句话，例如“修好上传进度”。直接回车会使用时间说明。没有改动时会显示 **“无改动无需提交”**，不会创建空快照。

在前端目录中也可以直接写说明：

```bash
npm run save -- "修好上传进度"
```

脚本先展示文件变化，再执行 `git add .` 和提交。因此，存档前要确认 `.gitignore` 已排除真实患者数据、密码、密钥、本地数据库、上传文件和备份包。Git 存档保存的是代码；数据库和上传数据需要使用项目的数据备份流程。

## 大改前，开一个实验分支

先存档，再开分支：

```bash
make save
make branch
```

输入一个名字，例如 `feature/new-import`。直接回车会生成 `feature/年月日-时分秒`。随后你就在实验分支上，可以继续让 AI 改代码、检查、存档。

实验通过检查后，把实验结果合到主分支：

```bash
make save
git checkout main
git merge feature/new-import
make backup
```

把示例分支名换成你创建的名称。如果出现文件冲突，先停下来，请 Codex 协助处理并重新验证，再继续存档。若主分支不叫 `main`，请使用实际名称。

Windows Git Bash 没有 `make` 时，把上述 `make save/branch/backup` 分别换成 `bash scripts/save.sh`、`bash scripts/branch.sh`、`bash scripts/push.sh`。

## 翻车时：先看清你要回到哪张快照

**默认回滚会撤销最近一次提交，并丢弃所有已跟踪文件的未提交改动。** 它等价于 `git reset --hard HEAD~1`，至少需要两次存档。之前的存档也不一定稳定，请自己核对。

例如：`A（正常）→ B（改坏并已存档）`，默认回滚会从 B 回到 A。

```bash
make rollback
```

脚本会展示目标，并要求两次确认：先输入 `YES`，再输入 `ROLLBACK`。其他输入或输入中断都会取消。确认前请暂停 AI 和其他修改文件的程序。

如果是 `A（正常，最近一次存档）→ 本轮尚未存档的坏改动`，你要保留 A，**不要用默认的上一个存档**，而是明确回到当前存档：

```bash
# 项目根目录，macOS / Linux / Windows Git Bash 相同
bash scripts/rollback.sh HEAD

# 或在 frontend-web 目录
npm run rollback -- HEAD
```

这也需要两次确认。未跟踪的新文件通常保留，但挡住目标文件的未跟踪文件或目录也可能被删除。脚本不会帮你清空所有新增文件。

只有一次存档、目标不存在，或浅下载缺少上一个提交时，脚本会拒绝回滚。若提示历史不完整，可先运行 `git fetch --unshallow origin` 补齐历史，再检查目标。脚本不会自动拉取或猜测目标。

回滚只改变本地。若 B 已备份到 GitHub，回到 A 后再次备份可能被拒绝；请 Codex 协助处理，**不要强行覆盖远端历史**。

## 每天结束

```bash
make save
make backup
```

或者在 `frontend-web` 目录，macOS 与 Windows Git Bash 都可以用：

```bash
npm run save
npm run backup
```

`backup` 只推送当前分支中已经存档的变化。没有 `origin` 时，它会给出“创建 GitHub 仓库 → 绑定地址 → 再备份”的说明，并正常结束；这表示给出了引导，不表示已经备份成功。网络或权限失败会明确报“备份未完成”，不会强推。

## 已做的自测

自测脚本在临时目录创建仓库，远端也是本机临时目录，**不会回滚本项目，也不会向真实 GitHub 推送**。

```bash
# 项目根目录；需要 Python 3.9+，完整包装测试还需要 make 和 npm
python3 scripts/test_git_safety.py
```

2026-12-07 在 macOS 上执行：**16 项 Git 集成测试全部通过**（5.588 秒），包含本项目真实的 Makefile 与前端 npm 包装命令。Linux、Windows Git Bash 尚未实机执行；本次使用 Bash 3.2.57 验证。

| 验收内容 | 检查方式 |
| --- | --- |
| 新手通过 make / npm 完成存档、回滚、备份 | 在临时仓库执行真实包装命令；检查提交位置和友好提示 |
| 无改动不创建空提交 | 连续存档两次，确认提交总数没有增加 |
| 没有远端时提供清晰引导 | 检查退出码为 0，并包含创建仓库和绑定 `origin` 的命令 |
| 两次确认才回滚 | 首次拒绝、第二次拒绝、输入中断都保持文件和提交不变 |
| 默认回到上一个存档 | 完成两次确认后核对父提交和文件内容 |
| 初次存档或浅下载时不误回滚 | 确认拒绝执行，文件内容保持不变 |
| 备份不强制覆盖远端 | 在临时远端验证正常推送和回滚后推送被拒绝 |
| 不误存档上一级项目 | 尚未初始化的子项目调用脚本会拒绝操作父仓库 |

测试同时覆盖新分支、默认分支名、无效名称、提交失败保留文件、从子目录存档整个项目。这些测试验证代码操作流程，不等于已验证真实 GitHub 登录或业务数据库恢复。
