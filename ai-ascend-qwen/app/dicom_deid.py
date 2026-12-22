"""DICOM 元数据规则处理与像素处理计划（不是完整文件脱敏验证器）.

面向医院 PACS 多模态入湖场景，提供可独立测试的元数据处理能力：
1. PS3.15 标准敏感 Tag 脱敏规约（覆盖 30+ 常见直接/准标识符及私有奇数群组 Tag），支持
   REMOVE / EMPTY / HASH_UID / SHIFT_DATE 四类标准动作；
2. 确定性 DICOM UID 重映射（HMAC-SHA256 -> 合规数字点分 UID，长度 <= 64 字符），
   保证同租户下 Study / Series / FrameOfReference 跨序列关联不断裂；
3. 保距日期偏移（Retain Longitudinal Temporal Information Modified Dates Option），
   保持患者历次检查的时间间隔与诊疗时序完整性；
4. 像素烧录隐私擦除计划生成（基于 Modality 与 BurnedInAnnotation 评估风险并给出四角 ROI 掩码坐标）；
5. DICOM Part 10 文件 128 字节前导区与 `DICM` 魔数检查。

本模块不读取/重写 DICOM 文件、不检查或擦除像素，也不证明完整 PS3.15 合规。
规则处理后必须经过实际文件与像素检查；不会自行宣布隐私已验证清除。
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal

DeidAction = Literal["REMOVE", "EMPTY", "HASH_UID", "SHIFT_DATE"]

DEFAULT_UID_ROOT_PREFIX = "1.2.826.0.1.3680043.10.910"
DICOM_UID_MAX_LENGTH = 64

_UID_REGEX = re.compile(r"^(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))*$")
_TAG_CODE_REGEX = re.compile(r"^\(?([0-9A-Fa-f]{4}),\s*([0-9A-Fa-f]{4})\)?$")
_DICOM_DATE_COMPACT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_DICOM_DATE_SEP_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_DICOM_DATETIME_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})(\d{2}(?:\d{2}(?:\d{2}(?:\.\d{1,6})?)?)?(?:[+-]\d{4})?)$"
)
_ISO_DATETIME_RE = re.compile(
    r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})([T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})?)$"
)

# 影像模态像素烧录风险分级
_HIGH_RISK_BURN_MODALITIES = frozenset({"US", "ES", "SC", "DX", "CR", "DR", "MG", "XC", "OT"})
_MEDIUM_RISK_BURN_MODALITIES = frozenset({"XA", "RF", "NM", "PT"})


@dataclass(frozen=True)
class DicomTagRule:
    """单条 DICOM PS3.15 Tag 脱敏规则定义."""

    keyword: str
    tag: str
    action: DeidAction
    profile_code: str
    description: str


# DICOM PS3.15 Annex E 核心敏感 Tag 清单 (35 项标准 Tag，覆盖患者/机构/医师/日期/UID)
PS315_TAG_RULES: dict[str, DicomTagRule] = {
    rule.keyword: rule
    for rule in (
        # --- 患者直接身份与人口学敏感标识 (Group 0010) ---
        DicomTagRule("PatientName", "(0010,0010)", "EMPTY", "Z", "患者姓名置空"),
        DicomTagRule("PatientID", "(0010,0020)", "EMPTY", "Z", "原始院内患者ID置空(由外层注入EMPI)"),
        DicomTagRule("IssuerOfPatientID", "(0010,0021)", "REMOVE", "X", "患者ID签发机构移除"),
        DicomTagRule("PatientBirthDate", "(0010,0030)", "EMPTY", "Z", "精确出生日期置空防止高龄重识别"),
        DicomTagRule("PatientBirthTime", "(0010,0032)", "REMOVE", "X", "出生时间移除"),
        DicomTagRule("OtherPatientIDs", "(0010,1000)", "REMOVE", "X", "其他患者号移除"),
        DicomTagRule("OtherPatientNames", "(0010,1001)", "REMOVE", "X", "患者曾用名移除"),
        DicomTagRule("PatientAddress", "(0010,1040)", "REMOVE", "X", "患者住址移除"),
        DicomTagRule("PatientMotherBirthName", "(0010,1060)", "REMOVE", "X", "母亲姓氏移除"),
        DicomTagRule("PatientTelephoneNumbers", "(0010,2154)", "REMOVE", "X", "患者联系电话移除"),
        DicomTagRule("PatientComments", "(0010,4000)", "REMOVE", "X", "患者自由文本备注移除"),
        DicomTagRule("EthnicGroup", "(0010,2160)", "REMOVE", "X", "民族/族群移除"),
        # --- 机构、设备与医护人员标识 (Group 0008 / 0018 / 0032) ---
        DicomTagRule("InstitutionName", "(0008,0080)", "REMOVE", "X/Z/D", "医院机构名称移除"),
        DicomTagRule("InstitutionAddress", "(0008,0081)", "REMOVE", "X", "医院机构地址移除"),
        DicomTagRule("InstitutionalDepartmentName", "(0008,1040)", "REMOVE", "X", "检查科室名称移除"),
        DicomTagRule("ReferringPhysicianName", "(0008,0090)", "EMPTY", "Z", "申请医师姓名置空"),
        DicomTagRule("ReferringPhysicianAddress", "(0008,0092)", "REMOVE", "X", "申请医师地址移除"),
        DicomTagRule("ReferringPhysicianTelephoneNumbers", "(0008,0094)", "REMOVE", "X", "申请医师电话移除"),
        DicomTagRule("PerformingPhysicianName", "(0008,1050)", "REMOVE", "X", "执行医师姓名移除"),
        DicomTagRule("NameOfPhysiciansReadingStudy", "(0008,1060)", "REMOVE", "X", "阅片医师姓名移除"),
        DicomTagRule("OperatorsName", "(0008,1070)", "REMOVE", "X/D", "技师操作员姓名移除"),
        DicomTagRule("RequestingPhysician", "(0032,1032)", "REMOVE", "X", "开单医师移除"),
        DicomTagRule("StationName", "(0008,1010)", "REMOVE", "X/Z/D", "设备工作站名移除"),
        DicomTagRule("DeviceSerialNumber", "(0018,1000)", "REMOVE", "X/Z/D", "设备序列号移除"),
        # --- 检查流水与保距日期时间 (Group 0008 / 0020 / 0040) ---
        DicomTagRule("AccessionNumber", "(0008,0050)", "EMPTY", "Z", "检查申请单号置空"),
        DicomTagRule("StudyID", "(0020,0010)", "EMPTY", "Z", "检查ID置空"),
        DicomTagRule("StudyDate", "(0008,0020)", "SHIFT_DATE", "Z/D", "检查日期保距偏移"),
        DicomTagRule("SeriesDate", "(0008,0021)", "SHIFT_DATE", "X/D", "序列日期保距偏移"),
        DicomTagRule("AcquisitionDate", "(0008,0022)", "SHIFT_DATE", "X/Z/D", "采集日期保距偏移"),
        DicomTagRule("ContentDate", "(0008,0023)", "SHIFT_DATE", "Z/D", "内容日期保距偏移"),
        DicomTagRule("InstanceCreationDate", "(0008,0012)", "SHIFT_DATE", "X/D", "实例创建日期保距偏移"),
        DicomTagRule("AcquisitionDateTime", "(0008,002A)", "SHIFT_DATE", "X/Z/D", "采集日期时间保距偏移"),
        DicomTagRule("PerformedProcedureStepStartDate", "(0040,0244)", "SHIFT_DATE", "X/D", "操作开始日期保距偏移"),
        # --- 全局唯一标识符重映射 (HASH_UID，保障跨序列拓扑一致) ---
        DicomTagRule("StudyInstanceUID", "(0020,000D)", "HASH_UID", "U", "检查实例UID确定性重映射"),
        DicomTagRule("SeriesInstanceUID", "(0020,000E)", "HASH_UID", "U", "序列实例UID确定性重映射"),
        DicomTagRule("SOPInstanceUID", "(0008,0018)", "HASH_UID", "U", "SOP实例UID确定性重映射"),
        DicomTagRule("FrameOfReferenceUID", "(0020,0052)", "HASH_UID", "U", "参考坐标系UID确定性重映射"),
        DicomTagRule("MediaStorageSOPInstanceUID", "(0002,0003)", "HASH_UID", "U", "文件头媒体存储SOP实例UID重映射"),
        DicomTagRule("ReferencedSOPInstanceUID", "(0008,1155)", "HASH_UID", "U", "引用SOP实例UID确定性重映射"),
        DicomTagRule("ConcatenationUID", "(0020,9161)", "HASH_UID", "U", "拼接序列UID确定性重映射"),
    )
}

_TAG_CODE_TO_RULE: dict[str, DicomTagRule] = {
    rule.tag.upper(): rule for rule in PS315_TAG_RULES.values()
}


def _normalize_tag_code(key: str) -> str | None:
    """将 `(0010,0010)` 或 `0010,0010` 归一化为大写 `(GGGG,EEEE)`."""
    match = _TAG_CODE_REGEX.match(key.strip())
    if not match:
        return None
    return f"({match.group(1).upper()},{match.group(2).upper()})"


def _is_private_dicom_tag(key: str) -> bool:
    """判断是否为 DICOM 私有标签（奇数群组号，如 (0009,0010) / (0029,1010)）."""
    match = _TAG_CODE_REGEX.match(key.strip())
    if not match:
        return False
    group_num = int(match.group(1), 16)
    return (group_num % 2) == 1


def remap_dicom_uid(
    raw_uid: str,
    tenant_salt: str,
    root_prefix: str = DEFAULT_UID_ROOT_PREFIX,
) -> str:
    """基于 HMAC-SHA256 将原始 DICOM UID 确定性重映射为合规 UID（长度 <= 64，仅含数字与点）.

    同一租户盐值 (`tenant_salt`) 与同一 `raw_uid` 在不同序列/影像实例中恒定输出相同 UID，
    保证 `StudyInstanceUID` / `SeriesInstanceUID` / `FrameOfReferenceUID` 拓扑关系不破坏。
    """
    cleaned_uid = (raw_uid or "").strip()
    if not cleaned_uid:
        raise ValueError("raw_uid must be a non-empty string")
    if not tenant_salt or not tenant_salt.strip():
        raise ValueError("tenant_salt must be a non-empty string")

    prefix = (root_prefix or "").strip().strip(".")
    if not prefix or not _UID_REGEX.match(prefix):
        raise ValueError(f"Invalid DICOM UID root_prefix: {root_prefix!r}")

    available_digits = DICOM_UID_MAX_LENGTH - len(prefix) - 1
    if available_digits < 12:
        raise ValueError(
            f"root_prefix is too long ({len(prefix)} chars); at least 12 suffix digits are required"
        )

    digest = hmac.new(
        tenant_salt.encode("utf-8"),
        cleaned_uid.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    numeric_hash = str(int.from_bytes(digest, byteorder="big")).lstrip("0") or "1"
    suffix = numeric_hash[:available_digits]
    remapped = f"{prefix}.{suffix}"

    if len(remapped) > DICOM_UID_MAX_LENGTH or not _UID_REGEX.match(remapped):
        raise RuntimeError(f"Generated invalid DICOM UID: {remapped!r}")
    return remapped


def _shift_dicom_date_value(raw_value: Any, date_shift_days: int) -> tuple[str, bool]:
    """对 DICOM DA / DT 及常见 ISO 日期执行保距天级偏移.

    返回 `(偏移后字符串, 是否成功解析偏移)`；若输入为空返回 `("", True)`，
    若格式不可识别则出于隐私安全返回 `("", False)`。
    """
    if raw_value is None:
        return "", True
    text = str(raw_value).strip()
    if not text:
        return "", True

    delta = timedelta(days=date_shift_days)

    # 1. 标准 DICOM DA: YYYYMMDD
    m = _DICOM_DATE_COMPACT_RE.match(text)
    if m:
        try:
            shifted = date(int(m.group(1)), int(m.group(2)), int(m.group(3))) + delta
            return shifted.strftime("%Y%m%d"), True
        except ValueError:
            return "", False

    # 2. 标准 DICOM DT: YYYYMMDDHHMMSS(.ffffff)(±ZZZZ)
    m = _DICOM_DATETIME_RE.match(text)
    if m:
        try:
            shifted = date(int(m.group(1)), int(m.group(2)), int(m.group(3))) + delta
            return f"{shifted.strftime('%Y%m%d')}{m.group(4)}", True
        except ValueError:
            return "", False

    # 3. 常见分隔日期: YYYY-MM-DD / YYYY/MM/DD / YYYY.MM.DD
    m = _DICOM_DATE_SEP_RE.match(text)
    if m:
        try:
            shifted = date(int(m.group(1)), int(m.group(2)), int(m.group(3))) + delta
            return shifted.strftime("%Y-%m-%d"), True
        except ValueError:
            return "", False

    # 4. ISO 日期时间: YYYY-MM-DD HH:MM:SS 或 YYYY-MM-DDTHH:MM:SS
    m = _ISO_DATETIME_RE.match(text)
    if m:
        try:
            shifted = date(int(m.group(1)), int(m.group(2)), int(m.group(3))) + delta
            return f"{shifted.strftime('%Y-%m-%d')}{m.group(4)}", True
        except ValueError:
            return "", False

    # 兜底尝试 fromisoformat
    try:
        dt = datetime.fromisoformat(text)
        return (dt + delta).isoformat(), True
    except ValueError:
        return "", False


def _parse_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(float(str(value).strip()))
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _get_tag_value(tags: Mapping[str, Any], keyword: str, code: str) -> Any:
    """统一 Keyword 与数字 Tag 的读取；冲突输入拒绝继续，避免漏判。"""
    found = [
        value for key, value in tags.items()
        if key == keyword or (isinstance(key, str) and _normalize_tag_code(key) == code)
    ]
    if found and any(value != found[0] for value in found[1:]):
        raise ValueError(f"Conflicting DICOM representations for {keyword}")
    return found[0] if found else None


def _build_pixel_scrub_plan(tags: Mapping[str, Any]) -> dict[str, Any]:
    """生成待复核的像素处理建议；四角坐标不是已完成擦除的证明。"""
    modality = str(_get_tag_value(tags, "Modality", "(0008,0060)") or "").upper().strip()
    burned_in_raw = str(_get_tag_value(tags, "BurnedInAnnotation", "(0028,0301)") or "").upper().strip()
    rows = _parse_positive_int(_get_tag_value(tags, "Rows", "(0028,0010)"), default=512)
    cols = _parse_positive_int(_get_tag_value(tags, "Columns", "(0028,0011)"), default=512)

    trigger_reasons: list[str] = []
    if burned_in_raw in {"YES", "Y", "TRUE", "1"}:
        trigger_reasons.append("BurnedInAnnotation=YES")
    if modality in _HIGH_RISK_BURN_MODALITIES:
        trigger_reasons.append(f"HIGH_RISK_MODALITY:{modality}")
    elif modality in _MEDIUM_RISK_BURN_MODALITIES and burned_in_raw != "NO":
        trigger_reasons.append(f"MEDIUM_RISK_MODALITY_UNVERIFIED:{modality}")

    requires_scrub = bool(trigger_reasons)
    if not requires_scrub:
        risk_level = "LOW"
    elif burned_in_raw in {"YES", "Y", "TRUE", "1"} or modality in {"US", "ES", "SC"}:
        risk_level = "HIGH"
    else:
        risk_level = "MEDIUM"

    mask_rois: list[dict[str, Any]] = []
    if requires_scrub:
        # 超声/内镜/截屏常见顶部信息栏与四角大面积文字烧录，采用更大覆盖比例
        if modality in {"US", "ES", "SC"}:
            w_ratio, h_ratio = 0.35, 0.14
        else:
            w_ratio, h_ratio = 0.28, 0.12

        roi_w = max(1, min(cols, int(round(cols * w_ratio))))
        roi_h = max(1, min(rows, int(round(rows * h_ratio))))

        corners = (
            ("top_left", 0, 0, roi_w, roi_h),
            ("top_right", max(0, cols - roi_w), 0, roi_w, roi_h),
            ("bottom_left", 0, max(0, rows - roi_h), roi_w, roi_h),
            ("bottom_right", max(0, cols - roi_w), max(0, rows - roi_h), roi_w, roi_h),
        )
        for region, x, y, w, h in corners:
            mask_rois.append(
                {
                    "region": region,
                    "x": x,
                    "y": y,
                    "width": w,
                    "height": h,
                    "normalized": {
                        "x": round(x / cols, 4),
                        "y": round(y / rows, 4),
                        "width": round(w / cols, 4),
                        "height": round(h / rows, 4),
                    },
                }
            )

    return {
        "requires_pixel_scrub": requires_scrub,
        "risk_level": risk_level,
        "trigger_reasons": trigger_reasons,
        "modality": modality or "UNKNOWN",
        "burned_in_annotation": burned_in_raw or "UNSPECIFIED",
        "image_dimensions": {"rows": rows, "columns": cols},
        "recommended_method": "CORNER_MASK_AND_VL_OCR_VERIFY" if requires_scrub else "NONE",
        "mask_rois": mask_rois,
        "requires_pixel_review": True,
        "pixel_processing_completed": False,
        "verification_status": "NOT_RUN",
    }


def deidentify_dicom_metadata(
    tags: Mapping[str, Any],
    tenant_salt: str,
    date_shift_days: int,
    *,
    uid_root_prefix: str = DEFAULT_UID_ROOT_PREFIX,
) -> dict[str, Any]:
    """递归处理元数据、日期与 UID，并输出尚未执行的像素处理计划。

    支持 Mapping / list / tuple 组成的元数据树，保留输入的键名形式。
    这份规则清单不是完整 DICOM 文件解析器；未知标签仍需进一步审核。

    Args:
        tags: 原始 DICOM 元数据键值对（键支持标准 Keyword 或 `(GGGG,EEEE)` 格式）。
        tenant_salt: 租户级脱敏密钥盐值，用于确定性 UID 重映射。
        date_shift_days: 患者级保距日期偏移天数（可正可负）。
        uid_root_prefix: 企业注册 OID 根前缀，默认 `DEFAULT_UID_ROOT_PREFIX`。

    Returns:
        包含 `deidentified_tags`、`audit_summary`、`pixel_scrub_plan` 的结果字典。
    """
    if not tenant_salt or not tenant_salt.strip():
        raise ValueError("tenant_salt must be a non-empty string")
    if isinstance(date_shift_days, bool) or not isinstance(date_shift_days, int):
        raise TypeError("date_shift_days must be an int")

    deid_tags: dict[str, Any] = {}
    removed_tags: list[str] = []
    removed_private_tags: list[str] = []
    emptied_tags: list[str] = []
    remapped_uid_tags: list[str] = []
    shifted_date_tags: list[str] = []
    fallback_empty_date_tags: list[str] = []
    preserved_tags: list[str] = []

    def walk_value(value: Any, path: str, depth: int) -> Any:
        if depth > 64:
            raise ValueError("DICOM metadata nesting exceeds 64 levels")
        if isinstance(value, Mapping):
            return walk_tags(value, path, depth + 1)
        if isinstance(value, (list, tuple)):
            cleaned = [walk_value(item, f"{path}[{idx}]", depth + 1) for idx, item in enumerate(value)]
            return tuple(cleaned) if isinstance(value, tuple) else cleaned
        return value

    def walk_tags(node: Mapping[str, Any], path: str, depth: int) -> dict[str, Any]:
        cleaned: dict[str, Any] = {}
        for key, value in node.items():
            if not isinstance(key, str):
                raise TypeError("DICOM metadata keys must be keywords or string tag codes")
            tag_path = f"{path}.{key}" if path else key
            normalized_code = _normalize_tag_code(key)
            rule = PS315_TAG_RULES.get(key) or _TAG_CODE_TO_RULE.get(normalized_code)
            if key == "PatientIdentityRemoved" or normalized_code == "(0012,0062)":
                cleaned[key] = "NO"
            elif key == "DeidentificationMethod" or normalized_code == "(0012,0063)":
                cleaned[key] = "METADATA_RULES_ONLY_PENDING_FILE_AND_PIXEL_REVIEW"
            elif rule is not None:
                if rule.action == "REMOVE":
                    removed_tags.append(tag_path)
                elif rule.action == "EMPTY":
                    cleaned[key] = ""
                    emptied_tags.append(tag_path)
                elif rule.action == "HASH_UID":
                    raw_text = "" if value is None else str(value).strip()
                    if raw_text:
                        cleaned[key] = remap_dicom_uid(raw_text, tenant_salt, uid_root_prefix)
                        remapped_uid_tags.append(tag_path)
                    else:
                        cleaned[key] = ""
                        emptied_tags.append(tag_path)
                elif rule.action == "SHIFT_DATE":
                    cleaned[key], parsed_ok = _shift_dicom_date_value(value, date_shift_days)
                    (shifted_date_tags if parsed_ok else fallback_empty_date_tags).append(tag_path)
            elif _is_private_dicom_tag(key):
                removed_private_tags.append(tag_path)
            else:
                cleaned[key] = walk_value(value, tag_path, depth)
                preserved_tags.append(tag_path)
        return cleaned

    deid_tags = walk_tags(tags, "", 0)
    # 元数据规则完成不等于完整文件/像素已通过，不能沿用输入的 YES 声明。
    deid_tags["PatientIdentityRemoved"] = "NO"
    deid_tags["DeidentificationMethod"] = "METADATA_RULES_ONLY_PENDING_FILE_AND_PIXEL_REVIEW"

    pixel_scrub_plan = _build_pixel_scrub_plan(tags)

    audit_summary = {
        "profile": "DICOM_METADATA_RULES_MODIFIED_DATES",
        "total_input_tags": len(tags),
        "total_output_tags": len(deid_tags),
        "date_shift_days": date_shift_days,
        "removed_tags": removed_tags,
        "removed_private_tags": removed_private_tags,
        "emptied_tags": emptied_tags,
        "remapped_uid_tags": remapped_uid_tags,
        "shifted_date_tags": shifted_date_tags,
        "fallback_empty_date_tags": fallback_empty_date_tags,
        "preserved_tags_count": len(preserved_tags),
        "metadata_rules_applied": True,
        "verification_status": "PENDING_FILE_AND_PIXEL_REVIEW",
        "phi_clean_verified": False,
    }

    return {
        "deidentified_tags": deid_tags,
        "audit_summary": audit_summary,
        "pixel_scrub_plan": pixel_scrub_plan,
    }


def inspect_dicom_preamble(raw_bytes: bytes | bytearray | memoryview) -> dict[str, Any]:
    """校验 DICOM Part 10 文件 128 字节前导区 + `DICM` 4 字节魔数及基础安全异常."""
    if not isinstance(raw_bytes, (bytes, bytearray, memoryview)):
        raise TypeError("raw_bytes must be bytes-like")

    data = bytes(raw_bytes)
    byte_len = len(data)
    if byte_len < 132:
        return {
            "is_valid_dicom_part10": False,
            "has_valid_magic": False,
            "byte_length": byte_len,
            "magic_bytes_hex": "",
            "preamble_all_zero": False,
            "suspicious_executable_header": False,
            "reason": f"Payload too short ({byte_len} bytes); DICOM Part 10 requires >= 132 bytes",
        }

    preamble = data[:128]
    magic = data[128:132]
    has_magic = magic == b"DICM"
    preamble_all_zero = preamble == (b"\x00" * 128)
    # 防范 CVE-2019-11687 类型的 DICOM/PE 或 DICOM/ELF 聚形文件攻击
    suspicious_exec = preamble.startswith((b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe"))

    if not has_magic:
        reason = f"Invalid DICOM magic bytes at offset 128: expected 4449434d ('DICM'), got {magic.hex()}"
    elif suspicious_exec:
        reason = "Valid DICM magic found, but 128-byte preamble contains suspicious executable header"
    else:
        reason = "Valid DICOM Part 10 preamble and DICM magic"

    return {
        "is_valid_dicom_part10": has_magic,
        "has_valid_magic": has_magic,
        "byte_length": byte_len,
        "magic_bytes_hex": magic.hex(),
        "preamble_all_zero": preamble_all_zero,
        "suspicious_executable_header": suspicious_exec,
        "reason": reason,
    }
