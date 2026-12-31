"""核对患者和就诊，处理人工关联、跨模态质控和全状态快照。"""

from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
from collections import defaultdict
from functools import lru_cache
from itertools import chain
from urllib.parse import quote
from typing import Any

from app.crypto_utils import patient_offset, deidentify_clinical_text, now_str, shift_date_str, sm3_hex
from app.db import ResearchDatabase, has_legacy_tasks
from app.quality_checks import IDENTIFIER, builtin_result, definition, inspect, source_item, supported, unit_hold
from app.quality_library import has_content
from app.intake_gate import is_missing
from app.visit_window import policy_for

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


def _resolve_std_diag(local_name: str, concept_rows: list[sqlite3.Row], *, demo: bool) -> tuple[str, str]:
    for c in concept_rows:
        if c["domain_id"] == "CONDITION" and c["map_status"] == "APPROVED" and c["local_term_raw"] == local_name:
            return c["std_code"], c["std_name"]
    if not demo:
        return "", local_name or "未提供诊断"
    for kw, code, std_name in DIAG_STD_MAP:
        if kw in (local_name or ""):
            return code, std_name
    return "R69.x00", local_name or "未分类诊断"


def known_identifiers(visits):
    names = [v["pat_name"] for v in visits if v["pat_name"]]
    names += [v[k] for v in visits for k in ("syxh", "zyhm", "id_card", "phone", "address")
              if v[k] and len(v[k].strip()) >= 5]
    return names


def lab_record(lb, offset, align_tag, mappings, lab_info, shift_lab_date=shift_date_str):
    # MIMIC-IV can redact value while retaining a real valuenum.
    hidden = lb["val_text"].strip() == "___"
    text = "" if hidden else lb["val_text"]
    mapping = mappings.get(("MEASUREMENT_LIS", lb["batch_id"], lb["local_code"], lb["local_name"], lb["unit"]), {})
    return {
        "measurementId": lb["lab_id"],
        **lab_info.get(lb["lab_id"], {}),
        "measureTimeShifted": shift_lab_date(lb["exam_date"], offset),
        "batchId": lb["batch_id"],
        "loincCode": mapping.get("stdCode") or lb["loinc_code"] or "LOINC-UNMAPPED",
        "loincStdName": mapping.get("stdName") or lb["loinc_std_name"] or lb["local_name"],
        **({"mappingRevision": mapping["id"], "standardVersion": mapping["version"]} if mapping else {}),
        **({"standardEdition": mapping["editionId"]} if mapping.get("editionId") else {}),
        "localItemName": lb["local_name"],
        "localCode": lb["local_code"],
        "valueAsNumber": lb["val"],
        "valueAsConcept": text or (str(lb["val"]) if lb["val"] is not None else None),
        **({"resultTextWithheld": True} if hidden and lb["val"] is None else {}),
        "unitStd": lb["unit"],
        "rangeLow": lb["range_low"],
        "rangeHigh": lb["range_high"],
        "refRange": lb["ref_range"],
        "abnormalFlag": lb["abnormal_flag"],
        "alignmentSource": align_tag,
    }


def timeline_report(batch, method, series, notes):
    """Only a single matched TCIA study may use its separate findings document."""
    if method != "STUDY_TIMELINE" or not series or any(
            s["batchId"] != batch or s["alignmentSource"] != method for s in series):
        return None
    studies = {(s["studyInstanceUid"] or s["imageOccurrenceId"], s["studyDateShifted"], s["hasPixels"]) for s in series}
    if len(studies) != 1:
        return None
    matches = [n for n in notes if n["batchId"] == batch and n["sectionStdCode"] == "FINDINGS"
               and n["docDateShifted"] == series[0]["studyDateShifted"]]
    return matches[0] if len(matches) == 1 else None


def _same_visit(row, visit):
    """按原始双键核对，包括旧库先到的记录。独立资料仅认本批容器。"""
    if row["syxh"] != visit["syxh"] or row["pat_id_card"] != visit["id_card"]:
        return False
    if visit["channel"] == "ASSET":
        return row["batch_id"] == visit["batch_id"]
    return not is_missing(row["syxh"]) and not is_missing(row["pat_id_card"])


def _manual_guard(tid, groups, unresolved):
    from app.identity import episode_id, link_guard

    permitted = link_guard(tid, groups)
    visits = {v["syxh"]: v for group in groups.values() for v in group}

    def check(row, target):
        if target in unresolved or not permitted(row, target):
            return False
        key = row["syxh"]
        if not key:
            return True  # 仅校验人工决定的患者一致性，不能据此自动关联。
        visit = visits.get(key)
        return bool(visit and _same_visit(row, visit) and
                    (visit["channel"] == "ASSET" or target == episode_id(tid, key)))

    return check


def compute_tenant_multimodal_state(
    conn: sqlite3.Connection,
    tenant_id: str,
    window_override: tuple[int, int] | None = None,
    *, apply_mappings: bool = True, lab_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """根据当前科研库 SQLite 贴源表、融合策略、人工挂接、质控修复和归档台账，构建一致性全景视图."""
    visits = conn.execute("SELECT * FROM raw_visits WHERE tenant_id = ? ORDER BY admit_date DESC, id DESC", (tenant_id,)).fetchall()
    # Candidate labs are sorted within each visit below. Use the patient index here
    # and preserve its original tie order for records sharing a date.
    labs = () if lab_counts is not None else conn.execute("""SELECT lab_id,batch_id,syxh,pat_id_card,exam_date,local_code,local_name,
            loinc_code,loinc_std_name,val,val_text,unit,ref_range,range_low,range_high,abnormal_flag,
            source_record_id GLOB 'MIMIC_IV:*' AS mimic
        FROM raw_labs WHERE tenant_id=? ORDER BY pat_id_card,rowid""", (tenant_id,)).fetchall()
    emrs = conn.execute("""
        SELECT d.*, c.corrected_text, coalesce(c.revision, 0) AS ocr_revision FROM raw_emr_docs d
        LEFT JOIN emr_ocr_corrections c ON c.tenant_id = d.tenant_id AND c.doc_id = d.doc_id
          AND c.revision = (SELECT max(x.revision) FROM emr_ocr_corrections x
                            WHERE x.tenant_id = d.tenant_id AND x.doc_id = d.doc_id)
        WHERE d.tenant_id = ? ORDER BY d.created_at DESC, d.doc_id
    """, (tenant_id,)).fetchall()
    from app.intake_review import link_failures
    from app.lab_revisions import history, project
    if labs and (versions := history(conn, tenant_id)):
        labs = [project(row, versions) for row in labs]
    suspended = {r["lab_id"] for r,_,_ in link_failures(conn,tenant_id,excluded=True).values()}
    if suspended:
        labs = [r for r in labs if r["lab_id"] not in suspended]
    reviewed_labs = {json.loads(payload)["lab_id"]: "REVIEWED_WINDOW" if kind=="UNIQUE" else "REVIEWED_VISIT"
                     for payload,kind in conn.execute("""SELECT h.payload,d.kind FROM intake_holds h
                     JOIN intake_decisions d ON h.tenant_id=d.tenant_id AND h.decision=d.id
                     WHERE h.tenant_id=? AND d.status='LINKED'""",(tenant_id,))}
    copies = dict(conn.execute("SELECT pacs_id,copy_id FROM pixel_jobs WHERE tenant_id=? AND status='APPROVED'",(tenant_id,)))
    pacs_rows = conn.execute("SELECT * FROM raw_pacs_series WHERE tenant_id = ? ORDER BY study_date DESC", (tenant_id,)).fetchall()
    policies = conn.execute("SELECT * FROM fusion_policies WHERE tenant_id = ? ORDER BY policy_id ASC", (tenant_id,)).fetchall()
    links = conn.execute("SELECT * FROM fusion_links WHERE tenant_id = ?", (tenant_id,)).fetchall()
    rules = conn.execute("SELECT * FROM qc_rules WHERE tenant_id = ?", (tenant_id,)).fetchall()
    resolutions = {
        r["issue_id"]: dict(r)
        for r in conn.execute("SELECT * FROM qc_issue_resolutions WHERE tenant_id = ?", (tenant_id,)).fetchall()
    }
    prior_holds = defaultdict(dict)
    for row in conn.execute("SELECT * FROM qc_prior_holds WHERE tenant_id=?", (tenant_id,)):
        if resolutions.get(row["issue_id"], {}).get("action_taken") != "QUARANTINE_REVIEW":
            prior_holds[row["episode_id"]][row["issue_id"]] = row
    from app.standards import approved, term_key
    from app.incremental import lab_context
    lab_info = lab_context(conn, tenant_id) if labs else {}
    mappings = approved(conn, tenant_id) if apply_mappings else {}
    concepts = conn.execute("""SELECT * FROM concept_mappings WHERE tenant_id=?
        AND (map_id NOT IN ('MAP_'||tenant_id||'_001','MAP_'||tenant_id||'_002','MAP_'||tenant_id||'_003')
             OR tenant_id IN (SELECT tenant_id FROM workspaces WHERE is_sample=1))""", (tenant_id,)).fetchall()
    empi_reviews = {
        r["person_id"]: r["review_status"]
        for r in conn.execute("SELECT person_id, review_status FROM empi_reviews WHERE tenant_id = ?", (tenant_id,)).fetchall()
    }
    # Preserve the decisions made on OCR source text in older databases. No markup is read.
    reviewed_ocr = {tuple(r) for r in conn.execute(
        "SELECT episode_id,doc_id,revision FROM qc_ocr_reviews WHERE tenant_id=?", (tenant_id,)
    )}
    prior_reviews = {tuple(r) for r in conn.execute("""
        SELECT episode_id,doc_id FROM annotation_tasks WHERE tenant_id=? AND stage='APPROVED'
    """, (tenant_id,))} if has_legacy_tasks(conn) else set()
    archives = conn.execute("SELECT * FROM archive_ledger WHERE tenant_id = ? ORDER BY archived_at DESC", (tenant_id,)).fetchall()
    active_archive_by_ep: dict[str, sqlite3.Row] = {}
    for a in archives:
        if a["status"] == "ARCHIVED" and a["episode_id"] not in active_archive_by_ep:
            active_archive_by_ep[a["episode_id"]] = a

    enabled_rules = {r["rule_code"] for r in rules if r["enabled"] == 1}
    held = {key for key, r in resolutions.items() if r["status"] == "QUARANTINED"}
    checks = {r["rule_code"]: r["severity"] for r in rules
              if r["engine_expr_type"] == "LOCAL" and supported(r["rule_code"])
              and (r["enabled"] or any(key.endswith("_"+r["rule_code"]) for key in held))}
    link_map: dict[tuple[str, str], dict[str, Any]] = {
        (lk["modality"], lk["record_id"]): dict(lk) for lk in links
    }
    from app.identity import assignments, episode_id as event_id, person
    from app.asset_events import historical
    project = conn.execute("SELECT 1 FROM project_spaces WHERE tenant_id=?", (tenant_id,)).fetchone()
    if project and (any(not p["syxh"] for p in pacs_rows) or any(not d["syxh"] for d in emrs)):
        prior = historical(conn,tenant_id)
        visits.extend(prior.values())
        for domain,rows,field in (("PACS",pacs_rows,"pacs_id"),("EMR",emrs,"doc_id")):
            for idx,row in enumerate(rows):
                if alias:=prior.get((domain,row[field])):
                    rows[idx] = dict(row,syxh=alias["syxh"],pat_id_card=alias["id_card"])
    empi_groups, unresolved = assignments(conn, tenant_id, visits)
    from app.associations import reviewed as reviewed_assets
    targets = reviewed_assets(conn, tenant_id)
    if targets:
        moves = {v["syxh"]:targets[key] for v in visits if v["channel"]=="ASSET"
                 and (key:=event_id(tenant_id,v["syxh"])) in targets}
        for domain,rows,field in (("PACS",pacs_rows,"pacs_id"),("EMR",emrs,"doc_id")):
            for row in rows:
                if row["syxh"] in moves:
                    link_map[domain,row[field]] = dict(action="LINK",episode_id=moves[row["syxh"]])
    if link_map:
        permitted = _manual_guard(tenant_id, empi_groups, unresolved)
        for mod, rows, field in (("LIS",labs,"lab_id"), ("EMR",emrs,"doc_id"), ("PACS",pacs_rows,"pacs_id")):
            for row in rows:
                link = link_map.get((mod,row[field]))
                if link and link["action"]=="LINK" and not permitted(row,link["episode_id"]):
                    link["action"] = "UNLINK"
    if targets:
        visits = [v for v in visits if v["syxh"] not in moves]
        empi_groups = {k:[v for v in group if v["syxh"] not in moves] for k,group in empi_groups.items()}
    # 病历正文也可能直接引用就诊号、院内证件号和患者联系方式。
    known_names = known_identifiers(visits)

    # 人工决定优先。时间窗只能提供候选，不能代替就诊号。
    by_visit, by_link = defaultdict(list), defaultdict(list)
    for lab in labs:
        link = link_map.get(("LIS", lab["lab_id"]))
        if link:
            if link["action"] == "LINK":
                by_link[link["episode_id"]].append(lab)
        elif lab["syxh"]:
            by_visit[lab["syxh"]].append(lab)
    # Only expose identifiers and display geometry to authenticated internal users.
    # published_episode drops the source references from the query and export projections.
    slides = defaultdict(list)
    slide_checks = defaultdict(list)
    for r in conn.execute("""SELECT slide_id,episode_id,width_px,height_px,page_number,page_count,tiled,batch_id,mpp_um,mpp_y_um
                              FROM pathology_slides WHERE tenant_id=? ORDER BY rowid""", (tenant_id,)):
        page = {
            "slideId": r["slide_id"], "widthPx": r["width_px"], "heightPx": r["height_px"],
            "pageNumber": r["page_number"], "pageCount": r["page_count"], "tiled": bool(r["tiled"]),
        }
        slides[r["episode_id"]].append(page)
        scaled = all(x is not None and math.isfinite(x) and x > 0 for x in (r["mpp_um"], r["mpp_y_um"]))
        slide_checks[r["episode_id"]].append(dict(page, batchId=r["batch_id"], scaled=scaled))

    # 1. EMPI 归并
    ambiguous = set()
    empi_records: list[dict[str, Any]] = []
    idcard_to_empi: dict[str, dict[str, Any]] = {}
    visit_to_empi: dict[str, dict[str, Any]] = {}
    for sm3_short, grp in empi_groups.items():
        person_id, offset = person(sm3_short), patient_offset(sm3_short)
        first = next((v for v in grp if v["channel"]!="ASSET"),grp[0])
        age_disp = "90+" if first["age"] >= 90 else f"{(first['age'] // 5) * 5}-{(first['age'] // 5) * 5 + 4}岁"
        if first["age"] < 0:
            age_disp = "未提供"
        visit_count = sum(g["channel"] != "ASSET" for g in grp)
        # 对缺身份证或高龄患者标记为灰区复核示例
        default_status = "PENDING_SPLIT_CHECK" if (not first["id_card"] or first["age"] >= 90) else "AUTO_MERGED"
        review_status = empi_reviews.get(person_id, default_status)
        rec = {
            "personId": person_id,
            "sm3IdentityHash": sm3_short,
            "genderStd": first["sex_name"],
            "birthYearMasked": int(first["birth_date"][:4]) if first["birth_date"] else None,
            "ageGroupDisplay": age_disp,
            "dateShiftDays": offset,
            "hisPatCnt": visit_count,
            "lisSampleCnt": 0,
            "pacsStudyCnt": 0,
            "matchConfidence": 0.86 if review_status == "PENDING_SPLIT_CHECK" else 0.99,
            "reviewStatus": review_status,
            "candidateSummary": f"{visit_count} 次就诊 · {len(grp) - visit_count} 份独立资料 · 偏移 {offset} 天",
            "updatedAt": first["created_at"],
        }
        empi_records.append(rec)
        for g in grp:
            visit_to_empi[g["syxh"]] = rec
            card = g["id_card"]
            if not is_missing(card) and idcard_to_empi.setdefault(card, rec) is not rec:
                ambiguous.add(card)
    for card in ambiguous:
        del idcard_to_empi[card]

    # 2. 为每次就诊分配稳定 episode_id 并执行多模态融合（显式双键或复核关联）
    attached_lab_ids: set[str] = set()
    attached_emr_ids: set[str] = set()
    attached_pacs_ids: set[str] = set()

    episodes: list[dict[str, Any]] = []
    qc_issues: list[dict[str, Any]] = []
    qc_context = {}

    shift_lab_date = lru_cache(maxsize=4096)(shift_date_str)
    for v in visits:
        syxh = v["syxh"]
        episode_id = event_id(tenant_id, syxh)
        visit_occ_id = f"VST_{sm3_hex(f'V|{tenant_id}|{syxh}')[:8]}"
        empi = visit_to_empi[syxh]
        offset = empi["dateShiftDays"]
        policy = policy_for(v["dept_name"], policies)
        asset = v["channel"] == "ASSET"
        admit_dt = dt.date.fromisoformat(v["admit_date"]) if v["admit_date"] else None
        disch_dt = dt.date.fromisoformat(v["discharge_date"]) if v["discharge_date"] else None
        admit_shifted = shift_date_str(v["admit_date"], offset)

        used_manual = False
        study_match = {"TCIA_AR":"STUDY_TIMELINE","TCIA_NY":"SAME_DAY_STUDY"}.get(v["channel"])
        reviewed = None

        # --- LIS 融合 ---
        matched_labs: list[dict[str, Any]] = []
        mimic_labs = {}
        no_text = {}
        lab_candidates = chain(by_visit.get(syxh, ()), by_link.get(episode_id, ()))
        for lb in sorted(lab_candidates, key=lambda row: row["exam_date"]):
            if ("LIS", lb["lab_id"]) in link_map:
                align_tag = "MANUAL_LINK"
                used_manual = True
            elif lb["lab_id"] in reviewed_labs or _same_visit(lb, v):
                # 独立复核的检验已由 link_failures 按当前主索引和签批依据逐行校验。
                align_tag = reviewed_labs.get(lb["lab_id"], "EXACT_APPLY_NO")
                if align_tag!="EXACT_APPLY_NO" and reviewed!="REVIEWED_WINDOW":
                    reviewed = align_tag
            else:
                continue

            if lb["mimic"]:
                mimic_labs[lb["lab_id"]] = True
            if lb["val"] is not None and lb["val_text"].strip() in ("", "___"):
                no_text[lb["lab_id"]] = True
            attached_lab_ids.add(lb["lab_id"])
            matched_labs.append(lab_record(lb, offset, align_tag, mappings, lab_info, shift_lab_date))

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
            elif not _same_visit(doc, v):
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
            elif _same_visit(p, v):
                align_tag = "STANDALONE" if asset else study_match or "EXACT_APPLY_NO"
            else:
                continue

            attached_pacs_ids.add(p["pacs_id"])
            matched_pacs_raw.append(p)
            mapping = mappings.get(("PACS_PROTOCOL", p["batch_id"], p["modality"], p["raw_series_desc"], ""), {})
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
                    "batchId": p["batch_id"],
                    "stdProtocolCode": mapping.get("stdCode") or p["std_protocol_code"],
                    "stdProtocolName": mapping.get("stdName") or p["std_protocol_name"],
                    **({"mappingRevision": mapping["id"], "standardVersion": mapping["version"]} if mapping else {}),
                    **({"standardEdition": mapping["editionId"]} if mapping.get("editionId") else {}),
                    "contrastPhase": p["contrast_phase"],
                    "sliceThicknessMm": p["slice_thickness_mm"],
                    "instanceSliceCount": p["slice_count"],
                    "pixelDeidVerified": bool(p["pixel_deid_verified"]),
                    **({"pixelCopyId":copies[p["pacs_id"]]} if p["pacs_id"] in copies else {}),
                    "sliceContinuityPass": bool(p["continuity_pass"]),
                    "hasPixels": bool(p["storage_rel_path"] or p["batch_id"] == "BATCH_SEED_001"),
                    "dicomwebWadoUri": f"/api/research/v1/pacs/series/{quote(p['pacs_id'], safe='')}/dicom?tenantId={quote(tenant_id, safe='')}",
                    **{k: deidentify_clinical_text(p[k], known_names=known_names,
                                                   date_offset_days=offset)["deid_text"] if p[k] else ""
                       for k in ("findings", "impression")},
                    "studyDateShifted": shift_date_str(p["study_date"], offset),
                    "alignmentSource": align_tag,
                }
            )

        # --- 质控规则检查 ---
        ep_open_blockers: list[str] = []
        issue_start = len(qc_issues)

        def _register_issue(
            issue_id: str,
            rule_code: str,
            record_key: str,
            mods: str,
            severity: str,
            detail: str,
            raw_snap: str,
            operator_code: str,
            term: str | None = None,
        ) -> None:
            res = resolutions.get(issue_id)
            status = res["status"] if res else "OPEN"
            if (rule_code != "IDENTITY-SPLIT" and rule_code not in enabled_rules and status != "QUARANTINED"
                    and issue_id not in prior_holds.get(episode_id, ())):
                return
            if status == "QUARANTINED" or (status == "OPEN" and severity in ("BLOCKER", "CRITICAL")):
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
                    **({"termKey": term} if term else {}),
                    "status": status,
                    "resolvedBy": res["resolved_by"] if res and status!="OPEN" else None,
                    "resolvedAt": res["resolved_at"] if res and status!="OPEN" else None,
                }
            )

        if episode_id in unresolved:
            _register_issue("QC_" + episode_id + "_IDENTITY", "IDENTITY-SPLIT", episode_id, "HIS",
                            "BLOCKER", "来源患者键有多个归属，请到主索引纠错核实新增就诊", "", "REVIEW_IDENTITY")

        # 规则 1: HIS <-> PACS 侧别冲突
        his_lat = v["diag_laterality"]
        facts = qc_context[episode_id] = {
            "side": his_lat, "mimicLabs": mimic_labs,
            "noSourceText": no_text, "slides": slide_checks.get(episode_id, []),
            "nonVisit": asset or bool(study_match), "visitType": v["visit_type"],
            "stay": (admit_shifted, shift_date_str(v["discharge_date"], offset)),
            "WS445-TIME-001": disch_dt < admit_dt if admit_dt and disch_dt else None,
            "DQD-GENDER-014": (v["sex_name"] == "男" and "妊娠" in v["local_diag_name"])
            if v["sex_name"] in ("男", "女") and v["local_diag_name"] not in ("", "未知") else None,
        }
        for p in matched_pacs_raw:
            if builtin_result("CROSS-LATERALITY-001", {"lateralityStd": p["laterality"]}, facts):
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
        if facts["WS445-TIME-001"]:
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
        if facts["DQD-GENDER-014"]:
            _register_issue(
                f"QC_{syxh}_SEX_DIAG",
                "DQD-GENDER-014",
                syxh,
                "HIS",
                "BLOCKER",
                f"来源性别为男，诊断含妊娠字样，需核实【{v['local_diag_name']}】",
                f"男 / {v['local_diag_name']}",
                "FIX_GENDER_DIAG",
            )

        # 来源更正后不再命中，也须保留该就诊原来未解除的隔离。
        if held:
            for suffix, code, mod, level in (
                ("DATE", "WS445-TIME-001", "HIS", "CRITICAL"),
                ("SEX_DIAG", "DQD-GENDER-014", "HIS", "BLOCKER"),
                ("LATERALITY", "CROSS-LATERALITY-001", "HIS+PACS", "BLOCKER"),
            ):
                key = f"QC_{syxh}_{suffix}"
                if key in held and key not in prior_holds.get(episode_id, ()) and not any(i["issueId"] == key for i in qc_issues[issue_start:]):
                    _register_issue(key, code, syxh, mod, level, "原隔离工单待独立复核", "", "CHECK_SOURCE")

        # 规则 4 & 5: LIS 单位与极值
        for lb in matched_labs:
            if builtin_result("LOINC-UNIT-008", lb):
                _register_issue(
                    f"QC_{lb['measurementId']}_UNIT",
                    "LOINC-UNIT-008",
                    lb["measurementId"],
                    "LIS",
                    "WARNING",
                    f"空腹血糖单位待核实 {lb['unitStd']}",
                    f"{lb['valueAsNumber']} {lb['unitStd']}",
                    "UNIT_CONVERT_MGDL_TO_MMOLL",
                )
            elif f"QC_{lb['measurementId']}_UNIT" in held:
                _register_issue(f"QC_{lb['measurementId']}_UNIT", "LOINC-UNIT-008", lb["measurementId"], "LIS",
                                "WARNING", "原单位隔离工单待独立复核", "", "CHECK_SOURCE")
            extreme_id = f"QC_{lb['measurementId']}_EXTREME"
            if builtin_result("DQD-PLAUS-029", lb):
                _register_issue(
                    extreme_id,
                    "DQD-PLAUS-029",
                    lb["measurementId"],
                    "LIS",
                    "CRITICAL",
                    f"HbA1c 测量值 {lb['valueAsNumber']}% 超出当前规则区间 [2.5%, 25.0%]，需核实",
                    f"{lb['valueAsNumber']} %",
                    "FIX_HBA1C_DECIMAL",
                )
            elif extreme_id in held:
                hold = unit_hold("DQD-PLAUS-029", "CRITICAL", [lb], facts,
                                 resolutions.get(extreme_id, {}))
                if hold:
                    _register_issue(extreme_id, "DQD-PLAUS-029", lb["measurementId"], "LIS",
                                    "CRITICAL", hold[1], "", "CHECK_SOURCE")

        # 文书去标识化与扫描件质控
        emr_notes: list[dict[str, Any]] = []
        for doc in matched_emr_rows:
            if (doc["doc_type"] == "EMR_PDF_OCR"
                    and (episode_id, doc["doc_id"]) not in prior_reviews
                    and (episode_id, doc["doc_id"], doc["ocr_revision"]) not in reviewed_ocr):
                # This blocks the individual document, not publication of other
                # eligible events. Only an actual review resolves it.
                detail = "扫描件识别文字待对照原页核对。该事件暂不纳入数据集和发布范围。"
                ep_open_blockers.append(detail)
                qc_issues.append({
                    "issueId": f"QC_{doc['doc_id']}_OCR", "ruleCode": "EMR-OCR-REVIEW",
                    "personId": empi["personId"], "episodeId": episode_id, "recordKey": doc["doc_id"],
                    "modalitiesInvolved": "EMR", "severity": "WARNING", "issueDetail": detail,
                    "rawConflictSnapshot": "", "suggestedOperator": "REVIEW_OCR", "status": "OPEN",
                    "resolvedBy": None, "resolvedAt": None,
                })
            # Corrections start from already shifted text. Recheck identifiers without shifting dates twice.
            deid = deidentify_clinical_text(doc["corrected_text"] or doc["raw_text"], known_names=known_names,
                                             date_offset_days=0 if doc["ocr_revision"] else offset)
            emr_notes.append(
                {
                    "noteChunkId": doc["doc_id"],
                    "batchId": doc["batch_id"],
                    "noteDomain": doc["doc_type"],
                    "docDateShifted": shift_date_str(doc["doc_date"], offset),
                    "pdfPages": doc["pdf_pages"],
                    "ocrRevision": doc["ocr_revision"],
                    "sectionStdCode": doc["section_code"],
                    "deidCleanText": deid["deid_text"],
                    "redactionCount": len(deid["redactions"]),
                    "allowlistHits": deid["allowlist_protected"],
                }
            )

        std_code, std_name = _resolve_std_diag(v["local_diag_name"], concepts, demo=v["batch_id"] == "BATCH_SEED_001")
        if v["channel"] == "MIMIC_IV":
            std_code, std_name = v["local_diag_code"], v["local_diag_name"] or "未提供诊断"
        elif not v["local_diag_name"] or v["local_diag_name"] == "未知":
            std_code, std_name = "", v["source_table"] if asset else "未提供诊断"
        facts["sourceDiagnosis"] = std_code
        diagnosis = mappings.get(("CONDITION", v["batch_id"], v["local_diag_code"], v["local_diag_name"], ""), {})
        procedure = mappings.get(("PROCEDURE", v["batch_id"], v["local_proc_code"], v["local_proc_name"], ""), {})
        modalities: list[str] = [] if asset else ["HIS"]
        n_labs = len(matched_labs) if lab_counts is None else lab_counts.get(syxh, 0)
        empi["lisSampleCnt"] += n_labs
        empi["pacsStudyCnt"] += len(matched_pacs_list)
        if n_labs:
            modalities.append("LIS")
        if emr_notes:
            modalities.append("EMR")
        if matched_pacs_list:
            modalities.append("PACS")
        slide_count = len(slides.get(episode_id, []))
        if slide_count:
            modalities.append("PATHOLOGY")

        if used_manual:
            align_method, align_conf = "MANUAL_LINK", None
        elif reviewed or study_match:
            align_method, align_conf = reviewed or study_match, None
        elif asset or modalities == ["HIS"]:
            align_method = "STANDALONE" if asset else "VISIT_ONLY"
            align_conf = None
        else:
            align_method, align_conf = "EXACT_APPLY_NO", 1.0
        if matched_pacs_list:
            note = timeline_report(v["batch_id"], align_method, matched_pacs_list, emr_notes)
            if note:
                facts["studyReport" if has_content(note["deidCleanText"]) else "maskedReport"] = True
            facts["otherReport"] = any(n["sectionStdCode"] == "FINDINGS" for n in emr_notes) or any(
                s["findings"] or s["impression"] for s in matched_pacs_list)

        hba1c_val = next((lb["valueAsNumber"] for lb in matched_labs
                          if lb["localCode"] == "JY_HBA1C" and lb["unitStd"].strip() == "%"
                          and lb["valueAsNumber"] is not None), None)
        arc_row = active_archive_by_ep.get(episode_id)
        if checks:
            inputs = {"qcContext": facts, "episodeId": episode_id, "batchId": v["batch_id"], "localDiagCode": v["local_diag_code"],
                      "anchorEventDate": admit_shifted, "deptName": v["dept_name"], "visitTypeStd": v["visit_type"],
                      "localDiagName": v["local_diag_name"], "primaryIcd10Code": diagnosis.get("stdCode") or std_code, "modalitiesBitmap": modalities,
                      "lisDetails": matched_labs, "emrNotes": emr_notes, "pacsSeriesList": matched_pacs_list}
            for code, severity in checks.items():
                issue_id = f"QC_{episode_id}_{code}"
                if code not in enabled_rules and issue_id not in held:
                    continue
                total, hits, first = inspect(code, inputs)
                if hits:
                    domain, label = definition(code)
                    identifier = IDENTIFIER[domain]
                    source = source_item(domain, first)
                    term = term_key(tenant_id, *source) if source else None
                    _register_issue(issue_id, code, first[identifier], domain, severity,
                                    label, f"命中 {hits} / {total} 条", "CHECK_SOURCE", term)
                elif hold := unit_hold(code, severity, matched_labs, facts, resolutions.get(issue_id, {})):
                    if not hold[0] and issue_id in prior_holds.get(episode_id, ()):
                        continue
                    row, detail = hold
                    _register_issue(issue_id, code, row["measurementId"] if row else episode_id,
                                    "LIS", severity, detail, "", "CHECK_SOURCE")
                elif issue_id in held and issue_id not in prior_holds.get(episode_id, ()):
                    _register_issue(issue_id, code, episode_id, definition(code)[0], severity,
                                    "原隔离工单待独立复核", "", "CHECK_SOURCE")
        if episode_id in prior_holds:
            current = {q["issueId"] for q in qc_issues[issue_start:]}
            for key, prior in prior_holds[episode_id].items():
                if key not in current:
                    retained = not prior["detached"] and any(r["measurementId"] == prior["record_key"] for r in matched_labs)
                    detail = "原单位规则已变更" if retained else "原关联已失效"
                    _register_issue(key, prior["rule_code"], prior["record_key"], definition(prior["rule_code"])[0],
                                    prior["severity"], detail+"，原质控工单待独立复核", "", "CHECK_SOURCE")
                    if not retained:
                        qc_issues[-1]["detached"] = True
        if len(qc_issues) > issue_start:
            # 同一就诊可分多批补采。记录级工单跟随原件批次，脱离的旧工单留在原就诊。
            sources = {r[IDENTIFIER[mod]]: r["batchId"]
                       for mod, rows in (("LIS", matched_labs), ("EMR", emr_notes), ("PACS", matched_pacs_list),
                                         ("PATH", facts["slides"])) for r in rows}
            for issue in qc_issues[issue_start:]:
                issue["batchId"] = sources.get(issue["recordKey"], v["batch_id"])
        qc_pass = len(ep_open_blockers) == 0
        pipeline_stage = "BLOCKED" if not qc_pass else ("ARCHIVED" if arc_row else "FUSED")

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
                **({"identityPending": True} if episode_id in unresolved else {}),
                "visitOccurrenceId": visit_occ_id,
                "rawSyxh": syxh,
                "episodeCategory": v["source_table"] if asset else (policy["episode_type"] if policy else "临床多模态就诊事件"),
                "anchorEventDate": admit_shifted or "未提供",
                "alignmentMethod": align_method,
                "alignmentConfidence": align_conf,
                "modalitiesBitmap": modalities,
                "crossModalQcStatus": "PASS" if qc_pass else "CONFLICT_BLOCKED",
                "batchId": v["batch_id"],
                "primaryIcd10Code": diagnosis.get("stdCode") or std_code,
                "primaryIcd10Name": diagnosis.get("stdName") or std_name,
                **({"diagnosisRevision": diagnosis["id"], "diagnosisVersion": diagnosis["version"]} if diagnosis else {}),
                **({"diagnosisEdition": diagnosis["editionId"]} if diagnosis.get("editionId") else {}),
                **({"procedureRevision": procedure["id"], "procedureVersion": procedure["version"]} if procedure else {}),
                **({"procedureEdition": procedure["editionId"]} if procedure.get("editionId") else {}),
                "localDiagCode": v["local_diag_code"],
                "localProcCode": v["local_proc_code"],
                "localProcName": v["local_proc_name"],
                "localDiagName": v["local_diag_name"],
                "lisMetricCount": n_labs,
                "pathologySlideCount": slide_count,
                "sourceImages": slides.get(episode_id, []),
                "emrDocumentCount": len(emr_notes),
                "pacsSeriesList": matched_pacs_list,
                "archiveNo": arc_row["archive_no"] if arc_row else None,
                "deptName": v["dept_name"],
                "visitTypeStd": v["visit_type"],
                "patientGender": v["sex_name"],
                "patientAgeBand": empi["ageGroupDisplay"],
                "primaryProcIcd9": procedure.get("stdCode"),
                "primaryProcName": procedure.get("stdName") or v["local_proc_name"] or None,
                "conflictDetail": "；".join(ep_open_blockers) if ep_open_blockers else None,
                "hba1cValue": hba1c_val,
                "pipelineStage": pipeline_stage,
                "lisDetails": matched_labs,
                "emrNotes": emr_notes,
                "lineageTrace": lineage,
            }
        )

    # 3. 旧工作台的未关联记录只返回脱敏日期和同患者的真实就诊。
    orphan_records = []
    by_person = defaultdict(list)
    for e in episodes:
        if e["visitTypeStd"] != "独立资料" and not e.get("identityPending"):
            by_person[e["personId"]].append(e["episodeId"])

    def orphan(row, modality, key, date, summary):
        empi = idcard_to_empi.get(row["pat_id_card"])
        pid = empi["personId"] if empi else "UNMATCHED_PATIENT"
        candidates = by_person.get(pid, [])
        if row["syxh"]:
            expected = event_id(tenant_id, row["syxh"])
            candidates = [expected] if expected in candidates else []
        orphan_records.append(dict(modality=modality, recordId=row[key], batchId=row["batch_id"],
            personId=pid, eventDate=shift_date_str(row[date],empi["dateShiftDays"]) if empi else "",
            summary=summary, reason="缺少唯一就诊依据或已解除关联，请核对来源",
            candidateEpisodeIds=candidates))

    unmatched = (lab for lab in labs if lab["lab_id"] not in attached_lab_ids)
    for lb in sorted(unmatched, key=lambda row: row["exam_date"]):
        orphan(lb,"LIS","lab_id","exam_date","数值检验" if lb["val"] is not None else "文本检验")
    for doc in emrs:
        if doc["doc_id"] not in attached_emr_ids:
            orphan(doc,"EMR","doc_id","doc_date",f"文书（{len(doc['raw_text'])} 字）")
    for p in pacs_rows:
        if p["pacs_id"] not in attached_pacs_ids:
            orphan(p,"PACS","pacs_id","study_date",f"影像（{p['slice_count']} 帧）")

    pacs_owner = {row["imageOccurrenceId"]:e["personId"] for e in episodes for row in e["pacsSeriesList"]}
    dicom_deid_records = [
        {
            "recordId": f"DEID_{p['pacs_id']}",
            "studyInstanceUid": p["study_uid"],
            "personId": pacs_owner.get(p["pacs_id"], "UNKNOWN"),
            "modalityCode": p["modality"],
            "bodyPartStdName": p["body_part"],
            "headerTagScrubbed": p["batch_id"] == "BATCH_SEED_001",
            "pixelBurnInCleared": bool(p["pixel_deid_verified"]),
            "uidRemapped": p["batch_id"] == "BATCH_SEED_001",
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
        "qcContext": qc_context,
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
    *, control=None, review_reason=None,
) -> dict[str, Any]:
    """根据质控工单号执行真实清洗修复（改写 SQLite 贴源记录并持久化修复状态）."""
    ts = now_str()
    with db.session() as conn:
        if status not in ("AUTO_CLEANED", "MANUAL_FIXED", "QUARANTINED", "OPEN"):
            raise ValueError("质控处理状态无效")
        state = compute_tenant_multimodal_state(conn, tenant_id)
        public_id = issue_id
        from app.governance import RequestError
        if control and control.space:
            from app.project_access import quality_view
            aliases = quality_view(control, state)["_issueKeys"]
            public_id = next((k for k,v in aliases.items() if issue_id in (k,v)), None)
            if public_id is None:
                raise RequestError(404, "当前范围未找到此质控问题")
            issue_id = aliases[public_id]
        issue = next((item for item in state["qcIssues"] if item["issueId"] == issue_id), None)
        if review_reason:
            if not issue:
                raise RequestError(404, "当前范围未找到此质控问题")
            if issue["status"] != "QUARANTINED" or status != "OPEN":
                raise RequestError(409, "工单已变化，请刷新后复核")
        if not issue or issue["status"] != ("QUARANTINED" if status == "OPEN" else "OPEN"):
            raise ValueError("质控问题不存在或已经处理")
        if status == "OPEN":
            from app.quality_review import review_states
            if not control or control.tid != tenant_id or not control.actor.reviewer or not review_reason:
                raise RequestError(403, "请由独立审核人复核隔离工单并填写依据")
            decision = review_states(control, [issue], {})[issue_id]
            if decision == "UNVERIFIED":
                raise RequestError(409, "原隔离操作无法核验，请核对历史审计")
            if decision != "READY":
                raise RequestError(403, "隔离人不能复核自己的工单")
        if issue["suggestedOperator"] == "REVIEW_IDENTITY":
            raise ValueError("请在主索引纠错中核实新增就诊归属")
        if issue["suggestedOperator"] == "REVIEW_OCR":
            raise ValueError("请在质量校验中对照原页复核 OCR 文本，不能用普通工单代替核对")
        # Original cleaning rules write fixed diagnoses and lab values. Only the
        # bundled teaching rows may use them, never a user's uploaded record.
        if status in ("AUTO_CLEANED", "MANUAL_FIXED"):
            if issue["suggestedOperator"] == "CHECK_SOURCE":
                raise ValueError("请核对原始数据或修订映射，重新检查后自动更新结果")
            if issue["modalitiesInvolved"] == "LIS":
                row = conn.execute("SELECT batch_id FROM raw_labs WHERE tenant_id=? AND lab_id=?",
                                   (tenant_id, issue["recordKey"])).fetchone()
            else:
                row = conn.execute("SELECT batch_id FROM raw_visits WHERE tenant_id=? AND syxh=?",
                                   (tenant_id, issue["recordKey"])).fetchone()
            if not row or row["batch_id"] != "BATCH_SEED_001":
                raise ValueError("请隔离异常记录并复核原始数据。自动改写仅适用于内置教学样例。")
        action_desc = "QUARANTINE_REVIEW" if review_reason else status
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
        audit = {"status": status, "action": action_desc}
        if review_reason:
            audit["reason"] = review_reason
        db.append_audit(conn, tenant_id, "QUALITY", "RESOLVE_ISSUE", issue_id, operator, audit)
        state = compute_tenant_multimodal_state(conn, tenant_id)
        if review_reason:
            current = next((i["status"] for i in state["qcIssues"] if i["issueId"] == issue_id), "CLEARED")
            return {"issueId":public_id, "currentStatus":current}
        if control and control.space:
            state = quality_view(control, state)
        return {"issueId": public_id, "status": status, "action": action_desc, "qcIssues": state["qcIssues"]}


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
        table, column = {"LIS": ("raw_labs", "lab_id"), "PACS": ("raw_pacs_series", "pacs_id"),
                         "EMR": ("raw_emr_docs", "doc_id")}[mod]
        record = conn.execute(f"SELECT syxh, pat_id_card, batch_id FROM {table} WHERE tenant_id=? AND {column}=?",
                              (tenant_id, record_id)).fetchone()
        if not record:
            raise ValueError("当前科研库没有对应的来源记录")
        if mod=="LIS" and conn.execute("""SELECT 1 FROM intake_holds
                WHERE tenant_id=? AND json_extract(payload,'$.lab_id')=?""", (tenant_id,record_id)).fetchone():
            raise ValueError("异常复核记录请在接入复核中处理")
        if act == "LINK":
            from app.identity import assignments
            visits = conn.execute("SELECT * FROM raw_visits WHERE tenant_id=?", (tenant_id,)).fetchall()
            groups, unresolved = assignments(conn, tenant_id, visits)
            if not _manual_guard(tenant_id, groups, unresolved)(record, episode_id):
                raise ValueError("患者标识、归属或就诊编号与目标不一致，请先核实主索引")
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
