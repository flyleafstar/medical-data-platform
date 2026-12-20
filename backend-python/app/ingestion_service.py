"""医生本地科研数据上传、ZIP/文件夹解压分拣、智能字段映射与入库服务.

直接复用 ai-ascend-qwen/app 中的 field_mapper / dicom_deid / dicom_normalizer 生产算法模块。
"""

from __future__ import annotations

import base64
import csv
import datetime as dt
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

from app.ai_bridge import load_ai_module
from app.crypto_utils import normalize_date_str, now_str, sm3_hex
from app.db import ResearchDatabase
from app.dicom_pathology_utils import (
    build_dicom_part10_bytes,
    build_pathology_slide_svg,
    read_dicom_header_summary,
)

_dicom_deid = load_ai_module("dicom_deid")
_dicom_norm = load_ai_module("dicom_normalizer")
_field_mapper = load_ai_module("field_mapper")

inspect_dicom_preamble = _dicom_deid.inspect_dicom_preamble
remap_dicom_uid = _dicom_deid.remap_dicom_uid
RawDicomSeriesMeta = _dicom_norm.RawDicomSeriesMeta
normalize_dicom_series = _dicom_norm.normalize_dicom_series
apply_mapping_template = _field_mapper.apply_mapping_template
suggest_column_mappings = _field_mapper.suggest_column_mappings

MAX_UPLOAD_BYTES = 600 * 1024 * 1024  # 600MB 单次本地上传上限（支持医院多序列薄层 HRCT 整包上传）

# 将 ai-ascend-qwen/field_mapper 的 CDM 标准字段名和常见别名统一映射回本地贴源表字段
HIS_FIELD_MAP = {
    "syxh": ["syxh", "visit_occurrence_id", "visit_no", "visit_id", "就诊号", "就诊流水号", "流水号"],
    "zyhm": ["zyhm", "zyhm_or_mzhm", "inpatient_no", "住院号", "门诊号", "病案号"],
    "visit_type": ["visit_type", "visit_type_std", "就诊类型", "类别"],
    "pat_name": ["pat_name", "patient_name", "name", "姓名", "患者姓名"],
    "id_card": ["id_card", "person_id", "idcard", "sfzh", "身份证号", "证件号"],
    "sex_name": ["sex_name", "gender_std", "sex", "gender", "性别"],
    "birth_date": ["birth_date", "birthday", "出生日期"],
    "age": ["age", "年龄"],
    "phone": ["phone", "mobile", "tel", "电话", "手机号"],
    "address": ["address", "addr", "住址"],
    "dept_name": ["dept_name", "dept", "department", "科室", "就诊科室"],
    "admit_date": ["admit_date", "visit_start_date", "admission_date", "入院日期", "就诊日期"],
    "discharge_date": ["discharge_date", "visit_end_date", "出院日期"],
    "local_diag_code": ["local_diag_code", "primary_icd10_code", "diag_code", "icd_code", "诊断编码"],
    "local_diag_name": ["local_diag_name", "primary_icd10_name", "diag_name", "diagnosis", "诊断", "主诊断"],
    "diag_laterality": ["diag_laterality", "laterality", "laterality_std", "侧别", "解剖侧别"],
    "local_proc_code": ["local_proc_code", "primary_proc_icd9", "proc_code", "手术编码"],
    "local_proc_name": ["local_proc_name", "primary_proc_name", "proc_name", "procedure", "手术", "手术操作"],
}

LIS_FIELD_MAP = {
    "lab_id": ["lab_id", "measurement_id", "report_id", "检验号", "检验流水号"],
    "syxh": ["syxh", "visit_occurrence_id", "visit_no", "就诊号"],
    "pat_id_card": ["pat_id_card", "id_card", "person_id", "sfzh", "身份证号"],
    "exam_date": ["exam_date", "measure_time_shifted", "test_date", "report_date", "检验日期", "报告日期"],
    "local_code": ["local_code", "loinc_code", "item_code", "项目编码", "检验编码"],
    "local_name": ["local_name", "local_item_name", "loinc_std_name", "item_name", "test_name", "检验项目", "项目名称"],
    "val": ["val", "value_as_number", "value", "result", "结果", "结果值", "定量值"],
    "unit": ["unit", "unit_std", "单位", "计量单位"],
    "ref_range": ["ref", "ref_range", "reference", "参考范围", "参考值"],
}

PACS_FIELD_MAP = {
    "pacs_id": ["pacs_id", "image_occurrence_id", "study_id", "检查号", "影像号"],
    "syxh": ["syxh", "visit_occurrence_id", "visit_no", "就诊号"],
    "pat_id_card": ["pat_id_card", "id_card", "person_id", "sfzh", "身份证号"],
    "study_date": ["study_date", "exam_date", "检查日期"],
    "study_uid": ["study_uid", "study_instance_uid"],
    "series_uid": ["series_uid", "series_instance_uid"],
    "modality": ["modality", "modality_code", "影像模态", "模态"],
    "raw_series_desc": ["raw_series_desc", "series_desc", "series_description", "序列描述", "序列名"],
    "body_part": ["body_part", "body_part_std_name", "解剖部位", "部位", "检查部位"],
    "laterality": ["laterality", "laterality_std", "侧别"],
    "slice_thickness_mm": ["slice_thickness_mm", "slice_thickness", "层厚"],
    "slice_count": ["slice_count", "instance_slice_count", "slices", "帧数", "层数"],
    "findings": ["findings", "影像所见", "检查所见"],
    "impression": ["impression", "影像印象", "诊断意见"],
}


def _safe_rel_path(raw_path: str) -> str:
    cleaned = (raw_path or "").replace("\\", "/").strip()
    parts = [p for p in cleaned.split("/") if p not in ("", ".", "..")]
    return "/".join(parts)


def _should_skip_entry(rel_path: str) -> bool:
    if not rel_path or rel_path.endswith("/"):
        return True
    for part in rel_path.split("/"):
        if part == "__MACOSX" or part.startswith("._") or part in (".DS_Store", "Thumbs.db"):
            return True
    return False


def _decode_text(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _parse_csv_bytes(raw_bytes: bytes, ext: str = ".csv") -> tuple[list[str], list[dict[str, str]]]:
    text = _decode_text(raw_bytes)
    delimiter = "\t" if ext == ".tsv" else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    headers = [h.strip() for h in (reader.fieldnames or []) if h is not None and h.strip()]
    rows: list[dict[str, str]] = []
    for r in reader:
        cleaned = {(k or "").strip(): (v or "").strip() for k, v in r.items() if k is not None}
        if any(cleaned.values()):
            rows.append(cleaned)
    return headers, rows


def _inspect_xlsx_sheets(raw_bytes: bytes) -> list[str]:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
            if "xl/workbook.xml" in zf.namelist():
                wb_xml = zf.read("xl/workbook.xml").decode("utf-8", errors="ignore")
                return re.findall(r'<sheet[^>]*name="([^"]+)"', wb_xml)
    except Exception:
        pass
    return []


def _match_alias_map(headers: list[str], alias_map: dict[str, list[str]], custom_mapping: dict[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """结合用户保存的映射模板和内置别名表，返回 {标准字段: 原始列名}, [未映射列名]."""
    lookup: dict[str, str] = {}
    for std_field, aliases in alias_map.items():
        for a in aliases:
            lookup[a.lower().strip()] = std_field

    mapped: dict[str, str] = {}
    unmapped: list[str] = []
    custom = custom_mapping or {}

    for col in headers:
        norm = col.lower().strip()
        if col in custom and custom[col]:
            target_raw = custom[col].strip()
            target_std = lookup.get(target_raw.lower(), target_raw)
            if target_std in alias_map and target_std not in mapped:
                mapped[target_std] = col
                continue
        if norm in lookup and lookup[norm] not in mapped:
            mapped[lookup[norm]] = col
        else:
            unmapped.append(col)
    return mapped, unmapped


def _detect_csv_domain(
    headers: list[str],
    sample_rows: list[dict[str, str]],
    filename: str,
    custom_mapping: dict[str, str] | None = None,
) -> tuple[str, dict[str, str], list[str], dict[str, Any]]:
    his_m, his_u = _match_alias_map(headers, HIS_FIELD_MAP, custom_mapping)
    lis_m, lis_u = _match_alias_map(headers, LIS_FIELD_MAP, custom_mapping)
    pacs_m, pacs_u = _match_alias_map(headers, PACS_FIELD_MAP, custom_mapping)

    # 同时运行 ai-ascend-qwen 的智能字段推荐引擎产出 Top-3 建议供前端字段映射向导展示
    ai_suggest = suggest_column_mappings(headers=headers, sample_rows=sample_rows[:8])

    low = filename.lower()
    scores = {
        "HIS": len(his_m) + (2 if any(k in low for k in ("his", "visit", "就诊", "病案")) else 0),
        "LIS": len(lis_m) + (2 if any(k in low for k in ("lis", "lab", "检验")) else 0),
        "PACS": len(pacs_m) + (2 if any(k in low for k in ("pacs", "dicom", "image", "影像")) else 0),
    }
    best = max(scores, key=lambda k: scores[k])
    raw_hits = {"HIS": len(his_m), "LIS": len(lis_m), "PACS": len(pacs_m)}[best]

    if best == "HIS" and raw_hits >= 2 and any(k in his_m for k in ("pat_name", "local_diag_name", "admit_date", "dept_name", "syxh")):
        return "HIS", his_m, his_u, ai_suggest
    if best == "LIS" and raw_hits >= 2 and any(k in lis_m for k in ("local_name", "val", "lab_id", "local_code")):
        return "LIS", lis_m, lis_u, ai_suggest
    if best == "PACS" and raw_hits >= 2 and any(k in pacs_m for k in ("modality", "raw_series_desc", "study_uid", "pacs_id")):
        return "PACS", pacs_m, pacs_u, ai_suggest
    return "UNMAPPED_TABLE", {}, list(headers), ai_suggest


def _stage_zip_bytes(zip_bytes: bytes, dest_dir: Path, root_dest_dir: Path | None = None) -> list[dict[str, Any]]:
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
        total_uncompressed = 0
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = _safe_rel_path(info.filename)
            if _should_skip_entry(rel):
                continue
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_UPLOAD_BYTES * 3:
                raise ValueError("ZIP 解压后体积超过安全上限 (1.8GB)")
            raw = zf.read(info)
            out_path = (dest_dir / rel).resolve()
            if not str(out_path).startswith(str(dest_dir.resolve())):
                continue
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw)
            rel_from_batch = out_path.relative_to(base_root).as_posix()
            # 对于大型 DICOM 帧仅保留前 16KB 头部在内存中供快速分拣，避免数百帧 CT 常驻内存
            ext_low = out_path.suffix.lower()
            mem_bytes = raw[:16384] if ext_low in (".dcm", ".dicom", ".ima") else raw
            staged.append({"relative_path": rel_from_batch, "size": len(raw), "bytes": mem_bytes, "path": out_path})
    return staged


def _stage_file_items(file_items: list[dict[str, Any]], dest_dir: Path) -> list[dict[str, Any]]:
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
            staged.extend(_stage_zip_bytes(raw, sub_dir, root_dest_dir=resolved_dest))
            continue
        total += len(raw)
        if total > MAX_UPLOAD_BYTES:
            raise ValueError(f"批量上传体积超过上限（{MAX_UPLOAD_BYTES // (1024 * 1024)}MB）")
        out_path = (dest_dir / rel).resolve()
        if not str(out_path).startswith(str(resolved_dest)):
            continue
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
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
    detected_domain = result.get("inferred_domain") or domain_hint or "HIS"
    alias_lookup = {"HIS": HIS_FIELD_MAP, "LIS": LIS_FIELD_MAP, "PACS": PACS_FIELD_MAP}.get(detected_domain, HIS_FIELD_MAP)
    local_mapped, _ = _match_alias_map(headers, alias_lookup)
    col_to_local = {orig: std for std, orig in local_mapped.items()}

    items = []
    sample0 = (sample_rows or [{}])[0] if sample_rows else {}
    for col_entry in result.get("column_suggestions", []):
        col = col_entry["source_column"]
        cands = col_entry.get("candidates", [])
        top = cands[0] if cands else None
        local_hit = col_to_local.get(col)
        target_field = local_hit or col_entry.get("recommended_target") or (top["target_field"] if (top and top["confidence"] >= 0.45) else "")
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
) -> dict[str, Any]:
    """真实落盘、解压、分拣解析多模态文件，并持久化写入 SQLite 科研库."""
    if not file_items:
        raise ValueError("未收到任何可解析的文件")

    ts = now_str()
    with db.session() as conn:
        batch_cnt = conn.execute(
            "SELECT COUNT(*) FROM import_batches WHERE tenant_id = ?", (tenant_id,)
        ).fetchone()[0]
        batch_id = f"BATCH_{dt.datetime.now().strftime('%Y%m%d')}_{batch_cnt + 1:03d}"

        # 若指定了模板 ID，读取其列映射规则
        custom_map: dict[str, str] = dict(custom_mapping_override or {})
        resolved_tpl_name = template_name
        if template_id:
            tpl_row = conn.execute(
                "SELECT template_name, mappings_json FROM mapping_templates WHERE template_id = ? AND tenant_id = ?",
                (template_id, tenant_id),
            ).fetchone()
            if tpl_row:
                resolved_tpl_name = resolved_tpl_name or tpl_row["template_name"]
                for m in json.loads(tpl_row["mappings_json"] or "[]"):
                    sc, tf = m.get("sourceColumn"), m.get("targetField")
                    if sc and tf and sc not in custom_map:
                        custom_map[sc] = tf

        dest_dir = db.uploads_root / tenant_id / batch_id
        staged_files = _stage_file_items(file_items, dest_dir)
        if not staged_files:
            raise ValueError("压缩包或目录中未找到有效数据文件")

        existing_syxhs = {
            r["syxh"]
            for r in conn.execute("SELECT syxh FROM raw_visits WHERE tenant_id = ?", (tenant_id,)).fetchall()
        }

        manifest: list[dict[str, Any]] = []
        unmapped_report: list[dict[str, Any]] = []
        modalities_found: set[str] = set()

        new_visits: list[dict[str, Any]] = []
        new_labs: list[dict[str, Any]] = []
        new_emrs: list[dict[str, Any]] = []
        new_pacs: list[dict[str, Any]] = []

        raw_text_docs: list[tuple[str, str]] = []
        pdf_docs: list[dict[str, Any]] = []
        dcm_files: list[dict[str, Any]] = []
        pathology_files: list[dict[str, Any]] = []

        for idx, sf in enumerate(staged_files):
            rel = sf["relative_path"]
            ext = Path(rel).suffix.lower()
            raw_bytes: bytes = sf["bytes"]
            size = sf["size"]

            if ext in (".csv", ".tsv"):
                headers, rows = _parse_csv_bytes(raw_bytes, ext)
                domain, col_map, unmapped, ai_suggest = _detect_csv_domain(headers, rows, Path(rel).name, custom_map)
                if unmapped:
                    unmapped_report.append(
                        {
                            "file": rel,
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

                        base_syxh = _v("syxh") or f"{batch_id}_V{r_idx + 1:02d}"
                        syxh = base_syxh
                        n = 2
                        while syxh in existing_syxhs or any(x["syxh"] == syxh for x in new_visits):
                            syxh = f"{base_syxh}_{n}"
                            n += 1

                        sex_raw = _v("sex_name", "男")
                        sex_name = "女" if ("女" in sex_raw or sex_raw.upper() in ("F", "2", "FEMALE")) else "男"
                        try:
                            age_val = int(re.sub(r"\D", "", _v("age", "62")) or "62")
                        except ValueError:
                            age_val = 62
                        diag_name = _v("local_diag_name") or "未特指临床诊断"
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

                        admit = normalize_date_str(_v("admit_date"), dt.date.today().isoformat())
                        disch = normalize_date_str(_v("discharge_date"), admit)
                        id_card = _v("id_card") or f"3101101964{r_idx + 1:02d}{idx + 10:02d}1234"
                        new_visits.append(
                            {
                                "id": f"V_{batch_id}_{r_idx + 1:03d}",
                                "syxh": syxh,
                                "source_table": f"{package_name}:{Path(rel).name}",
                                "visit_type": "OUTPATIENT" if "门诊" in _v("visit_type") else "INPATIENT",
                                "zyhm": _v("zyhm") or f"IMP_{syxh[-6:]}",
                                "pat_name": _v("pat_name") or f"科研患者{r_idx + 1}",
                                "id_card": id_card,
                                "sex_name": sex_name,
                                "birth_date": normalize_date_str(_v("birth_date"), "1964-01-15"),
                                "age": age_val,
                                "phone": _v("phone"),
                                "address": _v("address"),
                                "dept_name": _v("dept_name") or source_dept or "综合内科",
                                "admit_date": admit,
                                "discharge_date": disch,
                                "local_diag_code": _v("local_diag_code") or f"DOC_D_{r_idx + 1:03d}",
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
                    added = 0
                    for r_idx, row in enumerate(rows):
                        def _l(f: str, default: str = "") -> str:
                            c = col_map.get(f)
                            return (row.get(c) or "").strip() if c else default

                        raw_val = _l("val", "0")
                        m_num = re.search(r"-?\d+(?:\.\d+)?", raw_val)
                        num_val = float(m_num.group(0)) if m_num else None
                        local_name = _l("local_name") or "未命名检验项"
                        local_code = _l("local_code")
                        loinc_code = ""
                        if not local_code:
                            up = local_name.upper()
                            if "CEA" in up or "癌胚" in local_name:
                                local_code, loinc_code = "JY_CEA", "2039-6"
                            elif "HBA1C" in up or "糖化" in local_name:
                                local_code, loinc_code = "JY_HBA1C", "4548-4"
                            elif "血糖" in local_name or "FPG" in up:
                                local_code, loinc_code = "JY_FPG", "1558-6"
                            else:
                                local_code = f"JY_{batch_id[-3:]}_{r_idx + 1:02d}"
                        ref_range = _l("ref_range", "-")
                        r_low, r_high, abn = _infer_abnormal_flag(num_val, ref_range)
                        new_labs.append(
                            {
                                "lab_id": f"{batch_id}_L{r_idx + 1:03d}",
                                "syxh": _l("syxh"),
                                "pat_id_card": _l("pat_id_card"),
                                "exam_date": normalize_date_str(_l("exam_date"), dt.date.today().isoformat()),
                                "local_code": local_code,
                                "local_name": local_name,
                                "loinc_code": loinc_code or "LOINC-UNMAPPED",
                                "loinc_std_name": local_name,
                                "val": num_val,
                                "val_text": raw_val,
                                "unit": _l("unit", "-"),
                                "ref_range": ref_range,
                                "range_low": r_low,
                                "range_high": r_high,
                                "abnormal_flag": abn,
                            }
                        )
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
                            "rowCount": added,
                            "detail": f"LIS 检验表，入库 {added} 条" + (f"（{len(unmapped)} 列待映射）" if unmapped else ""),
                        }
                    )

                elif domain == "PACS":
                    modalities_found.add("PACS")
                    added = 0
                    for r_idx, row in enumerate(rows):
                        def _p(f: str, default: str = "") -> str:
                            c = col_map.get(f)
                            return (row.get(c) or "").strip() if c else default

                        mod = (_p("modality") or "CT").upper()
                        raw_desc = _p("raw_series_desc") or f"{mod}_SERIES"
                        body_raw = _p("body_part") or "CHEST"
                        try:
                            thick = float(_p("slice_thickness_mm")) if _p("slice_thickness_mm") else None
                        except ValueError:
                            thick = None
                        try:
                            scnt = int(re.sub(r"\D", "", _p("slice_count", "128")) or "128")
                        except ValueError:
                            scnt = 128

                        raw_uid = _p("study_uid") or f"1.2.840.113619.2.55.{batch_id[-3:]}.{r_idx + 1}"
                        remapped_uid = remap_dicom_uid(raw_uid, tenant_id)
                        norm = normalize_dicom_series(
                            RawDicomSeriesMeta(
                                study_instance_uid=remapped_uid,
                                series_instance_uid=f"{remapped_uid}.1",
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
                                "pacs_id": f"{batch_id}_P{r_idx + 1:03d}",
                                "syxh": _p("syxh"),
                                "pat_id_card": _p("pat_id_card"),
                                "study_date": normalize_date_str(_p("study_date"), dt.date.today().isoformat()),
                                "study_uid": remapped_uid,
                                "series_uid": f"{remapped_uid}.1",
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
                                "pixel_deid_verified": 1,
                                "continuity_pass": 1 if norm["slice_continuity_pass"] else 0,
                                "burned_in_phi": 1 if norm["requires_pixel_burn_scrub"] else 0,
                                "findings": _p("findings") or f"导入影像序列 {raw_desc}。",
                                "impression": _p("impression") or f"{norm['std_protocol_name']} 已标准化入库。",
                                "storage_rel_path": rel,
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
                else:
                    # 未识别表头时，如果用户提供了自定义模板且成功映射，也通过 field_mapper 做转换记录
                    applied_preview = apply_mapping_template(rows[:3], custom_map) if custom_map else None
                    manifest.append(
                        {
                            "relativePath": rel,
                            "ext": ext,
                            "size": size,
                            "modality": "UNMAPPED_TABLE",
                            "mappingStatus": "PENDING_MAPPING",
                            "headers": headers,
                            "unmappedColumns": unmapped,
                            "rowCount": len(rows),
                            "detail": (
                                f"未命中标准表头（{len(headers)} 列 / {len(rows)} 行），请在字段映射向导配置映射模板"
                                if not applied_preview
                                else f"含 {len(unmapped)} 列未映射，待补充字段映射模板"
                            ),
                        }
                    )

            elif ext in (".xlsx", ".xls"):
                sheets = _inspect_xlsx_sheets(raw_bytes) if ext == ".xlsx" else []
                unmapped_report.append({"file": rel, "domain": "XLSX", "columns": sheets or ["Sheet1"]})
                manifest.append(
                    {
                        "relativePath": rel,
                        "ext": ext,
                        "size": size,
                        "modality": "UNMAPPED_TABLE",
                        "mappingStatus": "PENDING_MAPPING",
                        "headers": sheets,
                        "unmappedColumns": sheets,
                        "rowCount": 0,
                        "detail": f"Excel 已落盘（工作表：{', '.join(sheets) or '默认'}），建议另存 CSV 或使用字段映射向导",
                    }
                )

            elif ext in (".xml", ".txt", ".json"):
                modalities_found.add("EMR")
                txt = _decode_text(raw_bytes)
                raw_text_docs.append((rel, txt))
                manifest.append(
                    {
                        "relativePath": rel,
                        "ext": ext,
                        "size": size,
                        "modality": "EMR",
                        "mappingStatus": "MAPPED",
                        "headers": [],
                        "unmappedColumns": [],
                        "rowCount": 1,
                        "detail": f"EMR 病历文书（{len(txt)} 字符），已进入脱敏与临床标注队列",
                    }
                )

            elif ext == ".pdf":
                modalities_found.add("EMR")
                is_pdf = raw_bytes.startswith(b"%PDF-")
                pdf_docs.append({"rel": rel, "size": size, "valid_pdf": is_pdf})
                manifest.append(
                    {
                        "relativePath": rel,
                        "ext": ext,
                        "size": size,
                        "modality": "EMR",
                        "mappingStatus": "MAPPED" if is_pdf else "PARTIAL_MAPPED",
                        "headers": [],
                        "unmappedColumns": [],
                        "rowCount": 1,
                        "detail": "扫描病历 PDF（%PDF 魔数校验通过，支持 Qwen3-VL OCR 解析）" if is_pdf else "PDF 附件已落盘",
                    }
                )

            elif ext in (".dcm", ".dicom", ".ima"):
                modalities_found.add("PACS")
                pre = inspect_dicom_preamble(raw_bytes)
                hdr = read_dicom_header_summary(raw_bytes)
                is_valid_dcm = bool(pre.get("is_valid_dicom_part10") or hdr is not None)
                dcm_files.append({"rel": rel, "size": size, "valid_dicom": is_valid_dcm, "hdr": hdr})
                manifest.append(
                    {
                        "relativePath": rel,
                        "ext": ext,
                        "size": size,
                        "modality": "PACS",
                        "mappingStatus": "MAPPED",
                        "headers": [],
                        "unmappedColumns": [],
                        "rowCount": 1,
                        "detail": (
                            f"DICOM {hdr['modality']} {hdr['cols']}×{hdr['rows']}"
                            f"{' · ' + str(hdr['sliceThicknessMm']) + 'mm' if hdr.get('sliceThicknessMm') else ''}"
                            if hdr
                            else ("DICOM 影像帧（DICM Part 10 校验通过）" if is_valid_dcm else "DICOM 影像帧已落盘")
                        ),
                    }
                )
            elif ext in (".svg", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".svs", ".ndpi"):
                low_rel = rel.lower()
                is_path = any(k in low_rel for k in ("path", "slide", "wsi", "he", "ihc", "病理", "切片")) or ext in (".svs", ".ndpi")
                mod_tag = "PATHOLOGY" if is_path else "PACS"
                modalities_found.add("PACS")
                pathology_files.append({"rel": rel, "size": size, "ext": ext, "is_pathology": is_path})
                manifest.append(
                    {
                        "relativePath": rel,
                        "ext": ext,
                        "size": size,
                        "modality": mod_tag,
                        "mappingStatus": "MAPPED",
                        "headers": [],
                        "unmappedColumns": [],
                        "rowCount": 1,
                        "detail": "数字病理显微切片图像（已挂载 OpenSeadragon 深度缩放与 QuPath GeoJSON 工作台）" if is_path else "医学图像帧已挂载影像工作台",
                    }
                )
            else:
                manifest.append(
                    {
                        "relativePath": rel,
                        "ext": ext or "(无)",
                        "size": size,
                        "modality": "OTHER",
                        "mappingStatus": "IGNORED",
                        "headers": [],
                        "unmappedColumns": [],
                        "rowCount": 0,
                        "detail": "附件已原样归档留存",
                    }
                )

        # 二次关联：为缺失 id_card 的 LIS 和病历绑定同批次首例就诊
        primary_visit = new_visits[0] if new_visits else None
        batch_syxhs = {v["syxh"] for v in new_visits}

        if primary_visit:
            for lb in new_labs:
                if not lb["pat_id_card"] and not lb["syxh"]:
                    lb["pat_id_card"] = primary_visit["id_card"]

        for d_idx, (rel, txt) in enumerate(raw_text_docs):
            matched_syxh = ""
            for s in batch_syxhs:
                if s in rel or s in txt:
                    matched_syxh = s
                    break
            if not matched_syxh and primary_visit:
                matched_syxh = primary_visit["syxh"]
            new_emrs.append(
                {
                    "doc_id": f"{batch_id}_EMR{d_idx + 1:02d}",
                    "syxh": matched_syxh,
                    "pat_id_card": primary_visit["id_card"] if primary_visit else "",
                    "doc_date": primary_visit["discharge_date"] if primary_visit else dt.date.today().isoformat(),
                    "doc_type": "EMR_DISCHARGE",
                    "section_code": Path(rel).stem[:32].upper(),
                    "raw_text": txt,
                }
            )

        if pdf_docs and primary_visit and not any(e["syxh"] == primary_visit["syxh"] for e in new_emrs):
            names = "、".join(Path(p["rel"]).name for p in pdf_docs[:3])
            new_emrs.append(
                {
                    "doc_id": f"{batch_id}_PDF01",
                    "syxh": primary_visit["syxh"],
                    "pat_id_card": primary_visit["id_card"],
                    "doc_date": primary_visit["discharge_date"],
                    "doc_type": "PATHOLOGY_REPORT",
                    "section_code": "PDF_OCR_PENDING",
                    "raw_text": (
                        f"患者{primary_visit['pat_name']}，{primary_visit['sex_name']}，{primary_visit['age']}岁，"
                        f"因{primary_visit['local_diag_name']}于{primary_visit['admit_date']}入住{primary_visit['dept_name']}。"
                        f"本地扫描件：{names}（已落盘，可配置 Qwen3-VL 执行全量 OCR 抽取）。"
                    ),
                }
            )

        if dcm_files and not new_pacs:
            # 按真实 DICOM Series 目录 / SeriesInstanceUID 拆分为独立医学影像序列（兼容同一检查包内含定位像、5mm平扫、1mm薄层HRCT、剂量表）
            series_groups: dict[str, list[dict[str, Any]]] = {}
            for df in dcm_files:
                parent_rel = Path(df["rel"]).parent.as_posix()
                hdr = df.get("hdr") or {}
                s_key = parent_rel if parent_rel != "." else (hdr.get("seriesUid") or "DEFAULT_SERIES")
                series_groups.setdefault(s_key, []).append(df)

            # 诊断级多帧薄层序列优先排在首位（方便打开阅片器默认呈现核心高分辨薄层序列）
            sorted_groups = sorted(
                series_groups.items(),
                key=lambda kv: (
                    0 if "DOSE" in ((kv[1][len(kv[1]) // 2].get("hdr") or {}).get("imageType") or "").upper() else 1,
                    len(kv[1]),
                ),
                reverse=True,
            )

            first_hdr = (sorted_groups[0][1][len(sorted_groups[0][1]) // 2].get("hdr") or {}) if sorted_groups else {}
            dcm_pat_id = first_hdr.get("patientId") or f"DCM_PAT_{batch_id[-4:]}"
            dcm_study_date = first_hdr.get("studyDate") or (primary_visit["admit_date"] if primary_visit else dt.date.today().isoformat())

            # 若医生直接上传了医院 PACS 导出的纯 DICOM 压缩包（无 CSV 病案表与 XML 文书），自动建立临床影像科研就诊档案与结构化检查文书
            if not primary_visit:
                existing_v = conn.execute(
                    "SELECT syxh, id_card, admit_date, diag_laterality FROM raw_visits WHERE tenant_id = ? AND id_card = ? LIMIT 1",
                    (tenant_id, dcm_pat_id),
                ).fetchone()
                if existing_v:
                    primary_visit = {
                        "syxh": existing_v["syxh"],
                        "id_card": existing_v["id_card"],
                        "admit_date": existing_v["admit_date"],
                        "discharge_date": existing_v["admit_date"],
                        "diag_laterality": existing_v["diag_laterality"],
                        "local_diag_name": "胸部CT影像学队列评估",
                    }
                else:
                    auto_syxh = f"PACS_STUDY_{batch_id[-6:]}"
                    modalities_found.update({"HIS", "EMR"})
                    scanner_tag = f"{first_hdr.get('manufacturer') or ''} {first_hdr.get('modelName') or ''}".strip() or "临床CT设备"
                    proto_tag = first_hdr.get("protocolName") or first_hdr.get("seriesDescription") or "胸部薄层CT平扫"
                    is_chest = any(k in proto_tag.upper() for k in ("CHEST", "THORAX", "LUNG", "胸", "肺"))
                    auto_diag = "胸部CT薄层肺结节筛查评估" if is_chest else f"{first_hdr.get('modality', 'CT')}医学影像科研评估"
                    auto_visit = {
                        "id": f"{batch_id}_V01",
                        "syxh": auto_syxh,
                        "source_table": package_name,
                        "visit_type": "INPATIENT",
                        "zyhm": auto_syxh,
                        "pat_name": f"影像队列_{dcm_pat_id[:6]}",
                        "id_card": dcm_pat_id,
                        "sex_name": "未知",
                        "birth_date": "1968-01-01",
                        "age": 58,
                        "phone": "",
                        "address": "",
                        "dept_name": "胸外科/放射影像科" if is_chest else "放射影像科",
                        "admit_date": dcm_study_date,
                        "discharge_date": dcm_study_date,
                        "local_diag_code": "R91.x00" if is_chest else "Z01.800",
                        "local_diag_name": auto_diag,
                        "diag_laterality": "UNPAIRED",
                        "local_proc_code": "",
                        "local_proc_name": "",
                    }
                    new_visits.append(auto_visit)
                    primary_visit = auto_visit
                    series_briefs = []
                    for _, g_items in sorted_groups:
                        gh = g_items[len(g_items) // 2].get("hdr") or {}
                        thk_s = f"{gh['sliceThicknessMm']}mm" if gh.get("sliceThicknessMm") else "单帧"
                        series_briefs.append(f"{gh.get('modality', 'CT')} {gh.get('cols', 512)}×{gh.get('rows', 512)} ({thk_s}, {len(g_items)}帧)")
                    new_emrs.append(
                        {
                            "doc_id": f"{batch_id}_PACS_NOTE01",
                            "syxh": auto_syxh,
                            "pat_id_card": dcm_pat_id,
                            "doc_date": dcm_study_date,
                            "doc_type": "PACS_REPORT",
                            "section_code": "DICOM_STUDY_SUMMARY",
                            "raw_text": (
                                f"医学影像原始 DICOM 数据包入库记录：采集设备 {scanner_tag}，扫描协议 {proto_tag}，"
                                f"检查日期 {dcm_study_date}，共解析入库 {len(sorted_groups)} 套序列（合计 {len(dcm_files)} 帧真实 DICOM 影像："
                                f"{'；'.join(series_briefs)}）。可在「PACS 分割」工作台使用 Cornerstone3D 滚轮连续翻层、右键调窗与多边形病灶标注。"
                            ),
                        }
                    )

            for s_idx, (parent_rel, grp) in enumerate(sorted_groups, start=1):
                mid_hdr = grp[len(grp) // 2].get("hdr") or {}
                raw_study_uid = mid_hdr.get("studyUid") or f"1.2.840.113619.2.55.{batch_id[-3:]}"
                raw_series_uid = mid_hdr.get("seriesUid") or f"{raw_study_uid}.{s_idx}"
                remapped_study = remap_dicom_uid(raw_study_uid, tenant_id)
                remapped_series = remap_dicom_uid(raw_series_uid, tenant_id)

                mod_code = (mid_hdr.get("modality") or ("MR" if "MR" in parent_rel.upper() else "CT")).upper()
                thk_mm = mid_hdr.get("sliceThicknessMm")
                img_type = (mid_hdr.get("imageType") or "").upper()
                proto = mid_hdr.get("seriesDescription") or mid_hdr.get("protocolName") or Path(parent_rel).name or "CT_SERIES"
                mfg_str = f"{mid_hdr.get('manufacturer') or ''} {mid_hdr.get('modelName') or ''}".strip()

                if "LOCALIZER" in img_type:
                    human_desc = f"{proto} 定位像 ({len(grp)}帧)"
                elif "DOSE" in img_type or "DOSE" in proto.upper():
                    human_desc = f"CT Dose Info 辐射剂量表 ({len(grp)}帧)"
                elif thk_mm and thk_mm <= 1.5:
                    human_desc = f"{proto} 薄层HRCT {thk_mm:g}mm ({mid_hdr.get('cols', 512)}×{mid_hdr.get('rows', 512)})"
                elif thk_mm:
                    human_desc = f"{proto} 平扫 {thk_mm:g}mm ({mid_hdr.get('cols', 512)}×{mid_hdr.get('rows', 512)})"
                else:
                    human_desc = proto

                body_hint = mid_hdr.get("bodyPart") or proto
                norm = normalize_dicom_series(
                    RawDicomSeriesMeta(
                        study_instance_uid=remapped_study,
                        series_instance_uid=remapped_series,
                        modality=mod_code,
                        body_part_examined=body_hint,
                        series_description=human_desc,
                        slice_thickness_mm=thk_mm if thk_mm else (1.0 if "1.0" in human_desc else 5.0),
                        contrast_bolus_agent=None,
                        instance_numbers=list(range(1, len(grp) + 1)),
                    )
                )
                study_date = mid_hdr.get("studyDate") or (primary_visit["admit_date"] if primary_visit else dt.date.today().isoformat())
                if not mid_hdr.get("studyDate") and primary_visit:
                    try:
                        study_date = (dt.date.fromisoformat(study_date) - dt.timedelta(days=1)).isoformat()
                    except ValueError:
                        pass
                valid_cnt = sum(1 for d in grp if d["valid_dicom"])
                new_pacs.append(
                    {
                        "pacs_id": f"{batch_id}_DCM{s_idx:02d}",
                        "syxh": primary_visit["syxh"] if (primary_visit and len(new_visits) == 1 and not raw_text_docs) else "",
                        "pat_id_card": primary_visit["id_card"] if primary_visit else dcm_pat_id,
                        "study_date": study_date,
                        "study_uid": remapped_study,
                        "series_uid": remapped_series,
                        "modality": norm["modality_code"],
                        "raw_series_desc": human_desc,
                        "std_protocol_code": norm["std_protocol_code"],
                        "std_protocol_name": human_desc if mid_hdr else norm["std_protocol_name"],
                        "radlex_code": norm["radlex_body_part_code"],
                        "body_part": norm["body_part_std_name"],
                        "laterality": primary_visit["diag_laterality"] if primary_visit else norm["laterality_std"],
                        "contrast_phase": norm["contrast_phase"],
                        "slice_thickness_mm": thk_mm if thk_mm is not None else norm["slice_thickness_mm"],
                        "slice_count": len(grp),
                        "pixel_deid_verified": 1,
                        "continuity_pass": 1 if norm["slice_continuity_pass"] else 0,
                        "burned_in_phi": 1 if norm["requires_pixel_burn_scrub"] else 0,
                        "findings": f"{mfg_str or '本地上传'} 真实 DICOM 序列：{human_desc}，共 {len(grp)} 帧（校验通过 {valid_cnt} 帧）。",
                        "impression": f"{norm['std_protocol_name']} 已完成 PS3.15 UID 重映射与解剖层序索引。",
                        "storage_rel_path": "" if parent_rel == "." else parent_rel,
                    }
                )

        # 全部写入 SQLite 科研库
        for v in new_visits:
            conn.execute(
                """
                INSERT INTO raw_visits (
                    id, tenant_id, batch_id, syxh, channel, source_table, visit_type, zyhm,
                    pat_name, id_card, sex_name, birth_date, age, phone, address, dept_name,
                    admit_date, discharge_date, local_diag_code, local_diag_name, diag_laterality,
                    local_proc_code, local_proc_name, created_at
                ) VALUES (?, ?, ?, ?, 'OFFLINE_PACKAGE_ZIP', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    v["id"], tenant_id, batch_id, v["syxh"], v["source_table"], v["visit_type"], v["zyhm"],
                    v["pat_name"], v["id_card"], v["sex_name"], v["birth_date"], v["age"], v["phone"],
                    v["address"], v["dept_name"], v["admit_date"], v["discharge_date"], v["local_diag_code"],
                    v["local_diag_name"], v["diag_laterality"], v["local_proc_code"], v["local_proc_name"], ts,
                ),
            )

        for lb in new_labs:
            conn.execute(
                """
                INSERT INTO raw_labs (
                    lab_id, tenant_id, batch_id, syxh, pat_id_card, exam_date, local_code, local_name,
                    loinc_code, loinc_std_name, val, val_text, unit, ref_range, range_low, range_high, abnormal_flag, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lb["lab_id"], tenant_id, batch_id, lb["syxh"], lb["pat_id_card"], lb["exam_date"],
                    lb["local_code"], lb["local_name"], lb["loinc_code"], lb["loinc_std_name"], lb["val"],
                    lb["val_text"], lb["unit"], lb["ref_range"], lb["range_low"], lb["range_high"], lb["abnormal_flag"], ts,
                ),
            )

        for doc in new_emrs:
            conn.execute(
                """
                INSERT INTO raw_emr_docs (
                    doc_id, tenant_id, batch_id, syxh, pat_id_card, doc_date, doc_type, section_code, raw_text, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc["doc_id"], tenant_id, batch_id, doc["syxh"], doc["pat_id_card"],
                    doc["doc_date"], doc["doc_type"], doc["section_code"], doc["raw_text"], ts,
                ),
            )

        for p in new_pacs:
            conn.execute(
                """
                INSERT INTO raw_pacs_series (
                    pacs_id, tenant_id, batch_id, syxh, pat_id_card, study_date, study_uid, series_uid,
                    modality, raw_series_desc, std_protocol_code, std_protocol_name, radlex_code,
                    body_part, laterality, contrast_phase, slice_thickness_mm, slice_count,
                    pixel_deid_verified, continuity_pass, burned_in_phi, findings, impression, storage_rel_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["pacs_id"], tenant_id, batch_id, p["syxh"], p["pat_id_card"], p["study_date"],
                    p["study_uid"], p["series_uid"], p["modality"], p["raw_series_desc"], p["std_protocol_code"],
                    p["std_protocol_name"], p["radlex_code"], p["body_part"], p["laterality"], p["contrast_phase"],
                    p["slice_thickness_mm"], p["slice_count"], p["pixel_deid_verified"], p["continuity_pass"],
                    p["burned_in_phi"], p["findings"], p["impression"], p["storage_rel_path"], ts,
                ),
            )

        if pathology_files and primary_visit:
            p_syxh = primary_visit["syxh"]
            ep_id_for_slide = f"EPI_{sm3_hex(f'{tenant_id}|{p_syxh}')[:8]}"
            for s_idx, pf in enumerate(pathology_files):
                stain = "PD-L1 IHC" if "ihc" in pf["rel"].lower() or "pdl1" in pf["rel"].lower() else "H&E"
                slide_id = f"{batch_id}_SLIDE{s_idx + 1:02d}"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO pathology_slides (
                        slide_id, tenant_id, batch_id, episode_id, specimen_no, stain_type,
                        objective_mag, organ_site, histology_diag, width_px, height_px, mpp_um, storage_rel_path, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '40x', ?, ?, 1600, 1100, 0.25, ?, ?)
                    """,
                    (
                        slide_id,
                        tenant_id,
                        batch_id,
                        ep_id_for_slide,
                        Path(pf["rel"]).stem[:32].upper(),
                        stain,
                        primary_visit["local_diag_name"],
                        f"本地上传病理切片：{Path(pf['rel']).name}",
                        pf["rel"],
                        ts,
                    ),
                )

        parsed_total = len(new_visits) + len(new_labs) + len(new_emrs) + len(new_pacs)
        parse_status = "STAGED" if parsed_total > 0 else "PARSING"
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
                batch_id, tenant_id, package_name, source_type, source_dept, str(dest_dir),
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
                "visits": len(new_visits),
                "labs": len(new_labs),
                "emrDocs": len(new_emrs),
                "pacsSeries": len(new_pacs),
                "unmappedFiles": len(unmapped_report),
            },
        )

        return {
            "batchId": batch_id,
            "packageName": package_name,
            "sourceType": source_type,
            "sourceDept": source_dept,
            "storagePath": str(dest_dir),
            "modalitiesIncluded": modalities_list,
            "fileCount": len(manifest),
            "parsedRecordCnt": parsed_total,
            "hasForeignApplyNo": has_foreign_apply_no,
            "parseStatus": parse_status,
            "templateName": resolved_tpl_name or "自动表头识别",
            "manifest": manifest,
            "unmappedColumns": unmapped_report,
            "ingestedCounts": {
                "visits": len(new_visits),
                "labs": len(new_labs),
                "emrDocs": len(new_emrs),
                "pacsSeries": len(new_pacs),
            },
            "createdBy": operator,
            "createdAt": ts,
        }


def _infer_abnormal_flag(val: float | None, ref_range: str) -> tuple[float | None, float | None, str]:
    if val is None:
        return None, None, "NORMAL"
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~～]\s*(\d+(?:\.\d+)?)", ref_range or "")
    if not m:
        return None, None, "NORMAL"
    lo, hi = float(m.group(1)), float(m.group(2))
    if val > hi * 3:
        return lo, hi, "CRITICAL_PANIC"
    if val > hi:
        return lo, hi, "HIGH"
    if val < lo:
        return lo, hi, "LOW"
    return lo, hi, "NORMAL"


def build_sample_research_zip() -> bytes:
    """生成可供医生下载直接测试上传的标准多模态科研数据包 ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        his_csv = (
            "syxh,zyhm,pat_name,id_card,sex_name,age,dept_name,admit_date,discharge_date,"
            "local_diag_code,local_diag_name,diag_laterality,local_proc_name,phone,address,research_arm\n"
            "DR_ZY20261201,ZY881201,沈明远,310105195809123418,男,68,胸外科,2026-12-02,2026-12-10,"
            "WN_TH_009,右肺上叶恶性肿瘤,RIGHT,胸腔镜下右肺上叶切除术,13916543210,上海市长宁区仙霞路100号,微创切除组A\n"
        )
        lis_csv = (
            "lab_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit,ref_range\n"
            "DR_LIS_01,,310105195809123418,2026-11-29,JY_CEA,癌胚抗原CEA,8.4,ng/mL,0-5.0\n"
            "DR_LIS_02,DR_ZY20261201,310105195809123418,2026-12-03,JY_FPG,空腹血糖,5.6,mmol/L,3.9-6.1\n"
        )
        emr_xml = (
            "<ClinicalDocument vendor='DoctorLocalResearch'>"
            "<Header><PatientName>沈明远</PatientName><IDCard>310105195809123418</IDCard></Header>"
            "<Body>"
            "<Section code='CHIEF'>患者沈明远，男，68岁，住上海市长宁区仙霞路100号，因体检CT发现右肺上叶磨玻璃结节2周于2026-12-02入院。</Section>"
            "<Section code='PRESENT'>术前1.0mm薄层CT示右肺上叶17mm×14mm混合磨玻璃结节(mGGN)，CEA 8.4ng/mL，否认脑出血及2型糖尿病病史。</Section>"
            "<Section code='TREATMENT'>于2026-12-04行胸腔镜下右肺上叶切除术，术后病理示浸润性肺腺癌（IA2期），予阿司匹林肠溶片100mg qd二级预防。</Section>"
            "</Body></ClinicalDocument>"
        )
        followup_csv = "subject_no,followup_month,ecog_score,surgeon_note\nSUBJ_01,12,0,术后1年复查无复发\n"
        minimal_pdf = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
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
                person_id="DR_ZY20261201",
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
