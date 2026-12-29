"""跨模态多维与语义检索服务（概念簇扩展 + 否定语境排除 + LIS/PACS 结构化分面过滤）."""

from __future__ import annotations

import math
import re
import time
from typing import Any

from app.clinical_labels import image_name, lab_display, visit_labels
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
    *,
    published_only: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    with db.session() as conn:
        state = compute_tenant_multimodal_state(conn, tenant_id)

    episodes = state["episodes"]
    if published_only:
        from app.dataset_service import published_episode
        # 匹配前过滤，避免通过关键词判断未发布的原报告里是否存在姓名、就诊号等。
        episodes = [published_episode(ep) for ep in episodes if ep["crossModalQcStatus"] == "PASS"]
    return match_episodes(episodes, req, t0)


LAB_FIELDS = ("localCode", "localItemName", "loincCode", "loincStdName", "unitStd", "valueAsConcept")


def lab_text(lab):
    shown = lab_display(lab)
    return " ".join(str(shown.get(k) or "") for k in (*LAB_FIELDS, "displayName", "displayValue"))


def series_text(series):
    keys = ("modalityCode", "bodyPartStdName", "rawSeriesDesc", "stdProtocolCode", "stdProtocolName", "findings", "impression")
    terms = [str(series.get(k) or "") for k in keys]
    return " ".join(terms + [image_name(s) for s in terms[:2] if image_name(s) != s])


def numeric(req, key):
    if req.get(key) in (None, ""):
        return None
    value = float(req[key])
    if not math.isfinite(value):
        raise ValueError("请输入有效数字")
    return value


def match_episodes(episodes, req, t0):
    query = str(req.get("naturalLanguageQuery") or req.get("query") or "").strip()
    mode = str(req.get("mode") or "HYBRID_QWEN3").upper()
    exclude_neg = bool(req.get("excludeNegatedAndFamilyHistory", True))
    req_mods = set(req.get("requireModalities") or [])
    pacs_mod = str(req.get("pacsModality") or "").upper().strip()
    max_slice = numeric(req, "maxSliceThicknessMm")
    min_hba1c = numeric(req, "minHba1c")
    minimum, maximum = numeric(req, "minValue"), numeric(req, "maxValue")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError("检验下限不能高于上限")
    unit = str(req.get("labUnit") or "").strip()
    lab_item = str(req.get("labItem") or "").strip().casefold()
    abnormal = req.get("abnormalOnly")
    mapped = req.get("mappedOnly")
    if (minimum is not None or maximum is not None) and not (lab_item and unit):
        raise ValueError("按数值筛选请指定检验编码或名称及原始单位，避免混算")
    start, end = req.get("fromDate"), req.get("toDate")
    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")

    def lab_matches(row):
        val = row["valueAsNumber"]
        if unit and row["unitStd"] != unit or mapped and not row.get("mappingRevision"):
            return False
        if abnormal and row["abnormalFlag"] not in ("HIGH", "LOW", "ABNORMAL", "CRITICAL_PANIC", "H", "L"):
            return False
        if minimum is not None and (val is None or val < minimum) or maximum is not None and (val is None or val > maximum):
            return False
        return not lab_item or any(lab_item == str(row.get(k) or "").casefold() for k in LAB_FIELDS[:4])

    dept_name = str(req.get("deptName") or "").strip()
    icd10_prefix = str(req.get("icd10Prefix") or "").upper().strip()
    archived_only = bool(req.get("archivedOnly", False))
    if req.get("annotatedOnly"):
        raise ValueError("该筛选条件已停用，请重新选择检索范围")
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
        if req_mods and not req_mods.issubset(set(ep["modalitiesBitmap"])):
            continue
        if dept_name and dept_name != "ALL" and dept_name not in (ep.get("deptName") or ""):
            continue
        if icd10_prefix and not (ep.get("primaryIcd10Code") or "").upper().startswith(icd10_prefix):
            continue
        if (start or end) and (ep["anchorEventDate"] == "未提供" or start and ep["anchorEventDate"] < start
                                or end and ep["anchorEventDate"] > end):
            continue
        if pacs_mod not in ("", "ALL") or max_slice is not None:
            series = [s for s in ep["pacsSeriesList"]
                      if (pacs_mod in ("", "ALL") or s["modalityCode"].upper() == pacs_mod)
                      and (max_slice is None or s["sliceThicknessMm"] is not None and s["sliceThicknessMm"] <= max_slice)]
            if not series:
                continue
            ep = {**ep, "pacsSeriesList": series}
        if min_hba1c is not None and (ep.get("hba1cValue") is None or ep["hba1cValue"] < min_hba1c):
            continue
        if lab_item or unit or abnormal or mapped:
            labs = [lab for lab in ep["lisDetails"] if lab_matches(lab)]
            if not labs:
                continue
            ep = {**ep, "lisDetails": labs}

        if not query:
            results.append({**ep, "matchScore": 1.0, "matchedHighlights": []})
            continue

        # 拼接跨模态检索引擎语料（HIS诊断 + 手术 + LIS指标 + EMR脱敏文书 + PACS报告）
        emr_text = " ".join(n["deidCleanText"] for n in ep.get("emrNotes", []))
        pacs_text = " ".join(map(series_text, ep["pacsSeriesList"]))
        lis_text = " ".join(map(lab_text, ep["lisDetails"]))
        info = " ".join(str(ep.get(k) or "") for k in (
            "episodeId", "personId", "visitOccurrenceId", "primaryIcd10Code", "primaryIcd10Name", "localDiagName",
            "localDiagCode", "primaryProcIcd9", "primaryProcName", "localProcName", "localProcCode", "deptName"
        ))
        corpus = f"{info} {lis_text} {emr_text} {pacs_text} " + " ".join(visit_labels(ep).values())

        # 仅根据来源文本判断否定语境。
        if exclude_neg:
            if _is_negated_only(corpus, query):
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
        "rerankModel": "本地关键词与医学词典匹配",
        "items": results,
    }
