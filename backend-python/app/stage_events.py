"""项目阶段的内部事件投影。保留就诊锚点供后续授权，绝不回填未选明细。"""
from collections import defaultdict
from copy import deepcopy
import csv

from app import lab_timing as clock, variable_sources
from app.governance import RequestError
from app.journey import independent
from app.stay_cohort import in_window


DETAIL = (("LIS", "lisDetails", "measureTimeShifted", "lisMetricCount"),
          ("EMR", "emrNotes", "docDateShifted", "emrDocumentCount"),
          ("PACS", "pacsSeriesList", "studyDateShifted", "seriesCount"),
          ("PATHOLOGY", "sourceImages", None, "pathologySlideCount"))


def _alignment(ep, notes):
    if ep["independent"]:
        return "STANDALONE", None
    tags = {r["alignmentSource"].split("(")[0] for _, field, _, _ in DETAIL
            for r in ep[field] if r.get("alignmentSource")}
    # 旧的文书明细没有 alignmentSource，须从仍在范围内的文书核对关联。
    for doc in ep["emrNotes"]:
        key, manual = notes.get(doc["noteChunkId"], (ep["rawSyxh"], False))
        if manual or (key and key != ep["rawSyxh"]):
            tags.add("MANUAL_LINK")
        elif not key:
            tags.add("TEMPORAL_WINDOW")
    for method in ("MANUAL_LINK", "TEMPORAL_WINDOW", "REVIEWED_WINDOW", "REVIEWED_VISIT",
                   "STUDY_TIMELINE", "SAME_DAY_STUDY"):
        if method in tags:
            return method, None
    if ep["modalitiesBitmap"] == ["HIS"]:
        return "VISIT_ONLY", None
    return "EXACT_APPLY_NO", 1.0


def _prepare(ctl, sources, allowed, scope, service_batches):
    """一次核验所选原件。仅明细入选时，另取关联 HIS 的时钟，不取该批病程或检验。"""
    grants = scope["variables"]
    extra = {"events"}
    if "diagnosis" in grants:
        extra.add("diagnoses_icd")
    if "treatment" in grants:
        extra.add("emar")
    anchors = {ep["batchId"] for ep in allowed.values()} - sources
    try:
        files = list(clock.originals(ctl, sources, extra))
        clocks = []
        if anchors:
            feeds = {b for b, in ctl.conn.execute(
                "SELECT run_id FROM feed_runs WHERE tenant_id=?", (ctl.tid,)) if b in anchors}
            if feeds:
                clocks.extend(clock.originals(ctl, feeds))
            if anchors - feeds:
                clocks.extend(clock.originals(ctl, anchors - feeds, only={"HIS", "admissions"}))
        times = clock.stay_times(ctl, files + clocks)
        observed = variable_sources.events(files, grants, allowed, times, scope)
        codes = {r["localCode"] for ep in allowed.values() for r in ep["lisDetails"]} if "service" in grants else set()
        offsets = clock.offsets(ctl, files, codes, times) if codes else {}
        # 已选但缺增量时刻回执，与未选同样不能用于延续科室。
        proven = {batch for batch, table, _, _ in files if table == "增量"}
        partial = {key for key in allowed if service_batches.get(key, set()) - proven}
        return sources, times, observed, offsets, partial
    except (OSError, ValueError, csv.Error, KeyError, OverflowError) as exc:
        raise RequestError(409, "阶段病程原件无法核对，请检查所选来源及住院时刻") from exc


def events(ctl, sources, refs, scope, *, fused=False, state=None, deferred=()) -> list[dict]:
    """按已选接入批次与成员裁剪。refs=None 才允许所有成员，空集始终为空。"""
    if not sources or (refs is not None and not refs) or not scope:
        return []
    sources = set(sources)
    grants = scope.get("variables", ())
    if state is None:
        state = ctl.clinical_state()
    from app.stage_fields import visit_in_scope
    candidates = [ep for ep in state["episodes"]
                  if (refs is None or ep["episodeId"] in refs)
                  and visit_in_scope(ep,scope)
                  and (not fused or ep["crossModalQcStatus"] == "PASS" and not ep.get("identityPending")
                       and not independent(ctl, ep))]
    if not candidates:
        return []
    slides, notes = {}, {}
    if any(ep["sourceImages"] for ep in candidates):
        slides = {(eid, sid): b for eid, sid, b in ctl.conn.execute(
            "SELECT episode_id,slide_id,batch_id FROM pathology_slides WHERE tenant_id=?", (ctl.tid,)) if b in sources}
    if any(ep["emrNotes"] for ep in candidates):
        notes = {doc: (key, linked) for doc, key, linked, b in ctl.conn.execute("""
            SELECT d.doc_id,d.syxh,f.action='LINK',d.batch_id FROM raw_emr_docs d
            LEFT JOIN fusion_links f ON d.tenant_id=f.tenant_id AND f.modality='EMR' AND f.record_id=d.doc_id
            WHERE d.tenant_id=?""", (ctl.tid,)) if b in sources}

    # 增量事件可能是该批唯一的明细。任何一个转科起点未选，都不能外推在科区间。
    care, service_batches = set(), defaultdict(set)
    if grants:
        for key, batch, kind in ctl.conn.execute("""
                SELECT c.syxh,c.batch_id,c.kind FROM raw_care_events c JOIN raw_visits v
                ON v.tenant_id=c.tenant_id AND v.syxh=c.syxh AND v.id_card=c.pat_id_card
                WHERE c.tenant_id=?""", (ctl.tid,)):
            if kind in grants and batch in sources:
                care.add(key)
            if kind == "service":
                service_batches[key].add(batch)

    selected = []
    for source in candidates:
        ref, key = source["episodeId"], source["rawSyxh"]
        own = source["batchId"] in sources
        detached = independent(ctl, source)
        ep = dict(source, independent=detached, _hasVisit=own and not detached)
        ep.pop("course", None)
        # 原链路和冲突说明针对整次就诊，可能包含未选来源的内容。
        ep["lineageTrace"] = []
        ep["conflictDetail"] = None
        mods = ep["modalitiesBitmap"] = ["HIS"] if ep["_hasVisit"] else []
        for mod, field, date, count in DETAIL:
            if date:
                rows = [r for r in source[field] if r["batchId"] in sources and in_window(r[date], scope)]
            else:
                rows = [dict(r, batchId=slides[ref,r["slideId"]]) for r in source[field] if (ref,r["slideId"]) in slides]
            ep[field], ep[count] = rows, len(rows)
            if rows or mod=="LIS" and key in deferred:
                mods.append(mod)
        if not mods and key not in care:
            continue
        ep["hba1cValue"] = next((r["valueAsNumber"] for r in ep["lisDetails"] if r["localCode"] == "JY_HBA1C"
                                 and r["unitStd"].strip() == "%" and r["valueAsNumber"] is not None), None)
        ep["alignmentMethod"], ep["alignmentConfidence"] = _alignment(ep, notes)
        selected.append(ep)

    # 仅有病程的批次也要先核验授权日期和原件，不能留下超期随访的空壳。
    allowed = {ep["rawSyxh"]: ep for ep in selected if grants and ep["visitTypeStd"] == "INPATIENT"
               and not ep.get("identityPending") and not ep["independent"]
               and (fused or not ep["modalitiesBitmap"])
               and (ep["_hasVisit"] or ep["rawSyxh"] in care or "service" in grants and ep["lisDetails"])}
    if allowed:
        prepared = _prepare(ctl, sources, allowed, scope, service_batches)
        if fused:
            selected = [variable_sources.with_course(ctl, ep, scope, prepared=prepared)
                        if ep["rawSyxh"] in allowed else ep for ep in selected]
        _, _, observed, _, _ = prepared
        for ep in selected:
            if not ep["modalitiesBitmap"] and observed.get(ep["rawSyxh"]):
                ep["modalitiesBitmap"] = ["EVENT"]
    selected = [ep for ep in selected if ep["modalitiesBitmap"]]
    # 其余字段由授权层继续裁剪，不能留下指向临床缓存的子对象。
    return deepcopy(selected)
