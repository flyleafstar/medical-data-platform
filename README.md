# 灵枢 · 临床科研多模态数据治理与融合平台

打开[数据总览](http://127.0.0.1:8087/)，在「当前数据」选项目或科研库，点数字看明细。导入后可直接预览本批记录，回到总览可对照治理前后。详见[看数指南与统计口径](docs/data-dashboard.md)。

首次查看可从「数据浏览 → 患者 360°」进入就诊时间轴，点检验趋势回到某一天，或从「脱敏文书 → 核验证据」逐句核对本机模型建议。文书核验与科研版本分开留存。详见[患者病程与文书核验](docs/data-dashboard.md#患者病程与文书核验)。

进入[我的项目](http://127.0.0.1:8087/research/?tab=projects)，为每个课题单独申请范围、分配成员和接入资料。治理人员从[我的任务](http://127.0.0.1:8087/research/?tab=tasks)开始。治理和融合使用同一批次，统一复核后才能取数。每个数据集版本独立发布，导出需两人依次审批。

本版用于本机单院试点验证，使用 H2 和 SQLite。可选本机开源模型或兼容 API，默认不向外部发送数据。真实院内系统、生产模型及院方审批要另行联调。

在临床项目的「数据治理」查看[质控建议和项目映射库](docs/project-governance-ai.md#项目质控与映射复用)。可按命中词条回查来源、试跑检查、申请启停并独立复核。同一项目下的增量接入可复用已核验依据。不开启模型也能完成这些操作。

在「数据接入 → 字段映射向导」可用本机模型核对 CSV / TSV 表头。遇到检验原码调整，去「标准映射 → 院内术语学习」核对旧审批。在「数据治理」可把已复核的质控提示试用于另一个原码。[操作步骤、复用限制和验收方法](docs/project-governance-ai.md#字段映射院内术语学习和规则复用)。

## 平台架构与数据链路

[多模态接入、异常复核与影像副本](docs/multimodal-intake.md)介绍原表配对、缺少就诊号的检验如何复核，以及怎样在指定科研版本交付研究用 PNG。

在同一工作台可以[用中文起草质控规则、批量比对检验和查看治理效果](docs/project-governance-ai.md#从起草到效果核验)。规则先试跑、再独立复核。本机模型一次最多比对 50 个检验词条，支持暂停和继续。外部 API 只用于逐条确认的公开词典比对。

[项目隔离、治理与 AI 接入指南](docs/project-governance-ai.md) · [原架构基线及历史库数据链路](docs/architecture/README.md)

医生先保存入组名单，再指定记录类型、字段和时间范围，预览内容后冻结快照。查询人员只能浏览所属项目的已发布版本。承担审批的人员独立于相关数据编辑和申请人员。发布只在平台内生效。原有科研库、批次、数据集与审计记录在[历史科研库](http://127.0.0.1:8087/research/?tab=history)保留。

## 治理与融合

在项目里依次打开「数据接入 → 数据治理 → 数据融合」。标准映射、质控与脱敏在治理阶段核对，患者归属和事件关联在融合阶段核对。专题项目按原研究队列处理。两个阶段共用任务和治理批次。标注功能继续停用。

## 查数据和做标准映射

「数据治理 → 标准映射」按本项目实际源词条给出优先事项，支持试跑、预览、独立复核、撤回和历史查询。可用中文起草限定条件，或手动选择模板。「科研数据集 → 查看数据」显示所选字段的真实快照。历史库的检索与原有工作流见[旧版操作说明](docs/project-workflow.md)。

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

打开[平台首页](http://127.0.0.1:8087/)。院内批次、账号和审计仍可从[院内工作台](http://127.0.0.1:8087/?workspace=pilot)进入。首次访问自行创建管理员，没有默认密码。已有单院版用户沿用原账号。停止服务用 `make stop`。仍可通过 `bash start_local.sh 8087` 启动统一入口。

macOS 用户重启电脑后，可以在项目目录双击 `打开医疗数据平台.command`。它会检查本机 8087 端口，按需启动已构建的服务，等科研库就绪后再打开浏览器。服务只在本机运行，默认不开机自启。

**从单院版升级前先停服备份。** 执行 `make stop` 和 `make data-backup`，再按上面的步骤构建启动。保留完整的原数据目录和备份包。旧版独立研究库不自动并入，请勿用旧 SQLite 文件覆盖合并版数据库。操作说明见 [运行与恢复指南](docs/local-development.md)。

## 体验独立项目

1. 从「我的项目」新建项目，选择批准使用的数据类型和字段。负责人添加本项目所需成员，审核人审批范围。
2. 在「数据接入」导入批次并建立治理任务。完成脱敏、标准映射与质控，再在同一任务核对融合，提交统一复核。
3. 在「科研取数」保存入组名单，明确行、列和时间，预览后冻结。审核人发布单个版本。查询人员申请导出，经两名审核人员依次批准后下载。

可选的本机 AI 在 Apple Silicon 上用 `make model-install` 和 `make model-start` 准备。若平台已启动，重启平台以载入本机配置。外部接口须显式配置和逐条同意。见[两种接法、词库来源和验收命令](docs/project-governance-ai.md#部署选择)。

## 旧科研库的合成样本流程

1. 管理员建立操作员、两位审核员和查询者。操作员上传 [就诊 CSV](tests/fixtures/synthetic/visits.csv) 和 [检验 CSV](tests/fixtures/synthetic/labs.csv)，分别确认字段映射、核对质检结果。
2. 独立审核员发布批次。操作员打开批次详情，选择同一个非示例科研库，先转入就诊，再转入检验。可在数据融合页核对 3 条就诊和 2 条检验。
3. 在科研数据集页面选择队列、保存版本。未参与本轮编辑的审核员到“发布与导出”核对并发布科研库。
4. 查询者检索已发布记录，选择数据集、用途、有效期和次数申请 CSV、JSONL 或 ZIP。两名不同审核人批准后，由申请人下载。
5. 也可以新建空白科研库，通过“数据接入”上传独立的多模态文件或 ZIP，检查文书、DICOM 和病理切片关联。练习时请使用 [合成样例](tests/fixtures/synthetic/README.md) 或内置示例库。

旧库编辑科研内容会使原发布及导出授权失效。撤回已转入的院内来源会暂停**整个关联科研库**，其他科研库仍可用。已下载的文件无法远程收回。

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
