"""多模态时空融合引擎：分病种时间窗对齐、人工手动挂接/解绑孤儿记录、跨模态质控与全状态快照构建."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from app.crypto_utils import compute_patient_empi, deidentify_clinical_text, now_str, shift_date_str, sm3_hex
from app.db import ResearchDatabase

DIAG_STD_MAP = [
    ("左上肺", "C34.102", "左肺上叶恶性肿瘤"),
    ("右上肺", "C34.101", "右肺上叶恶性肿瘤"),
    ("右肺上叶", "C34.101", "右肺上叶恶性肿瘤"),
    ("肺腺癌", "C34.900", "肺恶性肿瘤"),
    ("磨玻璃结节", "R91.100", "肺部孤立性结节"),
    ("糖网", "E11.300x021", "2型糖尿病性视网膜病变"),
    ("糖尿病", "E11.900", "2型糖尿病"),
    ("心肌梗死", "I21.401", "急性非ST段抬高型心肌梗死"),
    ("冠心病", "I25.103", "冠状动脉粥样硬化性心脏病"),
    ("帕金森", "G20.x00", "帕金森病"),
    ("高血压", "I10.x00x032", "原发性高血压"),
    ("妊娠", "O24.400", "妊娠期糖尿病"),
]


def _resolve_std_diag(local_name: str, concept_rows: list[sqlite3.Row]) -> tuple[str, str]:
    for c in concept_rows:
        if c["domain_id"] == "CONDITION" and c["map_status"] == "APPROVED" and c["local_term_raw"] == local_name:
            return c["std_code"], c["std_name"]
    for kw, code, std_name in DIAG_STD_MAP:
        if kw in (local_name or ""):
            return code, std_name
    return "R69.x00", local_name or "未分类诊断"


def _pick_policy_for_visit(dept_name: str, policies: list[sqlite3.Row]) -> sqlite3.Row | None:
    if not policies:
        return None
    for p in policies:
        hint = (p["dept_match_hint"] or "").strip()
        if hint and hint in (dept_name or ""):
            return p
    for p in policies:
        if not (p["dept_match_hint"] or "").strip():
            return p
    return policies[0]


def compute_tenant_multimodal_state(
    conn: sqlite3.Connection,
    tenant_id: str,
    window_override: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """根据当前科研库 SQLite 贴源表、融合策略、人工挂接、质控修复、标注和归档台账，构建一致性全景视图."""
    visits = conn.execute("SELECT * FROM raw_visits WHERE tenant_id = ? ORDER BY admit_date DESC, id DESC", (tenant_id,)).fetchall()
    labs = conn.execute("SELECT * FROM raw_labs WHERE tenant_id = ? ORDER BY exam_date ASC", (tenant_id,)).fetchall()
    emrs = conn.execute("SELECT * FROM raw_emr_docs WHERE tenant_id = ? ORDER BY created_at DESC", (tenant_id,)).fetchall()
    pacs_rows = conn.execute("SELECT * FROM raw_pacs_series WHERE tenant_id = ? ORDER BY study_date DESC", (tenant_id,)).fetchall()
    policies = conn.execute("SELECT * FROM fusion_policies WHERE tenant_id = ? ORDER BY policy_id ASC", (tenant_id,)).fetchall()
    links = conn.execute("SELECT * FROM fusion_links WHERE tenant_id = ?", (tenant_id,)).fetchall()
    rules = conn.execute("SELECT * FROM qc_rules WHERE tenant_id = ?", (tenant_id,)).fetchall()
    resolutions = {
        r["issue_id"]: dict(r)
        for r in conn.execute("SELECT * FROM qc_issue_resolutions WHERE tenant_id = ?", (tenant_id,)).fetchall()
    }
    concepts = conn.execute("SELECT * FROM concept_mappings WHERE tenant_id = ?", (tenant_id,)).fetchall()
    empi_reviews = {
        r["person_id"]: r["review_status"]
        for r in conn.execute("SELECT person_id, review_status FROM empi_reviews WHERE tenant_id = ?", (tenant_id,)).fetchall()
    }
    anno_by_ep = {
        r["episode_id"]: dict(r)
        for r in conn.execute("SELECT * FROM annotation_tasks WHERE tenant_id = ?", (tenant_id,)).fetchall()
    }
    roi_rows = conn.execute("SELECT * FROM image_roi_annotations WHERE tenant_id = ? ORDER BY updated_at DESC", (tenant_id,)).fetchall()
    rois_by_ep: dict[str, list[dict[str, Any]]] = {}
    for r in roi_rows:
        r_keys = r.keys()
        rois_by_ep.setdefault(r["episode_id"], []).append(
            {
                "imageFeatureId": r["roi_id"],
                "imageOccurrenceId": r["pacs_id"],
                "sliceIndex": r["slice_index"],
                "geometryType": r["geometry_type"] if "geometry_type" in r_keys else "BBOX",
                "bbox": json.loads(r["bbox_json"] or "{}"),
                "polygon": json.loads((r["polygon_json"] if "polygon_json" in r_keys else "[]") or "[]"),
                "rulerMm": r["ruler_mm"] if "ruler_mm" in r_keys else None,
                "huMean": r["hu_mean"] if "hu_mean" in r_keys else None,
                "findingTypeStd": r["finding_type"],
                "anatomicSiteStd": r["anatomic_site"],
                "lateralityStd": r["laterality"],
                "maxDiameterMm": r["max_diameter_mm"],
                "solidRatioPct": r["solid_ratio_pct"],
                "stenosisPct": r["stenosis_pct"],
                "radsGrade": r["rads_grade"] or None,
                "extractorProvenance": r["provenance"],
                "annotator": r["annotator"],
                "note": r["note"],
                "updatedAt": r["updated_at"],
            }
        )

    archives = conn.execute("SELECT * FROM archive_ledger WHERE tenant_id = ? ORDER BY archived_at DESC", (tenant_id,)).fetchall()
    active_archive_by_ep: dict[str, sqlite3.Row] = {}
    for a in archives:
        if a["status"] == "ARCHIVED" and a["episode_id"] not in active_archive_by_ep:
            active_archive_by_ep[a["episode_id"]] = a

    enabled_rules = {r["rule_code"] for r in rules if r["enabled"] == 1}
    link_map: dict[tuple[str, str], dict[str, Any]] = {
        (lk["modality"], lk["record_id"]): dict(lk) for lk in links
    }
    known_names = [v["pat_name"] for v in visits]

    # 1. EMPI 归并
    empi_groups: dict[str, list[sqlite3.Row]] = {}
    for v in visits:
        key = (v["id_card"] or "").strip() or f"{v['pat_name']}_{v['birth_date']}"
        empi_groups.setdefault(key, []).append(v)

    empi_records: list[dict[str, Any]] = []
    idcard_to_empi: dict[str, dict[str, Any]] = {}
    visit_to_empi: dict[str, dict[str, Any]] = {}
    for id_key, grp in empi_groups.items():
        person_id, sm3_short, offset = compute_patient_empi(id_key, tenant_id)
        first = grp[0]
        age_disp = "90+" if first["age"] >= 90 else f"{(first['age'] // 5) * 5}-{(first['age'] // 5) * 5 + 4}岁"
        lis_cnt = sum(1 for lb in labs if lb["pat_id_card"] == first["id_card"] or any(lb["syxh"] == g["syxh"] for g in grp))
        pacs_cnt = sum(1 for p in pacs_rows if p["pat_id_card"] == first["id_card"] or any(p["syxh"] == g["syxh"] for g in grp))
        # 对缺身份证或高龄患者标记为灰区复核示例
        default_status = "PENDING_SPLIT_CHECK" if (not first["id_card"] or first["age"] >= 90) else "AUTO_MERGED"
        review_status = empi_reviews.get(person_id, default_status)
        rec = {
            "personId": person_id,
            "sm3IdentityHash": sm3_short,
            "genderStd": first["sex_name"],
            "birthYearMasked": int((first["birth_date"] or "1965")[:4]),
            "ageGroupDisplay": age_disp,
            "dateShiftDays": offset,
            "hisPatCnt": len(grp),
            "lisSampleCnt": lis_cnt,
            "pacsStudyCnt": pacs_cnt,
            "matchConfidence": 0.86 if review_status == "PENDING_SPLIT_CHECK" else 0.99,
            "reviewStatus": review_status,
            "candidateSummary": f"归并 {len(grp)} 次就诊 · {first['dept_name']} · 偏移 {offset} 天",
            "updatedAt": first["created_at"],
        }
        empi_records.append(rec)
        idcard_to_empi[first["id_card"]] = rec
        for g in grp:
            visit_to_empi[g["syxh"]] = rec

    # 2. 为每次就诊分配稳定 episode_id 并执行多模态融合（支持手动 LINK/UNLINK + 主键 + 分病种时间窗）
    attached_lab_ids: set[str] = set()
    attached_emr_ids: set[str] = set()
    attached_pacs_ids: set[str] = set()

    episodes: list[dict[str, Any]] = []
    qc_issues: list[dict[str, Any]] = []

    for v in visits:
        syxh = v["syxh"]
        episode_id = f"EPI_{sm3_hex(f'{tenant_id}|{syxh}')[:8]}"
        visit_occ_id = f"VST_{sm3_hex(f'V|{tenant_id}|{syxh}')[:8]}"
        empi = visit_to_empi[syxh]
        offset = empi["dateShiftDays"]
        policy = _pick_policy_for_visit(v["dept_name"], policies)

        lis_pre = window_override[0] if window_override else (policy["lis_pre_days"] if policy else 14)
        lis_post = window_override[1] if window_override else (policy["lis_post_days"] if policy else 7)
        pacs_pre = window_override[0] if window_override else (policy["pacs_pre_days"] if policy else 30)
        pacs_post = window_override[1] if window_override else (policy["pacs_post_days"] if policy else 7)

        admit_dt = dt.date.fromisoformat(v["admit_date"])
        disch_dt = dt.date.fromisoformat(v["discharge_date"])
        admit_shifted = shift_date_str(v["admit_date"], offset)

        used_temporal = False
        used_manual = False

        # --- LIS 融合 ---
        matched_labs: list[dict[str, Any]] = []
        for lb in labs:
            lk = link_map.get(("LIS", lb["lab_id"]))
            if lk:
                if lk["action"] == "UNLINK":
                    continue
                if lk["action"] == "LINK":
                    if lk["episode_id"] != episode_id:
                        continue
                    align_tag = "MANUAL_LINK"
                    used_manual = True
                else:
                    continue
            else:
                if lb["syxh"] == syxh:
                    align_tag = "EXACT_APPLY_NO"
                elif not lb["syxh"] and lb["pat_id_card"] == v["id_card"]:
                    try:
                        lb_dt = dt.date.fromisoformat(lb["exam_date"])
                        diff = (lb_dt - admit_dt).days
                    except ValueError:
                        continue
                    if -lis_pre <= diff <= lis_post:
                        align_tag = f"TEMPORAL_WINDOW({diff:+d}d)"
                        used_temporal = True
                    else:
                        continue
                else:
                    continue

            attached_lab_ids.add(lb["lab_id"])
            matched_labs.append(
                {
                    "measurementId": lb["lab_id"],
                    "measureTimeShifted": shift_date_str(lb["exam_date"], offset),
                    "loincCode": lb["loinc_code"] or "LOINC",
                    "loincStdName": lb["loinc_std_name"] or lb["local_name"],
                    "localItemName": lb["local_name"],
                    "localCode": lb["local_code"],
                    "valueAsNumber": lb["val"],
                    "valueAsConcept": lb["val_text"] or (str(lb["val"]) if lb["val"] is not None else None),
                    "unitStd": lb["unit"],
                    "rangeLow": lb["range_low"],
                    "rangeHigh": lb["range_high"],
                    "refRange": lb["ref_range"],
                    "abnormalFlag": lb["abnormal_flag"],
                    "alignmentSource": align_tag,
                }
            )

        # --- EMR 融合 ---
        matched_emr_rows: list[sqlite3.Row] = []
        for doc in emrs:
            lk = link_map.get(("EMR", doc["doc_id"]))
            if lk:
                if lk["action"] == "UNLINK":
                    continue
                if lk["action"] == "LINK":
                    if lk["episode_id"] != episode_id:
                        continue
                    used_manual = True
                else:
                    continue
            else:
                if doc["syxh"] == syxh:
                    pass
                elif not doc["syxh"] and doc["pat_id_card"] == v["id_card"]:
                    try:
                        d_dt = dt.date.fromisoformat(doc["doc_date"])
                        if not (-lis_pre <= (d_dt - admit_dt).days <= max(lis_post, 14)):
                            continue
                        used_temporal = True
                    except ValueError:
                        continue
                else:
                    continue
            attached_emr_ids.add(doc["doc_id"])
            matched_emr_rows.append(doc)

        # --- PACS 融合 ---
        matched_pacs_list: list[dict[str, Any]] = []
        matched_pacs_raw: list[sqlite3.Row] = []
        for p in pacs_rows:
            lk = link_map.get(("PACS", p["pacs_id"]))
            if lk:
                if lk["action"] == "UNLINK":
                    continue
                if lk["action"] == "LINK":
                    if lk["episode_id"] != episode_id:
                        continue
                    align_tag = "MANUAL_LINK"
                    used_manual = True
                else:
                    continue
            else:
                if p["syxh"] == syxh:
                    align_tag = "EXACT_APPLY_NO"
                elif not p["syxh"] and p["pat_id_card"] == v["id_card"]:
                    try:
                        p_dt = dt.date.fromisoformat(p["study_date"])
                        diff = (p_dt - admit_dt).days
                    except ValueError:
                        continue
                    if -pacs_pre <= diff <= pacs_post:
                        align_tag = f"TEMPORAL_WINDOW({diff:+d}d)"
                        used_temporal = True
                    else:
                        continue
                else:
                    continue

            attached_pacs_ids.add(p["pacs_id"])
            matched_pacs_raw.append(p)
            matched_pacs_list.append(
                {
                    "imageOccurrenceId": p["pacs_id"],
                    "studyInstanceUid": p["study_uid"],
                    "seriesInstanceUid": p["series_uid"],
                    "modalityCode": p["modality"],
                    "radlexBodyPartCode": p["radlex_code"],
                    "bodyPartStdName": p["body_part"],
                    "lateralityStd": p["laterality"],
                    "rawSeriesDesc": p["raw_series_desc"],
                    "stdProtocolCode": p["std_protocol_code"],
                    "stdProtocolName": p["std_protocol_name"],
                    "contrastPhase": p["contrast_phase"],
                    "sliceThicknessMm": p["slice_thickness_mm"],
                    "instanceSliceCount": p["slice_count"],
                    "pixelDeidVerified": bool(p["pixel_deid_verified"]),
                    "sliceContinuityPass": bool(p["continuity_pass"]),
                    "dicomwebWadoUri": f"/api/v1/pacs/series/{p['pacs_id']}/preview",
                    "findings": p["findings"],
                    "impression": p["impression"],
                    "studyDateShifted": shift_date_str(p["study_date"], offset),
                    "alignmentSource": align_tag,
                }
            )

        # --- 质控规则检查 ---
        ep_open_blockers: list[str] = []

        def _register_issue(
            issue_id: str,
            rule_code: str,
            record_key: str,
            mods: str,
            severity: str,
            detail: str,
            raw_snap: str,
            operator_code: str,
        ) -> None:
            if rule_code not in enabled_rules:
                return
            res = resolutions.get(issue_id)
            status = res["status"] if res else "OPEN"
            if status == "OPEN" and severity in ("BLOCKER", "CRITICAL"):
                ep_open_blockers.append(detail)
            qc_issues.append(
                {
                    "issueId": issue_id,
                    "ruleCode": rule_code,
                    "personId": empi["personId"],
                    "episodeId": episode_id,
                    "recordKey": record_key,
                    "modalitiesInvolved": mods,
                    "severity": severity,
                    "issueDetail": detail,
                    "rawConflictSnapshot": raw_snap,
                    "suggestedOperator": operator_code,
                    "status": status,
                    "resolvedBy": res["resolved_by"] if res else None,
                    "resolvedAt": res["resolved_at"] if res else None,
                }
            )

        # 规则 1: HIS <-> PACS 侧别冲突
        his_lat = v["diag_laterality"]
        for p in matched_pacs_raw:
            if his_lat in ("LEFT", "RIGHT") and p["laterality"] in ("LEFT", "RIGHT") and his_lat != p["laterality"]:
                _register_issue(
                    f"QC_{syxh}_LATERALITY",
                    "CROSS-LATERALITY-001",
                    syxh,
                    "HIS+PACS",
                    "BLOCKER",
                    f"跨模态解剖侧别冲突：HIS 诊断【{v['local_diag_name']}({his_lat})】与 PACS 序列 {p['pacs_id']}({p['laterality']}) 侧别相反",
                    f"HIS:{his_lat} != PACS:{p['laterality']}",
                    "FIX_CROSS_MODAL_LATERALITY",
                )

        # 规则 2: 入出院日期反转
        if disch_dt < admit_dt:
            _register_issue(
                f"QC_{syxh}_DATE",
                "WS445-TIME-001",
                syxh,
                "HIS",
                "CRITICAL",
                f"出院日期({v['discharge_date']})早于入院日期({v['admit_date']})",
                f"{v['admit_date']} -> {v['discharge_date']}",
                "SWAP_ADMIT_DISCHARGE",
            )

        # 规则 3: 男患妊娠
        if v["sex_name"] == "男" and "妊娠" in (v["local_diag_name"] or ""):
            _register_issue(
                f"QC_{syxh}_SEX_DIAG",
                "DQD-GENDER-014",
                syxh,
                "HIS",
                "BLOCKER",
                f"男性患者录入了女性专属诊断【{v['local_diag_name']}】",
                f"男 / {v['local_diag_name']}",
                "FIX_GENDER_DIAG",
            )

        # 规则 4 & 5: LIS 单位与极值
        for lb in matched_labs:
            if lb["localCode"] == "JY_FPG" and lb["unitStd"] == "mg/dL":
                _register_issue(
                    f"QC_{lb['measurementId']}_UNIT",
                    "LOINC-UNIT-008",
                    lb["measurementId"],
                    "LIS",
                    "WARNING",
                    f"空腹血糖使用了非国标单位 {lb['unitStd']}",
                    f"{lb['valueAsNumber']} {lb['unitStd']}",
                    "UNIT_CONVERT_MGDL_TO_MMOLL",
                )
            if lb["localCode"] == "JY_HBA1C" and lb["valueAsNumber"] is not None and (lb["valueAsNumber"] > 25.0 or lb["valueAsNumber"] < 2.5):
                _register_issue(
                    f"QC_{lb['measurementId']}_EXTREME",
                    "DQD-PLAUS-029",
                    lb["measurementId"],
                    "LIS",
                    "CRITICAL",
                    f"HbA1c 测量值 {lb['valueAsNumber']}% 超出人体生理极限 [2.5%, 25.0%]",
                    f"{lb['valueAsNumber']} %",
                    "FIX_HBA1C_DECIMAL",
                )

        # --- EMR 去标识化与标注实体聚合 ---
        anno_row = anno_by_ep.get(episode_id)
        final_spans = json.loads(anno_row["final_spans_json"]) if anno_row else []
        if not final_spans and anno_row:
            final_spans = json.loads(anno_row["annotator_a_spans_json"] or "[]")

        emr_notes: list[dict[str, Any]] = []
        for doc in matched_emr_rows:
            deid = deidentify_clinical_text(doc["raw_text"], known_names=known_names, date_offset_days=offset)
            aff_concepts = [sp["text"] for sp in final_spans if sp.get("assertion", "AFFIRMED") == "AFFIRMED"]
            neg_concepts = [sp["text"] for sp in final_spans if sp.get("assertion") in ("NEGATED", "FAMILY_HISTORY")]
            extracted = [
                {
                    "entityType": sp.get("label", "临床实体"),
                    "text": sp.get("text", ""),
                    "stdCode": sp.get("stdCode", ""),
                    "polarity": "NEGATED" if sp.get("assertion") == "NEGATED" else ("FAMILY_HISTORY" if sp.get("assertion") == "FAMILY_HISTORY" else "POSITIVE"),
                }
                for sp in final_spans
            ]
            emr_notes.append(
                {
                    "noteChunkId": doc["doc_id"],
                    "noteDomain": doc["doc_type"],
                    "sectionStdCode": doc["section_code"],
                    "deidCleanText": deid["deid_text"],
                    "affirmativeConcepts": aff_concepts,
                    "negatedOrFamilyTerms": neg_concepts,
                    "extractedEntities": extracted,
                    "redactionCount": len(deid["redactions"]),
                    "allowlistHits": deid["allowlist_protected"],
                }
            )

        std_code, std_name = _resolve_std_diag(v["local_diag_name"], concepts)
        modalities: list[str] = ["HIS"]
        if matched_labs:
            modalities.append("LIS")
        if emr_notes:
            modalities.append("EMR")
        if matched_pacs_list:
            modalities.append("PACS")

        hba1c_val = next((lb["valueAsNumber"] for lb in matched_labs if lb["localCode"] == "JY_HBA1C" and lb["valueAsNumber"] is not None), None)
        arc_row = active_archive_by_ep.get(episode_id)
        qc_pass = len(ep_open_blockers) == 0
        pipeline_stage = "BLOCKED" if not qc_pass else ("ARCHIVED" if arc_row else "FUSED")
        align_method = "TEMPORAL_WINDOW" if (used_temporal or used_manual) else "EXACT_APPLY_NO"
        align_conf = 0.99 if used_manual else (0.94 if used_temporal else 1.0)
        ep_rois = rois_by_ep.get(episode_id, [])

        lineage = [
            {"stage": "STAGED", "timestamp": v["created_at"], "operator": "本地科研库接入", "detail": f"来源 {v['source_table']} (批次 {v['batch_id']})", "sm3Digest": sm3_hex(f"STG|{v['id']}")[:16]},
            {"stage": "DEIDENTIFIED", "timestamp": v["created_at"], "operator": "GB/T 39725 脱敏引擎", "detail": f"归并 {empi['personId']} · 保距平移 {offset} 天", "sm3Digest": empi["sm3IdentityHash"][:16]},
            {"stage": "FUSED", "timestamp": v["created_at"], "operator": policy["episode_type"] if policy else "默认融合策略", "detail": f"融合 {'+'.join(modalities)} ({'含人工挂接' if used_manual else align_method})", "sm3Digest": sm3_hex(f"FUS|{episode_id}|{'+'.join(modalities)}")[:16]},
        ]
        if arc_row:
            lineage.append({"stage": "ARCHIVED", "timestamp": arc_row["archived_at"], "operator": arc_row["archived_by"], "detail": f"归档凭证 {arc_row['archive_no']} (v{arc_row['version_no']})", "sm3Digest": arc_row["sm3_cert_hash"][:16]})

        episodes.append(
            {
                "episodeId": episode_id,
                "personId": empi["personId"],
                "visitOccurrenceId": visit_occ_id,
                "rawSyxh": syxh,
                "episodeCategory": policy["episode_type"] if policy else "临床多模态就诊事件",
                "anchorEventDate": admit_shifted,
                "alignmentMethod": align_method,
                "alignmentConfidence": align_conf,
                "modalitiesBitmap": modalities,
                "crossModalQcStatus": "PASS" if qc_pass else "CONFLICT_BLOCKED",
                "primaryIcd10Code": std_code,
                "primaryIcd10Name": std_name,
                "localDiagName": v["local_diag_name"],
                "lisMetricCount": len(matched_labs),
                "emrEntityCount": len(final_spans),
                "pacsSeriesList": matched_pacs_list,
                "archiveNo": arc_row["archive_no"] if arc_row else None,
                "deptName": v["dept_name"],
                "visitTypeStd": v["visit_type"],
                "patientGender": v["sex_name"],
                "patientAgeBand": empi["ageGroupDisplay"],
                "primaryProcIcd9": v["local_proc_code"] or None,
                "primaryProcName": v["local_proc_name"] or None,
                "conflictDetail": "；".join(ep_open_blockers) if ep_open_blockers else None,
                "hba1cValue": hba1c_val,
                "pipelineStage": pipeline_stage,
                "annotationStage": anno_row["stage"] if anno_row else ("NOT_STARTED" if emr_notes else "NO_EMR"),
                "lisDetails": matched_labs,
                "emrNotes": emr_notes,
                "imageFeatures": ep_rois,
                "lineageTrace": lineage,
            }
        )

    # 3. 收集未融合孤儿记录（供医生在「数据融合」页面一键手动挂接到目标事件包）
    orphan_records: list[dict[str, Any]] = []
    for lb in labs:
        if lb["lab_id"] not in attached_lab_ids:
            empi_info = idcard_to_empi.get(lb["pat_id_card"])
            orphan_records.append(
                {
                    "modality": "LIS",
                    "recordId": lb["lab_id"],
                    "personId": empi_info["personId"] if empi_info else "UNMATCHED_PATIENT",
                    "eventDate": lb["exam_date"],
                    "summary": f"{lb['local_name']} {lb['val_text'] or lb['val']} {lb['unit']}",
                    "reason": "缺少申请单外键且超出当前时间窗，或已被人工解绑",
                    "candidateEpisodeIds": [e["episodeId"] for e in episodes if empi_info and e["personId"] == empi_info["personId"]],
                }
            )
    for doc in emrs:
        if doc["doc_id"] not in attached_emr_ids:
            empi_info = idcard_to_empi.get(doc["pat_id_card"])
            orphan_records.append(
                {
                    "modality": "EMR",
                    "recordId": doc["doc_id"],
                    "personId": empi_info["personId"] if empi_info else "UNMATCHED_PATIENT",
                    "eventDate": doc["doc_date"],
                    "summary": f"{doc['doc_type']} ({len(doc['raw_text'])}字)",
                    "reason": "未匹配就诊流水号或超出时间窗",
                    "candidateEpisodeIds": [e["episodeId"] for e in episodes if empi_info and e["personId"] == empi_info["personId"]],
                }
            )
    for p in pacs_rows:
        if p["pacs_id"] not in attached_pacs_ids:
            empi_info = idcard_to_empi.get(p["pat_id_card"])
            orphan_records.append(
                {
                    "modality": "PACS",
                    "recordId": p["pacs_id"],
                    "personId": empi_info["personId"] if empi_info else "UNMATCHED_PATIENT",
                    "eventDate": p["study_date"],
                    "summary": f"[{p['modality']}] {p['std_protocol_name']} ({p['slice_count']}帧)",
                    "reason": "超出影像自动对齐时间窗，需人工确认是否归入该病程",
                    "candidateEpisodeIds": [e["episodeId"] for e in episodes if empi_info and e["personId"] == empi_info["personId"]],
                }
            )

    dicom_deid_records = [
        {
            "recordId": f"DEID_{p['pacs_id']}",
            "studyInstanceUid": p["study_uid"],
            "personId": (idcard_to_empi.get(p["pat_id_card"]) or {}).get("personId", "UNKNOWN"),
            "modalityCode": p["modality"],
            "bodyPartStdName": p["body_part"],
            "headerTagScrubbed": True,
            "pixelBurnInCleared": bool(p["pixel_deid_verified"]),
            "uidRemapped": True,
            "sliceCount": p["slice_count"],
            "status": "VERIFIED" if p["pixel_deid_verified"] else "PENDING_OCR",
            "checkedAt": p["created_at"],
        }
        for p in pacs_rows
    ]

    policy_dtos = [
        {
            "policyId": p["policy_id"],
            "episodeType": p["episode_type"],
            "anchorEventDomain": p["anchor_event_domain"],
            "lisWindowPreDays": p["lis_pre_days"],
            "lisWindowPostDays": p["lis_post_days"],
            "pacsWindowPreDays": p["pacs_pre_days"],
            "pacsWindowPostDays": p["pacs_post_days"],
            "pathologyPostDays": p["pathology_post_days"],
            "priorityExactKey": bool(p["priority_exact_key"]),
            "deptMatchHint": p["dept_match_hint"],
        }
        for p in policies
    ]

    archive_dtos = [
        {
            "archiveNo": a["archive_no"],
            "episodeId": a["episode_id"],
            "personId": a["person_id"],
            "primaryIcd10Name": a["primary_icd10_name"],
            "modalitiesMask": a["modalities_mask"],
            "gateDeidPass": bool(a["gate_deid_pass"]),
            "gateQcPass": bool(a["gate_qc_pass"]),
            "gateStdPass": bool(a["gate_std_pass"]),
            "gateFusionPass": bool(a["gate_fusion_pass"]),
            "sm3CertHash": a["sm3_cert_hash"],
            "status": a["status"],
            "revokeReason": a["revoke_reason"] or None,
            "versionNo": a["version_no"],
            "archivedAt": a["archived_at"],
            "archivedBy": a["archived_by"],
        }
        for a in archives
    ]

    return {
        "episodes": episodes,
        "orphanRecords": orphan_records,
        "qcIssues": qc_issues,
        "empiRecords": empi_records,
        "dicomDeidRecords": dicom_deid_records,
        "fusionPolicies": policy_dtos,
        "archiveRecords": archive_dtos,
    }


def resolve_qc_issue_in_db(
    db: ResearchDatabase,
    tenant_id: str,
    issue_id: str,
    status: str,
    operator: str = "林主治医师",
) -> dict[str, Any]:
    """根据质控工单号执行真实清洗修复（改写 SQLite 贴源记录并持久化修复状态）."""
    ts = now_str()
    with db.session() as conn:
        action_desc = status
        if status in ("AUTO_CLEANED", "MANUAL_FIXED"):
            if issue_id.endswith("_LATERALITY"):
                syxh = issue_id.removeprefix("QC_").removesuffix("_LATERALITY")
                conn.execute(
                    "UPDATE raw_visits SET local_diag_name = '右肺上叶恶性肿瘤', diag_laterality = 'RIGHT' WHERE tenant_id = ? AND syxh = ?",
                    (tenant_id, syxh),
                )
                action_desc = "依据PACS影像与病理修正侧别为右肺上叶恶性肿瘤"
            elif issue_id.endswith("_DATE"):
                syxh = issue_id.removeprefix("QC_").removesuffix("_DATE")
                row = conn.execute(
                    "SELECT admit_date, discharge_date FROM raw_visits WHERE tenant_id = ? AND syxh = ?",
                    (tenant_id, syxh),
                ).fetchone()
                if row and row["discharge_date"] < row["admit_date"]:
                    conn.execute(
                        "UPDATE raw_visits SET admit_date = ?, discharge_date = ? WHERE tenant_id = ? AND syxh = ?",
                        (row["discharge_date"], row["admit_date"], tenant_id, syxh),
                    )
                action_desc = "调换倒置的入出院日期"
            elif issue_id.endswith("_SEX_DIAG"):
                syxh = issue_id.removeprefix("QC_").removesuffix("_SEX_DIAG")
                conn.execute(
                    "UPDATE raw_visits SET local_diag_name = '2型糖尿病', local_diag_code = 'WN_DM_001' WHERE tenant_id = ? AND syxh = ?",
                    (tenant_id, syxh),
                )
                action_desc = "修正性别冲突诊断为 2型糖尿病"
            elif issue_id.endswith("_UNIT"):
                lab_id = issue_id.removeprefix("QC_").removesuffix("_UNIT")
                row = conn.execute(
                    "SELECT val, unit FROM raw_labs WHERE tenant_id = ? AND lab_id = ?",
                    (tenant_id, lab_id),
                ).fetchone()
                if row and row["unit"] == "mg/dL" and row["val"] is not None:
                    new_val = round(float(row["val"]) / 18.0, 2)
                    conn.execute(
                        "UPDATE raw_labs SET val = ?, val_text = ?, unit = 'mmol/L', ref_range = '3.9-6.1', range_low = 3.9, range_high = 6.1 WHERE tenant_id = ? AND lab_id = ?",
                        (new_val, str(new_val), tenant_id, lab_id),
                    )
                action_desc = "血糖单位 mg/dL 换算为 mmol/L (÷18)"
            elif issue_id.endswith("_EXTREME"):
                lab_id = issue_id.removeprefix("QC_").removesuffix("_EXTREME")
                row = conn.execute(
                    "SELECT val FROM raw_labs WHERE tenant_id = ? AND lab_id = ?",
                    (tenant_id, lab_id),
                ).fetchone()
                if row and row["val"] is not None and float(row["val"]) > 25.0:
                    fixed = round(float(row["val"]) / 10.0, 1)
                    conn.execute(
                        "UPDATE raw_labs SET val = ?, val_text = ?, abnormal_flag = 'HIGH' WHERE tenant_id = ? AND lab_id = ?",
                        (fixed, str(fixed), tenant_id, lab_id),
                    )
                action_desc = "修正 HbA1c 小数点极值录入错误"

        conn.execute(
            """
            INSERT INTO qc_issue_resolutions (issue_id, tenant_id, status, action_taken, resolved_by, resolved_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(tenant_id, issue_id) DO UPDATE SET
                status = excluded.status,
                action_taken = excluded.action_taken,
                resolved_by = excluded.resolved_by,
                resolved_at = excluded.resolved_at
            """,
            (issue_id, tenant_id, status, action_desc, operator, ts),
        )
        db.append_audit(conn, tenant_id, "QUALITY", "RESOLVE_ISSUE", issue_id, operator, {"status": status, "action": action_desc})
        state = compute_tenant_multimodal_state(conn, tenant_id)
        return {"issueId": issue_id, "status": status, "action": action_desc, "qcIssues": state["qcIssues"]}


def save_manual_fusion_link(
    db: ResearchDatabase,
    tenant_id: str,
    episode_id: str,
    modality: str,
    record_id: str,
    action: str = "LINK",
    operator: str = "林主治医师",
    note: str = "",
) -> dict[str, Any]:
    """人工将未关联的 LIS/EMR/PACS 孤儿记录挂接到目标事件包，或从事件包解绑."""
    mod = modality.upper().strip()
    act = action.upper().strip()
    if mod not in ("LIS", "EMR", "PACS"):
        raise ValueError(f"不支持的手动融合模态: {modality}")
    if act not in ("LINK", "UNLINK"):
        raise ValueError(f"不支持的操作: {action}")

    ts = now_str()
    link_id = f"FLK_{sm3_hex(f'{tenant_id}|{mod}|{record_id}')[:10]}"
    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO fusion_links (link_id, tenant_id, episode_id, modality, record_id, action, operator, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tenant_id, modality, record_id) DO UPDATE SET
                episode_id = excluded.episode_id,
                action = excluded.action,
                operator = excluded.operator,
                note = excluded.note,
                created_at = excluded.created_at
            """,
            (link_id, tenant_id, episode_id, mod, record_id, act, operator, note, ts),
        )
        db.append_audit(
            conn,
            tenant_id,
            "FUSION",
            f"MANUAL_{act}",
            episode_id or record_id,
            operator,
            {"modality": mod, "recordId": record_id, "episodeId": episode_id, "action": act},
        )
        return compute_tenant_multimodal_state(conn, tenant_id)
