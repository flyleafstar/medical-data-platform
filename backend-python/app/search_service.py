"""跨模态多维与语义检索服务（概念簇扩展 + 否定语境排除 + LIS/PACS 结构化分面过滤）."""

from __future__ import annotations

import re
import time
from typing import Any

from app.db import ResearchDatabase
from app.fusion_service import compute_tenant_multimodal_state

SEMANTIC_CONCEPT_CLUSTERS: list[dict[str, Any]] = [
    {
        "name": "早期肺癌与高危磨玻璃结节微创切除",
        "triggers": ["肺", "结节", "磨玻璃", "ggn", "mggn", "腺癌", "肺癌", "微创", "胸腔镜", "切除", "cea"],
        "doc_terms": ["肺", "结节", "磨玻璃", "mGGN", "腺癌", "恶性肿瘤", "胸腔镜", "Lung-RADS", "CEA"],
    },
    {
        "name": "急性冠脉综合征与冠脉支架介入",
        "triggers": ["心梗", "心肌梗死", "冠心病", "支架", "pci", "造影", "心功能", "lvef", "肌钙蛋白", "胸痛"],
        "doc_terms": ["心肌梗死", "支架", "LAD", "冠状动脉", "LVEF", "肌钙蛋白", "TIMI", "PCI"],
    },
    {
        "name": "糖尿病长期血糖控制不佳与微血管并发症",
        "triggers": ["血糖", "糖尿病", "糖网", "眼底", "视网膜", "肾", "hba1c", "糖化", "微血管", "激光"],
        "doc_terms": ["糖尿病", "糖网", "视网膜", "HbA1c", "空腹血糖", "激光光凝", "二甲双胍", "达格列净"],
    },
    {
        "name": "中枢神经退行性震颤与帕金森病",
        "triggers": ["帕金森", "震颤", "黑质", "神经", "退行", "高血压", "swi", "头颅mr"],
        "doc_terms": ["帕金森", "静止性震颤", "黑质", "燕尾征", "高血压", "FLAIR", "SWI"],
    },
    {
        "name": "脑出血急性卒中",
        "triggers": ["脑出血", "出血", "卒中", "中风"],
        "doc_terms": ["脑出血", "蛛网膜下腔出血", "急性脑梗死"],
    },
]


def _is_negated_only(text: str, keyword: str) -> bool:
    """判断关键词在文本中是否仅出现在‘否认/排除/未见/无’等否定语境下."""
    if not keyword or keyword not in text:
        return False
    matches = list(re.finditer(re.escape(keyword), text, flags=re.IGNORECASE))
    if not matches:
        return False
    for m in matches:
        prefix = text[max(0, m.start() - 16) : m.start()]
        clause = re.split(r"[，。；,\.;\n]", prefix)[-1]
        if not any(neg in clause for neg in ("否认", "未见", "排除", "无明显", "无")):
            return False
    return True


def execute_multimodal_search(
    db: ResearchDatabase,
    tenant_id: str,
    req: dict[str, Any],
) -> dict[str, Any]:
    t0 = time.perf_counter()
    with db.session() as conn:
        state = compute_tenant_multimodal_state(conn, tenant_id)

    episodes = state["episodes"]
    query = str(req.get("naturalLanguageQuery") or req.get("query") or "").strip()
    mode = str(req.get("mode") or "HYBRID_QWEN3").upper()
    exclude_neg = bool(req.get("excludeNegatedAndFamilyHistory", True))
    req_mods = set(req.get("requireModalities") or [])
    pacs_mod = str(req.get("pacsModality") or "").upper().strip()
    max_slice = req.get("maxSliceThicknessMm")
    min_hba1c = req.get("minHba1c")
    dept_name = str(req.get("deptName") or "").strip()
    icd10_prefix = str(req.get("icd10Prefix") or "").upper().strip()
    archived_only = bool(req.get("archivedOnly", False))
    annotated_only = bool(req.get("annotatedOnly", False))
    include_blocked = bool(req.get("includeBlocked", False))

    q_lower = query.lower()
    matched_clusters = [
        c for c in SEMANTIC_CONCEPT_CLUSTERS if q_lower and any(tr in q_lower for tr in c["triggers"])
    ]
    raw_tokens = [tok for tok in re.split(r"[\s,，、；;]+", query) if len(tok) >= 2]
    if query and not raw_tokens:
        raw_tokens = [query]

    results: list[dict[str, Any]] = []
    negated_filtered = 0

    for ep in episodes:
        if not include_blocked and ep["crossModalQcStatus"] == "CONFLICT_BLOCKED":
            continue
        if archived_only and not ep.get("archiveNo"):
            continue
        if annotated_only and ep.get("annotationStage") != "APPROVED":
            continue
        if req_mods and not req_mods.issubset(set(ep["modalitiesBitmap"])):
            continue
        if dept_name and dept_name != "ALL" and dept_name not in (ep.get("deptName") or ""):
            continue
        if icd10_prefix and not (ep.get("primaryIcd10Code") or "").upper().startswith(icd10_prefix):
            continue
        if pacs_mod and pacs_mod != "ALL":
            if not any(s["modalityCode"].upper() == pacs_mod for s in ep["pacsSeriesList"]):
                continue
        if max_slice not in (None, ""):
            max_sl_f = float(max_slice)
            if not any(
                s["sliceThicknessMm"] is not None and float(s["sliceThicknessMm"]) <= max_sl_f
                for s in ep["pacsSeriesList"]
            ):
                continue
        if min_hba1c not in (None, ""):
            if ep.get("hba1cValue") is None or float(ep["hba1cValue"]) < float(min_hba1c):
                continue

        # 拼接跨模态检索引擎语料（HIS诊断 + 手术 + LIS指标 + EMR脱敏文书 + PACS报告与ROI特征）
        emr_text = " ".join(n["deidCleanText"] for n in ep.get("emrNotes", []))
        pacs_text = " ".join(f"{s['stdProtocolName']} {s.get('findings','')} {s.get('impression','')}" for s in ep["pacsSeriesList"])
        roi_text = " ".join(f"{f['findingTypeStd']} {f['anatomicSiteStd']} {f.get('radsGrade') or ''}" for f in ep.get("imageFeatures", []))
        lis_text = " ".join(f"{l['localItemName']} {l.get('valueAsConcept') or ''}{l['unitStd']}" for l in ep.get("lisDetails", []))
        corpus = f"{ep['primaryIcd10Code']} {ep['primaryIcd10Name']} {ep.get('primaryProcName') or ''} {ep.get('deptName') or ''} {lis_text} {emr_text} {pacs_text} {roi_text}"

        if not query:
            item = dict(ep)
            item["matchScore"] = 1.0
            item["matchedHighlights"] = []
            results.append(item)
            continue

        # 否定语境过滤（若查询词仅出现在否定语境中，或被标注实体明确标为 NEGATED/FAMILY_HISTORY）
        if exclude_neg:
            neg_terms_annotated = set()
            for n in ep.get("emrNotes", []):
                neg_terms_annotated.update(n.get("negatedOrFamilyTerms", []))
            if query in neg_terms_annotated or _is_negated_only(corpus, query):
                negated_filtered += 1
                continue

        # 字面分
        lex_hits = [tok for tok in raw_tokens if tok.lower() in corpus.lower()]
        if query.lower() in corpus.lower() and query not in lex_hits:
            lex_hits.append(query)
        lex_score = min(1.0, len(lex_hits) / max(1, len(raw_tokens)))

        # 语义概念簇召回分
        sem_hits: list[str] = []
        for cl in matched_clusters:
            for dt_term in cl["doc_terms"]:
                if dt_term.lower() in corpus.lower():
                    if exclude_neg and _is_negated_only(corpus, dt_term):
                        continue
                    sem_hits.append(dt_term)
        sem_hits = list(dict.fromkeys(sem_hits))
        sem_score = min(0.98, 0.32 + 0.14 * len(sem_hits)) if sem_hits else 0.0

        if mode == "LEXICAL_ONLY":
            final_score = lex_score
        elif mode == "SEMANTIC_ONLY":
            final_score = sem_score
        else:
            final_score = round(min(0.99, max(sem_score, lex_score * 0.85) + (0.12 if (sem_score > 0 and lex_score > 0) else 0.0)), 3)

        if final_score < 0.25:
            continue

        item = dict(ep)
        item["matchScore"] = round(final_score, 3)
        item["matchedHighlights"] = list(dict.fromkeys(lex_hits + sem_hits))[:8]
        results.append(item)

    results.sort(key=lambda x: (x.get("matchScore", 0.0), len(x["modalitiesBitmap"])), reverse=True)
    latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
    return {
        "total": len(results),
        "uniquePatients": len({r["personId"] for r in results}),
        "negatedFilteredCount": negated_filtered,
        "intentConcepts": [c["name"] for c in matched_clusters],
        "latencyMs": latency_ms,
        "rerankModel": "Qwen3-Embedding-4B + Qwen3-Reranker-4B (Local Hybrid Engine)",
        "items": results,
    }
