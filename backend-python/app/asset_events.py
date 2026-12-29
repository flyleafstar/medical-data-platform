"""Associate original files only by explicit keys. File-only events are not HIS encounters."""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.ai_bridge import load_ai_module
from app.crypto_utils import sm3_hex
from app.dicom_input import series_groups, volume_geometry

_dicom = load_ai_module("dicom_normalizer")
remap_uid = load_ai_module("dicom_deid").remap_dicom_uid


def standalone(visits, batch, kind, date="", patient=""):
    index = len(visits) + 1
    key = f"ASSET_{batch}_{index}"
    event = {
        "id": key, "syxh": key, "channel": "ASSET", "source_table": kind, "visit_type": "独立资料",
        "zyhm": "", "pat_name": "", "id_card": patient or f"UNLINKED_{key}",
        "sex_name": "未提供", "birth_date": "", "age": -1, "phone": "", "address": "",
        "dept_name": "未提供", "admit_date": date, "discharge_date": date,
        "local_diag_code": "", "local_diag_name": "", "diag_laterality": "UNPAIRED",
        "local_proc_code": "", "local_proc_name": "",
    }
    visits.append(event)
    return event


def by_path(rel, candidates):
    matches = [v for v in candidates
               if re.search(r"(?<![A-Za-z0-9])" + re.escape(v["syxh"]) + r"(?![A-Za-z0-9])", rel)]
    return matches[0] if len(matches) == 1 else None


def attach_documents(documents, visits, batch, candidates):
    rows = []
    for idx, doc in enumerate(documents, start=1):
        rel, text = doc["rel"], doc["text"]
        event = by_path(doc["match_path"], candidates)
        if not candidates:
            event = standalone(visits, batch, "独立文书")
        rows.append({
            "doc_id": f"{batch}_EMR{idx:02d}", "syxh": event["syxh"] if event else "",
            "pat_id_card": event["id_card"] if event else "", "doc_date": event["discharge_date"] if event else "",
            "doc_type": "EMR_PDF_OCR" if doc["ocr"] else "EMR_" + Path(rel).suffix[1:].upper(),
            "section_code": "UPLOADED_TEXT", "raw_text": text, "rel": rel, "pages": doc["pages"],
        })
    return rows


def match_study_reports(indexed, images, tid):
    """Expand a single study-level report only across original series with that exact Study UID."""
    studies = {}
    for image in images:
        series = studies.setdefault(remap_uid(image["study"], tid), {})
        uid = remap_uid(image["series"], tid)
        series[uid] = series.get(uid, 0) + image["frames"]
    for report in list(indexed):
        study = report["study_uid"]
        if (study not in studies or report["has_series_uid"] or
                not (report["findings"] or report["impression"])):
            continue
        if sum(p["study_uid"] == study for p in indexed) != 1:
            raise ValueError("同一检查有多条索引或报告，请逐条指定序列 UID")
        if not (report["pat_id_card"] or report["syxh"]):
            raise ValueError("检查级报告缺少可核对的患者或就诊编号")
        if report["slice_count"] not in (0, sum(studies[study].values())):
            raise ValueError("检查级报告的帧数与原片总数不符")
        indexed.remove(report)
        indexed.extend(dict(report, series_uid=uid, has_series_uid=True, slice_count=n)
                       for uid, n in studies[study].items())
    return {(study, uid) for study, series in studies.items() for uid in series}


def attach_series(images, tid, batch, visits, candidates, indexed, existing, study_visits=None):
    studies = {}
    for number, group in enumerate(series_groups(images), 1):
        first = group[0]
        header = {**first["hdr"], "volumeGeometry": volume_geometry(group)}
        study_uid = remap_uid(first["study"], tid)
        series_uid = remap_uid(first["series"], tid)
        matches = [p for p in indexed if p.get("has_series_uid") and p["study_uid"] == study_uid and p["series_uid"] == series_uid]
        if len(matches) > 1:
            raise ValueError("同一 DICOM 序列匹配多个索引，请核对后重试")
        index = matches[0] if matches else None
        patient = first["patient"]
        if index and first["studyDate"] != index["study_date"]:
            raise ValueError("影像索引和原片的检查日期不符")
        if index and index["modality"] not in ("OT", header["modality"]):
            raise ValueError("影像索引和原片的模态不符")
        frame_count = sum(item["frames"] for item in group)
        if index and index["slice_count"] not in (0, frame_count):
            raise ValueError("影像索引和原片的帧数不符，请核对序列是否完整")
        previous = (study_visits or {}).get(first["study"]) or (existing.get(index["syxh"]) if index else None)
        if candidates or previous:
            # A separate PACS upload may explicitly reference a previous visit via its index.
            linked = [previous] if previous else candidates
            choices = [v for v in linked if patient and patient in (v["id_card"], v["syxh"], v["zyhm"])]
            if len(choices) > 1 and index:
                choices = [v for v in choices if v["syxh"] == index["syxh"]]
            if len(choices) != 1:
                raise ValueError("DICOM 患者编号无法唯一匹配同批就诊，请核对后重试")
            visit = choices[0]
            if index and ((index["syxh"] and index["syxh"] != visit["syxh"])
                          or (index["pat_id_card"] and index["pat_id_card"] != visit["id_card"])):
                raise ValueError("影像索引和原片指向不同就诊")
        else:
            if index and index["pat_id_card"] and (not patient or index["pat_id_card"] != patient):
                raise ValueError("影像索引与原片的患者编号不符")
            if first["study"] not in studies:
                # Keep unscoped IDs from unrelated uploads separate.
                scope = first["issuer"] or batch
                key = "DICOM_" + sm3_hex(f"{scope}|{patient}") if patient else ""
                studies[first["study"]] = standalone(visits, batch, "独立影像检查", first["studyDate"], key)
            visit = studies[first["study"]]
        instance_numbers = [item["instance"] for item in group]
        norm = _dicom.normalize_dicom_series(_dicom.RawDicomSeriesMeta(
            study_instance_uid=study_uid, series_instance_uid=series_uid,
            modality=header["modality"], body_part_examined=first["anatomy"],
            series_description=first["desc"], slice_thickness_mm=header["sliceThicknessMm"],
            contrast_bolus_agent=first["contrast"], instance_numbers=[],
        ))
        contiguous = len(set(instance_numbers)) == len(group) and max(instance_numbers) - min(instance_numbers) == len(group) - 1
        item = {
            "pacs_id": f"{batch}_DCM{number:02d}", "syxh": visit["syxh"], "pat_id_card": visit["id_card"],
            "study_date": first["studyDate"], "study_uid": study_uid, "series_uid": series_uid,
            "modality": header["modality"], "raw_series_desc": first["desc"],
            "std_protocol_code": norm["std_protocol_code"], "std_protocol_name": norm["std_protocol_name"],
            "radlex_code": norm["radlex_body_part_code"], "body_part": norm["body_part_std_name"],
            "laterality": first["laterality"], "contrast_phase": norm["contrast_phase"],
            "slice_thickness_mm": header["sliceThicknessMm"], "slice_count": frame_count,
            "pixel_deid_verified": 0, "continuity_pass": int(contiguous),
            "burned_in_phi": int(any(f["burned"] for f in group)),
            "findings": index["findings"] if index else "", "impression": index["impression"] if index else "",
            "storage_rel_path": first["rel"],
            "frame_index_json": json.dumps([[f["rel"], f["frames"]] for f in group], ensure_ascii=False),
            "viewer_json": json.dumps(header, ensure_ascii=False, allow_nan=False),
        }
        if index:
            indexed.remove(index)
        indexed.append(item)


def attach_slides(slides, tid, batch, visits, candidates):
    for slide in slides:
        visit = by_path(slide["match_path"], candidates)
        if visit is None:
            visit = standalone(visits, batch, "独立病理或图像资料")
        visit_no = visit["syxh"]
        slide["episode"] = "EPI_" + sm3_hex(f"{tid}|{visit_no}")[:8]


def store_slides(conn, slides, tid, batch, ts):
    sequence = 0
    for seq, slide in enumerate(slides, 1):
        for number, (width, height) in enumerate(slide["pages"], 1):
            sequence += 1
            _insert_slide(conn, slide, tid, batch, ts, seq, sequence, number, width, height)


def _insert_slide(conn, slide, tid, batch, ts, seq, sequence, number, width, height):
    conn.execute("""
        INSERT INTO pathology_slides (
            slide_id, tenant_id, batch_id, episode_id, specimen_no, stain_type,
            objective_mag, organ_site, histology_diag, width_px, height_px, mpp_um,
            mpp_y_um, storage_rel_path, tiled, created_at, page_number, page_count
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (f"{batch}_SLIDE{sequence:02d}", tid, batch, slide["episode"], f"IMAGE_{seq:02d}",
          "未提供", slide["objective"], "未提供", "未提供病理诊断", width, height,
          slide["mpp"], slide["mpp_y"], slide["rel"], int(slide["tiled"]), ts, number, len(slide["pages"])))
