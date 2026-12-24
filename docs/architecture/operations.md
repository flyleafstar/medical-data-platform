# 部署、核对与恢复

> 本文及原配图、PDF 记录历史基线。当前新项目各自接入，按数据集版本发布。请先看[项目隔离、统一复核与 AI 辅助映射](../project-governance-ai.md)。

[架构总览](README.md) · [数据链路](data-flow.md) · [接口与表](reference.md) · [已有运行指南](../local-development.md)

## 当前运行方式

应用按单院本机模式构建。构建脚本将前端静态资源打入 Java 应用，启动脚本提供统一的本机访问入口，Java 管理科研子进程。院内和科研使用同一数据目录，运行时由进程加锁。请在独立工作目录内做测试和恢复演练。

| 位置或配置 | 作用 | 管理要点 |
|---|---|---|
| `PILOT_PORT` | 启动脚本的 Java 端口，默认 8087 | 监听环回地址。另开 Vite 开发服务时检查代理目标 |
| `PILOT_RESEARCH_ENABLED`、`PILOT_PYTHON` | 启用科研服务、指定解释器 | 启动脚本启用科研。只运行裸 JAR 时配置默认关闭科研 |
| `PILOT_DATA_DIR`、`PILOT_HOSPITAL_ID` | 数据根目录和医院标识 | 默认目录为仓库下的 `.data/`。升级和恢复时保留原标识，勿拼接两套库或密钥 |
| `PILOT_FEED_DIR` | 院内只读增量源配置根目录 | 按科研库配置。连接资料不进入浏览器和仓库 |
| `PILOT_ALLOWED_ORIGINS`、`PILOT_COOKIE_SECURE` | 允许的请求来源及 Cookie 传输配置 | 更改访问域名、端口、代理或 HTTPS 时逐项复验 |
| `.runtime/` | 本机进程、端口及运行日志 | 排障使用。不得把日志或临时凭据提交到代码仓库 |

首次在新目录中运行，参照 [环境准备](../local-development.md)。本机脚本支持 macOS 和 Linux。常用基线为 Java 21、Maven、Node.js 22.12 或更新的兼容 LTS、Python 3.12 及支持 SM3 的运行环境。

```bash
make setup
make build
make start
curl --noproxy '*' --fail http://127.0.0.1:8087/api/pilot/v1/setup/status
```

首次访问自行创建管理员，无预置密码。确认登录、科研库切换及检索实际可用。初始化状态端点返回成功只能证明入口可达。已有运行实例应按[升级步骤](../local-development.md)停服、备份、构建再启动，避免在原目录同时开两套服务。

## 数据落点与恢复边界

以下相对路径以 `PILOT_DATA_DIR` 为根。原件加密和整库加密是两个独立控制项。**必须把数据库、导出文件、备份包和影像缓存按敏感资料保管。**

| 相对路径 | 内容 | 完整性与保护 |
|---|---|---|
| `database.mv.db` | H2 账户、会话、院内对象、审批和审计 | 院内状态、对象修订和启动完整性检查 |
| `keys/pilot.key` | 本机密钥 | 与数据库、加密原件匹配，科研库保存绑定指纹。不要另行生成替换 |
| `files/*.enc` | 院内上传原件 | 原件使用 AES-GCM，启动时校验登记内容 |
| `research/research.sqlite3` | 科研记录、治理、项目、快照与受控文件 | 请求事务、科研库维度的 SM3 审计链、快照和文件摘要。数据库包含解析后的内容 |
| `research/uploads/` | 科研上传原件 | 受控读取、加密存储和登记文件核对 |

**另行保管**仓库根目录下的 `output/standards/` 术语和检验参考包、`output/oncology/` 专题来源和 I-SPY 1 影像缓存、`output/public-data/` 验收输入，以及院内只读源配置、已下载文件和外部回执。记录来源版本与摘要。只恢复 SQLite 不能重建原件或外部影像帧。

1. 停服后执行 `make data-backup`。默认在 `backups/` 下生成 ZIP，包含数据库、登记文件、密钥及摘要清单。包内含密钥，须在受控位置另行保护。`make backup` 是代码远端操作，和数据备份用途不同。
2. 用 [data-backup.py](../../scripts/data-backup.py) 恢复到**尚不存在**的新目录。示例中的备份文件名需替换为本次实际生成的文件名。原目录保持不动。

```bash
python3 scripts/data-backup.py restore backups/pilot-YYYYMMDD-HHMMSS.zip \
  --destination ./backups/restore-check
```

3. 在隔离工作目录指定恢复后的绝对数据路径，核对医院标识、本机密钥绑定、原件数量、库版本、历史任务与科研集、审计链及受控文件摘要。专题另验影像缓存和抽帧。验收前保持原目录可恢复，演练时不消耗实际业务授权。
4. 遇到不匹配时停止切换。优先核对备份清单和缺失依赖，保留异常记录。未经复核不要重建库、覆盖密钥、改水位或改审计记录。

运行代码见 [配置](../../backend-java/src/main/resources/application.yml)、[文件保护](../../backend-java/src/main/java/com/lingshu/medgov/pilot/PilotFiles.java)、[完整性检查](../../backend-java/src/main/java/com/lingshu/medgov/pilot/PilotIntegrity.java)、[科研数据库](../../backend-python/app/db.py)及[术语包](../../backend-python/app/terminology.py)。

## 本版验证矩阵

下表记录应用基线 `5eb693d` 在本机隔离目录的复跑范围。测试使用合成数据或固定公开样本缓存，独立于日常运行库。各组存在重复覆盖，不能把测试数、格式数、患者数和事件数相加。

| 命令 | 本轮核对结果 |
|---|---|
| `make check` | Python 173 项、Java 36 项、前端 18 项，共 227 项通过。另有构建、契约、DDL 静态检查、备份恢复和 16 项合成数据 HTTP 检查 |
| `make browser-check` | 院内转入、科研集保存、独立发布、双审 ZIP、限次、390 像素布局和服务中断提示通过 |
| `make public-check-offline` | 校验 48 个来源文件，22 项格式记录、66 项检查通过。覆盖成功解析及预期拒收 |
| `make public-workflow` | 21 项公开样本流程检查通过，包括发布、受控导出与回读 |
| `make project-check`、`make project-browser`、`make batch-browser` | 项目范围、任务、资产目录、冻结、归档恢复及双审链路通过 |
| `make records-browser` | 真实记录、分页、筛选与数据集内容回读通过 |
| `make continuity-browser` | 身份合并与拆分、跨组拦截、补录、撤回、重启续接及快照回读通过。补录示例中旧快照 2,304 条，当前版本 2,305 条 |
| `make loinc-browser` | 50 组高频检验中 36 组独立复核、14 组保留。新旧快照的 79,307 行逐行回读，49,843 行匹配复核结果 |
| `make oncology-check`、`make project-oncology`、`make oncology-browser` | 两项专题的 22 项 HTTP 检查和 29 项浏览器检查通过，另核对项目成员、原始来源、恢复后回执与撤回拦截 |

### 如何复跑

- 先在独立目录按上方准备依赖。`make check` 会构建应用。随后运行 `make browser-check`，需要可用的 Chrome 与浏览器测试依赖。
- 公开样本离线回归需要先准备固定来源和预期摘要，见[公开数据说明](../public-data-validation.md)。术语、增量和映射参照[院内连续性指南](../hospital-continuity.md)与[检验核对指南](../mimic-loinc.md)。
- 肿瘤专题需要独立来源清单、索引与影像缓存，准备方法见[专题文档](../oncology.md)。完整回归不在普通 GitHub Actions 中下载这些大文件。
- 隔离环境的 HTTP、公开样本和专题报告分别写入 `output/verification/`、`output/public-data/reports/` 和 `output/oncology/reports/`。只保存汇总到本说明，仓库不随附运行库、真实账户、原始资料、导出包或审批回执。
- [GitHub Actions](../../.github/workflows/check.yml) 执行依赖安装、`scripts/check.sh`、合成数据浏览器验收和生成类型一致性检查。云端检查与公开样本本机回归单独记录。

## 院内试点仍需验证的事项

| 项目 | 当前依据 | 进入院内环境的验收动作 |
|---|---|---|
| 源端连接 | 本机只读 SQLite、CSV 可复跑，另有 DM8 和 Doris 读取适配 | 验证实际驱动、只读账号、字段精度、时区、断线恢复和对源系统的负载 |
| 存储切换 | [DM8 配置](../../backend-java/src/main/resources/application-dm8.yml) 标为 `DM8_UNVERIFIED`。[SQL 目录](../../sql) 提供 DDL 和静态检查 | 分开验证目标数据库部署、迁移、冲突处理、回滚和性能。默认服务仍用 H2 与 SQLite |
| 术语与主索引 | 已验证公开样本、版本映射和身份改判流程 | 核对院内字典、仪器、标本、单位、标识冲突和检验科复核责任 |
| 隐私与权限 | 本机账户角色、原件保护、发布和双审 | 验证组织级隔离、最小权限、图像像素与文书人工抽查、受控终端和离线交付追踪 |
| 对外服务与恢复 | 本机进程、单目录备份与独立恢复演练 | 另验网络访问、TLS、密钥托管、容量、可接受的数据损失与恢复时间。当前未验收生产高可用 |

返回 [平台架构](README.md) · [从接入到交付](data-flow.md) · [开发索引](reference.md)。
