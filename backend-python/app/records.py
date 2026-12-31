"""检索与科研集共用读视图。先限制可见事件和分组，再做匹配和分页。"""
import time

from app import note_checks
from app.clinical_labels import DOCUMENTS, image_name, lab_display, visit_labels
from app.journey import independent as detached, radiology
from app.lab_conditions import profile, project_episode, scoped_labs
from app.reports import domains, image_access, scope_for, in_window, study_note
from app.mapping_library import MODALITIES
from app.snapshots import clinical
from app.batch_service import page_of
from app.dataset_service import list_research_datasets, published_episode
from app.governance import RequestError
from app.search_service import _is_negated_only, lab_text, match_episodes, series_text

VIEWS = {
    "labs": ("lisDetails", "measurementId", lab_text),
    "notes": ("emrNotes", "noteChunkId", lambda row: row["noteDomain"] + " " + row["deidCleanText"]),
    "series": ("pacsSeriesList", "imageOccurrenceId", series_text),
    "slides": ("sourceImages", "slideId", lambda row: row["slideId"]),
}
TERM_VIEWS = {"MEASUREMENT_LIS": "labs", "PACS_PROTOCOL": "series"}
TERM_FIELDS = {
    "CONDITION": {"localCode": "primaryIcd10Code", "rawName": "primaryIcd10Name"},
    "PROCEDURE": {"localCode": "primaryProcIcd9", "rawName": "primaryProcName"},
    "PACS_PROTOCOL": {"rawName": "modalityCode"},
    "MEASUREMENT_LIS": {"localCode": "localCode", "rawName": "localItemName", "unit": "unitStd"},
}
SUMMARY = """episodeId personId visitOccurrenceId patientAgeBand patientGender deptName anchorEventDate
    modalitiesBitmap crossModalQcStatus archiveNo primaryIcd10Code primaryIcd10Name primaryProcName
    primaryProcIcd9 localDiagCode localDiagName localProcCode localProcName diagnosisRevision procedureRevision
    batchId identityPending diagnosisEdition procedureEdition lisMetricCount emrDocumentCount pathologySlideCount split matchedHighlights""".split()


def summary(ep):
    return {**visit_labels(ep), **{k: ep[k] for k in SUMMARY if k in ep}, "seriesCount": len(ep["pacsSeriesList"])}


def evidence(ep, query):
    """选择当前事件中实际命中的明细，未检索时优先展示首条检验或文书。"""
    def hit(text, tab, record):
        return {"evidence": text, "evidenceFocus": {"tab": tab, "id": record}}

    for lab in ep["lisDetails"]:
        if not query or query in lab_text(lab).casefold():
            shown = lab_display(lab)
            value = "文本已隐藏" if lab.get("resultTextWithheld") else shown.get("displayValue") or lab.get("valueAsConcept") or "—"
            if not lab.get("valueAsConcept") and lab.get("valueAsNumber") is not None and not lab.get("resultTextWithheld"):
                value = lab["valueAsNumber"]
            return hit(f"{shown.get('displayName',lab['localItemName'])} {value} {lab['unitStd']}".strip(),
                       "lis", lab["measurementId"])
    for note in ep["emrNotes"]:
        if not query or query in note["deidCleanText"].casefold():
            return hit(detail(note, "notes", query)["deidCleanText"], "emr", note["noteChunkId"])
    images = ep["pacsSeriesList"]
    if not query and len(images)>1:
        types = " / ".join(dict.fromkeys(image_name(s["modalityCode"]) for s in images))
        return dict(evidence=f"{types} · {len(images)} 个序列 · 合计 {sum(s['instanceSliceCount'] or 0 for s in images):,} 帧")
    for series in images:
        if not query or query in series_text(series).casefold():
            return hit(f"{image_name(series['modalityCode'])} · {series['stdProtocolName']} · {series['instanceSliceCount']} 帧",
                       "pacs", series["imageOccurrenceId"])
    return {"evidence": ep.get("primaryProcName") or ep["episodeCategory"]}


def detail(row, view, query):
    if view == "labs":
        return lab_display({k:v for k,v in row.items() if not k.startswith("_")})
    if view == "notes":
        text = row["deidCleanText"]
        start = max(0, text.casefold().find(query) - 40)
        return {**row, "deidCleanText": ("…" if start else "") + text[start:start+200] +
                ("…" if start+200 < len(text) else "")}
    if view == "series":
        return {k: v for k, v in row.items() if k not in ("findings", "impression", "dicomwebWadoUri",
                                                           "studyInstanceUid", "seriesInstanceUid")}
    return row


def linked_detail(ep, item, view, scope):
    extra = {}
    if view == "series":
        access = image_access(ep, item, scope)
        if item.get("reportAvailable") and access.get("imageSheetAvailable") and "deidCleanText" in scope["fields"].get("notes", ()):
            access["reportAvailable"] = True
        if not access.get("reportAvailable"):
            item = {k:v for k,v in item.items() if k not in ("findings", "impression", "reportAvailable")}
        extra.update(modalityLabel=image_name(item["modalityCode"]), bodyPartLabel=image_name(item["bodyPartStdName"]))
        return dict(item, **extra, **access)
    elif view == "notes":
        extra["noteLabel"] = DOCUMENTS.get(item["noteDomain"], "临床文书")
    if scope and (not scope["department"] or scope["department"] == ep.get("deptName")):
        fields = scope["fields"]
        available = (view == "labs" and fields.get("labs") and in_window(item["measureTimeShifted"], scope)
                     or view == "notes" and "deidCleanText" in fields.get("notes", ()) and radiology(item)
                     and in_window(item["docDateShifted"], scope))
        if available:
            extra["reportAvailable"] = True
    return dict(item, **extra)


def project_images(ctl, ep, original, scope):
    """按同批同序列核对脱敏报告，原检查号仅用于内部归组。"""
    from app.batch_index import fingerprint
    fields = scope["fields"]
    pixels = {"episodeId","modalityCode","instanceSliceCount"} <= set(fields["images"])
    text = "deidCleanText" in fields.get("notes", ())
    paired = text and study_note(original, scope)
    sources = {(r["batchId"],r["imageOccurrenceId"]):r for r in original["pacsSeriesList"]}
    for item in ep["pacsSeriesList"]:
        raw = sources[item["batchId"],item["imageOccurrenceId"]]
        if uid := raw.get("studyInstanceUid"):
            item["studyInstanceUid"] = fingerprint([ctl.tid,item["batchId"],uid])
        item["hasPixels"] = pixels and bool(raw.get("hasPixels"))
        if text:
            item.update({k:raw.get(k,"") for k in ("findings","impression")})
            if paired:
                item["reportAvailable"] = True


def source_rows(episodes, term):
    """用同批原值定位来源。只裁剪副本，不把内部匹配字段带入投影。"""
    target = (term["batchId"], term["localCode"], term["rawName"], term["unit"])
    domain = term["domain"]
    if domain in ("CONDITION", "PROCEDURE"):
        prefix = "localDiag" if domain == "CONDITION" else "localProc"
        return [ep for ep in episodes
                if (ep["batchId"], ep.get(prefix+"Code"), ep.get(prefix+"Name"), "") == target]
    field = VIEWS[TERM_VIEWS[domain]][0]

    def same(row):
        if domain == "MEASUREMENT_LIS":
            return (row["batchId"], row["localCode"], row["localItemName"], row["unitStd"]) == target
        return (row["batchId"], row["modalityCode"], row.get("rawSeriesDesc"), "") == target

    return [{**ep, field: rows} for ep in episodes if (rows := list(filter(same, ep[field])))]


def source_event(ep, batch):
    """普通库保留同批原码和协议。补充批次没有 HIS 时只展示本批资料与关联标识。"""
    if ep.pop("_hasVisit"):
        return ep
    result = {k: ep[k] for k in (
        "episodeId", "personId", "identityPending", "crossModalQcStatus", "modalitiesBitmap",
        "alignmentMethod", "alignmentConfidence", "lisDetails", "lisMetricCount", "hba1cValue",
        "pacsSeriesList", "seriesCount", "emrNotes", "emrDocumentCount", "sourceImages", "pathologySlideCount",
    ) if k in ep}
    return dict(result, batchId=batch, visitOccurrenceId="", anchorEventDate="",
                visitTypeStd="独立资料" if ep["independent"] else "",
                episodeCategory="独立资料" if ep["independent"] else "就诊")


def scoped_records(ctl, episodes, scope, route, body, pages, source=None):
    """先用未隐藏的科室、平移日期核对就诊，再按各类明细的日期和授权列投影。"""
    from app.stage_fields import _day, project, visit_in_scope
    from app.variable_sources import with_course

    rows = [ep for ep in episodes if visit_in_scope(ep, scope)]
    target = None
    if route in ("POST /records/episode", "POST /records/journey"):
        target = next((e for e in rows if e["episodeId"] == body.get("episodeId")), None)
        if not target:
            return []
        rows = ([target] if route.endswith("/episode") else
                [e for e in rows if e["personId"] == target["personId"]])

    counts = {}
    if pages and scope["fields"].get("labs"):
        # 目录和无检验筛选的事件列表只需首条可见检验及其余条数。
        brief = route == "GET /catalog" or (
            route == "POST /records" and body.get("view", "events") == "events"
            and set(body) <= {"view","page","size","version","includeBlocked"})
        for i, ep in enumerate(rows):
            if not ep["lisMetricCount"]:
                continue
            skip, count = 0, ep["lisMetricCount"]
            if scope["start"] or scope["end"]:
                count = 0
                days = ctl.conn.execute("""SELECT exam_date,count(*) FROM raw_labs
                    WHERE tenant_id=? AND syxh=? GROUP BY exam_date ORDER BY exam_date""", (ctl.tid,ep["rawSyxh"]))
                for day, n in days:
                    if in_window(_day(pages.shift(day, pages.offsets[ep["personId"]])), scope):
                        count += n
                    elif count:
                        break
                    else:
                        skip += n
            if count:
                if brief:
                    counts[ep["episodeId"]] = count
                    count = 1
                rows[i] = dict(ep, lisDetails=pages.details(ctl.conn, ep, skip, count))
    if source:
        from app.stage_events import events
        # 先定位同词条的原行，再从同批明细重算计数、来源和对齐信息。整次就诊的质控结论不变。
        rows = events(ctl, {source["batchId"]}, None, dict(scope, variables=()),
                      state={"episodes": source_rows(rows, source)})
        if not ctl.space:
            return [source_event(ep, source["batchId"]) for ep in rows]
    projected = project(ctl, rows, scope, "govern")
    if source:
        # 明细日期越界时，即使该次就诊或其他域仍可见，也不能留下词条命中。
        view = TERM_VIEWS.get(source["domain"])
        field = VIEWS[view][0] if view else "_hasVisit"
        projected = [ep for ep in projected if ep[field]]
    originals = {e["episodeId"]:e for e in rows}
    for ep in projected:
        original = originals[ep["episodeId"]]
        if source:
            ep["batchId"] = source["batchId"]
        if (not source and route == "POST /records/episode" and body.get("evidence") is True and ep["_hasVisit"]
                and "episodeId" in scope["fields"]["visits"]):
            ep["lineageTrace"] = original.get("lineageTrace", ())
        if ep["pacsSeriesList"]:
            project_images(ctl, ep, original, scope)
        # 未授权的检测条件只参与同一次病程内的精确分组，绝不向响应附加原始检验行。
        if route == "POST /records/journey" and ep["lisDetails"]:
            labs = {r["measurementId"]:r for r in original["lisDetails"]}
            for lab in ep["lisDetails"]:
                lab.pop("labSource", None)
                lab["_profile"] = profile(labs[lab["measurementId"]])
        if ep["episodeId"] in counts:
            ep["lisMetricCount"] = counts[ep["episodeId"]]
        if not source and target and ep["episodeId"] == target["episodeId"] and scope.get("variables"):
            observed = with_course(ctl, dict(original, lisDetails=scoped_labs(original, scope)), scope)
            if "course" in observed:
                ep["course"] = observed["course"]
            if "service" in scope["variables"] and "course" in observed:
                by_id = {r["measurementId"]:r for r in observed["lisDetails"]}
                for lab in ep["lisDetails"]:
                    raw = by_id[lab["measurementId"]]
                    lab.update({k:raw[k] for k in ("service","serviceStatus","sampleSeconds") if k in raw})
    return projected


def clean_detail(ep):
    result = {k:v for k,v in ep.items() if not k.startswith("_")}
    result["lisDetails"] = [{k:v for k,v in r.items() if not k.startswith("_")} for r in ep["lisDetails"]]
    result["pacsSeriesList"] = [{k:v for k,v in r.items() if k!="studyInstanceUid"} for r in ep["pacsSeriesList"]]
    return result


def handle(ctl, route, body):
    from app.stage_views import select
    body = dict(body)
    ctl, stage = select(ctl,body)
    t0 = time.perf_counter()
    viewer = ctl.actor.role == "VIEWER"
    preview = body.get("layout")=="preview"
    originals = body.get("source") is True
    if preview or originals:
        if viewer or ctl.sample or (ctl.space and ctl.space["duty"] not in ("OWNER","GOVERN","REVIEW")):
            raise RequestError(403,"当前范围不允许核对原片")
        if (preview and (route!="POST /records" or body.get("view") not in ("series","slides"))) or (
                originals and (route!="POST /records/episode" or not body.get("datasetId"))):
            raise RequestError(400,"请从当前记录核对影像")
    catalog = route == "GET /catalog"
    if viewer and not ctl.published and not catalog:
        raise RequestError(403, "当前科研库尚未发布或已撤回")
    if "version" in body and (body["version"] != ctl.release["version"]
                              or "termKey" in body and type(body["version"]) is not int):
        raise RequestError(409, "科研库已更新，请刷新后重新查询")
    datasets = list_research_datasets(ctl.db, ctl.tid) if catalog or "datasetId" in body else []
    snapshot = any(d["datasetId"] == body.get("datasetId") and d["stats"].get("snapshot") for d in datasets)
    single = route == "POST /records/episode" and "datasetId" not in body and "termKey" not in body
    project_scope = scope_for(ctl) if not viewer and (ctl.space or "datasetId" not in body) else {}
    restricted = bool(ctl.space and not stage)
    source = term = None
    if "termKey" in body:
        from app.standards import SOURCE_TYPES, inventory
        if viewer or "datasetId" in body or not project_scope:
            raise RequestError(403, "仅内部人员可从标准词条查看来源")
        if route not in ("POST /records", "POST /records/episode") or not isinstance(body["termKey"], str):
            raise RequestError(400, "请从标准词条查看来源")
        source = inventory(ctl)[0].get(body["termKey"])
        if not source or body.get("batchId", source["batchId"]) != source["batchId"]:
            raise RequestError(404, "当前库没有此词条")
        domain = source["domain"]
        if restricted:
            # 可复核汇总词条不代表可以通过未获批的临床字段反查患者。
            fields = project_scope.get("fields", {}).get(SOURCE_TYPES[domain], ())
            if not fields or any(source[k] and field not in fields for k, field in TERM_FIELDS[domain].items()):
                raise RequestError(404, "当前范围没有此词条")
        view = TERM_VIEWS.get(domain, "events")
        # 旧链接从词条查看就诊列表，仍按该词条裁剪同批来源明细。
        if body.get("view", "events") not in ("events", view):
            raise RequestError(400, "词条与记录类型不一致")
    if restricted and route == "POST /records/episode" and "document" in body and (
            "deidCleanText" not in project_scope["fields"].get("notes", ())):
        raise RequestError(403, "当前范围不含文书正文")
    pages = None
    if not viewer and not stage and (restricted or catalog or single or snapshot or route == "POST /records/journey"):
        from app.lab_pages import overview
        pages = overview(ctl)
    if pages:
        state = pages.state
    else:
        state = ctl.clinical_state() if not viewer or ctl.published else {"episodes":[]}
    episodes = state["episodes"]
    if restricted or source:
        episodes = scoped_records(ctl, episodes, project_scope, route, body, pages, source)
        pages = None
        # 授权列可能不含科室、日期。与阶段读路径一样，不用已隐藏的值再判一次归属。
        project_scope = dict(project_scope, department="", start="", end="")
        if datasets:
            valid = {e["episodeId"] for e in episodes}
            datasets = [d for d in datasets if set(d["episodeIds"]) <= valid]
    if viewer:
        episodes = [ep for ep in episodes if ep["crossModalQcStatus"] == "PASS"]
        valid = {ep["episodeId"] for ep in episodes}
        datasets = [d for d in datasets if ctl.dataset_visible(d, valid)]
    if catalog:
        return {"tenantId": ctl.tid, "episodes": [summary(published_episode(ep) if viewer else ep) for ep in episodes],
                "datasets": datasets, "releaseDetails": ctl.summary(computed_state=state)}

    if route == "POST /records/journey":
        from app.journey import course
        return course(ctl, episodes, body, pages=pages, projected_scope=project_scope if restricted else None)

    if route == "POST /cdr/multimodal-search":
        ctl.audit("SEARCH",ctl.tid,{"version":ctl.release["version"]})
        items = [project_episode(ep, project_scope) for ep in episodes]
        return match_episodes([clean_detail(ep) for ep in items] if restricted or stage else items,body,t0)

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
    if source:
        term = {k: source[k] for k in ("rawName","localCode","unit","count","batchId")}
        if restricted:
            if not episodes:
                raise RequestError(404, "当前范围没有此词条")
            if domain != "MEASUREMENT_LIS":
                term["rawName"] = ""
                if domain != "PACS_PROTOCOL":
                    term["localCode"] = ""
            term["count"] = sum(len(ep[VIEWS[view][0]]) for ep in episodes) if view in VIEWS else len(episodes)
    scope = project_scope if not term else {}

    if route == "POST /records/episode":
        ep = next((e for e in episodes if e["episodeId"] == body.get("episodeId")), None)
        if not ep:
            raise RequestError(404, "此记录不在当前可见范围内")
        if "document" in body:
            if (not single or set(body)-{"episodeId","document","batchId","version"}
                    or type(body.get("version")) is not int or body["version"]!=ctl.release["version"]
                    or not isinstance(body["document"],str) or not body["document"]
                    or ("batchId" in body and (viewer or not isinstance(body["batchId"],str) or not body["batchId"]))):
                raise RequestError(400, "请从当前明细打开文书")
            source = published_episode(ep) if viewer else ep
            note = next((n for n in source["emrNotes"] if n["noteChunkId"] == body["document"]), None)
            if not note or "batchId" in body and note.get("batchId") != body["batchId"]:
                raise RequestError(404,"此文书不在当前范围")
            if ctl.space and not note_checks.readable(scope, ep, note):
                raise RequestError(403, "当前范围不含文书正文")
            ctl.audit("RECORD_OPEN", ep["episodeId"], {"view":"document","item":body["document"],"version":body["version"]})
            result = dict(id=note["noteChunkId"], title=DOCUMENTS.get(note["noteDomain"],"临床文书"),
                          text=note["deidCleanText"], independent=detached(ctl,source))
            if not ctl.space and not viewer:
                result.update(date=note.get("docDateShifted"), pages=note.get("pdfPages"), batch=note["batchId"],
                              kind=note["noteDomain"], revision=note.get("ocrRevision"))
            return result
        if pages and single:
            ep = {**ep, "lisDetails":pages.details(ctl.conn, ep)}
        if originals and snapshot:
            from app.imaging import sources, source_for
            live = sources(state["episodes"])
            ep = dict(ep, pacsSeriesList=[dict(s,hasPixels=bool(source_for(live,ep,s).get("hasPixels")))
                                         for s in ep["pacsSeriesList"]])
        ctl.audit("RECORD_OPEN", ep["episodeId"], {"version": ctl.release["version"],
                  **({"datasetId":body["datasetId"],"source":True} if originals else {})})
        visible = published_episode(ep) if viewer else ep
        if single and scope and not stage and not restricted:
            from app.variable_sources import with_course
            visible = with_course(ctl, visible, scope)
        if ctl.space:
            visible = project_episode(visible,project_scope)
        if stage or restricted:
            visible = clean_detail(visible)
        result = dict(visible, **visit_labels(ep), independent=detached(ctl, visible))
        result.pop("rawSyxh", None)
        if "datasetId" in body:
            result["sourceDatasetId"] = body["datasetId"]
            if snapshot:
                result["snapshotId"] = body["datasetId"]
        if body.get("evidence") is not True:
            result["lisDetails"] = [lab_display(r) for r in visible["lisDetails"]]
            result["pacsSeriesList"] = [linked_detail(ep, r, "series", scope) for r in visible["pacsSeriesList"]]
            return result
        active = {}
        for view in ("labs", "notes", "series"):
            key = VIEWS[view][0]
            result[key] = [linked_detail(ep, lab_display(r) if view == "labs" else r, view, scope)
                           for r in visible[key]]
            flag = "imageSheetAvailable" if view == "series" else "reportAvailable"
            active[view] = any(r.get(flag) for r in result[key])
        if scope:
            result["reportDomains"] = domains(scope, active)
        return result

    view = body.get("view", "events")
    if view != "events" and view not in VIEWS:
        raise RequestError(400, "未知的数据类型")
    if viewer:
        if view == "slides":
            raise RequestError(403, "当前权限不含图像原件")
        episodes = [published_episode(ep) for ep in episodes]
    elif ctl.space and not (restricted and view == "events"):
        episodes = [project_episode(ep,project_scope) for ep in episodes]
    query = str(body.get("query") or "").strip().casefold()
    modality = query.upper() if view=="series" and query.upper() in MODALITIES else ""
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
                if modality:
                    if item["modalityCode"]!=modality:
                        continue
                elif query and not by_id and query != item[ident].casefold():
                    text = content(item).casefold()
                    if query not in text or (body.get("excludeNegatedAndFamilyHistory") and _is_negated_only(text, query)):
                        continue
                rows.append((ep, item))
            if len(rows) == before:
                continue
        matched.append(ep)
    page = page_of(rows, body)
    if preview:
        from app.imaging import clinical_groups, gallery, sources
        live = sources(state["episodes"]) if snapshot else None
        pairs = clinical_groups(ctl,rows,live)
        page["gallery"] = gallery(pairs,{**body,"query":"","modality":"slides" if view=="slides" else body.get("modality","")})
    independent = {ep["episodeId"] for ep in matched if ep.get("visitTypeStd") == "独立资料"
                   or ep["episodeId"] in ctl.unlinked_events}
    selected = page["rows"]
    page["rows"] = [{**summary(ep), "independent": ep["episodeId"] in independent, **({"detail": detail(linked_detail(ep, item, view, scope), view, query)}
                    if item else evidence(ep, query))}
                    for ep, item in selected]
    if not viewer and "datasetId" not in body and not term and view in ("labs","notes","series"):
        page["reportDomains"] = domains(scope, {view:len(rows)})
        if view == "notes":
            for row, (_, note) in zip(page["rows"], selected):
                row["radiology"] = bool(radiology(note))
    ctl.audit("SEARCH", body.get("datasetId", ctl.tid),
              {"version": ctl.release["version"], "view": view, "rows": page["total"]})
    scans = ([s for _,s in rows] if view=="series" else
             [s for e in matched for s in e["pacsSeriesList"]] if view=="events" else [])
    return {**page, "term": term, "series": len(scans), "frames":sum(s["instanceSliceCount"] or 0 for s in scans),
            "episodes": len(matched), "independent": len(independent),
            "patients": len({ep["personId"] for ep in matched if ep["episodeId"] not in independent}), "missing": missing,
            "eligible": [ep["episodeId"] for ep in matched if ctl.actor.editor and ep["crossModalQcStatus"] == "PASS"],
            "concepts": result["intentConcepts"] if body.get("mode") != "LEXICAL_ONLY" else [],
            "latencyMs": round((time.perf_counter()-t0)*1000)}
