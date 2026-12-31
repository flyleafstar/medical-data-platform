# LIS 单位核对

先查是否有数值结果，再分两步核对。零也是数值。空单位先核对项目是否需要单位，有单位时再查 UCUM 写法。原始单位、数值、已批准的 LOINC 和历史快照都保持原样。质控与标准映射共用 [lab_units.py](../backend-python/app/lab_units.py)，运行时离线查表。

## 核对结果

| 状态 | 含义 | 核对动作 |
| --- | --- | --- |
| `exact` | 与本地收录的 UCUM 写法一致 | 保留原文。仍需单独核实项目与单位是否相配 |
| `alias` | 可确定对应写法，倍率不变 | 同看原单位与建议符号，核对项目、分母和倍率 |
| `dimensionless` | 空单位且已确认为无量纲比值 | 不报缺失。`1` 只表示单位性质，不回填 |
| `missing` | 空单位且项目需要明确单位或报告尺度 | 回查原报告、仪器或接口字段。不得用示例单位代填 |
| `uncertain` | 空单位且依据不足 | 先向来源方核实项目定义、量纲及报告方式 |
| `unmapped` | 有单位，当前对照表无法安全解释 | 查大小写、倍率、项目限定或试剂定义。不能据此断定原单位错误 |

空白与占位符沿用 [missing_unit](../backend-python/app/lab_reference.py)。`assess` 只核对单位，返回 `state`、`code`、`basis`。质控调用方负责排除无数值行。术语的 `unitAssessment` 同样只描述单位，`ucum` 仅对有原单位且可核对的前两类提供。原始词条和审批依据仍按原单位隔离。

## 如何查证

- [UCUM 2.3 规范](https://ucum.org/ucum) 第 2、3、6、27、45 节和 [HL7 FHIR R4 常用 UCUM 值集](https://hl7.org/fhir/R4/valueset-ucum-common.html)说明符号、前缀、注释及常用表达。本地表采用区分大小写的写法，覆盖有限。仅去除首尾空白、将微符号 `µ` 或 `μ` 对照为 `u`，再精确查表。例如 `#/hpf` 对照 `/[HPF]`，`#/lpf` 对照 `/[LPF]`，`mOsm/kg` 对照 `mosm/kg`。不同视野不互换，`[IU]` 与酶活性单位 `U` 不合并。
- [MIMIC-IV Demo 2.2](https://physionet.org/content/mimic-iv-demo/2.2/) 的 [labevents 字段](https://mimic.mit.edu/docs/iv/modules/hosp/labevents)区分数值与原单位。专用规则要求导入来源标记、原项目号和原名一致，别名还要求原单位一致。混合来源不套用。对照 MIT-LCP 固定版本的[审阅表](https://github.com/MIT-LCP/mimic-code/blob/ce13daa43868abe47202168072c609c1c93960e7/mimic-iv/mapping/d_labitems_to_loinc.csv)与[修订表](https://github.com/MIT-LCP/mimic-code/blob/ce13daa43868abe47202168072c609c1c93960e7/mimic-iv/mapping/lab_itemid_to_loinc.csv)，只取可核实的项目性质。来源标记不证明文件是官方原件。LOINC 代码页的示例单位不能证明某次检验的单位、标本、方法或倍率。[既有 LOINC 复核流程](mimic-loinc.md)独立保留。
- 本平台内置项目仅限原码与原名同时匹配的 `JY_FPG` 空腹血糖和 `JY_HBA1C` 糖化血红蛋白HbA1c。前者要明确[浓度单位](https://loinc.org/1558-6)，后者要明确[报告尺度](https://loinc.org/4548-4)。不据此选择标准码或改写单位。

### 空单位

| MIMIC-IV 原码 | 依据与限制 |
| --- | --- |
| 51237、51498、51626 | [INR](https://loinc.org/6301-6)、[尿比重](https://loinc.org/5811-5)、[游离轻链 κ/λ 质量比](https://loinc.org/48378-4)是比值。示例中的单独花括号注释对应 UCUM 的单位一 |
| 50825、50819、50826 | [体温](https://loinc.org/8310-5)、[呼气末正压](https://loinc.org/20077-4)、[潮气量](https://loinc.org/20112-9)需要温标、压力或体积单位。仅提示缺项 |
| 50934、50947、51678 | H、I、L 在 MIT 审阅表缺少检验定义。空单位待核，出现 `U` 时亦须查仪器字典 |
| 50823 及其余证据不足项 | [吸入氧浓度](https://loinc.org/3150-0)的示例百分数无法确认 `Required O2` 的实际报告尺度。其他缩写同样需查询来源定义 |

### 仅在指定项目解释的单位

| 原单位及适用项目 | UCUM 对照或保留原因 |
| --- | --- |
| `K/uL`，仅 [51265](https://loinc.org/777-3)、[51301](https://loinc.org/6690-2)、[51133](https://loinc.org/731-0)、[52069](https://loinc.org/704-7)、[52073](https://loinc.org/711-2)、[52074](https://loinc.org/742-7)、[52075](https://loinc.org/751-8) | 血细胞计数的每微升千计写法，对照 `10*3/uL`。本地对照不替代仪器确认 |
| `m/uL`，51279、51282 | [红细胞计数](https://loinc.org/789-8)示例使用每微升百万计，但原始小写 `m` 无法证明此倍率。两项均留待核实 |
| `units`，50820、50831、51491 | 原项目明确为 [pH](https://loinc.org/11558-4)，对照 `[pH]`。其他项目不得沿用 |
| `Ratio` | 50903 [总胆固醇与 HDL 胆固醇之比](https://loinc.org/9830-1)对照 `{ratio}`。51099 [尿蛋白与肌酐之比](https://loinc.org/2890-2)涉及 mg/mg、mg/g 等不同倍率，需核实 |
| `ng/mL FEU`、`U/g/Hb` | 50915 [D-二聚体](https://loinc.org/48065-7)保留 `ng{FEU}/mL`，51276 [G6PD](https://loinc.org/32546-4)保留 `U/g{Hb}`。花括号注释应在展示时保留，不凭单位等价性合并临床项目 |
| `GPL`、`MPL` | 51138 [抗心磷脂 IgG](https://loinc.org/3181-5)与 51139 [抗心磷脂 IgM](https://loinc.org/3182-3)分别对应 `[GPL'U]`、`[MPL'U]` |
| `U/mL`，50892 | [CA-125](https://loinc.org/10334-1)的示例为任意单位，不能凭 `U` 确认酶活性或试剂单位，保留待核 |

## 离线复核

在隔离副本按单个公开批次汇总 `raw_labs`，只取 MIMIC-IV 来源且 `val IS NOT NULL` 的行。每批 79,307 行中有 71,906 条数值结果。以下是逐批核对结果，不叠加重复批次。

| 原单位 | 总行数 | 结果 |
| --- | ---: | --- |
| 空白或占位符 | 4,512 | 无量纲 1,452，缺失 406，待确认 2,654 |
| 已填写 | 67,394 | 写法一致 36,199，有据可对照 29,037，无可靠对照 2,158 |

其中未对照的 2,158 条包括 `m/uL` 2,152 条、尿蛋白肌酐比 2 条、H/I/L 的 `U` 3 条、CA-125 的 `U/mL` 1 条。计数限于此次公开样本的贴源数值行。各项目融合范围、批次版本、待关联记录和查看权限会影响页面计数。此结果不能用于证明临床正确率。

可在 `backend-python` 目录运行 `python -m unittest discover -s tests -p 'test_lab_units.py'`，复核六类结果、来源隔离、原值和已批准映射保留。
