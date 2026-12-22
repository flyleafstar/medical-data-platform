# 合并版的本地运行与维护

## 适用范围

在同一个浏览器窗口登录一次，即可在[院内工作台](http://127.0.0.1:8087/)和[多模态科研库](http://127.0.0.1:8087/research/)之间切换。院内的账号、批次和审批保存在 H2。科研库的工作空间、融合记录、治理项目和数据集保存在 SQLite。两个数据库和上传文件放在同一数据目录，停服后一起备份。

默认仅监听本机 `127.0.0.1`。Java 负责浏览器入口、登录和访问检查，并启动一个只接受内部请求的 Python 进程。无需单独启动 Python 服务或对外开放第二个端口。医院 DM8/Doris、真实数据和真实模型仍待联调。

## 首次准备

macOS/Linux 需安装 Node.js 22.12 或更新的 LTS 版本、npm、Python 3.12 或更新版、Git、curl 和 make。首次安装依赖需要联网。已有 JDK 21 和 Maven 3.6.3 以上版本时，准备脚本会直接使用。工具缺失或版本不适用时，脚本将工具下载到本项目 `.tools/`，不改变系统默认 Java。项目固定的工具版本和校验值见 `scripts/toolchain-lock.json`。

```bash
cd /你的目录/medical-data-platform
make setup
make build
make start
```

打开终端显示的地址，默认 `http://127.0.0.1:8087`。首次使用时自行创建管理员，没有默认密码。已有账号的单院工作台继续使用原账号。首次安装也可以在项目根目录运行 `bash start_local.sh 8087`。从旧版本升级时请按下文的完整步骤重新构建，避免沿用上次的程序包。

日常使用以下命令。

```bash
make stop       # 同时关闭工作台和科研后台
make check      # 停服后运行测试、构建和隔离验收
make start      # 再次启动，保留数据
```

修改代码后，按 `make stop` → `make build` → `make start` 更新程序。构建脚本会阻止覆盖正在运行的程序包。

Windows 的 Git 安全带可以在 Git Bash 使用，见 [Git 指南](git-for-vibe-coders.md)。本地服务的自动工具安装、停服数据备份与恢复目前按 macOS/Linux 实现，Windows 全套运行尚未实机验证。

## 从旧版本升级

如果你用过单院版 `9cc8412`，先保持原数据目录和医院标识，停止旧服务，再做一次完整数据备份。新安装可跳过备份步骤。

```bash
make stop
make data-backup
make setup
make build
make start
```

原单院版只有 H2 时，合并版会建立配套的科研库，不会自动把旧批次复制进去。旧版 GitHub 个人科研库使用的独立 SQLite 文件没有统一账号和密钥绑定，当前不支持直接接管。请保留旧库及原件，勿将它们覆盖到合并版数据目录。

如果启动提示数据库、单院标识或密钥不匹配，先核对 `PILOT_DATA_DIR` 和 `PILOT_HOSPITAL_ID`，再检查是否恢复了同一份完整备份。不要通过删除密钥、替换单个数据库或反复创建管理员来处理。

## 用合成数据走通院内流程

1. 管理员在“账号管理”建立操作员、审核员甲、审核员乙和查询者。测试时可用不同浏览器会话或退出后重新登录。
2. 操作员上传 `tests/fixtures/synthetic/visits.csv`，选择就诊数据并填写用途。姓名列不要映射。
3. 在批次详情中，将患者编号、就诊编号、科室、就诊日期分别对应到目标字段，执行处理。
4. 查看实际有效/问题/隔离行数。可用 `visits-with-errors.csv` 练习错误定位与附理由隔离。
5. 审核员核对批次并批准发布。上传者、当前版本处理者或隔离操作者不能审核自己的工作。
6. 查询者在正式查询中看到已发布数据，按批次申请导出并选择字段。
7. 两名不同审核者分别批准。申请人不能自行审批。查询者再下载文件。达到次数上限、过期或批次撤回后无法继续下载。

## 继续转入科研库

1. 用操作员或管理员账号进入“多模态科研库”，在“数据接入”选“新建个人科研库”。记录空白库名称，示例库只能用于练习，不能接收院内批次。
2. 返回“院内工作台”，打开已发布就诊批次，在“转入科研库”中点击“选择科研库”，核对目标后确认。服务端只复制有效记录的去标识字段，姓名和原始 CSV 留在院内。重复转入同一版本不会新增记录。
3. 如需检验数据，先完成 `tests/fixtures/synthetic/labs.csv` 的映射与独立发布，再转入同一科研库。患者、就诊编号和就诊日期必须匹配，否则整批取消。
4. 在“查看融合结果”中核对记录，再到“科研数据集”建立版本。由未参与本轮编辑的审核者在“发布与导出”核对并发布。查询者可检索已发布且通过质控的记录。
5. 申请人选择数据集、用途、文件格式、有效时长和次数。两位不同审核者通过后，由申请人本人下载。修改科研内容或撤回发布会使原导出授权失效。

如果撤回了已转入的院内批次，相关科研库将暂停访问，包括查询与下载。其他未关联的科研库仍可使用。已经下载到设备的文件无法自动收回。

还可以在科研库“数据接入”中选择文件、文件夹或 ZIP。每批上传与解压后的文件总量均限 128 MiB。需要演练时请切换到示例库。单院 CSV 仍单独限制在 5 MiB 和 10,000 行以内。

批次较多时，通过[批次与数据集](batch-management.md)按来源、负责人、材料和进度查找。MSK-CHORD 和 I-SPY 1 使用[独立准备及核验流程](oncology.md)，请将每项研究接入单独的空库。备份时请一并保管工作空间以外的影像缓存。

## 数据与配置

所有运行数据默认在仓库根 `.data/`，服务日志和 PID 在 `.runtime/`，都已忽略，不进入 Git。

| 路径 | 用途 |
|---|---|
| `.data/database.mv.db` | 账号密码摘要、批次、模板、去标识记录、审批、操作记录 |
| `.data/keys/pilot.key` | 本地加密与稳定去标识所需密钥，必须与数据库一起备份 |
| `.data/files/*.enc` | 加密保存的原始 CSV |
| `.data/research/research.sqlite3` | 科研库、解析记录、工作空间版本、质控复核、审批、导出快照及审计 |
| `.data/research/uploads/` | 科研上传原件 |
| `.data/service.lock` | 单实例写入与停服备份互斥锁 |
| `.runtime/server.log` | 服务启动及错误日志 |

可以用环境变量指定其他端口和目录。脚本不会自动执行 `.env` 内容。

```bash
export PILOT_PORT=8097
export PILOT_DATA_DIR=/受控目录/试点数据
make start
```

`export` 会让同一终端后面的启动和备份使用同一个目录。重新打开终端后，需要再次设置。仅在启动时临时指定目录会让后面的备份命令转向默认 `.data/`。建议自定义数据目录放在代码仓库外。

`PILOT_HOSPITAL_ID` 指定单院标识。已有数据时应保持标识和密钥稳定。`PILOT_COOKIE_SECURE`、`PILOT_ALLOWED_ORIGINS` 等部署选项以配置文件和院内反向代理实际环境为准。生产网络部署需要另外验证 HTTPS、代理和访问控制。

## 备份与恢复

`make backup` 用于 Git 代码备份。下列命令用于本地业务数据备份。

```bash
make stop
make data-backup
# 会在 backups/ 生成一个新文件，旧备份不会被覆盖。
```

使用自定义目录时，也可直接指定要备份的目录。

```bash
python3 scripts/data-backup.py backup --data-dir /受控目录/试点数据
```

恢复时填写实际备份文件名，并使用一个尚不存在的新目录。

```bash
python3 scripts/data-backup.py restore backups/实际文件名.zip --destination /新的受控目录/恢复数据
export PILOT_DATA_DIR=/新的受控目录/恢复数据
make start
```

旧单院版备份为格式 1，包含 H2、密钥和单院 CSV 原件。合并版备份为格式 2，另含 SQLite 一致性快照与科研上传原件。两种格式都可恢复到新目录。当前备份工具限制解压后总量为 5 GiB，包含清单。

**请将备份放在受控位置。** 单院 CSV 和科研上传原件使用 AES-GCM。科研 SQLite 中的解析表、导出快照和备份 ZIP 未做整体加密。备份还包含解密密钥，文件权限设为仅当前用户读写。SHA-256 摘要用于发现损坏，不能证明备份来源可信。

工具拒绝备份正在使用的数据目录。恢复时先核对清单、大小和摘要，只写全新目录。启动恢复副本后，核对账号、单院批次、科研工作空间、已转入的记录、审批和下载次数，并抽查上传原件能否正常读取。

## 开发调试与验收

前端可单独 `npm --prefix frontend-web run dev`，默认将 `/api` 代理到 `127.0.0.1:8087`，可用 `PILOT_API_TARGET` 指定另一个后端地址。日常使用推荐 `make build && make start` 的同源打包服务。

在会自动清理后台进程的开发工具中，可用 `PILOT_FOREGROUND=1 make start` 保持前台运行，另一个终端执行 `make stop` 即可停止。两种方式均把启动日志写入 `.runtime/server.log`。

`make check` 中的 HTTP 验收会启动临时 Java 和 Python 服务，使用独立 H2、SQLite 及测试文件，执行重启和备份恢复。报告在 `output/verification/`。Git 测试只操作临时 Git 仓库与本机临时远端。

[OpenAPI 契约](openapi.json) 目前只覆盖单院 `/api/pilot/v1`。修改后执行 `npm --prefix frontend-web run generate:api`，同步调整后端、界面和 HTTP 验收。科研接口通过同一地址下的 `/api/research/v1` 使用，具体边界见 [合并版范围](pilot-scope.md)。旧 `/api/v1` 仅供内部服务使用，默认不对浏览器开放。

数据库目标配置见 `backend-java/src/main/resources/application-dm8.yml`。当前本地业务表不等于旧 SQL 中的完整 DM8/Doris 数仓设计，切换前必须完成目标环境迁移与真实读写验证。此版本没有宣称 Doris/对象存储/医院在线连接器已接通。

工具来源可查阅 [Eclipse Temurin 发布](https://github.com/adoptium/temurin21-binaries/releases)和 [Apache Maven 下载说明](https://maven.apache.org/download.cgi)。安装脚本校验下载时的版本与摘要，手工替换工具后需自行复核。
