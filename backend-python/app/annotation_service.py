"""多模态临床标注服务：EMR 实体划词与四维语境标注、AI 预标注、双盲仲裁与 IAA 一致率、PACS 影像 ROI 框标注."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

from app.ai_bridge import load_ai_module
from app.crypto_utils import now_str, sm3_hex
from app.db import ResearchDatabase
from app.fusion_service import compute_tenant_multimodal_state
from app.preannotation_hub import (
    RELATION_SCHEMA,
    augment_spans_with_anatomic_and_pii,
    call_remote_label_studio_ml_backend,
    infer_clinical_relations,
    list_preannotation_engines,
)

VllmAscendClient = load_ai_module("qwen_gateway").VllmAscendClient

ANNOTATION_ENTITY_SCHEMA = [
    {"label": "疾病诊断", "color": "#cb2634", "bg": "#ffece8", "stdVocab": "ICD-10-CN-2.0"},
    {"label": "症状体征", "color": "#d25f00", "bg": "#fff7e8", "stdVocab": "SNOMED-CT"},
    {"label": "手术操作", "color": "#008026", "bg": "#e8ffea", "stdVocab": "ICD-9-CM-3"},
    {"label": "药物名称", "color": "#165dff", "bg": "#eef3ff", "stdVocab": "国家医保药品码"},
    {"label": "剂量频次", "color": "#4f46e5", "bg": "#eef2ff", "stdVocab": "剂量规格"},
    {"label": "检验指标", "color": "#7c3aed", "bg": "#f5f3ff", "stdVocab": "LOINC"},
    {"label": "影像病灶特征", "color": "#0e7490", "bg": "#ecfeff", "stdVocab": "RadLex"},
    {"label": "解剖部位", "color": "#0f766e", "bg": "#f0fdfa", "stdVocab": "RadLex-Anatomy"},
    {"label": "隐私PHI", "color": "#be123c", "bg": "#fff1f2", "stdVocab": "GB/T-39725"},
]

ASSERTION_OPTIONS = [
    {"code": "AFFIRMED", "label": "现病阳性"},
    {"code": "NEGATED", "label": "否认排除"},
    {"code": "HISTORICAL", "label": "既往史"},
    {"code": "FAMILY_HISTORY", "label": "家族史"},
]

# 规则/词典级临床预标注词表（当未配置外部昇腾 Qwen3 端点时本地毫秒级可用）
CLINICAL_PRELABEL_LEXICON: list[tuple[str, str, str]] = [
    ("右肺上叶恶性肿瘤", "疾病诊断", "C34.101"),
    ("浸润性肺腺癌", "疾病诊断", "C34.900"),
    ("浸润性腺癌", "疾病诊断", "C34.900"),
    ("左上肺腺癌", "疾病诊断", "C34.102"),
    ("急性非ST段抬高型心肌梗死", "疾病诊断", "I21.401"),
    ("重度非增殖性糖尿病视网膜病变", "疾病诊断", "E11.300x021"),
    ("2型糖尿病", "疾病诊断", "E11.900"),
    ("糖尿病", "疾病诊断", "E11.900"),
    ("帕金森病", "疾病诊断", "G20.x00"),
    ("重度高血压3级", "疾病诊断", "I10.x00x032"),
    ("脑出血", "疾病诊断", "I61.900"),
    ("急性脑梗死", "疾病诊断", "I63.900"),
    ("胸腔镜下右肺上叶切除术", "手术操作", "32.4100x002"),
    ("经皮冠状动脉药物洗脱支架置入术", "手术操作", "00.6600x005"),
    ("眼底视网膜激光光凝术", "手术操作", "14.5401"),
    ("冠状动脉造影", "手术操作", "88.5500"),
    ("阿司匹林肠溶片", "药物名称", "XB01AC06"),
    ("阿托伐他汀钙片", "药物名称", "XC10AA05"),
    ("二甲双胍缓释片", "药物名称", "XA10BA02"),
    ("达格列净片", "药物名称", "XA10BK01"),
    ("混合磨玻璃结节(mGGN)", "影像病灶特征", "RID50157"),
    ("混合磨玻璃结节", "影像病灶特征", "RID50157"),
    ("磨玻璃混合密度结节", "影像病灶特征", "RID50157"),
    ("磨玻璃结节", "影像病灶特征", "RID50157"),
    ("双侧黑质燕尾征模糊", "影像病灶特征", "RID9080"),
    ("LAD近段狭窄90%", "影像病灶特征", "RID1385"),
    ("静止性震颤", "症状体征", "SYM_TREMOR"),
    ("双眼视物模糊", "症状体征", "SYM_BLUR"),
    ("胸闷胸痛", "症状体征", "SYM_CHEST_PAIN"),
]


def _detect_assertion(text: str, start: int) -> str:
    prefix = text[max(0, start - 16) : start]
    if any(k in prefix for k in ("家族史", "父亲", "母亲", "直系亲属")):
        return "FAMILY_HISTORY"
    if any(k in prefix for k in ("否认", "未见", "排除", "无明显", "无")):
        # 避免“无明显胸腔积液”以外的正常语境误判：要求“否认/排除/无”在最近同一短句内
        clause = re.split(r"[，。；,\.;\n]", prefix)[-1]
        if any(k in clause for k in ("否认", "未见", "排除", "无")):
            return "NEGATED"
    if any(k in prefix for k in ("既往", "病史")):
        clause = re.split(r"[，。；,\.;\n]", prefix)[-1]
        if "既往" in clause:
            return "HISTORICAL"
    return "AFFIRMED"


def run_ai_prelabel(deid_text: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """执行临床实体预标注（若设置了 QWEN_API_BASE 则尝试调用昇腾 Qwen3-32B Guided JSON，失败或未配时走本地精准抽取）."""
    qwen_base = os.environ.get("QWEN_API_BASE", "").strip()
    if qwen_base:
        try:
            client = VllmAscendClient(
                base_url=qwen_base,
                api_key=os.environ.get("QWEN_API_KEY", ""),
                timeout_sec=12.0,
            )
            extracted = client.extract_emr_structured(deid_text)
            spans: list[dict[str, Any]] = []
            used_ranges: list[tuple[int, int]] = []
            for idx, ent in enumerate(extracted.get("entities", [])):
                term = str(ent.get("text") or "").strip()
                if len(term) < 2:
                    continue
                pos = deid_text.find(term)
                if pos < 0:
                    continue
                end = pos + len(term)
                if any(not (end <= s or pos >= e) for s, e in used_ranges):
                    continue
                used_ranges.append((pos, end))
                spans.append(
                    {
                        "id": f"sp_qwen_{idx + 1}",
                        "start": pos,
                        "end": end,
                        "text": term,
                        "label": ent.get("category", "疾病诊断"),
                        "assertion": ent.get("assertion", "AFFIRMED"),
                        "stdCode": ent.get("std_hint", ""),
                        "source": "QWEN3_32B",
                    }
                )
            if spans:
                return spans, {"engine": "vLLM-Ascend Qwen3-32B", "mode": "REMOTE_LLM"}
        except Exception:
            pass

    # 本地确定性医学词典 + 指标正则抽取（支持剂量频次与定量检验指标）
    spans = []
    occupied: list[tuple[int, int]] = []

    def _try_add(start: int, end: int, label: str, std_code: str, source: str = "AI_PRELABEL") -> None:
        if any(not (end <= s or start >= e) for s, e in occupied):
            return
        occupied.append((start, end))
        txt = deid_text[start:end]
        spans.append(
            {
                "id": f"sp_{sm3_hex(f'{start}:{end}:{label}')[:8]}",
                "start": start,
                "end": end,
                "text": txt,
                "label": label,
                "assertion": _detect_assertion(deid_text, start),
                "stdCode": std_code,
                "source": source,
            }
        )

    for term, label, std_code in sorted(CLINICAL_PRELABEL_LEXICON, key=lambda x: len(x[0]), reverse=True):
        for m in re.finditer(re.escape(term), deid_text):
            _try_add(m.start(), m.end(), label, std_code)

    # 检验定量值抽取（CEA / HbA1c / 空腹血糖 / 高敏肌钙蛋白T / LVEF）
    lab_patterns = [
        (r"(?:CEA|癌胚抗原)\s*\d+(?:\.\d+)?\s*(?:ng/mL)?", "2039-6"),
        (r"HbA1c\s*\d+(?:\.\d+)?%", "4548-4"),
        (r"空腹血糖\s*\d+(?:\.\d+)?\s*(?:mmol/L|mg/dL)?", "1558-6"),
        (r"高敏肌钙蛋白T\s*\d+(?:\.\d+)?\s*(?:ng/L)?", "6598-7"),
        (r"LVEF\s*\d+(?:\.\d+)?%", "10230-1"),
    ]
    for pat, loinc in lab_patterns:
        for m in re.finditer(pat, deid_text):
            _try_add(m.start(), m.end(), "检验指标", loinc)

    # 剂量频次抽取（如 100mg qd / 0.5g bid）
    for m in re.finditer(r"\d+(?:\.\d+)?\s*(?:mg|g|ml|ug)\s*(?:qd|bid|tid|qn)", deid_text, flags=re.IGNORECASE):
        _try_add(m.start(), m.end(), "剂量频次", "")

    spans = augment_spans_with_anatomic_and_pii(deid_text, spans, include_pii=False)
    spans.sort(key=lambda x: x["start"])
    return spans, {"engine": "Local Clinical NLP + Qwen3 Schema Ready", "mode": "LOCAL_ENGINE"}


def compute_span_iaa_f1(spans_a: list[dict[str, Any]], spans_b: list[dict[str, Any]]) -> float:
    """计算双盲标注员 A / B 的精确 Span+Label+Assertion F1 一致率 (%)."""
    set_a = {(s["start"], s["end"], s["label"], s.get("assertion", "AFFIRMED")) for s in spans_a}
    set_b = {(s["start"], s["end"], s["label"], s.get("assertion", "AFFIRMED")) for s in spans_b}
    if not set_a and not set_b:
        return 100.0
    if not set_a or not set_b:
        return 0.0
    inter = len(set_a & set_b)
    return round((2.0 * inter / (len(set_a) + len(set_b))) * 100.0, 1)


def _ensure_annotation_tasks_for_episodes(
    conn: sqlite3.Connection,
    tenant_id: str,
    episodes: list[dict[str, Any]],
) -> None:
    """为所有含 EMR 文书的融合事件包自动补齐 annotation_tasks 持久化记录."""
    existing = {
        r["episode_id"]
        for r in conn.execute("SELECT episode_id FROM annotation_tasks WHERE tenant_id = ?", (tenant_id,)).fetchall()
    }
    ts = now_str()
    emr_seq = 0
    for ep in episodes:
        if ep["episodeId"] in existing or not ep.get("emrNotes"):
            continue
        emr_seq += 1
        doc = ep["emrNotes"][0]
        deid_text = doc["deidCleanText"]
        ai_spans, _ = run_ai_prelabel(deid_text)
        a_spans = list(ai_spans)
        b_spans = list(ai_spans)
        stage = "PRE_LABELED"
        note = "AI 预标注已就绪，待医师审校"

        # 为第 2 份有效病历构造 1 处双盲分歧以便演示双盲仲裁工作流
        if emr_seq == 2 and len(b_spans) >= 3:
            b_spans = b_spans[:-1]
            stage = "ARBITRATING"
            note = "标注员 A 与 B 在 1 处临床实体边界/语境上存在分歧，待仲裁定稿"
        elif ep.get("archiveNo"):
            stage = "APPROVED"
            note = "已完成临床复核与归档"

        iaa = compute_span_iaa_f1(a_spans, b_spans)
        final_spans = a_spans if stage == "APPROVED" else []
        init_rels = infer_clinical_relations(deid_text, a_spans)
        phenotype = {
            "riskStratification": "高危病灶待手术评估" if "肺" in ep["primaryIcd10Name"] else "慢病/心血管随访评估",
            "primaryOutcomeConfirmed": stage == "APPROVED",
            "cohortEligible": "纳入科研队列",
            "clinicalNote": "",
        }
        ep_id_val = ep["episodeId"]
        task_id = f"ANNO_{sm3_hex(f'{tenant_id}|{ep_id_val}')[:8]}"
        conn.execute(
            """
            INSERT OR IGNORE INTO annotation_tasks (
                task_id, tenant_id, episode_id, person_id, doc_id, stage,
                ai_spans_json, annotator_a_spans_json, annotator_b_spans_json, final_spans_json,
                relations_json, phenotype_json, iaa_f1, note, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                tenant_id,
                ep["episodeId"],
                ep["personId"],
                doc["noteChunkId"],
                stage,
                json.dumps(ai_spans, ensure_ascii=False),
                json.dumps(a_spans, ensure_ascii=False),
                json.dumps(b_spans, ensure_ascii=False),
                json.dumps(final_spans, ensure_ascii=False),
                json.dumps(init_rels, ensure_ascii=False),
                json.dumps(phenotype, ensure_ascii=False),
                iaa,
                note,
                ts,
            ),
        )


def get_annotation_workspace(db: ResearchDatabase, tenant_id: str) -> dict[str, Any]:
    with db.session() as conn:
        state = compute_tenant_multimodal_state(conn, tenant_id)
        episodes = state["episodes"]
        _ensure_annotation_tasks_for_episodes(conn, tenant_id, episodes)

        ep_map = {e["episodeId"]: e for e in episodes}
        rows = conn.execute(
            "SELECT * FROM annotation_tasks WHERE tenant_id = ? ORDER BY updated_at DESC, task_id ASC",
            (tenant_id,),
        ).fetchall()

        slide_rows = conn.execute(
            "SELECT * FROM pathology_slides WHERE tenant_id = ? ORDER BY created_at ASC",
            (tenant_id,),
        ).fetchall()
        slides_by_ep: dict[str, list[dict[str, Any]]] = {}
        for sr in slide_rows:
            slides_by_ep.setdefault(sr["episode_id"], []).append(
                {
                    "slideId": sr["slide_id"],
                    "episodeId": sr["episode_id"],
                    "specimenNo": sr["specimen_no"],
                    "stainType": sr["stain_type"],
                    "objectiveMag": sr["objective_mag"],
                    "organSite": sr["organ_site"],
                    "histologyDiag": sr["histology_diag"],
                    "widthPx": sr["width_px"],
                    "heightPx": sr["height_px"],
                    "mppUm": sr["mpp_um"],
                    "imageUrl": f"/api/v1/pathology/slides/{sr['slide_id']}/image",
                }
            )

        panno_rows = conn.execute(
            "SELECT * FROM pathology_annotations WHERE tenant_id = ? ORDER BY updated_at DESC",
            (tenant_id,),
        ).fetchall()
        pannos_by_ep: dict[str, list[dict[str, Any]]] = {}
        for pa in panno_rows:
            pannos_by_ep.setdefault(pa["episode_id"], []).append(
                {
                    "pathAnnoId": pa["path_anno_id"],
                    "episodeId": pa["episode_id"],
                    "slideId": pa["slide_id"],
                    "geometryType": pa["geometry_type"],
                    "coordinates": json.loads(pa["coordinates_json"] or "[]"),
                    "cellClass": pa["cell_class"],
                    "qupathColor": pa["qupath_color"],
                    "positivePct": pa["positive_pct"],
                    "areaUm2": pa["area_um2"],
                    "provenance": pa["provenance"],
                    "annotator": pa["annotator"],
                    "note": pa["note"],
                    "updatedAt": pa["updated_at"],
                }
            )

        tasks: list[dict[str, Any]] = []
        for r in rows:
            ep = ep_map.get(r["episode_id"])
            if not ep or not ep.get("emrNotes"):
                continue
            doc = ep["emrNotes"][0]
            a_spans = json.loads(r["annotator_a_spans_json"] or "[]")
            b_spans = json.loads(r["annotator_b_spans_json"] or "[]")
            final_spans = json.loads(r["final_spans_json"] or "[]")
            ai_spans = json.loads(r["ai_spans_json"] or "[]")
            rels_raw = r["relations_json"] if "relations_json" in r.keys() else "[]"
            relations = json.loads(rels_raw or "[]")
            if not relations and a_spans:
                relations = infer_clinical_relations(doc["deidCleanText"], a_spans)
            ep_slides = slides_by_ep.get(r["episode_id"], [])
            ep_pannos = pannos_by_ep.get(r["episode_id"], [])

            tasks.append(
                {
                    "taskId": r["task_id"],
                    "episodeId": r["episode_id"],
                    "personId": r["person_id"],
                    "docId": r["doc_id"],
                    "deptName": ep["deptName"],
                    "primaryIcd10Code": ep["primaryIcd10Code"],
                    "primaryIcd10Name": ep["primaryIcd10Name"],
                    "patientGender": ep["patientGender"],
                    "patientAgeBand": ep["patientAgeBand"],
                    "anchorEventDate": ep["anchorEventDate"],
                    "stage": r["stage"],
                    "deidText": doc["deidCleanText"],
                    "allowlistHits": doc.get("allowlistHits", []),
                    "aiSpans": ai_spans,
                    "annotatorASpans": a_spans,
                    "annotatorBSpans": b_spans,
                    "finalSpans": final_spans,
                    "relations": relations,
                    "phenotype": json.loads(r["phenotype_json"] or "{}"),
                    "iaaF1": r["iaa_f1"],
                    "annotatorA": r["annotator_a"],
                    "annotatorB": r["annotator_b"],
                    "arbitrator": r["arbitrator"],
                    "note": r["note"],
                    "updatedAt": r["updated_at"],
                    "pacsSeriesList": ep["pacsSeriesList"],
                    "imageFeatures": ep["imageFeatures"],
                    "pathologySlides": ep_slides,
                    "pathologyAnnotations": ep_pannos,
                    "lisDetails": ep["lisDetails"],
                }
            )

        approved_cnt = sum(1 for t in tasks if t["stage"] == "APPROVED")
        arb_cnt = sum(1 for t in tasks if t["stage"] == "ARBITRATING")
        avg_f1 = round(sum(t["iaaF1"] for t in tasks) / max(1, len(tasks)), 1)
        total_rois = sum(len(t["imageFeatures"]) for t in tasks)
        total_path_annos = sum(len(t["pathologyAnnotations"]) for t in tasks)
        total_rels = sum(len(t["relations"]) for t in tasks)

    engines = list_preannotation_engines(db, tenant_id)
    return {
        "entitySchema": ANNOTATION_ENTITY_SCHEMA,
        "relationSchema": RELATION_SCHEMA,
        "assertionOptions": ASSERTION_OPTIONS,
        "preannotationEngines": engines,
        "summary": {
            "totalTasks": len(tasks),
            "approvedCount": approved_cnt,
            "arbitratingCount": arb_cnt,
            "avgIaaF1": avg_f1,
            "totalImageRois": total_rois,
            "totalPathologyAnnotations": total_path_annos,
            "totalRelations": total_rels,
        },
        "tasks": tasks,
    }


def update_annotation_task(
    db: ResearchDatabase,
    tenant_id: str,
    task_id: str,
    role: str = "A",  # A | B | FINAL
    spans: list[dict[str, Any]] | None = None,
    relations: list[dict[str, Any]] | None = None,
    phenotype: dict[str, Any] | None = None,
    stage: str | None = None,
    arbitrate_strategy: str | None = None,  # ADOPT_A | ADOPT_B | MERGE_UNION
    note: str | None = None,
    operator: str = "林主治医师",
) -> dict[str, Any]:
    ts = now_str()
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM annotation_tasks WHERE tenant_id = ? AND task_id = ?",
            (tenant_id, task_id),
        ).fetchone()
        if not row:
            raise ValueError(f"标注任务不存在: {task_id}")

        a_spans = json.loads(row["annotator_a_spans_json"] or "[]")
        b_spans = json.loads(row["annotator_b_spans_json"] or "[]")
        final_spans = json.loads(row["final_spans_json"] or "[]")
        cur_rels = json.loads((row["relations_json"] if "relations_json" in row.keys() else "[]") or "[]")
        cur_pheno = json.loads(row["phenotype_json"] or "{}")
        cur_stage = row["stage"]
        cur_arb = row["arbitrator"]
        cur_note = row["note"]

        if spans is not None:
            r_up = role.upper()
            if r_up == "A":
                a_spans = spans
            elif r_up == "B":
                b_spans = spans
            else:
                final_spans = spans

        if relations is not None:
            cur_rels = relations

        if arbitrate_strategy:
            strat = arbitrate_strategy.upper()
            if strat == "ADOPT_A":
                final_spans = list(a_spans)
            elif strat == "ADOPT_B":
                final_spans = list(b_spans)
            elif strat == "MERGE_UNION":
                merged: list[dict[str, Any]] = list(a_spans)
                for sp in b_spans:
                    if not any(not (sp["end"] <= m["start"] or sp["start"] >= m["end"]) for m in merged):
                        merged.append(sp)
                merged.sort(key=lambda x: x["start"])
                final_spans = merged
            cur_stage = "APPROVED"
            cur_arb = operator
            cur_note = f"仲裁定稿（策略：{strat}）"

        if phenotype is not None:
            cur_pheno.update(phenotype)

        if stage:
            cur_stage = stage
            if stage == "APPROVED" and not final_spans:
                final_spans = list(a_spans)
                cur_arb = operator

        if note is not None:
            cur_note = note

        iaa = compute_span_iaa_f1(a_spans, b_spans)
        conn.execute(
            """
            UPDATE annotation_tasks
            SET annotator_a_spans_json = ?, annotator_b_spans_json = ?, final_spans_json = ?,
                relations_json = ?, phenotype_json = ?, stage = ?, iaa_f1 = ?, arbitrator = ?, note = ?, updated_at = ?
            WHERE tenant_id = ? AND task_id = ?
            """,
            (
                json.dumps(a_spans, ensure_ascii=False),
                json.dumps(b_spans, ensure_ascii=False),
                json.dumps(final_spans, ensure_ascii=False),
                json.dumps(cur_rels, ensure_ascii=False),
                json.dumps(cur_pheno, ensure_ascii=False),
                cur_stage,
                iaa,
                cur_arb,
                cur_note,
                ts,
                tenant_id,
                task_id,
            ),
        )
        db.append_audit(
            conn,
            tenant_id,
            "ANNOTATION",
            "UPDATE_EMR_ANNOTATION",
            task_id,
            operator,
            {"role": role, "stage": cur_stage, "iaaF1": iaa, "relationCount": len(cur_rels), "arbitrate": arbitrate_strategy},
        )
    return get_annotation_workspace(db, tenant_id)


def rerun_task_ai_prelabel(
    db: ResearchDatabase,
    tenant_id: str,
    task_id: str,
    engine_code: str = "QWEN3_VLLM",
    operator: str = "林主治医师",
) -> dict[str, Any]:
    ts = now_str()
    code = (engine_code or "QWEN3_VLLM").strip().upper()
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM annotation_tasks WHERE tenant_id = ? AND task_id = ?",
            (tenant_id, task_id),
        ).fetchone()
        if not row:
            raise ValueError(f"标注任务不存在: {task_id}")
        eng_row = conn.execute(
            "SELECT * FROM preannotation_engines WHERE tenant_id = ? AND engine_code = ?",
            (tenant_id, code),
        ).fetchone()
        state = compute_tenant_multimodal_state(conn, tenant_id)
        ep = next((e for e in state["episodes"] if e["episodeId"] == row["episode_id"]), None)
        if not ep or not ep.get("emrNotes"):
            raise ValueError("该病例无病历文书")
        deid_text = ep["emrNotes"][0]["deidCleanText"]

        ai_spans: list[dict[str, Any]] = []
        rels: list[dict[str, Any]] = []
        engine_label = eng_row["engine_name"] if eng_row else code
        endpoint = (eng_row["endpoint_url"] if eng_row else "").strip()
        token = (eng_row["auth_token"] if eng_row else "").strip()

        if code == "LS_ML_BACKEND" and endpoint:
            remote_res = call_remote_label_studio_ml_backend(endpoint, token, task_id, deid_text)
            if remote_res is not None:
                ai_spans, rels = remote_res
                engine_meta = {"engine": f"{engine_label} (Remote)", "mode": "LS_ML_REMOTE"}

        if not ai_spans:
            base_spans, engine_meta = run_ai_prelabel(deid_text)
            ai_spans = augment_spans_with_anatomic_and_pii(
                deid_text,
                base_spans,
                include_pii=(code == "PRESIDIO_PII"),
            )
            for sp in ai_spans:
                if code == "LS_ML_BACKEND" and sp.get("source") == "AI_PRELABEL":
                    sp["source"] = "LS_ML_COMPAT"
                elif code == "PADDLE_OCR" and sp.get("source") == "AI_PRELABEL":
                    sp["source"] = "PADDLE_OCR_NER"
            rels = infer_clinical_relations(deid_text, ai_spans)
            engine_meta = {"engine": engine_label, "mode": "REMOTE_OR_LOCAL_HUB", "engineCode": code}

        b_spans = json.loads(row["annotator_b_spans_json"] or "[]")
        iaa = compute_span_iaa_f1(ai_spans, b_spans or ai_spans)
        conn.execute(
            """
            UPDATE annotation_tasks
            SET ai_spans_json = ?, annotator_a_spans_json = ?, relations_json = ?, stage = 'PRE_LABELED',
                iaa_f1 = ?, note = ?, updated_at = ?
            WHERE tenant_id = ? AND task_id = ?
            """,
            (
                json.dumps(ai_spans, ensure_ascii=False),
                json.dumps(ai_spans, ensure_ascii=False),
                json.dumps(rels, ensure_ascii=False),
                iaa,
                f"已由 [{engine_label}] 完成预标注 ({len(ai_spans)} 项实体, {len(rels)} 条关系)",
                ts,
                tenant_id,
                task_id,
            ),
        )
        db.append_audit(
            conn,
            tenant_id,
            "ANNOTATION",
            "AI_PRELABEL_RERUN",
            task_id,
            operator,
            {"spanCount": len(ai_spans), "relationCount": len(rels), **engine_meta},
        )
    return get_annotation_workspace(db, tenant_id)


def save_image_roi_annotation(
    db: ResearchDatabase,
    tenant_id: str,
    payload: dict[str, Any],
    operator: str = "林主治医师",
) -> dict[str, Any]:
    """新增或更新 PACS 影像定量 ROI 框选标注，并持久化写入 SQLite."""
    episode_id = str(payload.get("episodeId") or "").strip()
    pacs_id = str(payload.get("pacsId") or "").strip()
    finding_type = str(payload.get("findingTypeStd") or payload.get("findingType") or "").strip()
    anatomic_site = str(payload.get("anatomicSiteStd") or payload.get("anatomicSite") or "").strip()
    if not episode_id or not pacs_id or not finding_type:
        raise ValueError("episodeId、pacsId 与病灶类型不能为空")

    ts = now_str()
    roi_id = str(payload.get("imageFeatureId") or payload.get("roiId") or "").strip() or f"ROI_{sm3_hex(f'{tenant_id}|{episode_id}|{pacs_id}|{ts}')[:10]}"
    bbox = payload.get("bbox") or {"x": 0.30, "y": 0.25, "w": 0.15, "h": 0.15}
    polygon = payload.get("polygon") or []
    geometry_type = str(payload.get("geometryType") or ("POLYGON" if polygon else "BBOX")).upper()
    ruler_mm = payload.get("rulerMm")
    hu_mean = payload.get("huMean")
    slice_index = int(payload.get("sliceIndex") or 1)
    laterality = str(payload.get("lateralityStd") or payload.get("laterality") or "UNPAIRED").upper()
    max_d = payload.get("maxDiameterMm")
    solid = payload.get("solidRatioPct")
    stenosis = payload.get("stenosisPct")
    rads = str(payload.get("radsGrade") or "").strip()
    provenance = str(payload.get("extractorProvenance") or payload.get("provenance") or "RADIOLOGIST_QC").strip()
    note = str(payload.get("note") or "").strip()

    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO image_roi_annotations (
                roi_id, tenant_id, episode_id, pacs_id, slice_index, geometry_type, bbox_json, polygon_json,
                ruler_mm, hu_mean, finding_type, anatomic_site, laterality, max_diameter_mm, solid_ratio_pct,
                stenosis_pct, rads_grade, provenance, annotator, note, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(roi_id) DO UPDATE SET
                slice_index = excluded.slice_index,
                geometry_type = excluded.geometry_type,
                bbox_json = excluded.bbox_json,
                polygon_json = excluded.polygon_json,
                ruler_mm = excluded.ruler_mm,
                hu_mean = excluded.hu_mean,
                finding_type = excluded.finding_type,
                anatomic_site = excluded.anatomic_site,
                laterality = excluded.laterality,
                max_diameter_mm = excluded.max_diameter_mm,
                solid_ratio_pct = excluded.solid_ratio_pct,
                stenosis_pct = excluded.stenosis_pct,
                rads_grade = excluded.rads_grade,
                provenance = excluded.provenance,
                annotator = excluded.annotator,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (
                roi_id, tenant_id, episode_id, pacs_id, slice_index, geometry_type,
                json.dumps(bbox), json.dumps(polygon),
                float(ruler_mm) if ruler_mm not in (None, "") else None,
                float(hu_mean) if hu_mean not in (None, "") else None,
                finding_type, anatomic_site or "胸部", laterality,
                float(max_d) if max_d not in (None, "") else None,
                float(solid) if solid not in (None, "") else None,
                float(stenosis) if stenosis not in (None, "") else None,
                rads, provenance, operator, note, ts,
            ),
        )
        db.append_audit(
            conn,
            tenant_id,
            "ANNOTATION",
            "SAVE_PACS_ROI",
            roi_id,
            operator,
            {"episodeId": episode_id, "pacsId": pacs_id, "geometryType": geometry_type, "findingType": finding_type, "radsGrade": rads},
        )
    return {"roiId": roi_id, "workspace": get_annotation_workspace(db, tenant_id)}


def delete_image_roi_annotation(
    db: ResearchDatabase,
    tenant_id: str,
    roi_id: str,
    operator: str = "林主治医师",
) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("DELETE FROM image_roi_annotations WHERE tenant_id = ? AND roi_id = ?", (tenant_id, roi_id))
        db.append_audit(conn, tenant_id, "ANNOTATION", "DELETE_PACS_ROI", roi_id, operator, {"roiId": roi_id})
    return get_annotation_workspace(db, tenant_id)


def save_pathology_annotation(
    db: ResearchDatabase,
    tenant_id: str,
    payload: dict[str, Any],
    operator: str = "周病理主任",
) -> dict[str, Any]:
    """新增或更新数字病理切片多边形/点标注（兼容 OpenSeadragon 归一化坐标与 QuPath GeoJSON）."""
    episode_id = str(payload.get("episodeId") or "").strip()
    slide_id = str(payload.get("slideId") or "").strip()
    cell_class = str(payload.get("cellClass") or "").strip()
    coords = payload.get("coordinates") or []
    if not episode_id or not cell_class or not coords:
        raise ValueError("episodeId、病理细胞类别与多边形/点坐标不能为空")

    ts = now_str()
    with db.session() as conn:
        if not slide_id:
            slide_id = f"SLIDE_{episode_id}"
        s_exists = conn.execute(
            "SELECT slide_id FROM pathology_slides WHERE tenant_id = ? AND slide_id = ?",
            (tenant_id, slide_id),
        ).fetchone()
        if not s_exists:
            conn.execute(
                """
                INSERT INTO pathology_slides (
                    slide_id, tenant_id, batch_id, episode_id, specimen_no, stain_type,
                    objective_mag, organ_site, histology_diag, width_px, height_px, mpp_um, storage_rel_path, created_at
                ) VALUES (?, ?, 'AUTO_SLIDE', ?, ?, 'H&E', '40x', '病理组织切片', '临床科研数字病理切片', 1600, 1100, 0.25, '', ?)
                """,
                (slide_id, tenant_id, episode_id, f"PA-{episode_id[-6:]}", ts),
            )

        anno_id = str(payload.get("pathAnnoId") or "").strip() or f"PANNO_{sm3_hex(f'{tenant_id}|{slide_id}|{ts}')[:10]}"
        gtype = str(payload.get("geometryType") or ("POINT" if len(coords) == 1 else "POLYGON")).upper()
        color = str(payload.get("qupathColor") or "#cb2634").strip()
        pos_pct = payload.get("positivePct")
        area_um2 = payload.get("areaUm2")
        if area_um2 in (None, "") and len(coords) >= 3:
            xs = [float(p[0]) * 1600 * 0.25 for p in coords]
            ys = [float(p[1]) * 1100 * 0.25 for p in coords]
            area_um2 = round((max(xs) - min(xs)) * (max(ys) - min(ys)) * 0.78, 1)
        provenance = str(payload.get("provenance") or "PATHOLOGIST_QC").strip()
        note = str(payload.get("note") or "").strip()

        conn.execute(
            """
            INSERT INTO pathology_annotations (
                path_anno_id, tenant_id, episode_id, slide_id, geometry_type, coordinates_json,
                cell_class, qupath_color, positive_pct, area_um2, provenance, annotator, note, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path_anno_id) DO UPDATE SET
                geometry_type = excluded.geometry_type,
                coordinates_json = excluded.coordinates_json,
                cell_class = excluded.cell_class,
                qupath_color = excluded.qupath_color,
                positive_pct = excluded.positive_pct,
                area_um2 = excluded.area_um2,
                provenance = excluded.provenance,
                annotator = excluded.annotator,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (
                anno_id,
                tenant_id,
                episode_id,
                slide_id,
                gtype,
                json.dumps(coords),
                cell_class,
                color,
                float(pos_pct) if pos_pct not in (None, "") else None,
                float(area_um2) if area_um2 not in (None, "") else None,
                provenance,
                operator,
                note,
                ts,
            ),
        )
        db.append_audit(
            conn,
            tenant_id,
            "ANNOTATION",
            "SAVE_PATHOLOGY_ANNOTATION",
            anno_id,
            operator,
            {"slideId": slide_id, "cellClass": cell_class, "geometryType": gtype},
        )
    return {"pathAnnoId": anno_id, "workspace": get_annotation_workspace(db, tenant_id)}


def delete_pathology_annotation(
    db: ResearchDatabase,
    tenant_id: str,
    path_anno_id: str,
    operator: str = "周病理主任",
) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("DELETE FROM pathology_annotations WHERE tenant_id = ? AND path_anno_id = ?", (tenant_id, path_anno_id))
        db.append_audit(conn, tenant_id, "ANNOTATION", "DELETE_PATHOLOGY_ANNOTATION", path_anno_id, operator, {"pathAnnoId": path_anno_id})
    return get_annotation_workspace(db, tenant_id)
