"""科研数据集版本化保存、按患者主索引防泄漏切分（Train/Val/Test）与 JSONL / CSV / ZIP 真文件导出服务."""

from __future__ import annotations

import csv
import io
import json
import random
import zipfile
from typing import Any

from app.crypto_utils import now_str, sm3_hex
from app.db import ResearchDatabase
from app.fusion_service import compute_tenant_multimodal_state


def _patient_level_split(
    episodes: list[dict[str, Any]],
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    seed: int = 2026,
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

    pid_split: dict[str, str] = {}
    for idx, pid in enumerate(shuffled):
        if idx < n_train:
            pid_split[pid] = "TRAIN"
        elif idx < n_train + n_val:
            pid_split[pid] = "VAL"
        else:
            pid_split[pid] = "TEST"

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
        "annotatedEpisodes": sum(1 for ep in episodes if ep.get("annotationStage") == "APPROVED"),
        "pacsEpisodes": sum(1 for ep in episodes if ep.get("pacsSeriesList")),
        "roiCount": sum(len(ep.get("imageFeatures", [])) for ep in episodes),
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
    episode_ids_req = payload.get("episodeIds") or []
    filter_criteria = payload.get("filterCriteria") or {}
    split_cfg = payload.get("splitConfig") or {}
    train_ratio = float(split_cfg.get("trainRatio", 0.70))
    val_ratio = float(split_cfg.get("valRatio", 0.15))
    test_ratio = max(0.0, round(1.0 - train_ratio - val_ratio, 4))
    seed = int(split_cfg.get("seed", 2026))

    ts = now_str()
    with db.session() as conn:
        state = compute_tenant_multimodal_state(conn, tenant_id)
        all_eps = state["episodes"]

        if episode_ids_req:
            id_set = set(episode_ids_req)
            selected = [e for e in all_eps if e["episodeId"] in id_set]
        else:
            archived_only = bool(filter_criteria.get("archivedOnly", False))
            annotated_only = bool(filter_criteria.get("annotatedOnly", False))
            require_mods = set(filter_criteria.get("requireModalities") or [])
            dept = str(filter_criteria.get("deptName") or "").strip()
            selected = [
                e
                for e in all_eps
                if e["crossModalQcStatus"] == "PASS"
                and (not archived_only or bool(e.get("archiveNo")))
                and (not annotated_only or e.get("annotationStage") == "APPROVED")
                and (not require_mods or require_mods.issubset(set(e["modalitiesBitmap"])))
                and (not dept or dept == "ALL" or dept in (e.get("deptName") or ""))
            ]

        if not selected:
            raise ValueError("当前筛选条件下没有符合要求且质控通过的融合事件包，无法保存数据集")

        ep_splits, stats = _patient_level_split(selected, train_ratio=train_ratio, val_ratio=val_ratio, seed=seed)
        ep_ids = [e["episodeId"] for e in selected]
        cnt = conn.execute("SELECT COUNT(*) FROM research_datasets WHERE tenant_id = ?", (tenant_id,)).fetchone()[0]
        dataset_id = f"DS_{ts[:10].replace('-', '')}_{cnt + 1:03d}"
        fingerprint = sm3_hex(json.dumps({"id": dataset_id, "name": name, "v": version_tag, "eps": ep_ids, "splits": ep_splits}, sort_keys=True))[:32]
        full_split_cfg = {"trainRatio": train_ratio, "valRatio": val_ratio, "testRatio": test_ratio, "seed": seed}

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
            {"name": name, "versionTag": version_tag, "episodes": len(ep_ids), "patients": stats["patientCount"], "overlap": stats["crossSplitPatientOverlap"]},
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


def list_research_datasets(db: ResearchDatabase, tenant_id: str) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM research_datasets WHERE tenant_id = ? ORDER BY created_at DESC, dataset_id DESC",
            (tenant_id,),
        ).fetchall()
        return [
            {
                "datasetId": r["dataset_id"],
                "name": r["name"],
                "versionTag": r["version_tag"],
                "description": r["description"],
                "filterCriteria": json.loads(r["filter_criteria_json"] or "{}"),
                "splitConfig": json.loads(r["split_config_json"] or "{}"),
                "episodeIds": json.loads(r["episode_ids_json"] or "[]"),
                "splits": json.loads(r["splits_json"] or "{}"),
                "stats": json.loads(r["stats_json"] or "{}"),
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
        ep_map = {e["episodeId"]: e for e in state["episodes"]}
        ep_ids = json.loads(r["episode_ids_json"] or "[]")
        splits = json.loads(r["splits_json"] or "{}")

        samples = []
        for eid in ep_ids:
            ep = ep_map.get(eid)
            if not ep:
                continue
            item = dict(ep)
            item["split"] = splits.get(eid, "TRAIN")
            samples.append(item)

        return {
            "datasetId": r["dataset_id"],
            "name": r["name"],
            "versionTag": r["version_tag"],
            "description": r["description"],
            "filterCriteria": json.loads(r["filter_criteria_json"] or "{}"),
            "splitConfig": json.loads(r["split_config_json"] or "{}"),
            "episodeIds": ep_ids,
            "splits": splits,
            "stats": json.loads(r["stats_json"] or "{}"),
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
        conn.execute("DELETE FROM research_datasets WHERE tenant_id = ? AND dataset_id = ?", (tenant_id, dataset_id))
        db.append_audit(conn, tenant_id, "DATASET", "DELETE_RESEARCH_DATASET", dataset_id, operator, {"datasetId": dataset_id})
    return {"deleted": True, "datasetId": dataset_id}


def export_dataset_artifact(
    db: ResearchDatabase,
    tenant_id: str,
    dataset_id: str,
    export_format: str = "jsonl",
) -> tuple[bytes, str, str]:
    """导出科研数据集真文件：支持 jsonl / csv（UTF-8 BOM 科研宽表）/ zip（完整多模态科研数据包）."""
    detail = get_research_dataset_detail(db, tenant_id, dataset_id)
    samples = detail["samples"]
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
                "primary_proc_name": s.get("primaryProcName"),
                "modalities": s["modalitiesBitmap"],
                "alignment_method": s["alignmentMethod"],
                "archive_no": s.get("archiveNo"),
                "annotation_stage": s.get("annotationStage"),
                "lis_measurements": s.get("lisDetails", []),
                "emr_notes": s.get("emrNotes", []),
                "pacs_series": s.get("pacsSeriesList", []),
                "pacs_roi_annotations": s.get("imageFeatures", []),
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
            "primary_proc_name",
            "modalities",
            "alignment_method",
            "lis_count",
            "hba1c_pct",
            "cea_ng_ml",
            "pacs_modality",
            "pacs_protocol",
            "pacs_slice_mm",
            "roi_count",
            "roi_rads_grades",
            "emr_entity_count",
            "annotation_stage",
            "archive_no",
        ]
    )
    for s in samples:
        cea_val = next((l["valueAsNumber"] for l in s.get("lisDetails", []) if l.get("localCode") == "JY_CEA"), "")
        first_pacs = s["pacsSeriesList"][0] if s.get("pacsSeriesList") else None
        rads_joined = ";".join(f.get("radsGrade") or "" for f in s.get("imageFeatures", []) if f.get("radsGrade"))
        writer.writerow(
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
                s.get("primaryProcName") or "",
                "+".join(s.get("modalitiesBitmap", [])),
                s.get("alignmentMethod", ""),
                s.get("lisMetricCount", 0),
                s.get("hba1cValue") if s.get("hba1cValue") is not None else "",
                cea_val if cea_val is not None else "",
                first_pacs["modalityCode"] if first_pacs else "",
                first_pacs["stdProtocolName"] if first_pacs else "",
                first_pacs["sliceThicknessMm"] if (first_pacs and first_pacs["sliceThicknessMm"] is not None) else "",
                len(s.get("imageFeatures", [])),
                rads_joined,
                s.get("emrEntityCount", 0),
                s.get("annotationStage", ""),
                s.get("archiveNo") or "",
            ]
        )
    csv_bytes = ("\ufeff" + csv_buf.getvalue()).encode("utf-8")

    if fmt == "csv":
        return csv_bytes, f"{dataset_id}_{detail['versionTag']}_cohort.csv", "text/csv; charset=utf-8"

    # 3. 构建完整多模态科研数据包 ZIP
    # 同步收集数据集内病例的 Label Studio 任务集与 QuPath 病理 GeoJSON 合集
    ep_id_set = {s["episodeId"] for s in samples}
    with db.session() as conn:
        path_annos = [
            {
                "type": "Feature",
                "id": pa["path_anno_id"],
                "properties": {
                    "objectType": "annotation",
                    "episodeId": pa["episode_id"],
                    "slideId": pa["slide_id"],
                    "classification": {"name": pa["cell_class"], "colorHex": pa["qupath_color"]},
                    "measurements": {"Area_um2": pa["area_um2"], "Positive_pct": pa["positive_pct"]},
                },
                "geometry": {
                    "type": "Point" if pa["geometry_type"] == "POINT" else "Polygon",
                    "coordinates": json.loads(pa["coordinates_json"] or "[]"),
                },
            }
            for pa in conn.execute("SELECT * FROM pathology_annotations WHERE tenant_id = ?", (tenant_id,)).fetchall()
            if pa["episode_id"] in ep_id_set
        ]
    qupath_bundle = {"type": "FeatureCollection", "features": path_annos}

    manifest = {
        "datasetId": detail["datasetId"],
        "name": detail["name"],
        "versionTag": detail["versionTag"],
        "description": detail["description"],
        "sm3Fingerprint": detail["sm3Fingerprint"],
        "splitConfig": detail["splitConfig"],
        "stats": detail["stats"],
        "createdBy": detail["createdBy"],
        "createdAt": detail["createdAt"],
        "files": [
            "manifest.json",
            "episodes.jsonl",
            "cohort_wide_table.csv",
            "emr_annotations.jsonl",
            "pacs_roi_annotations.json",
            "pathology_qupath.geojson",
            "README_DATA_DICTIONARY.md",
        ],
    }

    emr_anno_lines = [
        json.dumps(
            {
                "episode_id": s["episodeId"],
                "person_id": s["personId"],
                "split": s["split"],
                "annotation_stage": s.get("annotationStage"),
                "notes": s.get("emrNotes", []),
            },
            ensure_ascii=False,
        )
        for s in samples
        if s.get("emrNotes")
    ]
    roi_payload = [
        {
            "episode_id": s["episodeId"],
            "person_id": s["personId"],
            "split": s["split"],
            "pacs_series": s.get("pacsSeriesList", []),
            "roi_annotations": s.get("imageFeatures", []),
        }
        for s in samples
        if s.get("imageFeatures")
    ]
    readme_md = (
        f"# 科研数据集：{detail['name']} ({detail['versionTag']})\n\n"
        f"- **数据集编号**：`{detail['datasetId']}`\n"
        f"- **国密 SM3 指纹**：`{detail['sm3Fingerprint']}`\n"
        f"- **规模**：{detail['stats'].get('patientCount', 0)} 名唯一患者 / {detail['stats'].get('episodeCount', 0)} 个多模态事件包\n"
        f"- **防跨集泄漏校验**：跨集患者重叠数 = `{detail['stats'].get('crossSplitPatientOverlap', 0)}`（按 `person_id` 强制互斥切分）\n"
        f"- **切分分布**：Train {detail['stats'].get('trainPatients', 0)} 人 · Val {detail['stats'].get('valPatients', 0)} 人 · Test {detail['stats'].get('testPatients', 0)} 人\n\n"
        "## 文件清单\n"
        "1. `manifest.json`：数据集元信息、切分策略与 SM3 存证指纹。\n"
        "2. `episodes.jsonl`：全模态融合事件包（适用于多模态大模型微调或程序加载）。\n"
        "3. `cohort_wide_table.csv`：UTF-8 BOM 科研统计宽表（SPSS / R / Python Pandas 直接打开）。\n"
        "4. `emr_annotations.jsonl`：去标识化病历文本与四维临床语境 NER 标注结果。\n"
        "5. `pacs_roi_annotations.json`：PACS 影像序列标准协议与定量病灶 ROI 坐标标注。\n"
    )

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("episodes.jsonl", jsonl_bytes)
        zf.writestr("cohort_wide_table.csv", csv_bytes)
        zf.writestr("emr_annotations.jsonl", ("\n".join(emr_anno_lines) + "\n").encode("utf-8"))
        zf.writestr("pacs_roi_annotations.json", json.dumps(roi_payload, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("pathology_qupath.geojson", json.dumps(qupath_bundle, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("README_DATA_DICTIONARY.md", readme_md.encode("utf-8"))
    return zbuf.getvalue(), f"{dataset_id}_{detail['versionTag']}_research_bundle.zip", "application/zip"
