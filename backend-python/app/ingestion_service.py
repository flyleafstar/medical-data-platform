"""医生本地科研数据上传、ZIP/文件夹解压分拣、智能字段映射与入库服务.

直接复用 ai-ascend-qwen/app 中的 field_mapper / dicom_deid / dicom_normalizer 生产算法模块。
"""

from __future__ import annotations

import base64
import datetime as dt
import math
import io
import json
import re
import zipfile
import uuid
from pathlib import Path
from typing import Any

from pypdf import PdfWriter

from app import asset_events, file_inputs, intake_gate, mimic_import, study_intake
from app.dicom_input import MAX_DECODED_BYTES, inspect_dicom
from app.slide_service import SLIDE_EXTENSIONS, inspect_slide
from app.ai_bridge import load_ai_module
from app.crypto_utils import normalize_date_str, now_str, sm3_hex
from app.batch_index import fingerprint
from app.db import ResearchDatabase
from app.governance import RequestError
from app.lab_replay import LabReplay, valid_identifier
from app.lab_reference import valid_loinc
from app.lab_reports import LIS_FIELDS, reference_bounds, standalone_reports
from app.upload_store import UploadStore
from app.dicom_pathology_utils import (
    build_dicom_part10_bytes,
    build_pathology_slide_svg,
)

_dicom_deid = load_ai_module("dicom_deid")
_dicom_norm = load_ai_module("dicom_normalizer")
_field_mapper = load_ai_module("field_mapper")

remap_dicom_uid = _dicom_deid.remap_dicom_uid
RawDicomSeriesMeta = _dicom_norm.RawDicomSeriesMeta
normalize_dicom_series = _dicom_norm.normalize_dicom_series
suggest_column_mappings = _field_mapper.suggest_column_mappings

MAX_UPLOAD_BYTES = 128 * 1024 * 1024

# 将 ai-ascend-qwen/field_mapper 的 CDM 标准字段名和常见别名统一映射回本地贴源表字段
VISIT_ALIASES = ["syxh", "visit_occurrence_id", "visit_no", "visit_id", "就诊编号", "就诊号", "就诊流水号"]
SOURCE_FIELDS = {
    "source_system": ["source_system", "source_namespace", "sourcesystem", "来源系统编号", "来源系统"],
    "source_org": ["source_org", "source_organization", "来源机构编号", "来源机构"],
}


def visit_source(row, mapping, skipped, *, require_org=False):
    # 主动忽略有值的归属列不等于来源未提供，不能据此退回默认来源。
    if any(row[k] and (not row.get(selected) or (ignored and row[k] != row[selected]))
           for k, selected, ignored in skipped):
        return None
    system, org = (row[mapping[k]].strip() if k in mapping else None for k in SOURCE_FIELDS)
    if system is None and org is None:
        return ""
    if not system or (require_org and not org):
        return None
    if any(intake_gate.is_missing(v) or not valid_identifier(v) for v in (system, org) if v is not None):
        return None
    return fingerprint([org, system])


HIS_FIELD_MAP = {
    **SOURCE_FIELDS,
    "syxh": [*VISIT_ALIASES, "流水号"],
    "zyhm": ["zyhm", "zyhm_or_mzhm", "inpatient_no", "住院号", "门诊号", "病案号"],
    "visit_type": ["visit_type", "visit_type_std", "就诊类型", "类别"],
    "pat_name": ["pat_name", "patient_name", "name", "姓名", "患者姓名"],
    "id_card": ["id_card", "person_id", "idcard", "sfzh", "patient_id", "患者编号", "患者ID", "身份证号", "证件号"],
    "sex_name": ["sex_name", "gender_std", "sex", "gender", "性别"],
    "birth_date": ["birth_date", "birthday", "出生日期"],
    "age": ["age", "年龄"],
    "phone": ["phone", "mobile", "tel", "电话", "手机号"],
    "address": ["address", "addr", "住址"],
    "dept_name": ["dept_name", "dept", "department", "科室", "就诊科室"],
    "admit_date": ["admit_date", "visit_start_date", "admission_date", "admit_time", "入院时间", "入院日期", "就诊日期"],
    "discharge_date": ["discharge_date", "visit_end_date", "discharge_time", "出院时间", "出院日期"],
    "local_diag_code": ["local_diag_code", "primary_icd10_code", "diag_code", "icd_code", "诊断编码"],
    "local_diag_name": ["local_diag_name", "primary_icd10_name", "diag_name", "diagnosis", "诊断", "主诊断"],
    "diag_laterality": ["diag_laterality", "laterality", "laterality_std", "侧别", "解剖侧别"],
    "local_proc_code": ["local_proc_code", "primary_proc_icd9", "proc_code", "手术编码"],
    "local_proc_name": ["local_proc_name", "primary_proc_name", "proc_name", "procedure", "手术", "手术操作"],
}

LIS_FIELD_MAP = {
    **LIS_FIELDS,
    **SOURCE_FIELDS,
    "source_record_id": ["source_record_id", "sourcerecordid", "来源记录号", "来源记录ID", "来源记录编号"],
    "lab_id": ["lab_id", "measurement_id", "检验号", "检验流水号"],
    "syxh": VISIT_ALIASES,
    "pat_id_card": ["pat_id_card", "id_card", "person_id", "sfzh", "patient_id", "患者编号", "患者ID", "身份证号"],
    "exam_date": ["exam_date", "measure_time_shifted", "test_date", "exam_time", "report_date", "检验时间", "检验日期", "报告日期"],
    "local_code": ["local_code", "item_code", "项目编码", "检验编码"],
    "loinc_code": ["loinc_code", "loinc", "来源LOINC编码"],
    "loinc_std_name": ["loinc_std_name", "来源LOINC名称"],
    "local_name": ["local_name", "local_item_name", "item_name", "test_name", "检验名称", "检验项目", "项目名称"],
    "val": ["val", "value_as_number", "value", "result", "检验结果", "结果", "结果值", "定量值"],
    "unit": ["unit", "unit_std", "单位", "计量单位"],
    "ref_range": ["ref", "ref_range", "reference", "参考范围", "参考值"],
}

PACS_FIELD_MAP = {
    "pacs_id": ["pacs_id", "image_occurrence_id", "study_id", "检查号", "影像号"],
    "syxh": VISIT_ALIASES,
    "pat_id_card": ["pat_id_card", "id_card", "person_id", "sfzh", "patient_id", "患者编号", "患者ID", "身份证号"],
    "study_date": ["study_date", "exam_date", "检查日期"],
    "study_uid": ["study_uid", "study_instance_uid", "studyinstanceuid", "检查实例UID"],
    "series_uid": ["series_uid", "series_instance_uid", "seriesinstanceuid", "序列实例UID"],
    "modality": ["modality", "modality_code", "影像模态", "模态"],
    "raw_series_desc": ["raw_series_desc", "series_desc", "series_description", "序列描述", "序列名"],
    "body_part": ["body_part", "body_part_std_name", "解剖部位", "部位", "检查部位"],
    "laterality": ["laterality", "laterality_std", "侧别"],
    "slice_thickness_mm": ["slice_thickness_mm", "slice_thickness", "层厚"],
    "slice_count": ["slice_count", "instance_slice_count", "slices", "帧数", "层数"],
    "findings": ["findings", "影像所见", "检查所见", "所见", "检查描述", "报告所见"],
    "impression": ["impression", "影像印象", "诊断意见", "影像诊断", "检查结论", "报告结论"],
}


EMR_FIELD_MAP = {
    "syxh": VISIT_ALIASES,
    "pat_id_card": LIS_FIELD_MAP["pat_id_card"],
    "doc_date": ["doc_date", "document_date", "note_date", "文书日期"],
    "raw_text": ["raw_text", "note_text", "document_text", "deid_clean_text", "文书正文", "病历正文"],
}
FIELD_MAPS = {"HIS":HIS_FIELD_MAP, "LIS":LIS_FIELD_MAP, "PACS":PACS_FIELD_MAP, "EMR":EMR_FIELD_MAP}
DATES = {"HIS":"admit_date", "LIS":"exam_date", "PACS":"study_date", "EMR":"doc_date"}


def canonical(domain, field):
    """将历史模板的 CDM 路径与当前的字段名归一到同一组可执行目标。"""
    key = field.split(".")[-1].strip().lower()
    key = {"raw_patient_key":"id_card", "raw_visit_or_acc_no":"syxh",
           "event_time_raw": DATES[domain], "dept_std_name":"dept_name"}.get(key, key)
    return next((name for name, aliases in FIELD_MAPS[domain].items() if key == name or
                 key in (a.lower() for a in aliases)), "")


def validated_mapping(domain, columns):
    if not isinstance(domain, str) or domain not in FIELD_MAPS or not isinstance(columns, list) or not 1 <= len(columns) <= 512:
        raise ValueError("请选择有效的数据域和字段")
    mapped, targets = {}, set()
    for item in columns:
        if not isinstance(item, dict) or not all(isinstance(item.get(k,""), str) for k in ("sourceColumn","targetField")):
            raise ValueError("映射列应为字段名")
        raw = item.get("sourceColumn", "").strip()
        target = item.get("targetField", "").strip()
        field = canonical(domain, target) if target else ""
        if not raw or raw in mapped or target and not field:
            raise ValueError("请检查重复源列和不属于当前数据域的目标字段")
        if field in targets:
            raise ValueError(f"多列指向 {field}，请只保留一列")
        mapped[raw] = field
        if field:
            targets.add(field)
    if DATES[domain] not in targets or len(targets) < 2 or (domain == "EMR" and "raw_text" not in targets):
        raise ValueError(f"请映射 {DATES[domain]} 和至少一个业务字段，文书必须含正文")
    return mapped


def _safe_rel_path(raw_path: str) -> str:
    cleaned = (raw_path or "").replace("\\", "/").strip()
    if cleaned.startswith("/") or ".." in cleaned.split("/") or "\0" in cleaned:
        raise ValueError("上传文件包含无效路径")
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    return "/".join(parts)


def _should_skip_entry(rel_path: str) -> bool:
    if not rel_path or rel_path.endswith("/"):
        return True
    for part in rel_path.split("/"):
        if part == "__MACOSX" or part.startswith("._") or part in (".DS_Store", "Thumbs.db"):
            return True
    return False


def _match_alias_map(headers: list[str], alias_map: dict[str, list[str]], custom_mapping: dict[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """结合用户保存的映射模板和内置别名表，返回 {标准字段: 原始列名}, [未映射列名]."""
    lookup = {a.lower().strip():key for key, aliases in alias_map.items() for a in [key, *aliases]}
    custom = custom_mapping or {}
    mapped = {}
    # Explicit selections win even when the inferred column appears first. Empty means skip.
    for col in sorted(headers, key=lambda c: c not in custom):
        target = lookup.get(custom.get(col, col).lower().strip())
        if target and target not in mapped:
            mapped[target] = col
    unmapped = [col for col in headers if col not in mapped.values()]
    return mapped, unmapped


_IDENTITY_FIELDS = {"syxh": "就诊号", "id_card": "患者编号", "pat_id_card": "患者编号",
                    "source_system": "来源系统", "source_org": "来源机构"}


def _identity_columns(headers, domain, custom, field):
    aliases = {a.lower() for a in FIELD_MAPS[domain][field]}
    columns = [c for c in headers if custom.get(c, c).strip().lower() in aliases]
    chosen = [c for c in columns if c in custom]
    if len(chosen) > 1:
        raise ValueError(f"多个字段被指定为{_IDENTITY_FIELDS[field]}，请只选择一列")
    return chosen or columns


def _detect_csv_domain(
    headers: list[str],
    sample_rows: list[dict[str, str]],
    filename: str,
    custom_mapping: dict[str, str] | None = None,
    domain: str = "",
) -> tuple[str, dict[str, str], list[str], dict[str, Any]]:
    his_m, his_u = _match_alias_map(headers, HIS_FIELD_MAP, custom_mapping)
    lis_m, lis_u = _match_alias_map(headers, LIS_FIELD_MAP, custom_mapping)
    pacs_m, pacs_u = _match_alias_map(headers, PACS_FIELD_MAP, custom_mapping)

    # 同时运行 ai-ascend-qwen 的智能字段推荐引擎产出 Top-3 建议供前端字段映射向导展示
    ai_suggest = suggest_column_mappings(headers=headers, sample_rows=sample_rows[:8])

    if domain:
        mapped, skipped = _match_alias_map(headers, FIELD_MAPS[domain], custom_mapping)
        return domain, mapped, skipped, ai_suggest
    emr, ignored = _match_alias_map(headers, EMR_FIELD_MAP, custom_mapping)
    if "doc_date" in emr and "raw_text" in emr:
        return "EMR", emr, ignored, ai_suggest
    low = filename.lower()
    scores = {
        "HIS": len(his_m.keys() - SOURCE_FIELDS.keys()) + (2 if any(k in low for k in ("his", "visit", "就诊", "病案")) else 0),
        "LIS": len(lis_m.keys() - SOURCE_FIELDS.keys() - {"source_record_id", "method"})
               + (2 if any(k in low for k in ("lis", "lab", "检验")) else 0),
        "PACS": len(pacs_m) + (2 if any(k in low for k in ("pacs", "dicom", "image", "影像")) else 0),
    }
    if "study_date" in pacs_m and any(k in pacs_m for k in ("study_uid", "modality", "series_uid", "findings", "impression")):
        scores["PACS"] += 4
    if "exam_date" in lis_m and ("val" in lis_m or "loinc_code" in lis_m):
        scores["LIS"] += 4
    best = max(scores, key=lambda k: scores[k])
    raw_hits = {"HIS": len(his_m), "LIS": len(lis_m), "PACS": len(pacs_m)}[best]

    if best == "HIS" and raw_hits >= 2 and any(k in his_m for k in ("pat_name", "local_diag_name", "admit_date", "dept_name", "syxh")):
        return "HIS", his_m, his_u, ai_suggest
    if best == "LIS" and raw_hits >= 2 and any(k in lis_m for k in ("local_name", "val", "lab_id", "local_code")):
        return "LIS", lis_m, lis_u, ai_suggest
    if best == "PACS" and raw_hits >= 2 and any(k in pacs_m for k in ("modality", "raw_series_desc", "study_uid", "pacs_id", "findings", "impression")):
        return "PACS", pacs_m, pacs_u, ai_suggest
    return "UNMAPPED_TABLE", {}, list(headers), ai_suggest


def _required_date(raw: str, field: str) -> str:
    normalized = normalize_date_str(raw, "")
    if not normalized:
        raise ValueError(f"{field}缺失或格式无效，请核对字段映射和日期")
    return normalized


def _stage_zip_bytes(zip_bytes: bytes, dest_dir: Path, store: UploadStore, root_dest_dir: Path | None = None, start_bytes: int = 0) -> list[dict[str, Any]]:
    if len(zip_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"上传压缩包超过上限（{MAX_UPLOAD_BYTES // (1024 * 1024)}MB）")
    dest_dir.mkdir(parents=True, exist_ok=True)
    base_root = (root_dest_dir or dest_dir).resolve()
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("上传的不是有效的 ZIP 压缩包") from exc

    staged: list[dict[str, Any]] = []
    with zf:
        total_uncompressed = start_bytes
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = _safe_rel_path(info.filename)
            if _should_skip_entry(rel):
                continue
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_UPLOAD_BYTES:
                raise ValueError("解压后的文件总量超过 128 MiB 限制")
            raw = zf.read(info)
            out_path = (dest_dir / rel).resolve()
            if not out_path.is_relative_to(base_root) or out_path.exists():
                raise ValueError("压缩包文件路径重复或无效")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            store.write(out_path, raw)
            rel_from_batch = out_path.relative_to(base_root).as_posix()
            # 对于大型 DICOM 帧仅保留前 16KB 头部在内存中供快速分拣，避免数百帧 CT 常驻内存
            ext_low = out_path.suffix.lower()
            mem_bytes = raw[:16384] if ext_low in (".dcm", ".dicom", ".ima") else raw
            staged.append({"relative_path": rel_from_batch, "size": len(raw),
                           "bytes": mem_bytes, "path": out_path})
    return staged


def _stage_file_items(file_items: list[dict[str, Any]], dest_dir: Path, store: UploadStore) -> list[dict[str, Any]]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_dest = dest_dir.resolve()
    staged: list[dict[str, Any]] = []
    total = 0
    for item in file_items:
        rel = _safe_rel_path(str(item.get("relative_path") or item.get("name") or ""))
        if _should_skip_entry(rel):
            continue
        raw = item.get("bytes")
        if raw is None:
            enc = item.get("encoding", "base64")
            content = item.get("content", "")
            raw = base64.b64decode(content) if enc == "base64" and content else str(content).encode("utf-8")
        # 如果上传的单个文件本身是 ZIP，自动展开其内部多模态文件，并保持相对于批次根目录的真实路径
        if Path(rel).suffix.lower() == ".zip":
            sub_dir = dest_dir / Path(rel).stem
            if not sub_dir.resolve().is_relative_to(resolved_dest):
                raise ValueError("压缩包路径无效")
            unpacked = _stage_zip_bytes(raw, sub_dir, store, root_dest_dir=resolved_dest, start_bytes=total)
            total += sum(entry["size"] for entry in unpacked)
            staged.extend(unpacked)
            continue
        total += len(raw)
        if total > MAX_UPLOAD_BYTES:
            raise ValueError(f"批量上传体积超过上限（{MAX_UPLOAD_BYTES // (1024 * 1024)}MB）")
        out_path = (dest_dir / rel).resolve()
        if not out_path.is_relative_to(resolved_dest) or out_path.exists():
            raise ValueError("上传文件路径重复或无效")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        store.write(out_path, raw)
        ext_low = out_path.suffix.lower()
        mem_bytes = raw[:16384] if ext_low in (".dcm", ".dicom", ".ima") else raw
        staged.append({"relative_path": rel, "size": len(raw), "bytes": mem_bytes, "path": out_path})
    return staged


def preview_csv_headers_with_ai(
    headers: list[str],
    sample_rows: list[dict[str, Any]] | None = None,
    domain_hint: str | None = None,
) -> dict[str, Any]:
    """调用 ai-ascend-qwen/field_mapper.py 并融合本地贴源别名表，对医生待上传 CSV 表头提供实时智能映射建议."""
    result = suggest_column_mappings(headers=headers, sample_rows=sample_rows or [], domain_hint=domain_hint)
    detected_domain = domain_hint or result.get("inferred_domain") or "HIS"
    if not domain_hint:
        exact, _, _, _ = _detect_csv_domain(headers, sample_rows or [], "")
        if exact in FIELD_MAPS:
            detected_domain = exact
    if detected_domain not in FIELD_MAPS:
        detected_domain = "HIS"
    alias_lookup = FIELD_MAPS[detected_domain]
    local_mapped, _ = _match_alias_map(headers, alias_lookup)
    ambiguous = {key for key in _IDENTITY_FIELDS if key in local_mapped
                 and len(_identity_columns(headers, detected_domain, {}, key)) > 1}
    col_to_local = {orig: std for std, orig in local_mapped.items()}

    items = []
    sample0 = (sample_rows or [{}])[0] if sample_rows else {}
    for col_entry in result.get("column_suggestions", []):
        col = col_entry["source_column"]
        cands = col_entry.get("candidates", [])
        top = cands[0] if cands else None
        local_hit = col_to_local.get(col)
        field = col_entry.get("recommended_target") or (top["target_field"] if top and top["confidence"]>=0.60 else "")
        target_field = local_hit or canonical(detected_domain, field)
        if target_field in ambiguous or (target_field == "syxh" and detected_domain != "HIS" and col.strip() == "流水号"):
            target_field = ""
        if not local_hit and (target_field in local_mapped or any(i["targetField"] == target_field for i in items)):
            target_field = ""
        conf = 0.98 if local_hit else (round(top["confidence"], 3) if top else 0.0)
        cand_list = [
            {
                "targetField": c["target_field"],
                "displayName": c.get("display_name", c["target_field"]),
                "domain": c.get("domain", detected_domain),
                "confidence": round(c["confidence"], 3),
                "reasons": c.get("match_reasons", []),
            }
            for c in cands[:3]
        ]
        if local_hit and not any(c["targetField"] == local_hit for c in cand_list):
            cand_list.insert(0, {"targetField": local_hit, "displayName": local_hit, "domain": detected_domain, "confidence": 0.98, "reasons": ["local_alias_exact"]})

        items.append(
            {
                "sourceColumn": col,
                "sampleValue": str(sample0.get(col, "")),
                "targetField": target_field,
                "autoMatched": bool(target_field and conf >= 0.60),
                "confidence": conf,
                "candidates": cand_list[:3],
            }
        )
    domain_scores = result.get("domain_scores") or {}
    return {
        "detectedDomain": detected_domain,
        "domainConfidence": round(float(domain_scores.get(detected_domain, 0.9)), 3),
        "mappings": items,
        "recommendedTemplate": {i["sourceColumn"]: i["targetField"] for i in items if i["targetField"]},
    }


def verified_visits(conn, tid, visits):
    """仅在检验缺患者键时核实就诊所属的主索引，不能借用待纠错的身份。"""
    from app import identity
    groups, unresolved = identity.assignments(conn, tid, visits)
    blocked = identity.conflicted(conn, tid, groups)
    return {v["syxh"] for digest, rows in groups.items() if identity.person(digest) not in blocked
            for v in rows if valid_identifier(v["syxh"]) and valid_identifier(v["id_card"])
            and identity.episode_id(tid, v["syxh"]) not in unresolved}


def same_visit(lab, stay, verified, same_package):
    source = lab["visit_source"]
    if (stay["archived"] or intake_gate.is_missing(stay["id_card"]) or source is None or stay["visit_source"] is None
            or source and stay["visit_source"] and source != stay["visit_source"]):
        return False
    if lab["pat_id_card"]:
        return lab["pat_id_card"] == stay["id_card"]
    # 没有患者键时，只接受同包未标来源的配对，或明确相同的来源。时间不能与已知住院证据矛盾。
    if lab["syxh"] not in verified or source != stay["visit_source"] or (not source and not same_package):
        return False
    at, start, end = lab["observed"], stay["admitted"], stay["discharged"]
    # 旧库未保存的入院时刻不能按当日零点推定。
    if (not start or intake_gate.date_value(start) != stay["admit_date"]
            or intake_gate.date_value(end) != stay["discharge_date"] or not intake_gate.date_value(at)):
        return False
    return not (intake_gate.earlier(at, start) or intake_gate.earlier(end, at))


def separate_labs(conn, tid, labs, existing, incoming, holds, profile):
    visits = {key:v for key,v in existing.items() if v["channel"] != "ASSET"}
    visits.update((v["syxh"],dict(v, archived=False, channel="OFFLINE_PACKAGE_ZIP")) for v in incoming
                  if "visit_source" in v)
    verified = (verified_visits(conn,tid,list(visits.values()))
                if any(not lab["pat_id_card"] and lab["syxh"] in visits for lab in labs) else set())
    linked = []
    for lab in labs:
        if lab.get("source_record_id", "").startswith("MIMIC_IV:"):
            linked.append(lab)
            continue
        visit, patient = lab["syxh"], lab["pat_id_card"]
        stay = visits.get(visit)
        if not profile:  # 旧科研库不支持问题行复核，归属矛盾时整批拒绝
            if stay and not same_visit(lab, stay, verified, visit not in existing):
                raise ValueError("检验的患者与就诊归属不符，请核对患者编号和来源")
            linked.append(lab)
            continue
        reason = intake_gate.lab_issue(lab)
        if not reason:
            if (patient or not stay) and intake_gate.is_missing(patient):
                reason = "PATIENT"
            elif lab["visit_source"] is None or visit and intake_gate.is_missing(visit):
                reason = "CONFLICT"
            elif stay and (stay["channel"] == "MIMIC_IV" or not same_visit(lab, stay, verified, visit not in existing)):
                reason = "CONFLICT"
            elif profile != "lis" and not stay:
                reason = "VISIT" if visit else "WINDOW"
        if not reason:
            linked.append(lab)
            continue
        holds.append((lab["lab_id"],reason,lab["source_row"],patient,lab["observed"],lab))
    return linked


def insert_lab(conn, tenant_id, batch_id, lb, ts):
    inserted = conn.execute(
        """
        INSERT INTO raw_labs (
            lab_id, tenant_id, batch_id, syxh, pat_id_card, exam_date, local_code, local_name,
            loinc_code, loinc_std_name, val, val_text, unit, ref_range, range_low, range_high, abnormal_flag, created_at, source_record_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(tenant_id, source_record_id) WHERE source_record_id <> '' DO NOTHING
        """,
        (
            lb["lab_id"], tenant_id, batch_id, lb["syxh"], lb["pat_id_card"], lb["exam_date"],
            lb["local_code"], lb["local_name"], lb["loinc_code"], lb["loinc_std_name"], lb["val"],
            lb["val_text"], lb["unit"], lb["ref_range"], lb["range_low"], lb["range_high"], lb["abnormal_flag"], ts,
            lb.get("source_record_id", ""),
        ),
    )
    if not inserted.rowcount:
        raise ValueError("该科研库已导入相同的检验记录编号，已取消本批导入")


def ingest_uploaded_files(
    db: ResearchDatabase,
    tenant_id: str,
    file_items: list[dict[str, Any]],
    package_name: str,
    source_dept: str = "医生个人科研队列",
    source_type: str = "UPLOAD_ZIP",
    has_foreign_apply_no: bool = False,
    template_id: str | None = None,
    template_name: str = "",
    custom_mapping_override: dict[str, str] | None = None,
    operator: str = "林主治医师",
    profile: str = "",
    header: int = 1,
    preflight: bool = False,
    conflicts: dict | None = None,
    gate_mode: str = "isolate",
) -> dict[str, Any]:
    """真实落盘、解压、分拣解析多模态文件，并持久化写入 SQLite 科研库."""
    if not file_items:
        raise ValueError("未收到任何可解析的文件")
    if gate_mode not in ("isolate", "reject"):
        raise ValueError("请选择隔离问题行或整批拒绝")
    if profile not in ("", "general", "lis", "ar", "ny"):
        raise ValueError("请核对适配方式")
    if profile in ("ar","ny"):
        header = 2 if profile == "ar" else 1

    ts = now_str()
    with db.session() as conn:
        batch_id = f"BATCH_{dt.datetime.now():%Y%m%d}_{uuid.uuid4().hex}"

        # Folder, API and template uploads to a project use the same quarantine as preflight.
        if not profile and conn.execute("SELECT 1 FROM project_spaces WHERE tenant_id=?",(tenant_id,)).fetchone():
            profile = "general"
        # 若指定了模板 ID，读取其列映射规则
        custom_map = custom_mapping_override or {}
        if not isinstance(custom_map, dict) or not all(isinstance(v, str) for v in custom_map.values()):
            raise ValueError("手工字段映射格式不正确")
        resolved_tpl_name = template_name
        template_domain = ""
        strict = applied = False
        if template_id:
            tpl = conn.execute("SELECT * FROM mapping_templates WHERE template_id=? AND tenant_id=?",
                               (template_id, tenant_id)).fetchone()
            if not tpl or custom_map:
                raise ValueError("字段模板不存在于当前科研库，或与手工覆盖冲突")
            template_domain, resolved_tpl_name = tpl["source_domain"], tpl["template_name"]
            columns = json.loads(tpl["mappings_json"])
            custom_map = validated_mapping(template_domain, columns)
            strict = columns[0].get("strict") is True

        dest_dir = db.uploads_root / tenant_id / batch_id
        dest_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
        db.track_upload(dest_dir)
        staged_files = _stage_file_items(file_items, dest_dir, db.upload_store)
        if not staged_files:
            raise ValueError("压缩包或目录中未找到有效数据文件")

        expanded = file_inputs.expand_tables(staged_files)
        existing = {}
        for visit in conn.execute("""
            SELECT v.id, v.syxh, v.id_card, v.zyhm, v.channel, v.visit_type, v.visit_source, v.admit_date,
                   v.discharge_date, v.pat_name, v.sex_name, v.birth_date,
                   coalesce(t.admitted,v.open_admitted) AS admitted, t.discharged, b.archived
            FROM raw_visits v LEFT JOIN visit_times t USING(tenant_id,syxh)
            LEFT JOIN work_batches b ON b.tenant_id=v.tenant_id AND b.item_id=v.batch_id
            WHERE v.tenant_id=?""", (tenant_id,)):
            if visit["syxh"] in existing:
                raise ValueError("就诊编号存在多个归属，停止接入并核对来源")
            existing[visit["syxh"]] = visit
        project = bool(conn.execute("SELECT 1 FROM project_spaces WHERE tenant_id=?", (tenant_id,)).fetchone())
        visit_patients = {key: r["id_card"] for key,r in existing.items() if r["channel"] != "ASSET"}

        manifest: list[dict[str, Any]] = []
        unmapped_report: list[dict[str, Any]] = []
        modalities_found: set[str] = set()

        new_visits: list[dict[str, Any]] = []
        new_labs: list[dict[str, Any]] = []
        replay = None
        new_emrs: list[dict[str, Any]] = []
        new_pacs: list[dict[str, Any]] = []

        raw_text_docs: list[dict[str, Any]] = []
        dcm_files: list[dict[str, Any]] = []
        remaining_dicom = MAX_DECODED_BYTES
        pathology_files: list[dict[str, Any]] = []

        paired = profile in ("ar","ny")
        sheets, holds, events = [], [], []
        existing_mimic = {key for key, row in existing.items() if row["channel"] == "MIMIC_IV"}
        staged_files, mimic_stats = mimic_import.collect(
            staged_files, batch_id, new_visits, new_labs, manifest, visit_patients, modalities_found, existing_mimic,
            holds if profile else None
        )
        for idx, sf in enumerate(file_inputs.logical_files(staged_files, expanded, header)):
            rel = sf["relative_path"]
            ext = sf.get("table_ext") or Path(rel).suffix.lower()
            raw_bytes: bytes = sf["bytes"]
            size = sf["size"]

            if ext in (".csv", ".tsv", ".xlsx", ".xls"):
                lines = sf.get("lines", [])
                headers, rows = sf.get("table") or file_inputs.parse_csv(raw_bytes, ext, header, lines)
                if Path(rel).name.lower().removesuffix(".gz") == "research_events.csv":
                    if events or header != 1 or not rows or set(headers) != {"patient_id","visit_id","kind","code","event_time","value"}:
                        raise ValueError("每批限一张非空的 research_events.csv，请核对标准表头")
                    events = rows
                    manifest.append(dict(relativePath=rel, ext=ext, size=size, modality="HIS", researchEvents=True,
                        mappingStatus="MAPPED", headers=headers, headerRow=1, unmappedColumns=[], rowCount=len(rows),
                        detail=f"科研事件表 · 同批住院关联 {len(rows)} 条，按批准范围用于变量取值"))
                    continue
                if paired:
                    sheets.append((sf,headers,rows))
                    continue
                name = sf.get("sheet", Path(rel).name)
                use = bool(custom_map) and all(c in headers for c, target in custom_map.items() if target)
                if use and strict and set(headers) != set(custom_map):
                    raise ValueError("表头与所选模板不一致，未导入。请核对新增或缺失的列")
                domain, col_map, unmapped, ai_suggest = _detect_csv_domain(
                    headers, rows, name, custom_map if use else None, template_domain if use else "")
                applied |= use and domain != "UNMAPPED_TABLE"
                # 就诊号和患者编号均须整表一致，不能逐行猜测或用首列掩盖冲突。
                skipped = []
                for field, label in _IDENTITY_FIELDS.items():
                    if use and domain in ("HIS", "LIS") and field in FIELD_MAPS[domain]:
                        chosen = col_map.get(field)
                        skipped.extend((c, chosen, c in custom_map)
                                       for c in _identity_columns(headers, domain, {}, field) if c != chosen)
                    if field not in col_map:
                        continue
                    keys = _identity_columns(headers, domain, custom_map if use else {}, field)
                    if len(keys) > 1:
                        for i, row in enumerate(rows):
                            if any(row[c] != row[keys[0]] for c in keys[1:]):
                                raise ValueError(f"{domain} 表第 {lines[i]} 行{label}列不一致，请用模板明确选择一列")
                if unmapped:
                    unmapped_report.append(
                        {
                            "file": f"{rel} · {name}" if "sheet" in sf else rel,
                            "domain": domain,
                            "columns": unmapped,
                            "suggestions": ai_suggest.get("recommended_template", {}),
                        }
                    )

                if domain == "HIS":
                    modalities_found.add("HIS")
                    added = 0
                    for r_idx, row in enumerate(rows):
                        def _v(f: str, default: str = "") -> str:
                            c = col_map.get(f)
                            return (row.get(c) or "").strip() if c else default

                        syxh, id_card = _v("syxh"), _v("id_card")
                        if profile:
                            if intake_gate.is_missing(syxh) or intake_gate.is_missing(id_card):
                                raise ValueError(f"就诊表第 {lines[r_idx]} 行缺少有效的就诊号或患者编号，请核对来源和字段映射")
                            admit, disch, birth = intake_gate.visit_dates(
                                _v("admit_date"), _v("discharge_date"), _v("birth_date"), lines[r_idx])
                        else:
                            syxh = syxh or f"{batch_id}_V{idx}_{r_idx + 1:02d}"
                            id_card = id_card or f"UNLINKED_{batch_id}_{idx}_{r_idx}"
                            admit = _required_date(_v("admit_date"), "就诊日期")
                            raw_end = _v("discharge_date")
                            disch = _required_date(raw_end, "出院日期") if raw_end else ""
                            birth = normalize_date_str(_v("birth_date"), "")
                        if syxh in visit_patients:
                            raise ValueError(f"就诊表第 {lines[r_idx]} 行就诊编号已存在，不能自动改号后关联其他记录")

                        sex_raw = _v("sex_name")
                        sex_name = ("女" if sex_raw.upper() in ("女", "F", "2", "FEMALE")
                                    else "男" if sex_raw.upper() in ("男", "M", "1", "MALE") else "未知")
                        try:
                            age_val = int(_v("age").removesuffix("岁"))
                        except ValueError:
                            age_val = -1
                        diag_name = _v("local_diag_name") or "未知"
                        lat = _v("diag_laterality").upper()
                        if lat not in ("LEFT", "RIGHT", "BILATERAL", "UNPAIRED"):
                            if "左" in diag_name:
                                lat = "LEFT"
                            elif "右" in diag_name:
                                lat = "RIGHT"
                            elif "双" in diag_name:
                                lat = "BILATERAL"
                            else:
                                lat = "UNPAIRED"

                        visit_patients[syxh] = id_card
                        new_visits.append(
                            {
                                "id": f"V_{batch_id}_{idx}_{r_idx + 1:03d}",
                                "syxh": syxh,
                                "visit_source": visit_source(row, col_map, skipped),
                                "source_table": f"{package_name}:{Path(rel).name}",
                                "visit_type": {"门诊": "OUTPATIENT", "OUTPATIENT": "OUTPATIENT",
                                               "住院": "INPATIENT", "INPATIENT": "INPATIENT"}.get(_v("visit_type").upper(), "UNKNOWN"),
                                "zyhm": _v("zyhm"),
                                "pat_name": _v("pat_name"),
                                "id_card": id_card,
                                "sex_name": sex_name,
                                "birth_date": birth,
                                "age": age_val,
                                "phone": _v("phone"),
                                "address": _v("address"),
                                "dept_name": _v("dept_name") or "未知",
                                "admit_date": admit,
                                "admitted": _v("admit_date"), "discharged": _v("discharge_date"),
                                "discharge_date": disch,
                                "local_diag_code": _v("local_diag_code"),
                                "local_diag_name": diag_name,
                                "diag_laterality": lat,
                                "local_proc_code": _v("local_proc_code"),
                                "local_proc_name": _v("local_proc_name"),
                            }
                        )
                        added += 1
                    manifest.append(
                        {
                            "relativePath": rel,
                            "ext": ext,
                            "size": size,
                            "modality": "HIS",
                            "mappingStatus": "PARTIAL_MAPPED" if unmapped else "MAPPED",
                            "headers": headers,
                            "unmappedColumns": unmapped,
                            "rowCount": added,
                            "detail": f"HIS 就诊表，入库 {added} 例" + (f"（{len(unmapped)} 列待映射）" if unmapped else ""),
                        }
                    )

                elif domain == "LIS":
                    modalities_found.add("LIS")
                    for key in ("source_system", "source_record_id"):
                        aliases = {a.lower() for a in LIS_FIELD_MAP[key]}
                        if sum(c.lower() in aliases and not (use and c in custom_map) for c in headers) > 1:
                            raise ValueError(f"多列对应{LIS_FIELD_MAP[key][-1]}，请用模板指定唯一列")
                    replay = replay or LabReplay(conn, tenant_id, batch_id, conflicts)
                    table = 1 + sum(bool(f["headers"]) for f in manifest)
                    added = 0
                    for r_idx, row in enumerate(rows):
                        def _l(f: str, default: str = "") -> str:
                            c = col_map.get(f)
                            return (row.get(c) or "").strip() if c else default

                        raw_val = _l("val")
                        num_val = float(raw_val) if intake_gate.NUMBER.fullmatch(raw_val) else None
                        invalid = ""
                        if num_val is not None and not math.isfinite(num_val):
                            if not profile:
                                raise ValueError("检验数值超出有效范围")
                            num_val, invalid = None, "NUMBER"
                        elif profile and num_val is None and raw_val not in ("", "___") and (
                                re.fullmatch(r"[+-]?(nan|inf|infinity)", raw_val, re.I)
                                or col_map.get("val", "").lower() in ("value_as_number","定量值")):
                            invalid = "NUMBER"
                        local_name = _l("local_name") or _l("loinc_std_name") or "未命名检验项"
                        local_code = _l("local_code")
                        loinc_code = _l("loinc_code")
                        if loinc_code and not valid_loinc(loinc_code):
                            if not profile:
                                raise ValueError("来源 LOINC 格式错误，请将本地检验编码映射至 local_code")
                            invalid = "LOINC"
                        ref_range = _l("ref_range", "-")
                        try:
                            bounds = re.sub("[至—–]","~",ref_range) if profile else ref_range
                            r_low, r_high, abn = reference_bounds(num_val, bounds, _l("range_low"),
                                                                  _l("range_high"), _l("abnormal_flag"))
                        except ValueError:
                            if not profile:
                                raise
                            r_low, r_high, abn, invalid = None, None, "UNKNOWN", "REFERENCE"
                        visit, patient = _l("syxh"), _l("pat_id_card")
                        # 仅跨批补号要求完整机构和系统，沿用原指纹核对明示身份与同包来源。
                        source = visit_source(row, col_map, skipped, require_org=not patient and visit in existing)
                        lab = {
                            "lab_id": f"{batch_id}_L{idx}_{r_idx + 1:03d}",
                            "syxh": visit,
                            "visit_source": source,
                            "pat_id_card": patient,
                            "exam_date": intake_gate.date_value(_l("exam_date")) if profile else _required_date(_l("exam_date"), "检验日期"),
                            "report": _l("report_id"),
                            "observed": _l("exam_date"), "source_row": lines[r_idx],
                            "source_table": table, "invalid": invalid,
                            "local_code": local_code,
                            "local_name": local_name,
                            "loinc_code": loinc_code or "LOINC-UNMAPPED",
                            "loinc_std_name": _l("loinc_std_name") or local_name,
                            "val": num_val,
                            "val_text": raw_val,
                            "unit": _l("unit"),
                            "ref_range": ref_range,
                            "range_low": r_low,
                            "range_high": r_high,
                            "abnormal_flag": abn,
                        }
                        if replay.accept(lab, row, col_map, unmapped, table):
                            new_labs.append(lab)
                            added += 1
                    manifest.append(
                        {
                            "relativePath": rel,
                            "ext": ext,
                            "size": size,
                            "modality": "LIS",
                            "mappingStatus": "PARTIAL_MAPPED" if unmapped else "MAPPED",
                            "headers": headers,
                            "unmappedColumns": unmapped,
                            "rowCount": len(rows),
                            "detail": f"LIS 检验表，原表 {len(rows)} 条，跳过重复 {len(rows)-added} 条"
                                      + (f"（{len(unmapped)} 列待映射）" if unmapped else ""),
                        }
                    )

                elif domain == "PACS":
                    modalities_found.add("PACS")
                    added = 0
                    for r_idx, row in enumerate(rows):
                        def _p(f: str, default: str = "") -> str:
                            c = col_map.get(f)
                            return (row.get(c) or "").strip() if c else default

                        line = lines[r_idx]
                        if profile and all(intake_gate.is_missing(_p(k), "item") for k in
                                           ("modality", "study_uid", "series_uid", "raw_series_desc", "findings", "impression")):
                            raise ValueError(f"影像索引第 {line} 行缺少可核对的影像信息，请核对原表或映射")
                        mod = (_p("modality") or "OT").upper()
                        raw_desc = _p("raw_series_desc") or f"{mod}_SERIES"
                        body_raw = _p("body_part")
                        try:
                            thick = float(_p("slice_thickness_mm")) if _p("slice_thickness_mm") else None
                            if thick is not None and (not math.isfinite(thick) or thick <= 0):
                                raise ValueError
                        except ValueError as exc:
                            if profile:
                                raise ValueError(f"影像索引第 {line} 行层厚无效，请核对原表") from exc
                            thick = None
                        try:
                            scnt = int(_p("slice_count") or 0)
                            if scnt < 0:
                                raise ValueError
                        except ValueError as exc:
                            raise ValueError("影像索引帧数无效") from exc

                        raw_uid = _p("study_uid") or f"2.25.{uuid.uuid4().int}"
                        remapped_uid = remap_dicom_uid(raw_uid, tenant_id)
                        series_uid = remap_dicom_uid(_p("series_uid") or f"2.25.{uuid.uuid4().int}", tenant_id)
                        norm = normalize_dicom_series(
                            RawDicomSeriesMeta(
                                study_instance_uid=remapped_uid,
                                series_instance_uid=series_uid,
                                modality=mod,
                                body_part_examined=body_raw,
                                series_description=raw_desc,
                                slice_thickness_mm=thick,
                                contrast_bolus_agent=None,
                                instance_numbers=list(range(1, min(scnt, 64) + 1)),
                            )
                        )
                        lat = _p("laterality").upper()
                        if lat not in ("LEFT", "RIGHT", "BILATERAL", "UNPAIRED"):
                            lat = norm["laterality_std"]
                        new_pacs.append(
                            {
                                "pacs_id": f"{batch_id}_P{idx}_{r_idx + 1:03d}",
                                "syxh": _p("syxh"),
                                "pat_id_card": _p("pat_id_card"),
                                "study_date": intake_gate.document_date(_p("study_date"), "影像索引", line)
                                              if profile else _required_date(_p("study_date"), "检查日期"),
                                "study_uid": remapped_uid,
                                "series_uid": series_uid,
                                "has_series_uid": bool(_p("series_uid")),
                                "modality": norm["modality_code"],
                                "raw_series_desc": raw_desc,
                                "std_protocol_code": norm["std_protocol_code"],
                                "std_protocol_name": norm["std_protocol_name"],
                                "radlex_code": norm["radlex_body_part_code"],
                                "body_part": norm["body_part_std_name"],
                                "laterality": lat,
                                "contrast_phase": norm["contrast_phase"],
                                "slice_thickness_mm": norm["slice_thickness_mm"],
                                "slice_count": scnt,
                                "pixel_deid_verified": 0,
                                "continuity_pass": 1 if norm["slice_continuity_pass"] else 0,
                                "burned_in_phi": 1 if norm["requires_pixel_burn_scrub"] else 0,
                                "findings": _p("findings"),
                                "impression": _p("impression"),
                                "storage_rel_path": "",  # 索引 CSV 不是可阅片的原始影像
                            }
                        )
                        added += 1
                    manifest.append(
                        {
                            "relativePath": rel,
                            "ext": ext,
                            "size": size,
                            "modality": "PACS",
                            "mappingStatus": "PARTIAL_MAPPED" if unmapped else "MAPPED",
                            "headers": headers,
                            "unmappedColumns": unmapped,
                            "rowCount": added,
                            "detail": f"PACS 影像索引表，入库 {added} 序列",
                        }
                    )
                elif domain == "EMR":
                    for number, row in enumerate(rows):
                        text = row[col_map["raw_text"]].strip()
                        if not text or len(text)>file_inputs.MAX_TEXT or profile and intake_gate.is_missing(text):
                            raise ValueError(f"文书表第 {lines[number]} 行正文为空、仅为占位符或过长，请核对原文")
                        raw_date = row[col_map["doc_date"]].strip()
                        date = (intake_gate.document_date(raw_date, "文书表", lines[number]) if profile
                                else _required_date(raw_date, "文书日期"))
                        new_emrs.append(dict(doc_id=f"{batch_id}_E{idx}_{number}", syxh=row.get(col_map.get("syxh"), ""),
                            pat_id_card=row.get(col_map.get("pat_id_card"), ""),
                            doc_date=date, doc_type="EMR_NOTE",
                            section_code="NOTE", raw_text=text, rel=rel, pages=0))
                    modalities_found.add("EMR")
                    manifest.append(dict(relativePath=rel, ext=ext, size=size, modality=domain,
                        mappingStatus="PARTIAL_MAPPED" if unmapped else "MAPPED", headers=headers,
                        unmappedColumns=unmapped, rowCount=len(rows), detail=f"文书表，入库 {len(rows)} 条"))
                else:
                    manifest.append(dict(relativePath=rel, ext=ext, size=size, modality=domain,
                        mappingStatus="PENDING_MAPPING", headers=headers, unmappedColumns=unmapped,
                        rowCount=len(rows), detail="未识别表头，请在字段映射向导配置模板"))
                if col_map:
                    manifest[-1]["fieldMapping"] = col_map
                    if use and template_id:
                        manifest[-1]["templateId"] = template_id
                if ext in (".csv", ".tsv", ".xlsx", ".xls") and domain in ("HIS", "LIS"):
                    # Locate the authenticated source row without copying unshifted timestamps.
                    manifest[-1].update(tableIndex=idx, headerRow=header)
                if "sheet" in sf:
                    manifest[-1]["sheet"] = sf["sheet"]
                if sf.get("table_ext"):
                    manifest[-1]["ext"] = ext + ".gz"
                continue

            entry = {"relativePath": rel, "ext": ext, "size": size, "headers": [], "unmappedColumns": [],
                     "mappingStatus": "MAPPED", "rowCount": 1}
            if ext in (".xml", ".txt", ".json", ".pdf"):
                pages, scanned, missed = 0, [], []
                if ext == ".pdf":
                    text, pages, scanned, missed = file_inputs.extract_pdf(raw_bytes, file_inputs.MAX_TEXT)
                else:
                    text = file_inputs.extract_document(raw_bytes, ext)
                if text:
                    raw_text_docs.append(dict(rel=rel, text=text,
                                              pages=pages, ocr=bool(scanned or missed)))
                    detail = f"提取文书正文 {len(text)} 字符"
                    if scanned or missed:
                        detail += f"。本地 OCR 草稿 {len(scanned)} 页，未读出 {len(missed)} 页，需逐页核对"
                        entry.update(mappingStatus="PARTIAL_MAPPED", ocrPages=scanned, unreadablePages=missed)
                    entry.update(modality="EMR", detail=detail)
                else:
                    entry.update(modality="ATTACHMENT", mappingStatus="PARTIAL_MAPPED", rowCount=0,
                                 detail="PDF 未读出文字，原件仅作附件保存")
            elif ext in (".dcm", ".dicom", ".ima") or raw_bytes[128:132] == b"DICM":
                raw = db.upload_store.read(sf["path"]) if len(raw_bytes) < size else raw_bytes
                image = inspect_dicom(raw, rel, remaining_dicom)
                remaining_dicom -= image["decoded_bytes"]
                dcm_files.append(image)
                entry.update(modality="PACS", rowCount=image["frames"],
                             detail=f'{image["hdr"]["modality"]} · {image["frames"]} 帧')
            elif ext in SLIDE_EXTENSIONS:
                slide = inspect_slide(raw_bytes, rel)
                pathology_files.append(slide)
                mode = "分层切片" if slide["tiled"] else "平面图像"
                pages = len(slide["pages"])
                detail = (f"多页图像 · {pages} 页" if pages > 1 else
                          f'{mode} · {slide["width"]} × {slide["height"]} px')
                entry.update(modality="PATHOLOGY", detail=detail, rowCount=pages)
            else:
                entry.update(modality="ATTACHMENT", mappingStatus="PENDING_MAPPING", rowCount=0,
                             detail="未支持的文件类型，原件仅作附件保存")
            if entry["modality"] != "ATTACHMENT":
                modalities_found.add(entry["modality"])
            manifest.append(entry)

        if custom_map and not applied:
            raise ValueError("没有表格匹配所选模板的全部映射列，未导入。请核对表头和模板")
        if conflicts is not None:
            return {"batchId":batch_id}
        linked = {}
        if paired:
            if mimic_stats or pathology_files or raw_text_docs or any(e["modality"]!="PACS" for e in manifest):
                raise ValueError("原表配对仅接受指定临床表及 DICOM 原片")
            incompatible = {v["id_card"] for v in existing.values() if v["channel"]!="TCIA_"+profile.upper()}
            if any(d["patient"] in incompatible for d in dcm_files):
                raise ValueError("本项目其他来源已有相同患者编号，请核对来源后再接入")
            linked = study_intake.attach(profile, sheets, dcm_files, tenant_id, batch_id, visit_patients,
                                         new_visits, new_emrs, holds, manifest)
            modalities_found.add("HIS")
            if new_emrs:
                modalities_found.add("EMR")
        if events:
            from app.variable_sources import validate_events
            validate_events(events, new_visits)
        if profile == "lis":
            if mimic_stats or holds:
                raise ValueError("MIMIC-IV 请使用通用接入")
            if new_labs or not replay or not replay.stats["duplicates"]:
                standalone_reports(new_labs, manifest)
        if new_labs and not paired:
            new_labs = separate_labs(conn, tenant_id, new_labs, existing, new_visits, holds, profile)
        manifest = file_inputs.group_manifest(manifest)
        candidates = list(new_visits)
        if existing_mimic:
            if any(item["syxh"] in existing_mimic for item in new_pacs + new_emrs):
                raise ValueError("普通影像或文书不能直接引用 MIMIC-IV 就诊号，请核对来源或作为独立资料接入")
            if any(lab["syxh"] in existing_mimic and not lab.get("source_record_id","").startswith("MIMIC_IV:")
                   for lab in new_labs):
                raise ValueError("普通检验不能直接引用 MIMIC-IV 就诊号，请核对来源")
        # 同一就诊号不能跨患者。独立的检验、影像索引不凭空生成 HIS 就诊。
        if profile:
            for image in new_pacs:
                if intake_gate.is_missing(image["pat_id_card"]):
                    image["pat_id_card"] = ""
                if intake_gate.is_missing(image["syxh"]):
                    image["syxh"] = ""
                if image["syxh"] and image["syxh"] not in visit_patients:
                    raise ValueError("影像索引指定的就诊不存在，请核对就诊号或先接入对应就诊")
        indexed_images = asset_events.match_study_reports(new_pacs, dcm_files, tenant_id)
        if not project:
            # 跨批文书和影像不能从旧就诊借用患者号。配套原片还会核对实际 PatientID。
            for row in new_emrs + new_pacs:
                if (row["syxh"] in existing and intake_gate.is_missing(row["pat_id_card"])
                        and (row.get("study_uid"), row.get("series_uid")) not in indexed_images):
                    raise ValueError("跨批文书或影像缺少患者编号，请核对患者与就诊归属")
        standalone_rows = {}
        for item in new_labs + new_pacs:
            patient = visit_patients.get(item["syxh"])
            if patient:
                if item["pat_id_card"] and item["pat_id_card"] != patient:
                    raise ValueError("检验或影像的患者与就诊编号不符，请核对后重新上传")
                item["pat_id_card"] = patient
            elif not project and item["syxh"]:
                # 旧库无待核队列。未匹配行保留原双键，不能把空患者留给后到的就诊补齐。
                if (intake_gate.is_missing(item["syxh"]) or intake_gate.is_missing(item["pat_id_card"])
                        or not valid_identifier(item["syxh"]) or not valid_identifier(item["pat_id_card"])):
                    raise ValueError("未匹配就诊的检验或影像缺少有效双键，请先核对患者和就诊编号")
            elif (project or not candidates) and (item.get("study_uid"), item.get("series_uid")) not in indexed_images:
                kind = "独立检验" if "lab_id" in item else "独立影像索引"
                date = item.get("exam_date") or item.get("study_date")
                # Same day is not a study identifier. Keep separate studies independently reviewable.
                group = item.get("study_uid") if project and "pacs_id" in item else item.get("report") if profile=="lis" else ""
                key = (kind, item["syxh"], item["pat_id_card"], date, group)
                if not (item["syxh"] or item["pat_id_card"]):
                    key = (kind, item.get("lab_id") or item["pacs_id"])
                if key not in standalone_rows:
                    standalone_rows[key] = asset_events.standalone(new_visits, batch_id, kind, date, item["pat_id_card"])
                owner = standalone_rows[key]
                item.update(syxh=owner["syxh"], pat_id_card=owner["id_card"])

        for doc in new_emrs:
            if project and intake_gate.is_missing(doc["syxh"]):
                doc["syxh"] = ""
            patient = visit_patients.get(doc["syxh"])
            if doc["syxh"] and (intake_gate.is_missing(patient) or
                                doc["pat_id_card"] and patient != doc["pat_id_card"]):
                raise ValueError("文书就诊号不存在或患者不符，请核对后再导入")
            if not patient:
                owner = asset_events.standalone(new_visits, batch_id, "独立文书", doc["doc_date"], doc["pat_id_card"])
                doc["syxh"], patient = owner["syxh"], owner["id_card"]
            doc["pat_id_card"] = patient
        new_emrs.extend(asset_events.attach_documents(raw_text_docs, new_visits, batch_id, candidates, independent=project))
        if not project and candidates and dcm_files:
            # 保留普通库原有的同包患者冲突拦截。仅核实患者的原片独立保存。
            from collections import Counter
            patients = Counter(v["id_card"] for v in candidates)
            keyed = {(p["study_uid"], p["series_uid"]) for p in new_pacs if p["syxh"]}
            for study, series, patient in {(d["study"], d["series"], d["patient"]) for d in dcm_files}:
                if (remap_dicom_uid(study, tenant_id), remap_dicom_uid(series, tenant_id)) in keyed:
                    continue
                if intake_gate.is_missing(patient) or patients[patient] != 1:
                    raise ValueError("DICOM 患者编号缺失或无法唯一匹配对应就诊，请核对患者和就诊编号")
        asset_events.attach_series(dcm_files, tenant_id, batch_id, new_visits, candidates, new_pacs, existing, linked,
                                   require_visit_key=True)
        # Match the file to its index first. Generated placeholders are not source identifiers.
        uids = [p["series_uid"] for p in new_pacs if p["storage_rel_path"] or p.get("has_series_uid")]
        if project and new_pacs and manifest:
            asset_events.check_studies(conn,tenant_id,new_pacs,visit_patients)
            manifest[0]["unkeyedSeries"] = [p["pacs_id"] for p in new_pacs
                                            if not p["storage_rel_path"] and not p.get("has_series_uid")]
        if uids and project:
            if len(set(uids)) != len(uids) or conn.execute("""
                SELECT 1 FROM raw_pacs_series WHERE tenant_id=?
                AND series_uid IN (SELECT value FROM json_each(?)) LIMIT 1
            """, (tenant_id, json.dumps(uids))).fetchone():
                raise ValueError("本项目或本批次已有相同的影像序列 UID，请去重后再接入")
        asset_events.attach_slides(pathology_files, tenant_id, batch_id, new_visits)

        # 此时已包含独立文书、检验和影像索引。预览与提交使用同一检查。
        from app.identity import case_conflict
        if case_conflict(new_visits, existing.values()):
            raise RequestError(409, "患者编号大小写存在冲突，整批未接入。请核对来源编号和发号规则后再提交。")

        counts = {
            "visits": len(candidates), "fileEvents": len(new_visits) - len(candidates),
            "labs": len(new_labs), "emrDocs": len(new_emrs), "pacsSeries": len(new_pacs),
            "frames": sum(image["frames"] for image in dcm_files), "slides": sum(len(slide["pages"]) for slide in pathology_files),
        }
        parsed_total = sum(counts[k] for k in ("visits", "labs", "emrDocs", "pacsSeries", "slides"))
        summary = {}
        if profile:
            existing.update((v["syxh"],v) for v in candidates)
            if project and any(key and key in package_name for v in existing.values()
                               for key in (v["syxh"],v["id_card"])):
                package_name = "接入批次 " + batch_id[-12:]
            check = intake_gate.summary(gate_mode, parsed_total, holds, new_labs, existing)
            if check["blocked"] and not preflight:
                raise RequestError(409, f"整批拒绝，共 {len(holds)} 条记录未通过接入检查，请先预览并核对原表")
            summary["gate"] = check
            if manifest:
                manifest[0].update(summary)

        # 全部写入 SQLite 科研库
        for v in new_visits:
            conn.execute(
                """
                INSERT INTO raw_visits (
                    id, tenant_id, batch_id, syxh, channel, source_table, visit_type, zyhm,
                    pat_name, id_card, sex_name, birth_date, age, phone, address, dept_name,
                    admit_date, discharge_date, local_diag_code, local_diag_name, diag_laterality,
                    local_proc_code, local_proc_name, created_at, visit_source, open_admitted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    v["id"], tenant_id, batch_id, v["syxh"], v.get("channel", "OFFLINE_PACKAGE_ZIP"), v["source_table"], v["visit_type"], v["zyhm"],
                    v["pat_name"], v["id_card"], v["sex_name"], v["birth_date"], v["age"], v["phone"],
                    v["address"], v["dept_name"], v["admit_date"], v["discharge_date"], v["local_diag_code"],
                    v["local_diag_name"], v["diag_laterality"], v["local_proc_code"], v["local_proc_name"], ts, v.get("visit_source",""),
                    v.get("admitted") if not v.get("discharged") else None,
                ),
            )

        for v in candidates:
            if v.get("admitted") and v.get("discharged"):
                conn.execute("INSERT INTO visit_times VALUES (?,?,?,?)",
                             (tenant_id,v["syxh"],v["admitted"],v["discharged"]))
        if mimic_stats:
            prior = {r[0] for r in conn.execute("SELECT record_id FROM intake_holds WHERE tenant_id=?",(tenant_id,))}
            if any(lab.get("source_record_id") in prior for lab in new_labs) or any(r[0] in prior for r in holds):
                raise ValueError("本项目已有相同的检验复核记录，请勿重复接入")
        for rid,reason,line,patient,observed,payload in holds:
            if rid.startswith("MIMIC_IV:") and conn.execute(
                "SELECT 1 FROM raw_labs WHERE tenant_id=? AND source_record_id=?", (tenant_id,rid)).fetchone():
                raise ValueError("同一检验已入库，不能再次进入复核")
            conn.execute("""INSERT INTO intake_holds
                (tenant_id,batch_id,record_id,origin,source_row,patient,observed,payload)
                VALUES (?,?,?,?,?,?,?,?)""",(tenant_id,batch_id,rid,reason,line,patient,observed,json.dumps(payload)))
        for lb in new_labs:
            insert_lab(conn,tenant_id,batch_id,lb,ts)

        for doc in new_emrs:
            conn.execute(
                """
                INSERT INTO raw_emr_docs (
                    doc_id, tenant_id, batch_id, syxh, pat_id_card, doc_date, doc_type, section_code, raw_text, storage_rel_path, pdf_pages, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc["doc_id"], tenant_id, batch_id, doc["syxh"], doc["pat_id_card"],
                    doc["doc_date"], doc["doc_type"], doc["section_code"], doc["raw_text"], doc["rel"], doc["pages"], ts,
                ),
            )

        for p in new_pacs:
            conn.execute(
                """
                INSERT INTO raw_pacs_series (
                    pacs_id, tenant_id, batch_id, syxh, pat_id_card, study_date, study_uid, series_uid,
                    modality, raw_series_desc, std_protocol_code, std_protocol_name, radlex_code,
                    body_part, laterality, contrast_phase, slice_thickness_mm, slice_count,
                    pixel_deid_verified, continuity_pass, burned_in_phi, findings, impression, storage_rel_path,
                    frame_index_json, viewer_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["pacs_id"], tenant_id, batch_id, p["syxh"], p["pat_id_card"], p["study_date"],
                    p["study_uid"], p["series_uid"], p["modality"], p["raw_series_desc"], p["std_protocol_code"],
                    p["std_protocol_name"], p["radlex_code"], p["body_part"], p["laterality"], p["contrast_phase"],
                    p["slice_thickness_mm"], p["slice_count"], p["pixel_deid_verified"], p["continuity_pass"],
                    p["burned_in_phi"], p["findings"], p["impression"], p["storage_rel_path"],
                    p.get("frame_index_json", "[]"), p.get("viewer_json", "{}"), ts,
                ),
            )

        asset_events.store_slides(conn, pathology_files, tenant_id, batch_id, ts)
        if replay and not preflight:
            if replay.stats["duplicates"] and not parsed_total and not holds:
                raise RequestError(409, "检验记录已接入，新增 0 条，未创建批次。")
            if replay.stats["suspected"] and conn.execute("SELECT 1 FROM project_spaces WHERE tenant_id=?", (tenant_id,)).fetchone():
                raise RequestError(409, "缺少可靠来源键，检验疑似重传。请从项目的预览接入入口人工核对。")
        parse_status = "STAGED" if parsed_total or holds else "PENDING_MAPPING"
        modalities_list = sorted(modalities_found) or ["UNMAPPED"]

        conn.execute(
            """
            INSERT INTO import_batches (
                batch_id, tenant_id, package_name, source_type, source_dept, storage_path,
                modalities_json, file_count, parsed_record_cnt, has_foreign_apply_no, parse_status,
                template_name, manifest_json, unmapped_json, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                batch_id, tenant_id, package_name, source_type, source_dept, f"uploads/{tenant_id}/{batch_id}",
                json.dumps(modalities_list, ensure_ascii=False), len(manifest), parsed_total,
                1 if has_foreign_apply_no else 0, parse_status, resolved_tpl_name or "自动表头识别",
                json.dumps(manifest, ensure_ascii=False), json.dumps(unmapped_report, ensure_ascii=False),
                operator, ts,
            ),
        )

        db.append_audit(
            conn,
            tenant_id,
            "INGESTION",
            "LOCAL_RESEARCH_UPLOAD",
            batch_id,
            operator,
            {
                "packageName": package_name,
                "fileCount": len(manifest),
                **counts,
                "unmappedFiles": len(unmapped_report),
                "labReplay": replay.stats if replay else None,
                **summary,
            },
        )

        return {
            "batchId": batch_id,
            "packageName": package_name,
            "sourceType": source_type,
            "sourceDept": source_dept,
            "storagePath": f"uploads/{tenant_id}/{batch_id}",
            "modalitiesIncluded": modalities_list,
            "fileCount": len(manifest),
            "parsedRecordCnt": parsed_total,
            "hasForeignApplyNo": has_foreign_apply_no,
            "parseStatus": parse_status,
            "templateName": resolved_tpl_name or "自动表头识别",
            "manifest": manifest,
            "unmappedColumns": unmapped_report,
            "ingestedCounts": counts,
            "held": len(holds),
            **summary,
            "labReplay": replay.stats if replay else None,
            "review": dict(positions=replay.positions, batches=list(replay.batches)) if preflight and replay else None,
            "mimic": mimic_stats or None,
            "createdBy": operator,
            "createdAt": ts,
        }


def build_sample_research_zip() -> bytes:
    """生成可供医生下载直接测试上传的标准多模态科研数据包 ZIP."""
    patient_id = "310105195809123418"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        his_csv = (
            "syxh,zyhm,pat_name,id_card,sex_name,age,dept_name,admit_date,discharge_date,"
            "local_diag_code,local_diag_name,diag_laterality,local_proc_name,phone,address,research_arm\n"
            f"DR_ZY20261201,ZY881201,沈明远,{patient_id},男,68,胸外科,2026-12-02,2026-12-10,"
            "WN_TH_009,右肺上叶恶性肿瘤,RIGHT,胸腔镜下右肺上叶切除术,13916543210,上海市长宁区仙霞路100号,微创切除组A\n"
        )
        lis_csv = (
            "lab_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit,ref_range\n"
            f"DR_LIS_01,,{patient_id},2026-11-29,JY_CEA,癌胚抗原CEA,8.4,ng/mL,0-5.0\n"
            f"DR_LIS_02,DR_ZY20261201,{patient_id},2026-12-03,JY_FPG,空腹血糖,5.6,mmol/L,3.9-6.1\n"
        )
        emr_xml = (
            "<ClinicalDocument vendor='DoctorLocalResearch'>"
            f"<Header><PatientName>沈明远</PatientName><IDCard>{patient_id}</IDCard></Header>"
            "<Body>"
            "<Section code='CHIEF'>患者沈明远，男，68岁，住上海市长宁区仙霞路100号，因体检CT发现右肺上叶磨玻璃结节2周于2026-12-02入院。</Section>"
            "<Section code='PRESENT'>术前1.0mm薄层CT示右肺上叶17mm×14mm混合磨玻璃结节(mGGN)，CEA 8.4ng/mL，否认脑出血及2型糖尿病病史。</Section>"
            "<Section code='TREATMENT'>于2026-12-04行胸腔镜下右肺上叶切除术，术后病理示浸润性肺腺癌（IA2期），予阿司匹林肠溶片100mg qd二级预防。</Section>"
            "</Body></ClinicalDocument>"
        )
        followup_csv = "subject_no,followup_month,ecog_score,surgeon_note\nSUBJ_01,12,0,术后1年复查无复发\n"
        writer = PdfWriter()
        writer.add_blank_page(595, 842)
        pdf_stream = io.BytesIO()
        writer.write(pdf_stream)
        minimal_pdf = pdf_stream.getvalue()
        pathology_svg = build_pathology_slide_svg("H&E", "沈明远 右肺上叶浸润性肺腺癌 40x")

        zf.writestr("his/his_visits.csv", his_csv.encode("utf-8-sig"))
        zf.writestr("lis/lis_labs.csv", lis_csv.encode("utf-8-sig"))
        zf.writestr("emr/DR_ZY20261201_discharge.xml", emr_xml.encode("utf-8"))
        zf.writestr("emr/pathology_scan.pdf", minimal_pdf)
        zf.writestr("pathology/DR_ZY20261201_HE_40x.svg", pathology_svg)
        for i in range(1, 6):
            real_dcm = build_dicom_part10_bytes(
                study_uid="1.2.826.0.1.3680043.10.999.20261201",
                series_uid="1.2.826.0.1.3680043.10.999.20261201.1",
                person_id=patient_id,
                modality="CT",
                series_desc="HRCT_CHEST_1.0mm",
                body_part="胸部",
                laterality="RIGHT",
                slice_index=i,
                total_slices=5,
                rows=128,
                cols=128,
            )
            zf.writestr(f"pacs/HRCT_CHEST_1.0mm/slice_{i:03d}.dcm", real_dcm)
        zf.writestr("extra/followup_unmapped.csv", followup_csv.encode("utf-8-sig"))
    return buf.getvalue()
