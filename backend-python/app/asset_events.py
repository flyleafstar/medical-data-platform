"""Associate original files only by explicit keys. File-only events are not HIS encounters."""
from __future__ import annotations

import json
from pathlib import Path

from app.ai_bridge import load_ai_module
from app.crypto_utils import sm3_hex
from app.dicom_input import series_groups, volume_geometry
from app.intake_gate import is_missing

_dicom = load_ai_module("dicom_normalizer")
remap_uid = load_ai_module("dicom_deid").remap_dicom_uid


def standalone(visits, batch, kind, date="", patient="", *, key=""):
    index = len(visits) + 1
    key = key or f"ASSET_{batch}_{index}"
    event = {
        "id": key, "syxh": key, "channel": "ASSET", "source_table": kind, "visit_type": "独立资料",
        "zyhm": "", "pat_name": "", "id_card": f"UNLINKED_{key}" if is_missing(patient) else patient,
        "sex_name": "未提供", "birth_date": "", "age": -1, "phone": "", "address": "",
        "dept_name": "未提供", "admit_date": date, "discharge_date": date,
        "local_diag_code": "", "local_diag_name": "", "diag_laterality": "UNPAIRED",
        "local_proc_code": "", "local_proc_name": "",
    }
    visits.append(event)
    return event


def historical(conn, tid):
    """Provide a stable container for unpaired project records from early imports."""
    result = {}
    for domain,table,field,day,kind in (("PACS","raw_pacs_series","pacs_id","study_date","独立影像索引"),
                                        ("EMR","raw_emr_docs","doc_id","doc_date","独立文书")):
        for rid,batch,date,card,created,archived in conn.execute(f"""SELECT r.{field},r.batch_id,r.{day},r.pat_id_card,r.created_at,b.archived
                FROM {table} r LEFT JOIN work_batches b ON b.tenant_id=r.tenant_id AND b.item_id=r.batch_id
                WHERE r.tenant_id=? AND r.syxh='' AND NOT EXISTS(SELECT 1 FROM fusion_links l
                WHERE l.tenant_id=r.tenant_id AND l.modality=? AND l.record_id=r.{field} AND l.action='LINK')""",
                (tid,domain)):
            event = standalone([],batch,kind,date,card,key="ASSET_HISTORY_"+domain+"_"+rid)
            result[domain,rid] = dict(event,batch_id=batch,archived=archived,created_at=created)
    return result


def check_studies(conn,tid,series,visits):
    """One study cannot have conflicting patients, study dates or source encounters."""
    studies = {}
    def check(uid,patient,day,visit):
        current = ("" if is_missing(patient) else patient,day,visit if visit in visits else "")
        known = studies.get(uid,("","",""))
        if any(a and b and a!=b for a,b in zip(current,known)):
            raise ValueError("同一检查的患者、检查日期或指定就诊不一致，请核对检查 UID 和序列归属")
        studies[uid] = tuple(a or b for a,b in zip(current,known))
    for item in series:
        check(item["study_uid"],item["pat_id_card"],item["study_date"],item["syxh"])
    for row in conn.execute("""SELECT study_uid,pat_id_card,study_date,syxh FROM raw_pacs_series
            WHERE tenant_id=? AND study_uid IN (SELECT value FROM json_each(?))""",(tid,json.dumps(list(studies)))):
        check(*row)


def attach_documents(documents, visits, batch, candidates, *, independent=False):
    rows = []
    for idx, doc in enumerate(documents, start=1):
        rel, text = doc["rel"], doc["text"]
        # 散装文书的目录或文件名不是就诊凭据。旧工作台仍按原有方式保留未关联记录。
        event = standalone(visits, batch, "独立文书") if independent or not candidates else None
        rows.append({
            "doc_id": f"{batch}_EMR{idx:02d}", "syxh": event["syxh"] if event else "",
            "pat_id_card": event["id_card"] if event else "", "doc_date": event["discharge_date"] if event else "",
            "doc_type": "EMR_PDF_OCR" if doc["ocr"] else "EMR_" + Path(rel).suffix[1:].upper(),
            "section_code": "UPLOADED_TEXT", "raw_text": text, "rel": rel, "pages": doc["pages"],
        })
    return rows


def match_study_reports(indexed, images, tid):
    """Match a study-level index to one series, or a shared report to the whole study."""
    studies = {}
    for image in images:
        series = studies.setdefault(remap_uid(image["study"], tid), {})
        uid = remap_uid(image["series"], tid)
        series[uid] = series.get(uid, 0) + image["frames"]
    for report in list(indexed):
        study = report["study_uid"]
        if study not in studies or report["has_series_uid"]:
            continue
        if len(studies[study]) > 1 and not (report["findings"] or report["impression"]):
            raise ValueError("同一检查包含多个序列，空正文索引请逐条指定序列 UID")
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


def attach_series(images, tid, batch, visits, candidates, indexed, existing, study_visits=None, *, require_visit_key=False):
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
        patient = "" if is_missing(first["patient"]) else first["patient"]
        if index and first["studyDate"] != index["study_date"]:
            raise ValueError("影像索引和原片的检查日期不符")
        if index and index["modality"] not in ("OT", header["modality"]):
            raise ValueError("影像索引和原片的模态不符")
        frame_count = sum(item["frames"] for item in group)
        if index and index["slice_count"] not in (0, frame_count):
            raise ValueError("影像索引和原片的帧数不符，请核对序列是否完整")
        if index and index["pat_id_card"] and index["pat_id_card"] != patient:
            raise ValueError("影像索引与原片的患者编号不符")
        visit_key = index["syxh"] if index else ""
        previous = (study_visits or {}).get(first["study"]) or (existing.get(visit_key) if visit_key else None)
        if previous or candidates and (not require_visit_key or visit_key):
            # PatientID 仅核对患者键，索引中的就诊号只在该患者的就诊中选择。
            linked = [previous] if previous else candidates
            choices = [v for v in linked if patient and v["id_card"] == patient
                       and (not visit_key or v["syxh"] == visit_key)]
            if len(choices) != 1:
                raise ValueError("DICOM 患者编号缺失或无法唯一匹配对应就诊，请核对患者和就诊编号")
            visit = choices[0]
        else:
            if first["study"] not in studies:
                # Keep unscoped IDs from unrelated uploads separate.
                scope = first["issuer"] or batch
                key = "DICOM_" + sm3_hex(f"{scope}|{patient}") if patient else ""
                if require_visit_key and index and index["pat_id_card"]:
                    key = index["pat_id_card"]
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


def attach_slides(slides, tid, batch, visits):
    # 散装图像没有结构化就诊键。一份原件对应一条独立资料，多页共用同一归属。
    for slide in slides:
        event = standalone(visits, batch, "独立病理或图像资料")
        slide["episode"] = "EPI_" + sm3_hex(f"{tid}|{event['syxh']}")[:8]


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
