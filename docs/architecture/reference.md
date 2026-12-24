# 接口与数据表索引

> 本文及原配图、PDF 记录历史基线。当前新项目各自接入，按数据集版本发布。请先看[项目隔离、统一复核与 AI 辅助映射](../project-governance-ai.md)。

[架构总览](README.md) · [全链路](data-flow.md) · [字段字典 CSV](columns.csv) · [部署和验收](operations.md)

查接口先确定前缀。同名的 `/batches`、`/records`、`/exports` 在院内和科研侧管理不同对象，方法及权限也可能不同。下表中 `{id}` 等为路径参数。正文仅列业务语义，不含凭据或业务行。

## 院内接口

前缀 `/api/pilot/v1`。共 27 个方法与路径组合，逐项对照 [PilotController](../../backend-java/src/main/java/com/lingshu/medgov/pilot/PilotController.java) 和 [OpenAPI 契约](../openapi.json)。参数与请求体以契约为准。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/setup/status` | 检查首次初始化 |
| POST | `/setup` | 首次创建管理员 |
| POST | `/auth/login` | 登录 |
| GET | `/auth/me` | 当前会话 |
| POST | `/auth/logout` | 退出登录 |
| GET | `/users` | 管理员查看账号 |
| POST | `/users` | 管理员创建账号 |
| POST | `/users/{id}/disable` | 禁用账号 |
| GET | `/batches` | 批次台账 |
| POST | `/batches` | 上传VISIT/LAB CSV |
| GET | `/batches/{id}` | 查看批次 |
| POST | `/batches/{id}/process` | 按映射处理批次 |
| GET | `/batches/{id}/records` | 批次处理记录 |
| GET | `/batches/{id}/issues` | 批次问题 |
| POST | `/batches/{id}/exclude` | 附理由隔离问题行 |
| POST | `/batches/{id}/review` | 审核发布或退回 |
| POST | `/batches/{id}/revoke` | 撤回已发布批次 |
| GET | `/templates` | 字段模板 |
| POST | `/templates` | 保存字段模板 |
| GET | `/published-batches` | 获准查询的已发布批次 |
| GET | `/records` | 结构化查询已发布记录 |
| GET | `/exports` | 导出申请列表 |
| POST | `/exports` | 申请固定批次版本及字段导出 |
| POST | `/exports/{id}/review` | 独立账号双人审核 |
| POST | `/exports/{id}/revoke` | 撤销导出申请 |
| GET | `/exports/{id}/download` | 仅申请人下载未过期且仍有效的文件 |
| GET | `/audit` | 查看真实操作记录 |

## 科研接口

前缀 `/api/research/v1`。现行入口按方法与路径模板列出 94 项，含 Java 处理的人员查询。按角色、库类型、来源状态和业务前置条件决定实际开放范围。内部健康检查与停用接口不计入。

- 登录来自院内会话 `PILOT_SESSION`。已登录的非 GET 请求和受保护下载需传 `X-CSRF-Token`。浏览器请求带有 Origin 时由 Java 过滤器校验。科研库选择使用 `X-LingShu-Tenant`。委派对象经 Java 核验后传递。
- Java 网关只转发约定的字段，身份和来源清单由服务端提供。内部 `/api/v1` 使用独立进程凭据。客户端只访问公开前缀。桥接操作只提交来源批次与目标科研库编号。
- 科研 JSON 响应通常含 `code`、`message`、`data` 和 `sm3TraceId`，下载、图像等使用二进制响应。`401` 查会话，`403` 查授权和业务权限，`409` 查版本或依赖，`413` 查负载大小，`503` 查启动与完整性状态。
- 首先从 [ResearchGateway](../../backend-java/src/main/java/com/lingshu/medgov/pilot/ResearchGateway.java) 到 [research_routes.py](../../backend-python/app/research_routes.py) 查权限和分派。通用路由还会进入 [server.py](../../backend-python/app/server.py)。记录明细见 [records.py](../../backend-python/app/records.py)，数据集接口见 [dataset_service.py](../../backend-python/app/dataset_service.py)。

### 科研库与记录

[相关实现](../../backend-python/app/research_routes.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/workspaces` | 可用库及关联来源状态 |
| POST | `/workspaces` | 创建科研库 |
| PUT | `/workspaces/{id}` | 更新当前科研库 |
| GET | `/bootstrap` | 受角色和库类型限制的初始数据 |
| GET | `/catalog` | 轻量目录与可见科研集 |
| POST | `/records` | 分页检索数据或指定科研集内容 |
| POST | `/records/episode` | 查询事件与分项明细 |
| POST | `/cdr/multimodal-search` | 按多模态条件检索 |

### 项目与任务

[相关实现](../../backend-python/app/project_service.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/projects/people` | Java 返回可选的在用编辑账号 |
| GET | `/projects` | 项目、任务、进度和可用库 |
| POST | `/projects/create` | 建立项目 |
| POST | `/projects/preview` | 预览项目范围 |
| POST | `/projects/bind` | 绑定项目资料 |
| POST | `/projects/change` | 修改项目和生命周期 |
| POST | `/projects/task` | 领取、开始、提交、改派、退回或复核 |
| POST | `/projects/inspect` | 核查项目或任务范围 |
| POST | `/projects/compare` | 比较版本 |
| POST | `/projects/history` | 项目操作历史 |
| POST | `/projects/freeze` | 依据复核结果冻结项目版本 |

### 数据资产

[相关实现](../../backend-python/app/batch_service.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/batches` | 资产与批次目录 |
| POST | `/batches/detail` | 批次详情和历史 |
| POST | `/batches/scope` | 普通库范围与问题定位 |
| POST | `/batches/create` | 建立治理批次或符合条件的独立科研集 |
| POST | `/batches/change` | 更新批次信息、归档或恢复 |

### 接入与原件

[相关实现](../../backend-python/app/server.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/bridge/import-published` | 由网关重读已发布的院内行 |
| GET | `/ingestion/sample-zip` | 示例数据包 |
| GET | `/ingestion/mapping-templates` | 查询字段模板 |
| POST | `/ingestion/mapping-templates` | 保存字段模板 |
| POST | `/ingestion/preview-headers` | 预览源字段 |
| POST | `/ingestion/upload` | 上传科研资料 |
| GET | `/ingestion/batches` | 导入台账 |
| GET | `/ingestion/batches/{id}` | 导入详情 |
| POST | `/deid/preview` | 预览去标识效果 |
| GET | `/qc/documents/{id}/pages/{page}` | 受控页面 |
| GET | `/pacs/series/{id}/metadata` | 影像序列元数据 |
| GET | `/pacs/series/{id}/dicom` | 影像实例内容 |
| GET | `/pacs/series/{id}/preview` | 影像预览 |
| GET | `/pathology/slides/{id}/image` | 切片图像 |
| GET | `/pathology/slides/{id}/tiles/{level}/{x}/{y}` | 切片分块 |

### 增量读取

[相关实现](../../backend-python/app/incremental.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/feeds` | 来源、水位和近期运行 |
| POST | `/feeds/preview` | 预演与影响核对 |
| POST | `/feeds/run` | 按预演凭据正式提交 |

### 标准映射

[相关实现](../../backend-python/app/standards.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/standards/editions` | 可用术语版本 |
| POST | `/standards/search` | 医学术语检索 |
| POST | `/standards/report` | 来源词条核对报表 |
| GET | `/standards/catalog` | 词条目录与映射状态 |
| POST | `/standards/template` | 获取映射模板 |
| POST | `/standards/preview` | 核对映射影响 |
| POST | `/standards/submit` | 提交复核 |
| POST | `/standards/review` | 独立复核 |

### 患者主索引

[相关实现](../../backend-python/app/identity.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/identity` | 主索引与纠错记录 |
| GET | `/identity/alerts` | 冲突和跨组风险 |
| POST | `/identity/preview` | 预览变更范围 |
| POST | `/identity/submit` | 提交身份纠错 |
| POST | `/identity/review` | 审核纠错 |

### 质控、融合与归档

[相关实现](../../backend-python/app/server.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/empi/{personId}/review` | 标记主索引核对结果 |
| GET | `/qc/catalog` | 质量检查目录 |
| GET | `/qc/preview` | 预演质控检查 |
| GET | `/qc/rules` | 查看规则 |
| POST | `/qc/rules` | 保存规则 |
| POST | `/qc/issues/{id}/resolve` | 处置或重开问题 |
| POST | `/qc/verify-ocr` | 核对文书识别 |
| GET | `/fusion/state` | 当前融合视图 |
| POST | `/fusion/execute` | 执行融合 |
| POST | `/fusion/policies` | 保存策略 |
| POST | `/fusion/links` | 人工关联或解除 |
| POST | `/archive/commit` | 事件归档 |
| POST | `/archive/{id}/revoke` | 撤回事件归档 |

### 科研集与快照

[相关实现](../../backend-python/app/snapshots.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/datasets` | 当前可见科研集列表 |
| POST | `/datasets` | 保存普通科研集 |
| GET | `/datasets/{id}` | 普通科研集详情 |
| DELETE | `/datasets/{id}` | 删除未受项目或导出引用保护的版本，历史版本宜归档 |
| POST | `/snapshots/evidence` | 核对冻结依据 |
| POST | `/snapshots/compare` | 比较两个内容快照 |
| POST | `/snapshots/freeze` | 按当前有效内容另存快照 |

### 肿瘤专题

[相关实现](../../backend-python/app/oncology_service.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/oncology/preparation/{study}` | 核对 msk 或 ispy 来源准备情况 |
| POST | `/oncology/import` | 在符合条件的库导入专题 |
| GET | `/oncology/summary` | 专题统计与条件 |
| POST | `/oncology/search` | 检索研究队列 |
| POST | `/oncology/record` | 获取专题记录 |
| GET | `/oncology/patients/{ref}` | 研究患者详情 |
| GET | `/oncology/frames/{series}/{frame}` | 按权限读取帧预览 |
| POST | `/oncology/datasets` | 建立专题科研集 |

### 发布与受控交付

[相关实现](../../backend-python/app/governance.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/release` | 发布状态和可执行动作 |
| POST | `/release/publish` | 发布指定科研库版本 |
| POST | `/release/revoke` | 撤回发布 |
| GET | `/exports` | 按角色和申请人查看记录 |
| POST | `/exports` | 申请指定科研集的文件 |
| POST | `/exports/{id}/review` | 依次执行两次独立审批 |
| POST | `/exports/{id}/download` | 申请人下载，使用 POST |
| POST | `/exports/{id}/revoke` | 撤销授权 |

### 审计与历史

[相关实现](../../backend-python/app/server.py)

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/audit/logs` | 科研操作记录 |
| GET | `/audit/verify` | 科研审计链核验 |
| GET | `/vault/approvals` | 授权角色可查询历史审批 |

### 已关闭的旧路径

- 直接下载 `GET /datasets/{id}/export`、旧的 `POST /ingestion/sync` 和身份复原写入 `POST /vault/approvals` 均被拦截。按当前的受控导出和只读增量源办理。
- 标注与预标注、旧队列与派发、旧概念直写等在科研路由中返回 `410`。主索引纠错不能用于复原真实身份。
- 归档批次、归档事件、撤回发布和撤销导出是不同操作。需要保留项目和交付历史时，应优先选归档，不能删除关联记录规避审计。

## 数据表与字段

院内 5 表。科研库在空目录完成院内密钥绑定与初始化后有 40 表，首次执行来源校验时再建 1 表。合计 46 张应用表、476 个字段。统计不含数据库系统表、临时表和仅升级库保留的旧表。

[下载字段字典 CSV](columns.csv) 可按存储、主题和表名筛选。主键顺序从 1 起算，组合唯一约束按一整组理解。SQLite 的非空标志照录 PRAGMA 返回值，需结合主键和应用层校验判断。H2 标识在此转为小写以对应源码。字段名来自新建的空库，字典不含行值。

建表依据为 [H2](../../backend-java/src/main/resources/pilot-schema.sql)、[科研 SQLite](../../backend-python/app/db.py)、[专题表](../../backend-python/app/oncology_schema.py)及[来源关联](../../backend-python/app/pilot_bridge.py)。

### 院内与网关

| 表名 | 主键 | 作用 |
|---|---|---|
| `pilot_settings` | `name` | 配置、模式版本、并发初始化与发布锁 |
| `pilot_users` | `id` | 账号、角色、启用状态和口令校验信息 |
| `pilot_sessions` | `token_hash` | 会话、账号、有效期和请求校验信息 |
| `pilot_objects` | `id` | 模板、批次、记录、问题与导出。按 kind 区分，parent_id 串联，payload 存业务内容 |
| `pilot_audit` | `seq` | 院内操作与转入调用的审计记录 |

### 科研库与来源

| 表名 | 主键 | 作用 |
|---|---|---|
| `pilot_binding` | `id` | 科研文件与本机院内密钥的指纹绑定 |
| `workspaces` | `tenant_id` | 科研库目录与元数据 |
| `pilot_source_links` | `tenant_id + source_id` | 按需创建，保存来源发布版本、领域、转入批次和行数 |
| `datasources` | `conn_id` | 来源配置和同步状态目录。增量实跑以外部配置与 feed_events 为准 |
| `import_batches` | `batch_id` | 输入包、解析状态、批次归属和数量 |
| `mapping_templates` | `template_id` | 表头到科研字段的映射模板 |
| `feed_runs` | `tenant_id + run_id` | 增量运行摘要和批次结果 |
| `feed_events` | `position` | 来源序号、业务记录键、事件、撤回标志和变更内容 |

### 来源与资料

| 表名 | 主键 | 作用 |
|---|---|---|
| `raw_visits` | `id` | 就诊与独立资产锚点、患者关联和诊疗字段 |
| `raw_labs` | `lab_id` | 检验原码、原名、数值、原文、单位、范围和来源键 |
| `raw_emr_docs` | `doc_id` | 文书、就诊关联与处理信息 |
| `raw_pacs_series` | `pacs_id` | 影像序列、索引、就诊关联与隐私核对状态 |
| `pathology_slides` | `slide_id` | 事件关联、图像参数与原件相对位置 |

### 标准、身份与融合

| 表名 | 主键 | 作用 |
|---|---|---|
| `concept_mappings` | `map_id` | 基础概念对照。旧版直写关闭 |
| `standard_changes` | `id` | 来源词条的提案、提交者、审核状态和复核依据 |
| `empi_reviews` | `tenant_id + person_id` | 患者主索引核对标记 |
| `identity_changes` | `id` | 合并、拆分、保留及撤销的提案和审核历史 |
| `fusion_policies` | `policy_id` | 不同业务场景下的关联策略与时间窗 |
| `fusion_links` | `link_id` | 人工挂接或解除的显式决定 |
| `qc_rules` | `tenant_id + rule_code` | 质控规则及启用情况 |
| `qc_issue_resolutions` | `tenant_id + issue_id` | 动态问题对应的处置结果 |
| `qc_ocr_reviews` | `tenant_id + doc_id + episode_id + revision` | 扫描文书按事件及修订版的复核记录 |
| `emr_ocr_corrections` | `tenant_id + doc_id + revision` | 文书识别修订与版本轨迹 |
| `archive_ledger` | `archive_no` | 事件归档、门槛证据及撤销状态 |
| `vault_approvals` | `approval_id` | 历史身份复原审批。现行写入已关闭 |

### 项目与交付

| 表名 | 主键 | 作用 |
|---|---|---|
| `work_batches` | `tenant_id + item_id` | 接入、治理、科研集的目录项、范围定义、归档和修订号 |
| `research_projects` | `tenant_id + project_id` | 负责人、期限、来源范围与参考科研集 |
| `project_tasks` | `tenant_id + task_id` | 任务、执行人、状态、复核意见及证据 |
| `project_versions` | `tenant_id + dataset_id` | 冻结科研集与项目、复核证据和版本的绑定 |
| `research_datasets` | `dataset_id` | 科研集、筛选条件、成员、分组、统计及指纹 |
| `dataset_snapshots` | `tenant_id + dataset_id` | 元数据、清单、冻结时的内容 |
| `workspace_releases` | `tenant_id` | 当前整库发布版本、状态、审核人和意见 |
| `workspace_editors` | `tenant_id + user_id` | 本发布轮次参与内容修改的账号 |
| `controlled_exports` | `id` | 申请、两级审核、期限、次数、文件摘要及可用期间的文件 |
| `audit_chain` | `audit_id` | 科研操作、目标、摘要及前后 SM3 链值 |

### 肿瘤研究

| 表名 | 主键 | 作用 |
|---|---|---|
| `oncology_sources` | `tenant_id` | 研究类型、输入摘要、统计及来源信息 |
| `oncology_patients` | `tenant_id + ref` | 研究患者、病程、特征与分组 |
| `oncology_members` | `tenant_id + ref + cohort` | 患者与研究队列、亚型和基因的关系 |
| `oncology_facets` | `tenant_id + ref + field + value` | 研究患者的可筛选特征 |
| `oncology_segments` | `tenant_id + ref + sample` | 样本分段内容 |
| `oncology_series` | `tenant_id + series_key` | 检查、序列、帧信息和缓存校验依据 |


## 开发定位

| 变更对象 | 入口与核对方法 |
|---|---|
| 院内契约 | [OpenAPI](../openapi.json) 与 [生成类型](../../frontend-web/src/pilot/generated.ts) 同步，核对 [Java 测试](../../backend-java/src/test) |
| 科研页面与接口 | 从 [科研页面](../../frontend-web/src/pages)、[项目界面](../../frontend-web/src/projects) 和 [前端 API](../../frontend-web/src/api) 追到网关与 Python 分派 |
| 数据模型 | 对照建表逻辑与升级迁移，分别以空库和旧库副本测试，保留发布、快照与审计历史 |
| 字段与投影 | 同时核对当前事件、查询员投影、冻结快照、CSV 和 JSONL。检查旧快照仍能回读，受撤回保护的内容仍会被拦截 |
| 完整验收 | [本机验证矩阵](operations.md) 与 [Python 测试](../../backend-python/tests) |

返回 [架构总览](README.md) · [数据链路](data-flow.md)。
