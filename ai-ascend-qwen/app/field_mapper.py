"""医院自定义 CSV/XLSX 导入智能表头字段映射引擎（对齐 Apache Doris 多模态 CDM）.

解决医院离线导包/手工报表中表头千奇百怪（如 '病人ID' / '身份证' / '检验数值(mmol/L)' / '层厚mm' / 'col_01'）
的治理痛点，为前端「字段映射向导」提供生产级自动推荐与模板执行能力：
1. 预置 HIS / LIS / PACS 三大域标准目标字段目录（与 `sql/02_doris_multimodal_cdm.sql` 对齐）；
2. 融合三路信号打分：中英别名精确/包含匹配 + 字符二元组 (bigram) Jaccard 相似度 + 样例值正则分布特征；
3. 自动判断目标业务域并输出每列 Top-3 映射候选、置信度、匹配依据与无冲突推荐模板；
4. 按人工确认保存的映射模板将原始行转换为标准字典，并完整统计未映射列与缺失必填字段。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

DomainCode = Literal["HIS", "LIS", "PACS"]
VALID_DOMAINS: tuple[DomainCode, ...] = ("HIS", "LIS", "PACS")

_SHARED_KEY_FIELDS = frozenset({"raw_patient_key", "visit_occurrence_id"})

_HEADER_CLEAN_RE = re.compile(r"[\s_\-/:：()（）\[\]【】.。,，]+")

# 医疗样例值正则识别规则库
_PATTERN_REGEXES: dict[str, re.Pattern[str]] = {
    "id_card_18": re.compile(r"^[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]$"),
    "dicom_uid": re.compile(r"^[12](?:\.(?:0|[1-9]\d*)){4,}$"),
    "datetime": re.compile(
        r"^(?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])[T\s]\d{2}:\d{2}(?::\d{2})?$"
    ),
    "date": re.compile(
        r"^(?:(?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])|(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))$"
    ),
    "value_with_lab_unit": re.compile(
        r"^[+-]?\d+(?:\.\d+)?\s*(?:mmol/l|umol/l|μmol/l|mg/dl|mg/l|g/l|g/dl|u/l|iu/l|miu/l|ng/ml|pg/ml|ug/l|μg/l|%|10\^9/l|10\^12/l|×10\^9/l|kpa|mmhg|fl|pg|mm/h|s)$",
        re.IGNORECASE,
    ),
    "value_with_length_unit": re.compile(
        r"^[+-]?\d+(?:\.\d+)?\s*(?:mm|cm)$",
        re.IGNORECASE,
    ),
    "lab_unit": re.compile(
        r"^(?:mmol/l|umol/l|μmol/l|mg/dl|mg/l|g/l|g/dl|u/l|iu/l|miu/l|ng/ml|pg/ml|ug/l|μg/l|%|10\^9/l|10\^12/l|×10\^9/l|kpa|mmhg|fl|pg|mm/h|s)$",
        re.IGNORECASE,
    ),
    "icd10": re.compile(r"^[A-TV-Z]\d{2}(?:\.[\dA-Za-z]{1,4})?$"),
    "icd9_proc": re.compile(r"^\d{2}\.\d{1,3}$"),
    "loinc": re.compile(r"^\d{1,5}-\d$"),
    "modality": re.compile(r"^(?:CT|MR|MRI|DR|DX|CR|US|XA|PT|PET|MG|ES|SC)$", re.IGNORECASE),
    "gender": re.compile(r"^(?:男|女|未知|M|F|MALE|FEMALE)$", re.IGNORECASE),
    "visit_type": re.compile(r"^(?:住院|门诊|急诊|体检|INPATIENT|OUTPATIENT|EMERGENCY)$", re.IGNORECASE),
    "abnormal_flag": re.compile(
        r"^(?:H|L|N|HH|LL|HIGH|LOW|NORMAL|↑|↓|偏高|偏低|正常|危急|CRITICAL|CRITICAL_PANIC)$",
        re.IGNORECASE,
    ),
    "qualitative": re.compile(
        r"^(?:阴性|阳性|弱阳性|\+|\-|\+\+|\+\+\+|NEGATIVE|POSITIVE|WEAK_POS)$",
        re.IGNORECASE,
    ),
    "laterality": re.compile(r"^(?:左|右|双侧|左侧|右侧|LEFT|RIGHT|BILATERAL|UNPAIRED)$", re.IGNORECASE),
    "contrast_phase": re.compile(
        r"^(?:平扫|增强|动脉期|静脉期|门脉期|延迟期|NON_CONTRAST|ARTERIAL|VENOUS|DELAYED)$",
        re.IGNORECASE,
    ),
    "rads_grade": re.compile(r"^(?:Lung|BI|TI|PI|LI)-?RADS\s*[0-6][A-CXa-cx]?$", re.IGNORECASE),
    "blood_abo": re.compile(r"^(?:A|B|AB|O)型?$", re.IGNORECASE),
    "blood_rh": re.compile(r"^(?:RH)?(?:阳性|阴性|\+|\-|POS|NEG|POSITIVE|NEGATIVE)$", re.IGNORECASE),
    "uri": re.compile(r"^(?:https?|s3|wado)://\S+$", re.IGNORECASE),
    "department": re.compile(r"^[\u4e00-\u9fa5A-Za-z]{1,12}(?:科|病区|门诊|中心|ICU|CCU)$"),
    "integer": re.compile(r"^\d{1,6}$"),
    "numeric": re.compile(r"^[+-]?\d+(?:\.\d+)?$"),
}


@dataclass(frozen=True)
class StandardFieldSpec:
    """标准目标字段定义（与 Doris CDM 物理列对齐）."""

    domain: DomainCode
    target_field: str
    cdm_table: str
    display_name: str
    required: bool
    aliases: tuple[str, ...]
    value_patterns: tuple[tuple[str, float], ...] = ()


# 预置 HIS / LIS / PACS 标准目标字段目录 (对齐 sql/02_doris_multimodal_cdm.sql)
STANDARD_FIELD_CATALOG: dict[DomainCode, tuple[StandardFieldSpec, ...]] = {
    "HIS": (
        StandardFieldSpec(
            domain="HIS",
            target_field="raw_patient_key",
            cdm_table="ods_unified_staging_event",
            display_name="患者主键/证件号",
            required=True,
            aliases=(
                "患者ID", "病人ID", "病案号", "身份证号", "身份证号码", "公民身份号码", "证件号",
                "主索引", "EMPI", "patient_id", "person_id", "id_card", "id_no", "mrn", "raw_patient_key",
            ),
            value_patterns=(("id_card_18", 1.0),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="visit_occurrence_id",
            cdm_table="cdm_visit_occurrence",
            display_name="就诊流水号/住院号",
            required=True,
            aliases=(
                "就诊号", "住院号", "门诊号", "就诊流水号", "住院流水号", "挂号流水号",
                "visit_id", "visit_no", "admission_no", "inpatient_no", "encounter_id", "visit_occurrence_id",
            ),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="gender_std_code",
            cdm_table="cdm_person",
            display_name="患者性别",
            required=False,
            aliases=("性别", "患者性别", "病人性别", "性别代码", "gender", "sex", "gender_code", "gender_std_code"),
            value_patterns=(("gender", 0.98),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="birth_date",
            cdm_table="cdm_person",
            display_name="出生日期",
            required=False,
            aliases=("出生日期", "出生年月", "生日", "birth_date", "dob", "birthday", "birth_year_shifted"),
            value_patterns=(("date", 0.72),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="abo_blood_code",
            cdm_table="cdm_person",
            display_name="ABO血型",
            required=False,
            aliases=("血型", "ABO血型", "abo_blood", "blood_type", "abo_blood_code"),
            value_patterns=(("blood_abo", 0.92),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="rh_blood_code",
            cdm_table="cdm_person",
            display_name="Rh血型",
            required=False,
            aliases=("Rh血型", "RH血型", "rh_blood", "rh_blood_code"),
            value_patterns=(("blood_rh", 0.88),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="admit_date_shifted",
            cdm_table="cdm_visit_occurrence",
            display_name="入院/就诊日期",
            required=True,
            aliases=(
                "入院日期", "入院时间", "就诊日期", "就诊时间", "挂号日期",
                "admit_date", "admission_date", "visit_date", "admit_time", "admit_date_shifted",
            ),
            value_patterns=(("date", 0.82), ("datetime", 0.78)),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="discharge_date_shifted",
            cdm_table="cdm_visit_occurrence",
            display_name="出院日期",
            required=False,
            aliases=(
                "出院日期", "出院时间", "离院日期", "discharge_date", "discharge_time", "discharge_date_shifted",
            ),
            value_patterns=(("date", 0.75), ("datetime", 0.72)),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="visit_type_std",
            cdm_table="cdm_visit_occurrence",
            display_name="就诊类型",
            required=False,
            aliases=("就诊类型", "病人类别", "门急住标志", "就诊方式", "visit_type", "encounter_type", "visit_type_std"),
            value_patterns=(("visit_type", 0.96),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="dept_std_code",
            cdm_table="cdm_visit_occurrence",
            display_name="科室编码",
            required=False,
            aliases=("科室编码", "科室代码", "入院科室代码", "dept_code", "department_code", "dept_std_code"),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="dept_std_name",
            cdm_table="cdm_visit_occurrence",
            display_name="就诊科室名称",
            required=True,
            aliases=(
                "科室", "科室名称", "就诊科室", "入院科室", "出院科室", "科别",
                "dept_name", "department", "department_name", "dept_std_name",
            ),
            value_patterns=(("department", 0.90),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="los_days",
            cdm_table="cdm_visit_occurrence",
            display_name="住院天数",
            required=False,
            aliases=("住院天数", "实际住院天数", "在院天数", "los", "los_days", "length_of_stay"),
            value_patterns=(("integer", 0.50),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="primary_icd10_code",
            cdm_table="cdm_visit_occurrence",
            display_name="主诊断ICD-10编码",
            required=False,
            aliases=(
                "主诊断编码", "诊断编码", "主要诊断编码", "ICD10", "ICD10编码", "疾病编码",
                "icd10_code", "diag_code", "diagnosis_code", "primary_icd10_code",
            ),
            value_patterns=(("icd10", 0.98),),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="primary_icd10_name",
            cdm_table="cdm_visit_occurrence",
            display_name="主诊断名称",
            required=False,
            aliases=(
                "主诊断", "主诊断名称", "主要诊断", "出院诊断", "入院诊断", "诊断名称", "疾病诊断",
                "primary_diagnosis", "diagnosis_name", "primary_icd10_name",
            ),
        ),
        StandardFieldSpec(
            domain="HIS",
            target_field="his_proc_icd9",
            cdm_table="cdm_episode_fusion",
            display_name="手术操作ICD-9编码",
            required=False,
            aliases=(
                "手术编码", "手术操作编码", "ICD9", "ICD9CM3", "操作编码",
                "proc_code", "surgery_code", "icd9_code", "his_proc_icd9",
            ),
            value_patterns=(("icd9_proc", 0.94),),
        ),
    ),
    "LIS": (
        StandardFieldSpec(
            domain="LIS",
            target_field="raw_patient_key",
            cdm_table="ods_unified_staging_event",
            display_name="患者主键/证件号",
            required=True,
            aliases=(
                "患者ID", "病人ID", "病案号", "身份证号", "身份证号码", "证件号",
                "patient_id", "person_id", "id_card", "id_no", "mrn", "raw_patient_key",
            ),
            value_patterns=(("id_card_18", 1.0),),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="visit_occurrence_id",
            cdm_table="cdm_measurement_lis",
            display_name="就诊流水号",
            required=False,
            aliases=("就诊号", "住院号", "门诊号", "就诊流水号", "visit_id", "visit_no", "visit_occurrence_id"),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="measurement_id",
            cdm_table="cdm_measurement_lis",
            display_name="检验条码/报告流水号",
            required=False,
            aliases=(
                "检验单号", "检验流水号", "标本条码", "条码号", "报告单号",
                "lab_no", "barcode", "specimen_id", "measurement_id",
            ),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="measure_time_shifted",
            cdm_table="cdm_measurement_lis",
            display_name="检验采样/报告时间",
            required=True,
            aliases=(
                "检验时间", "检验日期", "采样时间", "报告时间", "审核时间", "送检日期",
                "measure_time", "test_time", "lab_date", "report_time", "measure_time_shifted",
            ),
            value_patterns=(("datetime", 0.88), ("date", 0.78)),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="loinc_code",
            cdm_table="cdm_measurement_lis",
            display_name="LOINC标准码",
            required=False,
            aliases=("LOINC", "LOINC码", "标准项目码", "loinc_code"),
            value_patterns=(("loinc", 0.98),),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="loinc_std_name",
            cdm_table="cdm_measurement_lis",
            display_name="LOINC标准项目名",
            required=False,
            aliases=("标准项目名称", "LOINC名称", "loinc_name", "loinc_std_name"),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="local_item_name",
            cdm_table="cdm_measurement_lis",
            display_name="院内检验项目名称",
            required=True,
            aliases=(
                "检验项目", "检验项目名称", "化验项目", "子项名称", "项目名称", "检测指标",
                "item_name", "test_name", "lab_item", "analyte", "local_item_name",
            ),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="value_as_number",
            cdm_table="cdm_measurement_lis",
            display_name="定量检验结果",
            required=False,
            aliases=(
                "检验结果", "检验数值", "定量结果", "测定值", "结果值", "数值",
                "result_value", "numeric_value", "lab_value", "value", "value_as_number",
            ),
            value_patterns=(("value_with_lab_unit", 0.96), ("numeric", 0.68)),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="value_as_concept",
            cdm_table="cdm_measurement_lis",
            display_name="定性检验结果",
            required=False,
            aliases=("定性结果", "阴阳结果", "定性结论", "qualitative_result", "value_as_concept"),
            value_patterns=(("qualitative", 0.95),),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="unit_std",
            cdm_table="cdm_measurement_lis",
            display_name="检验结果单位",
            required=False,
            aliases=("单位", "结果单位", "计量单位", "检验单位", "unit", "units", "unit_std"),
            value_patterns=(("lab_unit", 0.98),),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="range_low",
            cdm_table="cdm_measurement_lis",
            display_name="参考范围下限",
            required=False,
            aliases=("参考下限", "正常低值", "参考值低限", "ref_low", "low_limit", "range_low"),
            value_patterns=(("numeric", 0.45),),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="range_high",
            cdm_table="cdm_measurement_lis",
            display_name="参考范围上限",
            required=False,
            aliases=("参考上限", "正常高值", "参考值高限", "ref_high", "high_limit", "range_high"),
            value_patterns=(("numeric", 0.45),),
        ),
        StandardFieldSpec(
            domain="LIS",
            target_field="abnormal_flag",
            cdm_table="cdm_measurement_lis",
            display_name="高低危急异常标志",
            required=False,
            aliases=(
                "异常标志", "异常提示", "高低标志", "结果状态", "危急值标志",
                "flag", "abnormal", "abnormal_flag", "result_flag",
            ),
            value_patterns=(("abnormal_flag", 0.96),),
        ),
    ),
    "PACS": (
        StandardFieldSpec(
            domain="PACS",
            target_field="raw_patient_key",
            cdm_table="ods_unified_staging_event",
            display_name="患者主键/证件号",
            required=True,
            aliases=(
                "患者ID", "病人ID", "病案号", "身份证号", "身份证号码", "证件号",
                "patient_id", "person_id", "id_card", "id_no", "mrn", "raw_patient_key",
            ),
            value_patterns=(("id_card_18", 1.0),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="visit_occurrence_id",
            cdm_table="mi_image_occurrence",
            display_name="就诊流水号",
            required=False,
            aliases=("就诊号", "住院号", "门诊号", "visit_id", "visit_no", "visit_occurrence_id"),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="raw_visit_or_acc_no",
            cdm_table="ods_unified_staging_event",
            display_name="检查申请单号/影像号",
            required=False,
            aliases=(
                "检查号", "影像号", "申请单号", "检查流水号", "accession", "accession_no",
                "accession_number", "raw_visit_or_acc_no",
            ),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="study_date_shifted",
            cdm_table="mi_image_occurrence",
            display_name="影像检查日期",
            required=True,
            aliases=(
                "检查日期", "检查时间", "拍片日期", "扫描日期", "影像日期",
                "study_date", "exam_date", "study_date_shifted",
            ),
            value_patterns=(("date", 0.82), ("datetime", 0.78)),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="study_instance_uid",
            cdm_table="mi_image_occurrence",
            display_name="StudyInstanceUID",
            required=True,
            aliases=("检查UID", "研究UID", "StudyUID", "study_uid", "study_instance_uid"),
            value_patterns=(("dicom_uid", 0.96),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="series_instance_uid",
            cdm_table="mi_image_occurrence",
            display_name="SeriesInstanceUID",
            required=False,
            aliases=("序列UID", "SeriesUID", "series_uid", "series_instance_uid"),
            value_patterns=(("dicom_uid", 0.86),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="modality_code",
            cdm_table="mi_image_occurrence",
            display_name="影像检查模态",
            required=True,
            aliases=("检查设备", "模态", "影像模态", "设备类型", "检查类型", "modality", "modality_code"),
            value_patterns=(("modality", 0.98),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="body_part_std_name",
            cdm_table="mi_image_occurrence",
            display_name="检查解剖部位",
            required=False,
            aliases=("检查部位", "解剖部位", "扫描部位", "部位", "body_part", "body_part_examined", "body_part_std_name"),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="laterality_std",
            cdm_table="mi_image_occurrence",
            display_name="解剖左右侧别",
            required=False,
            aliases=("侧别", "左右侧", "方位", "laterality", "laterality_std"),
            value_patterns=(("laterality", 0.95),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="raw_series_desc",
            cdm_table="mi_image_occurrence",
            display_name="原始序列描述",
            required=False,
            aliases=("序列描述", "序列名称", "检查项目描述", "series_desc", "series_description", "raw_series_desc"),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="contrast_phase",
            cdm_table="mi_image_occurrence",
            display_name="增强扫描期相",
            required=False,
            aliases=("增强期相", "扫描期相", "平扫增强", "contrast_phase", "phase"),
            value_patterns=(("contrast_phase", 0.94),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="slice_thickness_mm",
            cdm_table="mi_image_occurrence",
            display_name="扫描层厚(mm)",
            required=False,
            aliases=("层厚", "扫描层厚", "重建层厚", "slice_thickness", "thickness", "slice_thickness_mm"),
            value_patterns=(("value_with_length_unit", 0.96), ("numeric", 0.48)),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="instance_slice_count",
            cdm_table="mi_image_occurrence",
            display_name="序列图像层数",
            required=False,
            aliases=("图像层数", "序列层数", "切片数", "张数", "slice_count", "instance_count", "instance_slice_count"),
            value_patterns=(("integer", 0.50),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="dicomweb_wado_uri",
            cdm_table="mi_image_occurrence",
            display_name="DICOMweb WADO URI",
            required=False,
            aliases=("影像路径", "影像URI", "WADO地址", "dicom_uri", "wado_uri", "dicomweb_wado_uri"),
            value_patterns=(("uri", 0.94),),
        ),
        StandardFieldSpec(
            domain="PACS",
            target_field="rads_grade",
            cdm_table="mi_image_feature",
            display_name="RADS影像分级",
            required=False,
            aliases=("RADS分级", "肺结节分级", "乳腺分级", "rads", "rads_grade", "lung_rads", "bi_rads"),
            value_patterns=(("rads_grade", 0.98),),
        ),
    ),
}


def _normalize_header(text: str) -> str:
    return _HEADER_CLEAN_RE.sub("", (text or "").strip().lower())


def _char_bigrams(text: str) -> set[str]:
    if not text:
        return set()
    if len(text) == 1:
        return {text}
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _bigram_jaccard(a: str, b: str) -> float:
    set_a = _char_bigrams(a)
    set_b = _char_bigrams(b)
    if not set_a or not set_b:
        return 0.0
    inter = len(set_a & set_b)
    union = len(set_a | set_b)
    return inter / union if union else 0.0


def _extract_column_samples(
    headers: Sequence[str],
    sample_rows: Sequence[Mapping[str, Any] | Sequence[Any]] | None,
) -> dict[str, list[str]]:
    """同时兼容 dict 行与 sequence 行，抽取每列非空字符串样例值."""
    samples: dict[str, list[str]] = {h: [] for h in headers}
    if not sample_rows:
        return samples

    for row in sample_rows:
        if isinstance(row, Mapping):
            for h in headers:
                val = row.get(h)
                if val is not None:
                    s = str(val).strip()
                    if s:
                        samples[h].append(s)
        else:
            for idx, h in enumerate(headers):
                if idx < len(row) and row[idx] is not None:
                    s = str(row[idx]).strip()
                    if s:
                        samples[h].append(s)
    return samples


def _profile_sample_patterns(values: Sequence[str]) -> tuple[dict[str, float], str]:
    """计算列样例在预置医疗正则模式上的命中比例，并返回最显著特征名."""
    if not values:
        return {}, "no_samples"

    total = len(values)
    ratios: dict[str, float] = {}
    for pattern_name, regex in _PATTERN_REGEXES.items():
        hits = sum(1 for v in values if regex.match(v))
        if hits > 0:
            ratios[pattern_name] = hits / total

    # 优先挑更具信息量的专用医疗模式作为列主特征标签
    priority_order = (
        "id_card_18",
        "dicom_uid",
        "loinc",
        "icd10",
        "icd9_proc",
        "rads_grade",
        "modality",
        "uri",
        "value_with_lab_unit",
        "value_with_length_unit",
        "lab_unit",
        "datetime",
        "date",
        "gender",
        "visit_type",
        "abnormal_flag",
        "qualitative",
        "laterality",
        "contrast_phase",
        "blood_abo",
        "blood_rh",
        "department",
        "integer",
        "numeric",
    )
    dominant = "free_text"
    for p_name in priority_order:
        if ratios.get(p_name, 0.0) >= 0.5:
            dominant = p_name
            break
    return ratios, dominant


def _score_field_candidate(
    header: str,
    spec: StandardFieldSpec,
    pattern_ratios: Mapping[str, float],
    has_samples: bool,
) -> tuple[float, list[str]]:
    """融合别名精确/包含匹配 + bigram Jaccard 相似度 + 样例值正则分布给出 [0, 1] 置信度."""
    norm_h = _normalize_header(header)
    candidates_norm = [
        _normalize_header(spec.target_field),
        _normalize_header(spec.display_name),
        *(_normalize_header(a) for a in spec.aliases),
    ]
    candidates_norm = [c for c in candidates_norm if c]

    exact_score = 0.0
    contain_score = 0.0
    bigram_score = 0.0

    for cand in candidates_norm:
        if norm_h and norm_h == cand:
            exact_score = 1.0
            break
        if norm_h and len(norm_h) >= 2 and len(cand) >= 2:
            if norm_h in cand or cand in norm_h:
                overlap = min(len(norm_h), len(cand)) / max(len(norm_h), len(cand))
                contain_score = max(contain_score, 0.55 + 0.30 * overlap)
        bigram_score = max(bigram_score, _bigram_jaccard(norm_h, cand))

    name_score = max(exact_score, contain_score, bigram_score * 0.90)

    # 样例值正则匹配得分
    value_score = 0.0
    matched_pattern: str | None = None
    for pattern_name, weight in spec.value_patterns:
        ratio = pattern_ratios.get(pattern_name, 0.0)
        if ratio > 0:
            candidate_v = ratio * weight
            if candidate_v > value_score:
                value_score = candidate_v
                matched_pattern = pattern_name

    # 检测明显强类型互斥（例如样例全是 18 位身份证号，而候选字段期望日期/模态等）
    strong_exclusive = ("id_card_18", "dicom_uid", "modality", "icd10", "loinc", "lab_unit", "rads_grade")
    expected_pattern_names = {p for p, _ in spec.value_patterns}
    has_strong_conflict = False
    if has_samples and value_score == 0.0:
        for exclusive_p in strong_exclusive:
            if pattern_ratios.get(exclusive_p, 0.0) >= 0.8 and exclusive_p not in expected_pattern_names:
                has_strong_conflict = True
                break

    reasons: list[str] = []
    if exact_score >= 1.0:
        reasons.append("exact_alias")
    elif contain_score > 0.0 and contain_score >= bigram_score * 0.90:
        reasons.append(f"partial_alias:{contain_score:.2f}")
    elif bigram_score >= 0.20:
        reasons.append(f"bigram_jaccard:{bigram_score:.2f}")

    if matched_pattern and value_score >= 0.30:
        reasons.append(f"value_pattern:{matched_pattern}")

    # 三路融合评分（Noisy-OR 连续单调融合，杜绝分段阈值跃迁倒挂）
    if has_strong_conflict:
        reasons.append("value_type_warning")
        p_header = 0.72 if exact_score >= 1.0 else name_score * 0.48
        p_value = 0.0
    else:
        p_header = 0.92 * name_score
        p_value = 0.76 * value_score if has_samples else 0.0

    score = 1.0 - (1.0 - p_header) * (1.0 - p_value)

    return min(1.0, max(0.0, score)), reasons


def suggest_column_mappings(
    headers: Sequence[str],
    sample_rows: Sequence[Mapping[str, Any] | Sequence[Any]] | None = None,
    domain_hint: str | None = None,
    *,
    top_k: int = 3,
    auto_map_threshold: float = 0.45,
) -> dict[str, Any]:
    """智能推荐 CSV/XLSX 表头到 Doris CDM 标准字段的映射候选（每列 Top-3）与目标业务域.

    Args:
        headers: 原始表格列名列表。
        sample_rows: 可选样例行列表（支持 dict 列表或按列顺序的 list/tuple 列表）。
        domain_hint: 可选已知业务域提示（`HIS` / `LIS` / `PACS`），未指定时自动推断。
        top_k: 每列返回候选数，默认 3。
        auto_map_threshold: 自动写入 `recommended_template` 的最低置信度阈值。
    """
    normalized_hint: DomainCode | None = None
    if domain_hint is not None and str(domain_hint).strip():
        upper_hint = str(domain_hint).strip().upper()
        if upper_hint not in VALID_DOMAINS:
            raise ValueError(f"Unsupported domain_hint {domain_hint!r}; expected one of {VALID_DOMAINS}")
        normalized_hint = upper_hint  # type: ignore[assignment]

    header_list = [str(h) for h in headers]
    col_samples = _extract_column_samples(header_list, sample_rows)

    # 第一轮：在全三域上评估每列候选并统计域特有信号分，用于推断目标域
    raw_scores_by_col: dict[str, list[tuple[StandardFieldSpec, float, list[str]]]] = {}
    dominant_pattern_by_col: dict[str, str] = {}
    domain_scores: dict[DomainCode, float] = {"HIS": 0.0, "LIS": 0.0, "PACS": 0.0}

    for col in header_list:
        samples = col_samples[col]
        pattern_ratios, dominant_pattern = _profile_sample_patterns(samples)
        dominant_pattern_by_col[col] = dominant_pattern
        has_samples = bool(samples)

        col_candidates: list[tuple[StandardFieldSpec, float, list[str]]] = []
        best_domain_exclusive: dict[DomainCode, float] = {"HIS": 0.0, "LIS": 0.0, "PACS": 0.0}

        for domain in VALID_DOMAINS:
            for spec in STANDARD_FIELD_CATALOG[domain]:
                score, reasons = _score_field_candidate(col, spec, pattern_ratios, has_samples)
                col_candidates.append((spec, score, reasons))
                if spec.target_field not in _SHARED_KEY_FIELDS and score >= 0.45:
                    if score > best_domain_exclusive[domain]:
                        best_domain_exclusive[domain] = score

        for domain in VALID_DOMAINS:
            domain_scores[domain] += best_domain_exclusive[domain]

        raw_scores_by_col[col] = col_candidates

    if normalized_hint is not None:
        inferred_domain: DomainCode = normalized_hint
    else:
        inferred_domain = max(VALID_DOMAINS, key=lambda d: (domain_scores[d], d == "HIS"))

    domain_bonus = 0.08 if normalized_hint is not None else 0.06

    # 第二轮：结合目标域上下文加权并去重选出每列 Top-K 候选
    column_suggestions: list[dict[str, Any]] = []
    for col in header_list:
        adjusted: list[tuple[StandardFieldSpec, float, list[str]]] = []
        for spec, base_score, reasons in raw_scores_by_col[col]:
            if base_score <= 0.0:
                continue
            final_score = base_score
            final_reasons = list(reasons)
            if spec.domain == inferred_domain and base_score >= 0.25:
                final_score = min(1.0, base_score + domain_bonus)
                final_reasons.append(f"domain_context:{inferred_domain}")
            adjusted.append((spec, final_score, final_reasons))

        # 排序：先按分数降序，同分优先目标域、再优先必填字段
        adjusted.sort(
            key=lambda item: (
                round(item[1], 6),
                item[0].domain == inferred_domain,
                item[0].required,
            ),
            reverse=True,
        )

        # 按 target_field 去重保留最高分项（共享主键如 raw_patient_key 优先展示推断域下的定义）
        deduped: list[dict[str, Any]] = []
        seen_targets: set[str] = set()
        for spec, score, reasons in adjusted:
            if spec.target_field in seen_targets:
                continue
            seen_targets.add(spec.target_field)
            deduped.append(
                {
                    "target_field": spec.target_field,
                    "domain": spec.domain,
                    "cdm_table": spec.cdm_table,
                    "display_name": spec.display_name,
                    "required": spec.required,
                    "confidence": round(score, 4),
                    "match_reasons": reasons,
                }
            )
            if len(deduped) >= top_k:
                break

        top1 = deduped[0] if deduped else None
        recommended_target = (
            top1["target_field"]
            if top1 is not None and top1["confidence"] >= auto_map_threshold
            else None
        )
        column_suggestions.append(
            {
                "source_column": col,
                "detected_value_pattern": dominant_pattern_by_col[col],
                "recommended_target": recommended_target,
                "recommended_confidence": top1["confidence"] if top1 is not None else 0.0,
                "candidates": deduped,
            }
        )

    # 冲突消解：若多列推荐同一目标字段，优先分配给最高置信度列
    recommended_template: dict[str, str] = {}
    used_targets: set[str] = set()
    ranked_cols = sorted(
        column_suggestions,
        key=lambda item: item["recommended_confidence"],
        reverse=True,
    )
    for item in ranked_cols:
        target = item["recommended_target"]
        if target and target not in used_targets:
            recommended_template[item["source_column"]] = target
            used_targets.add(target)

    # 保持原列顺序输出推荐模板
    ordered_template = {
        col: recommended_template[col] for col in header_list if col in recommended_template
    }

    return {
        "inferred_domain": inferred_domain,
        "domain_hint_used": normalized_hint,
        "domain_scores": {d: round(domain_scores[d], 4) for d in VALID_DOMAINS},
        "column_suggestions": column_suggestions,
        "recommended_template": ordered_template,
    }


def _infer_domain_from_targets(targets: set[str]) -> DomainCode:
    best_domain: DomainCode = "HIS"
    best_hits = -1
    for domain in VALID_DOMAINS:
        domain_fields = {s.target_field for s in STANDARD_FIELD_CATALOG[domain]}
        exclusive_hits = len((targets & domain_fields) - _SHARED_KEY_FIELDS)
        total_hits = len(targets & domain_fields)
        score = exclusive_hits * 10 + total_hits
        if score > best_hits:
            best_hits = score
            best_domain = domain
    return best_domain


def apply_mapping_template(
    rows: Sequence[Mapping[str, Any]],
    column_mapping: Mapping[str, str | None],
    *,
    domain: str | None = None,
    required_fields: Sequence[str] | None = None,
) -> dict[str, Any]:
    """按人工确认保存的映射模板将原始 CSV/XLSX 行转换为标准字典，并统计未映射列与缺失必填字段.

    Args:
        rows: 原始数据行列表（每行为 `{原始列名: 原始值}`）。
        column_mapping: 字段映射模板 `{原始列名: 标准目标字段名}`；映射值为 `None` 或空串表示显式忽略。
        domain: 可选业务域（`HIS` / `LIS` / `PACS`），未指定时根据映射目标自动推断。
        required_fields: 可选自定义必填目标字段集合，缺省使用所属域 CDM 标准必填字段清单。
    """
    active_mapping: dict[str, str] = {}
    for src_col, target in column_mapping.items():
        if target is not None and str(target).strip():
            active_mapping[str(src_col)] = str(target).strip()

    mapped_target_set = set(active_mapping.values())

    resolved_domain: DomainCode
    if domain is not None and str(domain).strip():
        upper_domain = str(domain).strip().upper()
        if upper_domain not in VALID_DOMAINS:
            raise ValueError(f"Unsupported domain {domain!r}; expected one of {VALID_DOMAINS}")
        resolved_domain = upper_domain  # type: ignore[assignment]
    else:
        resolved_domain = _infer_domain_from_targets(mapped_target_set)

    if required_fields is not None:
        req_fields = list(dict.fromkeys(str(f).strip() for f in required_fields if str(f).strip()))
    else:
        req_fields = [s.target_field for s in STANDARD_FIELD_CATALOG[resolved_domain] if s.required]

    # 收集所有在原始行中出现但未有效映射的列（保持首次出现顺序）
    seen_source_cols: list[str] = []
    seen_set: set[str] = set()
    for row in rows:
        for col in row.keys():
            col_name = str(col)
            if col_name not in seen_set:
                seen_set.add(col_name)
                seen_source_cols.append(col_name)
    for col in column_mapping.keys():
        col_name = str(col)
        if col_name not in seen_set:
            seen_set.add(col_name)
            seen_source_cols.append(col_name)

    unmapped_columns = [c for c in seen_source_cols if c not in active_mapping]
    missing_required_fields = [f for f in req_fields if f not in mapped_target_set]

    mapped_rows: list[dict[str, Any]] = []
    row_missing_required: dict[int, list[str]] = {}
    valid_row_count = 0

    for idx, row in enumerate(rows):
        std_record: dict[str, Any] = {}
        for src_col, target_field in active_mapping.items():
            raw_val = row.get(src_col)
            if isinstance(raw_val, str):
                cleaned = raw_val.strip()
                std_record[target_field] = cleaned if cleaned else None
            else:
                std_record[target_field] = raw_val

        row_missing = [
            req
            for req in req_fields
            if req not in std_record or std_record[req] is None or std_record[req] == ""
        ]
        if row_missing:
            row_missing_required[idx] = row_missing
        else:
            valid_row_count += 1

        mapped_rows.append(std_record)

    return {
        "domain": resolved_domain,
        "required_fields": req_fields,
        "total_rows": len(rows),
        "valid_row_count": valid_row_count,
        "incomplete_row_count": len(rows) - valid_row_count,
        "mapped_rows": mapped_rows,
        "unmapped_columns": unmapped_columns,
        "missing_required_fields": missing_required_fields,
        "row_missing_required": row_missing_required,
    }
