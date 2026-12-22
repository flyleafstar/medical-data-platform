"""检索与科研集共用读视图。先限制可见事件和分组，再做匹配和分页。"""
import time

from app.snapshots import clinical
from app.batch_service import page_of
from app.dataset_service import list_research_datasets, published_episode
from app.fusion_service import compute_tenant_multimodal_state
from app.governance import RequestError
from app.search_service import _is_negated_only, lab_text, match_episodes, series_text

VIEWS = {
    "labs": ("lisDetails", "measurementId", lab_text),
    "notes": ("emrNotes", "noteChunkId", lambda row: row["noteDomain"] + " " + row["deidCleanText"]),
    "series": ("pacsSeriesList", "imageOccurrenceId", series_text),
    "slides": ("sourceImages", "slideId", lambda row: row["slideId"]),
}
SUMMARY = """episodeId personId visitOccurrenceId patientAgeBand patientGender deptName anchorEventDate
    modalitiesBitmap crossModalQcStatus archiveNo primaryIcd10Code primaryIcd10Name primaryProcName
    primaryProcIcd9 localDiagCode localDiagName localProcCode localProcName diagnosisRevision procedureRevision
    batchId identityPending diagnosisEdition procedureEdition lisMetricCount emrDocumentCount pathologySlideCount split matchedHighlights""".split()


def summary(ep):
    return {**{k: ep[k] for k in SUMMARY if k in ep}, "seriesCount": len(ep["pacsSeriesList"])}


def evidence(ep, query):
    """选择当前事件中实际命中的明细，未检索时优先展示首条检验或文书。"""
    for lab in ep["lisDetails"]:
        if not query or query in lab_text(lab).casefold():
            value = "文本已隐藏" if lab.get("resultTextWithheld") else lab.get("valueAsConcept") or "—"
            return f"{lab['localItemName']} {value} {lab['unitStd']}".strip()
    for note in ep["emrNotes"]:
        if not query or query in note["deidCleanText"].casefold():
            return detail(note, "notes", query)["deidCleanText"]
    for series in ep["pacsSeriesList"]:
        if not query or query in series_text(series).casefold():
            return f"{series['modalityCode']} · {series['stdProtocolName']} · {series['instanceSliceCount']} 帧"
    return ep.get("primaryProcName") or ep["episodeCategory"]


def detail(row, view, query):
    if view == "notes":
        text = row["deidCleanText"]
        start = max(0, text.casefold().find(query) - 40)
        return {**row, "deidCleanText": ("…" if start else "") + text[start:start+200] +
                ("…" if start+200 < len(text) else "")}
    if view == "series":
        return {k: v for k, v in row.items() if k not in ("findings", "impression", "dicomwebWadoUri",
                                                           "studyInstanceUid", "seriesInstanceUid")}
    return row


def handle(ctl, route, body):
    t0 = time.perf_counter()
    viewer = ctl.actor.role == "VIEWER"
    catalog = route == "GET /catalog"
    if viewer and not ctl.published and not catalog:
        raise RequestError(403, "当前科研库尚未发布或已撤回")
    if "version" in body and body["version"] != ctl.release["version"]:
        raise RequestError(409, "科研库已更新，请刷新后重新查询")
    state = compute_tenant_multimodal_state(ctl.conn, ctl.tid) if not viewer or ctl.published else {"episodes": []}
    episodes = state["episodes"]
    datasets = list_research_datasets(ctl.db, ctl.tid) if catalog or "datasetId" in body else []
    if viewer:
        episodes = [ep for ep in episodes if ep["crossModalQcStatus"] == "PASS"]
        valid = {ep["episodeId"] for ep in episodes}
        datasets = [d for d in datasets if ctl.dataset_visible(d, valid)]
    if catalog:
        return {"tenantId": ctl.tid, "episodes": [summary(published_episode(ep) if viewer else ep) for ep in episodes],
                "datasets": datasets, "releaseDetails": ctl.summary(computed_state=state)}

    split = body.get("split") or ""
    missing = 0
    if "datasetId" in body:
        ds = next((d for d in datasets if d["datasetId"] == body["datasetId"]), None)
        if not ds:
            raise RequestError(404, "当前库中没有可查看的这个科研集")
        if split not in ("", "TRAIN", "VAL", "TEST"):
            raise RequestError(400, "未知的数据集分组")
        members = {eid for eid in ds["episodeIds"] if not split or ds["splits"].get(eid) == split}
        episodes = [ep for ep in clinical(ctl.conn, ctl.tid, ds, episodes) if ep["episodeId"] in members]
        missing = len(members) - len(episodes)
    elif split:
        raise RequestError(400, "请先选择科研数据集")
    term = None
    if "termKey" in body:
        if viewer or "datasetId" in body:
            raise RequestError(403, "仅内部人员可从标准词条查看来源")
        from app.standards import inventory
        source = inventory(ctl)[0].get(body["termKey"])
        if not source:
            raise RequestError(404, "当前库没有此词条")
        term = {k: source[k] for k in ("rawName","localCode","unit","count","batchId")}
        target = (term["batchId"], term["localCode"], term["rawName"], term["unit"])
        domain = source["domain"]
        if domain in ("CONDITION", "PROCEDURE"):
            prefix = "localDiag" if domain == "CONDITION" else "localProc"
            episodes = [ep for ep in episodes if (ep["batchId"], ep[prefix+"Code"], ep[prefix+"Name"], "") == target]
        else:
            lab = domain == "MEASUREMENT_LIS"
            field = "lisDetails" if lab else "pacsSeriesList"
            def same(row):
                return (row["batchId"], row["localCode"], row["localItemName"], row["unitStd"]) == target if lab else (
                    row["batchId"], row["modalityCode"], row["rawSeriesDesc"], "") == target
            episodes = [{**ep, field: rows} for ep in episodes if (rows := list(filter(same, ep[field])))]
    if route == "POST /records/episode":
        ep = next((e for e in episodes if e["episodeId"] == body.get("episodeId")), None)
        if not ep:
            raise RequestError(404, "此记录不在当前可见范围内")
        ctl.audit("RECORD_OPEN", ep["episodeId"], {"version": ctl.release["version"]})
        return published_episode(ep) if viewer else ep

    view = body.get("view", "events")
    if view != "events" and view not in VIEWS:
        raise RequestError(400, "未知的数据类型")
    if viewer:
        if view == "slides":
            raise RequestError(403, "当前权限不含图像原件")
        episodes = [published_episode(ep) for ep in episodes]
    query = str(body.get("query") or "").strip().casefold()
    filters = {**body, "naturalLanguageQuery": "", "query": query if view == "events" else "",
               "includeBlocked": not viewer and body.get("includeBlocked", False)}
    result = match_episodes(episodes, filters, t0)
    rows, matched = [], []
    for ep in result["items"]:
        if view == "events":
            rows.append((ep, None))
        else:
            field, ident, content = VIEWS[view]
            by_id = query in (ep["episodeId"].casefold(), ep["personId"].casefold(), ep["visitOccurrenceId"].casefold())
            before = len(rows)
            for item in ep.get(field, []):
                if query and not by_id and query != item[ident].casefold():
                    text = content(item).casefold()
                    if query not in text or (body.get("excludeNegatedAndFamilyHistory") and _is_negated_only(text, query)):
                        continue
                rows.append((ep, item))
            if len(rows) == before:
                continue
        matched.append(ep)
    page = page_of(rows, body)
    page["rows"] = [{**summary(ep), **({"detail": detail(item, view, query)} if item else {"evidence": evidence(ep, query)})}
                    for ep, item in page["rows"]]
    ctl.audit("SEARCH", body.get("datasetId", ctl.tid),
              {"version": ctl.release["version"], "view": view, "rows": page["total"]})
    return {**page, "term": term, "episodes": len(matched), "patients": len({ep["personId"] for ep in matched}), "missing": missing,
            "eligible": [ep["episodeId"] for ep in matched if ctl.actor.editor and ep["crossModalQcStatus"] == "PASS"],
            "concepts": result["intentConcepts"] if body.get("mode") != "LEXICAL_ONLY" else [],
            "latencyMs": round((time.perf_counter()-t0)*1000)}
