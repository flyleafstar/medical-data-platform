"""PACS 医学影像序列协议智能标准化与质量检核模块 (对齐 OMOP MI-CDM).

解决医院真实痛点：
各厂家 CT/MR 设备技师手填的 SeriesDescription 命名极度杂乱（如 'LUNG 1.0', 'Chest Thin', 'C+ ART', 'T2_tse_dark-fluid_tra'），
无法直接用于专病检索与跨模态融合。本模块联合 DICOM 物理采集参数将其标准化为统一协议码，并自动校验缺层断层。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RawDicomSeriesMeta:
    study_instance_uid: str
    series_instance_uid: str
    modality: str
    body_part_examined: str
    series_description: str
    slice_thickness_mm: float | None
    contrast_bolus_agent: str | None
    instance_numbers: list[int]
    z_positions_mm: list[float] | None = None
    burned_in_annotation: str = "NO"


def normalize_dicom_series(meta: RawDicomSeriesMeta) -> dict[str, Any]:
    """根据 DICOM 模态 + 解剖部位 + 层厚 + 对比剂 + 原始描述文本推断标准协议编码与侧别."""
    mod = (meta.modality or "").upper().strip()
    desc = f"{meta.body_part_examined} {meta.series_description}".upper()
    agent = (meta.contrast_bolus_agent or "").strip().upper()
    has_contrast = agent not in ("", "NONE", "NO", "N/A", "UNKNOWN", "NO CONTRAST", "0") or any(
        k in desc for k in ("C+", "ENH", "增强", "ARTERIAL", "VENOUS", "动脉期", "静脉期")
    )
    thickness = meta.slice_thickness_mm

    # 1. 解剖部位与 RadLex 标准映射
    if any(k in desc for k in ("CHEST", "THORAX", "LUNG", "胸", "肺")):
        radlex_code, body_std = "RID1243", "胸部"
    elif any(k in desc for k in ("BRAIN", "HEAD", "CRANIAL", "头", "颅", "脑")):
        radlex_code, body_std = "RID9080", "头颅"
    elif any(k in desc for k in ("CORO", "CARDIAC", "HEART", "LAD", "冠脉", "心脏")):
        radlex_code, body_std = "RID1385", "心脏及冠状动脉"
    elif any(k in desc for k in ("ABDOMEN", "LIVER", "腹", "肝")):
        radlex_code, body_std = "RID56", "腹部"
    else:
        radlex_code, body_std = "RID39569", meta.body_part_examined or "未特指部位"

    # 2. 左右侧别识别 (支撑跨模态侧别冲突质控)
    if re.search(r"\bLEFT\b|左", desc) and not re.search(r"\bRIGHT\b|右", desc):
        laterality = "LEFT"
    elif re.search(r"\bRIGHT\b|右", desc) and not re.search(r"\bLEFT\b|左", desc):
        laterality = "RIGHT"
    elif any(k in desc for k in ("BILAT", "双侧", "双肺", "双眼")):
        laterality = "BILATERAL"
    else:
        laterality = "UNPAIRED"

    # 3. 增强期相识别
    if not has_contrast:
        phase = "NON_CONTRAST"
    elif any(k in desc for k in ("ART", "动脉期")):
        phase = "ARTERIAL"
    elif any(k in desc for k in ("VEN", "PORTAL", "静脉期", "门脉期")):
        phase = "VENOUS"
    elif any(k in desc for k in ("DELAY", "延迟期")):
        phase = "DELAYED"
    else:
        phase = "CONTRAST_UNSPECIFIED"

    # 4. 标准序列协议归一
    if mod == "CT" and body_std == "胸部":
        is_thin = thickness is not None and thickness <= 1.5
        if not has_contrast and is_thin:
            proto_code, proto_name = "CT_CHEST_PLAIN_THIN", f"胸部CT平扫薄层重建({thickness}mm)"
        elif not has_contrast:
            proto_code, proto_name = "CT_CHEST_PLAIN_STD", f"胸部CT常规平扫({thickness or 5.0}mm)"
        else:
            proto_code, proto_name = f"CT_CHEST_ENH_{phase}", f"胸部CT增强扫描({phase})"
    elif mod == "MR" and body_std == "头颅":
        if "FLAIR" in desc or "DARK-FLUID" in desc:
            proto_code, proto_name = "MR_BRAIN_T2_FLAIR", "头颅MR T2压水序列(FLAIR)"
        elif "DWI" in desc or "DIFF" in desc:
            proto_code, proto_name = "MR_BRAIN_DWI", "头颅MR弥散加权序列(DWI)"
        elif "SWI" in desc:
            proto_code, proto_name = "MR_BRAIN_SWI", "头颅MR磁敏感加权序列(SWI)"
        else:
            proto_code, proto_name = "MR_BRAIN_ROUTINE", "头颅MR常规序列"
    elif mod in ("XA", "CT") and body_std == "心脏及冠状动脉":
        proto_code, proto_name = f"{mod}_CORONARY_ANGIO", f"冠状动脉{mod}造影序列"
    else:
        proto_code = f"{mod}_{radlex_code}_{phase}"
        proto_name = f"{body_std}{mod}标准序列"

    # 5. 序列层连续性/缺层质检 (校验 InstanceNumber 是否连续且层数充足)
    sorted_inst = sorted(set(meta.instance_numbers))
    missing_slices: list[int] = []
    if len(sorted_inst) >= 2:
        expected = set(range(sorted_inst[0], sorted_inst[-1] + 1))
        missing_slices = sorted(expected - set(sorted_inst))
    # 零实例不可能证明连续；这里仍只是编号检查，不是几何完整性验证。
    continuity_pass = bool(sorted_inst) and len(missing_slices) == 0

    needs_pixel_ocr_scrub = meta.burned_in_annotation.upper() == "YES" or mod in ("US", "ES", "DX")

    return {
        "study_instance_uid": meta.study_instance_uid,
        "series_instance_uid": meta.series_instance_uid,
        "modality_code": mod,
        "radlex_body_part_code": radlex_code,
        "body_part_std_name": body_std,
        "laterality_std": laterality,
        "contrast_phase": phase,
        "std_protocol_code": proto_code,
        "std_protocol_name": proto_name,
        "slice_thickness_mm": thickness,
        "instance_slice_count": len(sorted_inst),
        "slice_continuity_pass": continuity_pass,
        "continuity_check_basis": "INSTANCE_NUMBERS_ONLY",
        "geometry_verified": False,
        "continuity_status": "NO_INSTANCES" if not sorted_inst else ("PASS" if continuity_pass else "MISSING_INSTANCES"),
        "missing_instance_numbers": missing_slices,
        "requires_pixel_burn_scrub": needs_pixel_ocr_scrub,
    }
