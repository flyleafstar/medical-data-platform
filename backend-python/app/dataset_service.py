"""科研数据集版本化保存、按患者主索引防泄漏切分（Train/Val/Test）与 JSONL / CSV / ZIP 真文件导出服务."""

from __future__ import annotations

import csv
import io
import json
import random
import re
import zipfile
import uuid
from typing import Any

from app import snapshots
from app.crypto_utils import now_str, sm3_hex
from app.db import ResearchDatabase
from app.fusion_service import compute_tenant_multimodal_state


def _patient_level_split(
    episodes: list[dict[str, Any]],
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    seed: int = 2026,
    fixed_splits: dict[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """强制按 personId 互斥切分，保证同一患者所有就诊绝不跨 Train/Val/Test 泄漏."""
    unique_pids = sorted({ep["personId"] for ep in episodes})
    rng = random.Random(int(seed))
    shuffled = list(unique_pids)
    rng.shuffle(shuffled)

    n = len(shuffled)
    if n == 0:
        return {}, {"trainPatients": 0, "valPatients": 0, "testPatients": 0, "trainEpisodes": 0, "valEpisodes": 0, "testEpisodes": 0, "crossSplitPatientOverlap": 0}
    if n == 1:
        n_train, n_val = 1, 0
    elif n == 2:
        n_train, n_val = 1, 1
    else:
        n_train = max(1, min(n - 2, round(n * train_ratio)))
        n_val = max(1, min(n - n_train - 1, round(n * val_ratio)))

    if fixed_splits is not None:
        if set(fixed_splits) != set(unique_pids) or not set(fixed_splits.values()) <= {"TRAIN", "VAL", "TEST"}:
            raise ValueError("固定分组与当前队列成员不符")
        pid_split = fixed_splits
    else:
        pid_split = {pid: ("TRAIN" if i < n_train else "VAL" if i < n_train+n_val else "TEST")
                     for i, pid in enumerate(shuffled)}

    ep_splits = {ep["episodeId"]: pid_split[ep["personId"]] for ep in episodes}

    # 显式验证零跨集患者泄漏
    train_p = {p for p, s in pid_split.items() if s == "TRAIN"}
    val_p = {p for p, s in pid_split.items() if s == "VAL"}
    test_p = {p for p, s in pid_split.items() if s == "TEST"}
    overlap = len((train_p & val_p) | (train_p & test_p) | (val_p & test_p))

    stats = {
        "patientCount": n,
        "episodeCount": len(episodes),
        "trainPatients": len(train_p),
        "valPatients": len(val_p),
        "testPatients": len(test_p),
        "trainEpisodes": sum(1 for s in ep_splits.values() if s == "TRAIN"),
        "valEpisodes": sum(1 for s in ep_splits.values() if s == "VAL"),
        "testEpisodes": sum(1 for s in ep_splits.values() if s == "TEST"),
        "crossSplitPatientOverlap": overlap,
        "pacsEpisodes": sum(1 for ep in episodes if ep.get("pacsSeriesList")),
    }
    return ep_splits, stats


def create_research_dataset(
    db: ResearchDatabase,
    tenant_id: str,
    payload: dict[str, Any],
    operator: str = "林主治医师",
) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip() or "多模态专病科研数据集"
    version_tag = str(payload.get("versionTag") or "").strip() or "v1.0.0"
    description = str(payload.get("description") or "").strip()
    episode_ids_req = payload.get("episodeIds")
    if "episodeIds" in payload and not episode_ids_req:
        raise ValueError("手动选择的事件不能为空")
    filter_criteria = payload.get("filterCriteria") or {}
    if not isinstance(filter_criteria, dict) or set(filter_criteria) & {"fromBatch", "batchStep", "projectId", "basedOn"}:
        raise ValueError("批次和项目来源由系统记录，请通过对应批次或项目冻结版本")
    if filter_criteria.pop("annotatedOnly", False):
        raise ValueError("该筛选条件已停用，请重新核对科研集范围")
    split_cfg = payload.get("splitConfig") or {}
    train_ratio = float(split_cfg.get("trainRatio", 0.70))
    val_ratio = float(split_cfg.get("valRatio", 0.15))
    seed = int(split_cfg.get("seed", 2026))

    with db.session() as conn:
        if "expectedVersion" in payload:
            version = conn.execute("SELECT version FROM workspace_releases WHERE tenant_id=?", (tenant_id,)).fetchone()
            if not version or payload["expectedVersion"] != version[0]:
                from app.governance import RequestError
                raise RequestError(409, "科研库已变更，请重新查询后再保存")
        state = compute_tenant_multimodal_state(conn, tenant_id)
        all_eps = state["episodes"]

        if episode_ids_req:
            if not isinstance(episode_ids_req, list) or not all(isinstance(i, str) for i in episode_ids_req):
                raise ValueError("请选择有效的科研事件")
            id_set = set(episode_ids_req)
            selected = [e for e in all_eps if e["episodeId"] in id_set]
            if len(selected) != len(id_set) or any(e["crossModalQcStatus"] != "PASS" for e in selected):
                raise ValueError("所选事件不存在或尚未通过质控，请重新选择")
        else:
            archived_only = bool(filter_criteria.get("archivedOnly", False))
            require_mods = set(filter_criteria.get("requireModalities") or [])
            dept = str(filter_criteria.get("deptName") or "").strip()
            selected = [
                e
                for e in all_eps
                if e["crossModalQcStatus"] == "PASS"
                and (not archived_only or bool(e.get("archiveNo")))
                and (not require_mods or require_mods.issubset(set(e["modalitiesBitmap"])))
                and (not dept or dept == "ALL" or dept in (e.get("deptName") or ""))
            ]

        if not selected:
            raise ValueError("当前筛选条件下没有符合要求且质控通过的融合事件包，无法保存数据集")

        return save_selected_dataset(db, conn, tenant_id, name, version_tag, description, filter_criteria,
                                     operator, selected, train_ratio, val_ratio, seed)


def save_selected_dataset(db, conn, tenant_id, name, version_tag, description, filter_criteria, operator, selected,
                          train_ratio=0.70, val_ratio=0.15, seed=2026, *, fixed_splits=None, study=True):
    """Freeze cohort membership within the caller's transaction, using patient-disjoint splits."""
    # Both catalogue and direct creation use this one check in the write transaction.
    # Preserve all previous versions, including legacy records and archived snapshots.
    if conn.execute("""SELECT 1 FROM research_datasets WHERE tenant_id=?
                       AND name=? COLLATE NOCASE AND version_tag=? COLLATE NOCASE""",
                    (tenant_id, name, version_tag)).fetchone():
        from app.governance import RequestError
        raise RequestError(409, "该数据集已有相同版本，请修改名称或版本号")
    test_ratio = max(0.0, round(1.0 - train_ratio - val_ratio, 4))
    ts = now_str()
    ep_splits, stats = _patient_level_split(selected, train_ratio=train_ratio, val_ratio=val_ratio, seed=seed,
                                           fixed_splits=fixed_splits)
    ep_ids = [e["episodeId"] for e in selected]
    dataset_id = "DS_" + uuid.uuid4().hex
    fingerprint = sm3_hex(json.dumps({"id": dataset_id, "name": name, "v": version_tag, "eps": ep_ids, "splits": ep_splits}, sort_keys=True))[:32]
    full_split_cfg = {"trainRatio": train_ratio, "valRatio": val_ratio, "testRatio": test_ratio, "seed": seed}
    is_study = fixed_splits is not None and study
    if is_study:
        full_split_cfg["strategy"] = "STUDY_PATIENT"
        stats["sourceLabeledPatients"] = sum(ep["sourceLabels"] > 0 for ep in selected)
        stats["sourceLabels"] = sum(ep["sourceLabels"] for ep in selected)
        stats["pacsEpisodes"] = sum(ep["series"] > 0 for ep in selected)

    stats["snapshot"] = snapshots.freeze(conn, tenant_id, dataset_id, selected, ep_splits, is_study, ts, filter_criteria)
    conn.execute(
        """
        INSERT INTO research_datasets (
            dataset_id, tenant_id, name, version_tag, description,
            filter_criteria_json, split_config_json, episode_ids_json, splits_json, stats_json,
            sm3_fingerprint, created_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            dataset_id,
            tenant_id,
            name,
            version_tag,
            description,
            json.dumps(filter_criteria, ensure_ascii=False),
            json.dumps(full_split_cfg, ensure_ascii=False),
            json.dumps(ep_ids, ensure_ascii=False),
            json.dumps(ep_splits, ensure_ascii=False),
            json.dumps(stats, ensure_ascii=False),
            fingerprint,
            operator,
            ts,
        ),
    )
    db.append_audit(
        conn,
        tenant_id,
        "DATASET",
        "CREATE_RESEARCH_DATASET",
        dataset_id,
        operator,
        {"name": name, "versionTag": version_tag, "content": stats["snapshot"]["sha256"], "episodes": len(ep_ids), "patients": stats["patientCount"], "overlap": stats["crossSplitPatientOverlap"]},
    )

    return {
        "datasetId": dataset_id,
        "name": name,
        "versionTag": version_tag,
        "description": description,
        "filterCriteria": filter_criteria,
        "splitConfig": full_split_cfg,
        "episodeIds": ep_ids,
        "splits": ep_splits,
        "stats": stats,
        "sm3Fingerprint": fingerprint,
        "createdBy": operator,
        "createdAt": ts,
    }


def _metadata(raw):
    # Older snapshots remain byte-for-byte unchanged. Only expose current governance fields.
    data = json.loads(raw or "{}")
    for field in ("annotatedEpisodes", "annotatedOnly", "markedPatients", "roiCount", "marked", "annotated"):
        data.pop(field, None)
    if data.get("batchStep") == "annotate":
        data.pop("batchStep", None)
        data.pop("kind", None)
    return data


def list_research_datasets(db: ResearchDatabase, tenant_id: str) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """SELECT d.*, COALESCE(w.archived,0) AS archived, p.project_id, p.title AS project_title,
                (p.project_id IS NOT NULL OR EXISTS(SELECT 1 FROM research_projects s
                    WHERE s.tenant_id=d.tenant_id AND s.reference_id=d.dataset_id)
                  OR EXISTS(SELECT 1 FROM controlled_exports x
                    WHERE x.tenant_id=d.tenant_id AND x.dataset_id=d.dataset_id)) AS retained
               FROM research_datasets d
               LEFT JOIN work_batches w ON d.tenant_id=w.tenant_id AND d.dataset_id=w.item_id AND w.step='dataset'
               LEFT JOIN project_versions v ON d.tenant_id=v.tenant_id AND d.dataset_id=v.dataset_id
               LEFT JOIN research_projects p ON p.tenant_id=v.tenant_id AND p.project_id=v.project_id
               WHERE d.tenant_id = ? ORDER BY d.created_at DESC, d.rowid DESC""",
            (tenant_id,),
        ).fetchall()
        return [
            {
                "datasetId": r["dataset_id"],
                "archived": bool(r["archived"]),
                "retained": bool(r["retained"]),
                **({"projectId": r["project_id"], "projectTitle": r["project_title"]} if r["project_id"] else {}),
                "name": r["name"],
                "versionTag": r["version_tag"],
                "description": r["description"],
                "filterCriteria": _metadata(r["filter_criteria_json"]),
                "splitConfig": json.loads(r["split_config_json"] or "{}"),
                "episodeIds": json.loads(r["episode_ids_json"] or "[]"),
                "splits": json.loads(r["splits_json"] or "{}"),
                "stats": _metadata(r["stats_json"]),
                "sm3Fingerprint": r["sm3_fingerprint"],
                "createdBy": r["created_by"],
                "createdAt": r["created_at"],
            }
            for r in rows
        ]


def get_research_dataset_detail(db: ResearchDatabase, tenant_id: str, dataset_id: str) -> dict[str, Any]:
    with db.session() as conn:
        r = conn.execute(
            "SELECT * FROM research_datasets WHERE tenant_id = ? AND dataset_id = ?",
            (tenant_id, dataset_id),
        ).fetchone()
        if not r:
            raise ValueError(f"科研数据集不存在: {dataset_id}")
        state = compute_tenant_multimodal_state(conn, tenant_id)
        ep_ids = json.loads(r["episode_ids_json"] or "[]")
        splits = json.loads(r["splits_json"] or "{}")

        samples = snapshots.clinical(conn, tenant_id, {
            "datasetId":dataset_id, "episodeIds":ep_ids,"splits":splits,"stats":_metadata(r["stats_json"])
        }, state["episodes"])

        return {
            "datasetId": r["dataset_id"],
            "name": r["name"],
            "versionTag": r["version_tag"],
            "description": r["description"],
            "filterCriteria": _metadata(r["filter_criteria_json"]),
            "splitConfig": json.loads(r["split_config_json"] or "{}"),
            "episodeIds": ep_ids,
            "splits": splits,
            "stats": _metadata(r["stats_json"]),
            "sm3Fingerprint": r["sm3_fingerprint"],
            "createdBy": r["created_by"],
            "createdAt": r["created_at"],
            "samples": samples,
        }


def delete_research_dataset(
    db: ResearchDatabase,
    tenant_id: str,
    dataset_id: str,
    operator: str = "林主治医师",
) -> dict[str, Any]:
    with db.session() as conn:
        if conn.execute("""SELECT 1 FROM project_versions WHERE tenant_id=? AND dataset_id=?
            UNION ALL SELECT 1 FROM research_projects WHERE tenant_id=? AND reference_id=?
            UNION ALL SELECT 1 FROM controlled_exports WHERE tenant_id=? AND dataset_id=?""",
                        (tenant_id, dataset_id) * 3).fetchone():
            raise ValueError("此版本已关联项目或导出申请，请用归档保留成员和交付记录")
        conn.execute("DELETE FROM dataset_snapshots WHERE tenant_id=? AND dataset_id=?", (tenant_id,dataset_id))
        conn.execute("DELETE FROM research_datasets WHERE tenant_id = ? AND dataset_id = ?", (tenant_id, dataset_id))
        db.append_audit(conn, tenant_id, "DATASET", "DELETE_RESEARCH_DATASET", dataset_id, operator, {"datasetId": dataset_id})
    return {"deleted": True, "datasetId": dataset_id}


# 仅放行明确枚举的检验结果。其他自由文本可能包含标识符，不能按长度猜测。
_PUBLIC_LAB_TERMS = frozenset((
    "阴性", "阳性", "弱阳性", "未检出", "检出", "NEGATIVE", "POSITIVE", "NEG", "POS",
    "-", "+", "++", "+++", "ART.", "VEN.", "CENTRAL VENOUS.", "MIX.", "INTUBATED.",
    "NOT INTUBATED.", "CONTROLLED.", "SPONTANEOUS.", "NONE", "DONE", "HOLD.",
    "FEW", "MANY", "TR", "LG", "SM", "YELLOW", "CLEAR",
))


_PUBLIC_LAB_FIELDS = """measurementId measureTimeShifted loincCode loincStdName localItemName localCode
    valueAsNumber unitStd specimen method rangeLow rangeHigh abnormalFlag alignmentSource mappingRevision
    standardVersion standardEdition""".split()


def public_lab_concept(value, *, allow_number=False):
    """比较式需要数值授权，独立定性枚举不受同一行数值影响。"""
    if isinstance(value, str) and (value.upper() in _PUBLIC_LAB_TERMS or
            (allow_number and re.fullmatch(r"(?:[<>]=?|[≤≥]) *[+-]?(?:\d+(?:\.\d+)?|\.\d+)", value))):
        return value


def published_episode(ep, *, lab_fields=None):
    """查询、检索和受控导出共用字段白名单，避免新增原始字段时一并对外泄露。"""
    def select(row, fields):
        return {key: row[key] for key in fields.split() if key in row}

    result = select(ep, """
        episodeId personId visitOccurrenceId episodeCategory anchorEventDate alignmentMethod alignmentConfidence
        modalitiesBitmap crossModalQcStatus primaryIcd10Code primaryIcd10Name lisMetricCount emrDocumentCount pathologySlideCount archiveNo
        deptName visitTypeStd patientGender patientAgeBand primaryProcIcd9 primaryProcName hba1cValue pipelineStage
        split diagnosisRevision diagnosisVersion diagnosisEdition procedureRevision procedureVersion procedureEdition
    """)
    allow_number = lab_fields is None or "valueAsNumber" in lab_fields
    allow_concept = lab_fields is None or "valueAsConcept" in lab_fields
    result["lisDetails"] = []
    for lab in ep["lisDetails"]:
        item = {key: lab[key] for key in _PUBLIC_LAB_FIELDS if key in lab}
        result["lisDetails"].append(item)
        if not allow_number:
            item.pop("valueAsNumber", None)
        if not allow_concept:
            continue
        value = lab.get("valueAsConcept")
        item["valueAsConcept"] = public_lab_concept(value, allow_number=allow_number)
        if item["valueAsConcept"] is None:
            number = item.get("valueAsNumber")
            item["valueAsConcept"] = str(number) if number is not None else None
            if lab.get("valueAsNumber") is None and (value or lab.get("resultTextWithheld")):
                item["resultTextWithheld"] = True
    # sectionStdCode 可能源于原始文件名。扫描件占位文字和 PACS 报告未经过文书审核。
    result["emrNotes"] = [
        select(note, """noteChunkId noteDomain deidCleanText redactionCount allowlistHits""")
        for note in ep["emrNotes"] if note["noteDomain"].startswith("EMR_")
    ]
    result["pacsSeriesList"] = [
        select(series, """imageOccurrenceId modalityCode radlexBodyPartCode bodyPartStdName lateralityStd
                        stdProtocolCode stdProtocolName contrastPhase sliceThicknessMm instanceSliceCount
                        pixelDeidVerified pixelCopyId sliceContinuityPass studyDateShifted alignmentSource mappingRevision standardVersion standardEdition""")
        for series in ep["pacsSeriesList"]
    ]
    return result


def export_dataset_artifact(
    db: ResearchDatabase,
    tenant_id: str,
    dataset_id: str,
    export_format: str = "jsonl", *, detail=None,
) -> tuple[bytes, str, str]:
    """导出科研数据集真文件：支持 jsonl / csv（UTF-8 BOM 科研宽表）/ zip（完整多模态科研数据包）."""
    detail = detail or get_research_dataset_detail(db, tenant_id, dataset_id)
    samples = [published_episode(ep) for ep in detail["samples"]]
    fmt = export_format.lower().strip()

    # 1. 构建 JSONL 内容
    jsonl_lines = [
        json.dumps(
            {
                "dataset_id": detail["datasetId"],
                "version_tag": detail["versionTag"],
                "split": s["split"],
                "episode_id": s["episodeId"],
                "person_id": s["personId"],
                "dept_name": s["deptName"],
                "gender": s["patientGender"],
                "age_band": s["patientAgeBand"],
                "anchor_date_shifted": s["anchorEventDate"],
                "primary_icd10_code": s["primaryIcd10Code"],
                "primary_icd10_name": s["primaryIcd10Name"],
                "primary_proc_icd9": s.get("primaryProcIcd9"),
                "primary_proc_name": s.get("primaryProcName"),
                "diagnosis_version": s.get("diagnosisVersion"),
                "procedure_version": s.get("procedureVersion"),
                **({"diagnosis_edition": s["diagnosisEdition"]} if "diagnosisEdition" in s else {}),
                **({"procedure_edition": s["procedureEdition"]} if "procedureEdition" in s else {}),
                "modalities": s["modalitiesBitmap"],
                "alignment_method": s["alignmentMethod"],
                "archive_no": s.get("archiveNo"),
                "qc_status": s["crossModalQcStatus"],
                "alignment_confidence": s.get("alignmentConfidence"),
                "lis_measurements": s.get("lisDetails", []),
                "emr_notes": s.get("emrNotes", []),
                "pacs_series": s.get("pacsSeriesList", []),
                "pathology_slide_count": s.get("pathologySlideCount", 0),
            },
            ensure_ascii=False,
        )
        for s in samples
    ]
    jsonl_bytes = ("\n".join(jsonl_lines) + "\n").encode("utf-8")

    if fmt == "jsonl":
        return jsonl_bytes, f"{dataset_id}_{detail['versionTag']}.jsonl", "application/x-ndjson; charset=utf-8"

    # 2. 构建科研统计宽表 CSV（UTF-8 BOM，SPSS / Excel / R / Pandas 无乱码）
    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)

    def spreadsheet_value(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    writer.writerow(
        [
            "split",
            "episode_id",
            "person_id",
            "dept_name",
            "gender",
            "age_band",
            "anchor_date_shifted",
            "primary_icd10_code",
            "primary_icd10_name",
            "primary_proc_icd9",
            "primary_proc_name",
            "modalities",
            "alignment_method",
            "lis_count",
            "hba1c_pct",
            "cea_ng_ml",
            "pacs_modality",
            "pacs_protocol",
            "pacs_slice_mm",
            "pathology_slide_count",
            "emr_document_count",
            "qc_status",
            "archive_no",
        ]
    )
    for s in samples:
        cea_val = next((l["valueAsNumber"] for l in s.get("lisDetails", []) if l.get("localCode") == "JY_CEA"), "")
        first_pacs = s["pacsSeriesList"][0] if s.get("pacsSeriesList") else None
        writer.writerow(map(spreadsheet_value,
            [
                s["split"],
                s["episodeId"],
                s["personId"],
                s.get("deptName", ""),
                s.get("patientGender", ""),
                s.get("patientAgeBand", ""),
                s.get("anchorEventDate", ""),
                s.get("primaryIcd10Code", ""),
                s.get("primaryIcd10Name", ""),
                s.get("primaryProcIcd9") or "",
                s.get("primaryProcName") or "",
                "+".join(s.get("modalitiesBitmap", [])),
                s.get("alignmentMethod", ""),
                s.get("lisMetricCount", 0),
                s.get("hba1cValue") if s.get("hba1cValue") is not None else "",
                cea_val if cea_val is not None else "",
                first_pacs["modalityCode"] if first_pacs else "",
                first_pacs["stdProtocolName"] if first_pacs else "",
                first_pacs["sliceThicknessMm"] if (first_pacs and first_pacs["sliceThicknessMm"] is not None) else "",
                s.get("pathologySlideCount", 0),
                s.get("emrDocumentCount", 0),
                s["crossModalQcStatus"],
                s.get("archiveNo") or "",
            ]
        ))
    csv_bytes = ("\ufeff" + csv_buf.getvalue()).encode("utf-8")

    if fmt == "csv":
        return csv_bytes, f"{dataset_id}_{detail['versionTag']}_cohort.csv", "text/csv; charset=utf-8"

    if fmt != "zip":
        raise ValueError("仅支持 CSV、JSONL 和 ZIP")
    # Reuse the same release-safe projection for all formats. Do not rehydrate old sidecars.
    manifest = {
        "format": "lingshu-governed-v2",
        "datasetId": detail["datasetId"], "name": detail["name"], "versionTag": detail["versionTag"],
        "sm3Fingerprint": detail["sm3Fingerprint"], "createdAt": detail["createdAt"],
        "splitConfig": detail["splitConfig"],
        "stats": {**detail["stats"], "pacsEpisodes": sum(bool(ep["pacsSeriesList"]) for ep in samples),
                  "documents": sum(len(ep["emrNotes"]) for ep in samples),
                  "labs": sum(len(ep["lisDetails"]) for ep in samples),
                  "series": sum(len(ep["pacsSeriesList"]) for ep in samples),
                  "slides": sum(ep.get("pathologySlideCount", 0) for ep in samples)},
        "files": ["manifest.json", "episodes.jsonl", "cohort_wide_table.csv", "README_DATA_DICTIONARY.md"],
        "originalPixels": False,
    }
    readme = """# 治理与融合数据集

manifest.json 记录版本、分组和各类资料数量。成员与分组在冻结时确定。
episodes.jsonl 每行一个质控通过的事件，包含去标识文书、检验明细、影像协议索引和切片数量。
cohort_wide_table.csv 按事件汇总。多序列事件仅列首个影像协议，完整索引请查 JSONL。
person_id 为库内化名。anchor_date_shifted 为平移后的日期。split 为同一患者固定分组。
alignment_method 记录关联方式。STANDALONE 表示独立原件，VISIT_ONLY 表示仅有就诊记录。
qc_status 记录数据内容的质控结果。stats.snapshot 为非空时记录内容快照、来源依据和摘要。文件不含原件、像素数据和身份映射。
"""
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("episodes.jsonl", jsonl_bytes)
        zf.writestr("cohort_wide_table.csv", csv_bytes)
        zf.writestr("README_DATA_DICTIONARY.md", readme.encode("utf-8"))
    return zbuf.getvalue(), f"{dataset_id}_{detail['versionTag']}_research_bundle.zip", "application/zip"
