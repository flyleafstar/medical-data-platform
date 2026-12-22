# 灵枢 · 临床科研多模态数据治理与融合平台

一次登录可在院内工作台和多模态科研库之间切换。院内先核对就诊、检验数据，再把已发布的有效记录转入科研库。科研数据集经过独立发布和两人审批，申请人才能下载。

本版用于本机单院流程验证。默认使用 H2 和 SQLite，未接入医院生产数据或真实模型服务。

## 平台架构与数据链路

[架构总览](docs/architecture/README.md) · [数据从哪里来、如何交付](docs/architecture/data-flow.md) · [接口与数据表](docs/architecture/reference.md) · [字段字典](docs/architecture/columns.csv) · [部署和验收](docs/architecture/operations.md) · [图解手册 PDF](docs/architecture/platform-and-data-flow.pdf)

[![平台运行架构。浏览器通过 Java 访问院内工作台和 Python 科研服务，两端分别管理 H2 和 SQLite。](docs/architecture/figures/platform.svg)](docs/architecture/README.md)

## 按项目组织科研工作

编辑和审核人员进入科研库后，首页是[项目管理](http://127.0.0.1:8087/research/projects)。可以直接选择旧科研集「用此版本立项」，也可以先建项目再接入资料。任务中心负责领取、改派和复核治理任务。数据资产中心管理接入批次、治理批次与科研数据集。查询人员仍只读已发布内容。

参见[项目工作流与验收](docs/project-workflow.md)。完成构建、准备公开样本缓存后，运行 `make project-check` 和 `make project-browser`。肿瘤专题缓存齐备后可另跑 `make project-oncology`。这些测试使用临时数据目录。

## 治理与融合

打开[治理与融合工作台](http://127.0.0.1:8087/research/workbench)，选择项目后检查「接入与脱敏 → 标准化与质控 → 数据融合」。肿瘤专题按患者查看病程关联。扫描件在质量校验中核对，其他原件在融合事件的 360° 档案中只读查看。治理任务经独立复核即可冻结版本，之后再发布和双审导出。详见[批次与数据集](docs/batch-management.md)。

新版已停用标注功能和交换文件，历史记录保存在原库。旧版导出申请只保留回执，需要文件时请按当前格式重新申请。

## 查数据和做标准映射

「数据检索」可查事件和单条明细，选中质控通过的事件可建科研集。「科研数据集 → 查看数据」按保存的成员和分组浏览，肿瘤专题可以继续打开患者病程。「标准映射」从实际源词条开始，支持 CSV 预检、复核、撤回和历史查询。质量校验可先预检规则，再决定是否启用。

完整操作与适用范围见[本版能力、GitHub 对照和单院开发方案](docs/governance-roadmap.md)。准备公开样本并完成构建后，执行 `make standard-data` 安装可选的 MIMIC 检验候选表，执行 `make records-browser` 在临时库验证检索、复核、分组和受控下载。

在 MIMIC-IV Demo 2.2 的「标准映射 → MIMIC 高频核对」可查[前 50 项检验](docs/mimic-loinc.md)，下载含核对依据的清单或仅含可提交项的 CSV。运行 `make loinc-browser` 可在隔离库验证复核、快照、检索和双审导出。

## 院内增量、医学术语、患者纠错和内容快照

在普通科研库从「数据接入 → 院内增量」预检变更。「数据标准映射」可查离线词典、提交复核并下载前 50 项核对清单。「患者主索引纠错」支持核对疑似冲突、合并、拆分和撤销。新科研集保存可发布内容和依据。老版本保留原成员与分组，可另存当前内容，原版本不变。

按[接入、词库与快照指南](docs/hospital-continuity.md)配置只读视图与词表。联网准备 CDC、CMS、WHO 发布包用 `make terminology-data`，安装两份公开国家临床版历史参考表用 `make clinical-data`。准备好 MIMIC-IV Demo、词库和构建产物后用 `make continuity-browser` 验证增量接入至双审批下载，运行目录和账号均隔离。

## 公开样本验证

可按[公开数据验收指南](docs/public-data-validation.md)复跑 22 种输入格式、浏览器原件核对、受控导出和备份恢复。完成安装和构建后执行 `make public-check`。首次运行下载样本并核对摘要，已有缓存可以执行 `make public-check-offline`。所有验收均在临时数据目录执行。结果在本地 `output/public-data/reports/acceptance.html`。有缓存后运行 `make public-workflow` 可额外验证两库接入、脱敏、质控、融合、独立发布、六份双审下载和逐项回读，结果在同目录的 `workflow.json`。

## 肺癌全病程与乳腺癌影像

按[肿瘤专题库接入和验收指南](docs/oncology.md)准备 MSK-CHORD 和 I-SPY 1。已构建的平台可先运行 `make oncology-data` 和 `make oncology-check ONCOLOGY_STUDY=msk`，验证肺癌患者的诊断、用药、评估、分子检测和随访。乳腺癌 MRI 与分割另需约 78.36 GB 网络流量，执行 `make oncology-images` 准备。两项研究各用一个空白科研库，验收脚本只在临时环境中运行。

## 快速运行

在 macOS 或 Linux 准备 Node.js 22.12 以上、Python 3.12 以上（支持 SM3）、Git、make 和 curl。在项目根目录执行以下命令。准备脚本优先使用已有的 Java 21 和 Maven，缺失时会安装到项目内的 `.tools/`。

```bash
make setup
make build
make start
```

打开 [院内工作台](http://127.0.0.1:8087/) 或 [科研库](http://127.0.0.1:8087/research/)。首次访问自行创建管理员，没有默认密码。已有单院版用户沿用原账号。停止服务用 `make stop`。仍可通过 `bash start_local.sh 8087` 启动统一入口。

macOS 用户重启电脑后，可以在项目目录双击 `打开医疗数据平台.command`。它会检查本机 8087 端口，按需启动已构建的服务，等科研库就绪后再打开浏览器。服务只在本机运行，默认不开机自启。

**从单院版升级前先停服备份。** 执行 `make stop` 和 `make data-backup`，再按上面的步骤构建启动。保留完整的原数据目录和备份包。旧版独立研究库不自动并入，请勿用旧 SQLite 文件覆盖合并版数据库。操作说明见 [运行与恢复指南](docs/local-development.md)。

## 用合成数据体验

1. 管理员建立操作员、两位审核员和查询者。操作员上传 [就诊 CSV](tests/fixtures/synthetic/visits.csv) 和 [检验 CSV](tests/fixtures/synthetic/labs.csv)，分别确认字段映射、核对质检结果。
2. 独立审核员发布批次。操作员打开批次详情，选择同一个非示例科研库，先转入就诊，再转入检验。可在数据融合页核对 3 条就诊和 2 条检验。
3. 在科研数据集页面选择队列、保存版本。未参与本轮编辑的审核员到“发布与导出”核对并发布科研库。
4. 查询者检索已发布记录，选择数据集、用途、有效期和次数申请 CSV、JSONL 或 ZIP。两名不同审核人批准后，由申请人下载。
5. 也可以新建空白科研库，通过“数据接入”上传独立的多模态文件或 ZIP，检查文书、DICOM 和病理切片关联。练习时请使用 [合成样例](tests/fixtures/synthetic/README.md) 或内置示例库。

编辑科研内容会使原发布及导出授权失效。撤回已转入的院内来源会暂停**整个关联科研库**，其他科研库仍可用。已下载的文件无法远程收回。

## 模块和验证

| 目录 | 用途 |
|---|---|
| `backend-java/` | Spring Boot 统一入口、账号与会话、H2、批次、审批、审计和科研服务管理 |
| `backend-python/` | 科研库、上传解析、治理和质控、跨模态融合、原件核对、检索、受控数据集导出 |
| `frontend-web/` | React 工作台、Cornerstone3D 影像阅片、OpenSeadragon 切片、科研库发布与导出 |
| `ai-ascend-qwen/` | 字段映射、DICOM 处理、模型接口和本地算法测试 |
| `sql/` | DM8 和 Doris 建表脚本与静态检查 |

```bash
make stop
make check
make browser-check
```

`make check` 执行自动测试、接口类型生成、构建、隔离数据库的 HTTP 流程和备份恢复。`make browser-check` 另需已安装的 Chrome，运行桌面和手机宽度的多账号流程。结果保存在本机 `output/verification/`。两项均使用临时数据目录。

## 数据保护与维护

院内原始 CSV 和科研上传原件使用 AES-GCM 加密。**解析后的 SQLite 数据、导出快照和备份 ZIP 未整体加密，备份包含密钥。** 文件名也可能包含个人信息。请使用受控存储，仅向授权人员开放。自由文本和图像中的身份信息仍须逐批复核。

- [合并说明、验收记录和后续工作](docs/integrated-research.md)
- [本地运行、账号操作和备份恢复](docs/local-development.md) · [功能与限制](docs/pilot-scope.md) · [历史验收](docs/verification.md)
- [单院接口说明](docs/pilot-api-contract.md) · [单院 OpenAPI](docs/openapi.json) · [自动检查配置](.github/workflows/check.yml)
- [早期开发方案](docs/development-plan.md) · [项目 Git 操作指南](docs/git-for-vibe-coders.md)

`make data-backup` 备份本地数据库和登记的原件。请另行保管 `output/oncology/` 下的公开来源、I-SPY 1 影像缓存和导出记录，详见[专题库备份与恢复](docs/oncology.md#备份与恢复)。`make backup` 是 Git 远端推送命令，只用于经授权的代码发布，不能替代数据备份。
