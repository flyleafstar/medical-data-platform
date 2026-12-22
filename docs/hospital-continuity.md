# 单院接入与科研版本核对

四个入口均在[本机科研工作台](http://127.0.0.1:8087/research/)。先确认右上角库名。在普通科研库做增量接入和患者纠错。MSK-CHORD、I-SPY 1 使用各自的专题接入与版本管理，不向专题库混入普通就诊。

| 入口 | 操作 | 验收方法 |
|---|---|---|
| 数据接入 → 院内增量 | 选择只读来源或变更文件，预检后确认 | 核对序号、新增、更正、撤回、跳过和批次。重放无新增 |
| 数据标准映射 → 医学术语库 | 按系统和版本查词，在源词条上选码，填写依据后交另一人复核 | 检查来源、文件指纹、受影响行数及原值。未核实项保留原因 |
| 患者主索引纠错 | 检索伪匿名编号，核对就诊，提交合并、拆分、保留或撤销 | 另一人查看影响，核对冲突后通过或退回。再查就诊归属和科研集分组 |
| 科研数据集 → 查看数据 | 查看冻结依据、比较快照、另存当前快照 | 对照新旧版本、分组与双审导出的 JSONL。专题库按患者核对 |

实质性数据或归属变化、新建版本会使科研库回到草稿，旧导出授权失效。发布、导出申请和双审按原流程重新办理。只读查词、比较快照、预检、原样重放和确认保留现状不改变已发布数据。生产接入前在独立科研库演练，避免把测试资料混进原库。

## 1. 只读变更源

**操作员**可直接下载普通、扩展或完整检验 CSV 模板。保存为 UTF-8，保持列名、顺序与键值的前导零。每份最多 5,000 行，界面显示预检结果后还需点击「确认接入」。同库的 CSV 共用一个进度。一个来源固定使用同一个名字，避免重命名造成重复接入。

**信息科**可配置院内只读视图。把 `PILOT_FEED_DIR` 设为服务端专用绝对路径，在其下按 `<科研库 tenantId>/<来源名>.json` 放置配置。文件名使用 1 至 48 个字母、数字、下划线或连字符，保留名 `CSV` 不可用。仅给服务账号读取权限，目录放在部署包、数据备份和 Git 之外。重启服务以使用新环境变量。

```json
{"engine":"sqlite","database":"/srv/feeds/hospital.sqlite3","contract":2}
```

SQLite 以只读模式打开。DM8 用 `engine=dm8` 和 `dmPython`，Doris 用 `engine=doris` 和 `pymysql`。在服务实际使用的 `PILOT_PYTHON` 环境安装匹配驱动，配置文件用 `connect` 对象提供驱动连接参数。仅授予目标视图的读取权限。页面不接收连接字符串、路径或 SQL。先在院内验证账号权限、字段类型、查询时延、超时和断线恢复。查询采用绑定参数、序号排序和 [DM8](https://eco.dameng.com/document/dm/zh-cn/pm/check-phrases) 与 [Doris](https://doris.apache.org/docs/4.x/sql-manual/sql-statements/data-query/SELECT/) 支持的行数上限。

请提供只追加的 `hospital_changes` 视图，给 `change_no` 配置唯一有序索引或等效排序。按业务提交顺序从 1 连续递增，保留已提交断点行。默认 `contract=1` 使用前 12 列。`contract=2` 增加后 8 列。含定性、缺失或缺单位结果时，`contract=3` 在此基础上再加 `result_kind,result_text`。

```csv
change_no,domain,operation,record_key,visit_key,patient_key,event_date,department,item_code,item_name,result_value,unit
1,HIS,UPSERT,V1,V1,P1,2026-04-04,演示科室,D01,合成诊断,,
2,LIS,UPSERT,L1,V1,P1,2026-04-04,,LAB01,合成检验,0,mg/dL
```

| 字段 | 要求 |
|---|---|
| `change_no`、`domain`、`operation` | 同一来源的 HIS 和 LIS 共用序号。新增或更正用 UPSERT。撤回用 DELETE |
| `record_key`、`visit_key`、`patient_key` | 来源内稳定的行键、就诊键、患者键。HIS 行键须等于就诊键。先就诊后检验。LIS 必须匹配同来源就诊和患者。键在入库时按库和来源转换，禁止传姓名、联系方式或自由文本病历 |
| `event_date`、`department` | 业务日期用 YYYY-MM-DD。就诊必填科室。若视图返回时间戳，应先投影为业务日期 |
| `item_code`、`item_name`、`result_value`、`unit` | HIS 可提供诊断码与名称，后两列空。LIS 须提供项目码和项目名。普通和扩展格式还须有有限数值和单位 |
| `updated_at` | 扩展格式每行必填，包括撤回。使用带时区的 ISO 时间，如 `2026-04-04T10:00:00+08:00`。同一主键的更新时间不能倒退 |
| `specimen`、`method`、`ref_low`、`ref_high` | 检验的标本、方法及数值参考上下限，可空。下限不得高于上限 |
| `order_key`、`specimen_key`、`report_key` | 可选的医嘱、标本、报告关联键。保存转换后的键，不在检索和导出中展示原值 |

完整检验模板中，HIS 留空最后两列。LIS 按结果类型填写，只有数值型可以填写 `result_value`。识别信息及未经脱敏的自由文本不得进入接入文件。

| `result_kind` | 来源含义 | 填写方式 |
|---|---|---|
| `NUMBER` | 有单位的数值 | 填数值和单位。原始数值文本可选，须与数字相等。原表只隐藏文本且保留数值时可填 `___` |
| `NO_UNIT` | 有数值，原表无单位 | 填数值，单位留空。原单位缺失仍进入「数值型检验缺少单位」预检 |
| `TEXT` | 已脱敏的定性或短文本结果 | 写入 `result_text`。发布只放行允许的枚举和数值比较表达式，其他文本在快照与导出中隐藏 |
| `EMPTY` | 原表无结果 | 结果两列留空，保留该行 |
| `WITHHELD` | 来源已隐藏结果 | 结果两列留空，单独标记为隐藏。与无结果一起进入「检验结果为空或原表已隐藏」预检 |

预检和执行记录分别列出新增、更正记录中的无单位数值、空结果和隐藏结果数量。质量校验按当前在库行复算，可以按院内要求配置提示或阻断。

每次最多提交 5,000 条新序号。若仍有后续记录，重复预检和确认。迟到、更正都追加新序号，保持原患者和就诊关系不变。撤回只需序号、类型、操作和行键，扩展格式还需更新时间。先撤回明细再撤回就诊。已撤回的主键不能重新启用。原操作与历史事件保留。

缺号、断点消失、在重放范围内改写旧记录、错挂患者或参考区间错误会阻断写入。先检查「最近 30 次执行与阻断记录」，按行号修正未提交记录并重新预检。视图每次回查上个断点，CSV 校验本次提供的历史序号。预检后来源、科研库版本或经办账号变化时重新预检。当前为人工触发批量同步，未启用定时采集。

## 2. 可信来源和离线升级

联网准备机执行 `make terminology-data` 和 `make clinical-data`，分别安装国际发布包与国内公开参考表。安装脚本[固定了来源、文件摘要和预期行数](../scripts/terminology_data.py)。服务只读本地 `output/standards/terminology.sqlite3`，查词不上传检索词。再次执行 `ai-ascend-qwen/.venv/bin/python -B scripts/terminology_data.py --offline` 可从缓存校验并重建国际发布包。加 `--clinical` 参数可从缓存重建国内公开参考表。带入内网前核对来源、许可、摘要和适用期，按院内制度单独保管词库与授权文件。数据目录备份不含这些外部文件和只读连接配置。

| 发布方与词库 | 版本 | 词条数 | 本版用途 |
|---|---|---:|---|
| [山东医药大学附属医院 · 疾病分类与代码](https://www.byfy.cn/Zlglbgs/Info/Text/Content_1406_24972.html) | 国家临床版 2.0，2022-11-25 公开 | 37,507 | 37,289 条主表记录及 218 条历史记录。1,133 条组合码、2,581 条单列附加码不允许作为单码提交 |
| [山东医药大学附属医院 · 手术操作分类代码](https://www.byfy.cn/Zlglbgs/Info/Text/Content_1406_24971.html) | 国家临床版 3.0，2022-11-25 公开 | 13,763 | 13,653 条主表记录、38 条停用、72 条改码。保留类别与录入选项，42 条单列附加码只供查阅 |
| [CDC / NCHS ICD-10-CM](https://www.cdc.gov/nchs/icd/icd-10-cm/files.html) | [FY2027](https://ftp.cdc.gov/pub/health_statistics/nchs/Publications/ICD10CM/2027/) | 74,879 | 美国诊断编码。有效期 2026-10-01 至 2027-09-30，支持人工选码并复核 |
| [CDC / NCHS ICD-10-CM](https://ftp.cdc.gov/pub/health_statistics/nchs/Publications/ICD10CM/2026/) | FY2026 首版 | 74,719 | 历史查阅，不代表 2026 全部修订 |
| [CMS ICD-9-CM](https://www.cms.gov/medicare/coding-billing/icd-10-codes/icd-9-cm-diagnosis-procedure-codes-abbreviated-and-full-code-titles) | v32 | 14,567 | 历史诊断查阅 |
| [CMS ICD-9-CM-3](https://www.cms.gov/medicare/coding-billing/icd-10-codes/icd-9-cm-diagnosis-procedure-codes-abbreviated-and-full-code-titles) | v32 | 3,882 | 美国历史手术编码，限确用该版本的资料人工核对 |
| [WHO ICD-11 MMS 中文](https://icd.who.int/browse/2026-01/mms/zh) | 2026-01 | 35,664 | 带码分类及原文标题，部分词条仅有英文。只供查阅，不生成跨体系对照 |

共 254,981 条版本记录，含跨版本重复编码和停用项。国内公开文件来自医院质量管理办公室，其发布日期不能代表本院启用日期或全国最新修订。按本院已确认的体系和版本选码。旧码只提示原表的去向，复核时重新查词，不自动替换。

International Classification of Diseases, Eleventh Revision (ICD-11), World Health Organization (WHO) 2019/2021. [ICD-11](https://icd.who.int/browse11). Licensed under [Creative Commons Attribution-NoDerivatives 3.0 IGO](https://icd.who.int/icdapi/docs2/license/).

### 院方核验的词表

中国国家临床版与美国 CM 版分开管理。按院内实际采用的版本核对[疾病分类与代码](https://wjw.fujian.gov.cn/jggk/csxx/yzc/gzdt_33135/202106/t20210603_5607241.htm)和[手术操作分类代码](https://wjw.fujian.gov.cn/jggk/csxx/yzc/gzdt_33135/202106/t20210603_5607259.htm)。[LOINC 发布文件](https://loinc.org/get/)按[官方许可](https://loinc.org/license/)获取。院方采用的正式文件不随代码提供。管理员核验真实发布方、版本、授权和文件摘要后离线安装。

- 诊断用 `ICD-10-CN`，手术用 `ICD-9-CM-3-CN`。UTF-8 CSV 表头为 `code,name,status,replaced_by`。仅 `ACTIVE` 可选，停用码可指定同版有效替代码。转换格式时保留原文件、转换记录和两份摘要。编码按文本导出，不删除前导零。
- 检验用 `LOINC`，输入官方 `Loinc.csv`，读取 `LOINC_NUM`、`LONG_COMMON_NAME`、`STATUS`、`SYSTEM`、`EXAMPLE_UCUM_UNITS` 和 `METHOD_TYP`。`make standard-data` 只提供历史参考候选。[MIMIC-IV Demo 高频检验](mimic-loinc.md)另有经原件校验的 2.83 选编，限该样本使用。
- 下例中 `FILE`、`VERSION`、`ISSUER`、`DIGEST` 由管理员按核验记录设置，摘要为待导入文件的 SHA-256。可附加 `--valid-from`、`--valid-until`，日期为 YYYY-MM-DD。有效期按服务器当天校验。编码适用的地区、病历日期及业务场景仍由复核人确认。

```bash
ai-ascend-qwen/.venv/bin/python -B scripts/terminology_data.py \
  --file "$FILE" --system ICD-10-CN --issuer "$ISSUER" \
  --version "$VERSION" --sha256 "$DIGEST"
```

校验失败整次回滚，同版不允许换文件。更新须使用新版本。单条选码与批量 CSV 都会复查版本、域、编码、状态、来源摘要和适用期。批量填写完整标识如 `ICD-10-CM@FY2027`，名称可留空。国内公开版可填 `ICD-10-CN@国家临床版2.0-20221125` 或 `ICD-9-CM-3-CN@国家临床版3.0-20221125`。人工填写会标为「未核词库」。同码多标本或多方法有冲突时先核实并拆分来源。例示单位不触发数值转换。按筛选结果下载前 50 项清单，优先处理覆盖记录数多、含冲突或无依据的项目。跨批次建议仍需另行复核。

## 3. 纠错和追溯

1. 在「患者主索引纠错」查看疑似同名同生日或同一主索引下性别、出生日期不一致的记录。只展示伪匿名就诊线索。缺少可靠来源标识时分开处理。相似信息只用于提示。
2. 有足够业务证据后，选择保留的主索引或勾选需要拆出的就诊。预览影响的就诊、科研集和分组，说明理由。意见里不要填写可识别身份的信息。确认无需合并时可选「确认保留现状」。
3. 由另一名有复核权的账号查看申请、确认冲突并通过，或说明原因退回。若科研库版本已变化，退回后重新预览。只有生效的纠错会改变归属。原始记录和历次决定保留。
4. 在「纠错记录 → 详情」申请撤销，仍需独立复核。存在后续纠错时按相反顺序处理。若已增加或撤回就诊，按最新成员重新核对。相同来源键拆到多人后，新到的就诊会单独阻断，核实后合并或确认独立。无法确定归属的旧挂接回到待融合。
5. 跨分组时重新建集。同一患者不能同时出现在训练、验证和测试组。需要核对内容时，先完成身份与质控复查。

## 4. 新旧版本

- **历史版本**只保存当时的成员和分组，明细来自当前可见数据。旧版本无法还原当时未保存的值。使用「另存当前快照」会生成新版本，沿用旧成员和分组，按当前内容保存。缺失成员或质控未通过时会中止。项目版本从项目任务重新冻结，归档版本须先恢复。
- **内容快照**保存允许发布的事件、检验、脱敏文书、影像与病理可见信息，或专题的患者病程、标签、分段和序列索引。原始文件、像素和可识别身份对应关系不复制。成员、分组、内容和依据均有摘要。比较快照按当前版本到所选对照版本计数，最多显示 10 个变化样例。
- **读取与下载**使用同一版本。来源撤回、患者归属变化、当前质控阻断、跨组或快照损坏时停止相应访问，不能改读当前明细来替代。重新发布后仍会执行这些检查。核对逐条检验请读取 JSONL，普通 CSV 提供事件摘要。
- **备份**在停服后用 `make data-backup` 保存管理库、科研库、密钥和原件。受控存放备份。恢复到空目录，按[项目启动说明](../README.md)核对版本、授权、审计和关键原件后再切换。另行准备已核验的词库、驱动和院内连接配置。

## 5. 在隔离环境复跑

安装项目依赖和 Chrome，按[公开样本](public-data-validation.md)与[专题库](oncology.md)准备缓存。执行以下命令。`make continuity-browser` 使用独立数据目录、临时角色和本机只读视图，场景中的更正、错挂及撤回是测试操作。

```bash
make check
make standard-data
make terminology-data
make clinical-data
make public-check-offline
make public-workflow
make records-browser
make continuity-browser
make project-check project-browser batch-browser browser-check
make oncology-check project-oncology oncology-browser
```

浏览器流程先用 275 次就诊与 2,304 条检验核对序号重放、映射版本、患者合并和拆分、撤销、增量更正、快照复现及撤回拦截。随后回放同一批就诊和 79,307 条完整检验，共 16 批，第 25,000 条后重启，复核质控命中数并比对双审下载。用例涉及的术语选择只检验流转。当地医院实际采用的词表、临床判断、身份归属、DM8 与 Doris 真机、并发量和生产权限须在院内单独验收。
