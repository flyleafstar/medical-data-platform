"""首页和接入预览共用只读投影。统计与翻页取同一批已授权的记录。"""
from collections import Counter, defaultdict
import json
import zlib

from app.batch_index import fingerprint
from app.batch_service import page_of
from app.clinical_labels import DOCUMENTS, image_name, lab_display, lab_name, mimic_id, visit_labels
from app.dataset_service import published_episode
from app.governance import RequestError
from app.mapping_library import MODALITIES
from app.lab_reference import valid_loinc
from app import lab_pages, mapping_model, note_checks
from app.journey import date_key, radiology
from app.oncology_schema import COHORTS, STUDIES, schema_for
from app.oncology_service import where_clause
from app.version_release import datasets


def row(*cells, **links):
    return dict(cells=cells, **links)


def modalities(values):
    labels = {"HIS":"就诊", "LIS":"检验", "PACS":"影像", "EMR":"文书", "PATHOLOGY":"切片"}
    return " · ".join(f"{labels[k]} {k}" if k in labels else k for k in values)


def searchable(record):
    values = (*record["cells"], *record.get("labels", {}).values())
    return " ".join(str(v) for v in values if v is not None).casefold()


def table(items, body, columns, render, group=None):
    term = body.get("query", "").strip().casefold()
    if body.get("view") in ("series","copies","mr","seg") and (term.upper() in MODALITIES or term=="seg"):
        items = [r for r in items if render(*r)["cells"][2]==term.upper()]
    elif term:
        items = [r for r in items if term in searchable(render(*r)) or
                 (body.get("view") in ("notes","pending","verified") and term in r[1]["deidCleanText"].casefold())]
    page = page_of(items, body)
    page.update(columns=columns.split(),rows=[render(*r) for r in page["rows"]])
    if group:
        from app.imaging import gallery
        # Group the full filtered set before paginating exams. Moving to the table keeps the same scope.
        kind = "slides" if body.get("view")=="slides" else body.get("modality","")
        page["gallery"] = gallery(group(items),dict(body,query="",modality=kind))
    return page


BANDS = ("visits1","visits2","visits3","visits4","visits5")


def lab_key(r):
    return r["localCode"], r["localItemName"], r["unitStd"]


def restricted(ctl):
    # 阶段投影后可能已隐藏科室、日期列，未关联资料只能按项目原授权判断。
    scope = json.loads(ctl.space["scope"])
    return any(scope.get(k) for k in ("department", "start", "end"))


def clinical_index(ctl, batch, pages, scope):
    tid, conn = ctl.tid, ctl.conn
    public = ctl.actor.role == "VIEWER"
    projected = bool(ctl.stage or batch and ctl.space)
    if batch and ctl.space:
        # 旧批次预览保留当前映射，但与阶段视图共用授权裁剪，不赋予治理或复核状态。
        from app.stage_views import materialize
        data = materialize(ctl, "govern", {batch:batch}, None)
    else:
        data = pages.state if pages else ctl.clinical_state()
    episodes = data["episodes"]
    if public:
        episodes = [published_episode(e) for e in episodes if e["crossModalQcStatus"] == "PASS"]
    independent = {e["episodeId"] for e in episodes if e["visitTypeStd"]=="独立资料"} | ctl.unlinked_events
    slides = dict(conn.execute("SELECT slide_id,batch_id FROM pathology_slides WHERE tenant_id=?", (tid,))) if batch else {}
    people = defaultdict(list)
    items = defaultdict(list)
    for e in episodes:
        own = (not batch or e.get("batchId") == batch) and e.get("_hasVisit",True)
        found = own
        for key, field in (("labs","lisDetails"), ("notes","emrNotes"), ("series","pacsSeriesList"), ("slides","sourceImages")):
            for r in e.get(field, ()):
                if batch and (slides.get(r["slideId"]) if key == "slides" else r["batchId"]) != batch:
                    continue
                items[key].append((e, r))
                found = True
        if found or ctl.stage:
            items["events"].append((e,))
            if not ctl.stage or ctl.stage["stage"] != "intake":
                items["pass" if e["crossModalQcStatus"] == "PASS" else "blocked"].append((e,))
            if e["episodeId"] in independent:
                items["assets"].append((e,))
            else:
                if e["personId"] and not e.get("identityPending"):
                    people[e["personId"]].append(e)
                if own:
                    items["visits"].append((e,))
    checks = data["checks"] if projected else {} if public else note_checks.current(ctl)
    if note_checks.shows_status(ctl):
        for e, n in items["notes"]:
            if not note_checks.readable(scope, e, n):
                continue
            verified = note_checks.status(e, n, checks) in ("VERIFIED", "DISMISSED")
            items["verified" if verified else "pending"].append((e, n))
    items["patients"] = sorted(people.items(), key=lambda pair: -len(pair[1]))
    for p, es in items["patients"]:
        n = len(es)
        items[BANDS[min(n, 5)-1]].append((p, es))
        if n > 1:
            items["repeat"].append((p, es))
    # Count actual linked visits. A separate document or an independent slide has no visit.
    linked = defaultdict(set)
    for kind in ("labs", "notes", "series", "slides"):
        for e, _ in items[kind]:
            if e["episodeId"] not in independent:
                linked[e["episodeId"]].add(kind)
    if pages:
        for e in episodes:
            if e["lisMetricCount"] and e["episodeId"] not in independent:
                linked[e["episodeId"]].add("labs")
    items["combined"] = [(e,) for e, in items["events"] if len(linked[e["episodeId"]]) >= 2]
    labs = items["labs"]
    # Only overridden codes need a source lookup. Never infer a match from a local code alone.
    source = {}
    if projected:
        source = {r["measurementId"]:r.get("_sourceLoinc") or "" for _,r in labs if r.get("mappingRevision")}
    elif not public and any(r.get("mappingRevision") for _,r in labs):
        source = dict(conn.execute("SELECT lab_id,loinc_code FROM raw_labs WHERE tenant_id=? AND loinc_code<>''", (tid,)))

    top = pages.top if pages else Counter()
    local = pages.local if pages else set()
    with_labs = {}
    for entry in labs:
        e,r = entry
        with_labs[e["episodeId"]] = (e,)
        visible_code = not projected or "_sourceLoinc" in r
        if visible_code and r.get("loincCode") is not None:
            items["mapped" if valid_loinc(r["loincCode"]) else "unmapped"].append(entry)
        if visible_code and not public and r.get("loincCode") is not None:
            if valid_loinc(source.get(r["measurementId"], "") if r.get("mappingRevision") else r["loincCode"]):
                items["before"].append(entry)
            if r.get("mappingRevision"):
                items["changed"].append(entry)
        key = lab_key(r)
        top[key] += 1
        if not mimic_id(r["measurementId"]):
            local.add(key)
    items["tested"] = [(e,) for e in episodes if e["lisMetricCount"]] if pages else list(with_labs.values())
    frequent = top.most_common(5)
    groups = [{"id":"lab-"+fingerprint(k)[:16],"label":" · ".join(filter(None,(lab_name(*k[:2], mimic=k not in local),k[2],k[0]))),"count":v}
              for k,v in frequent]
    keys = {g["id"]: k for g,(k,_) in zip(groups, frequent)}
    for pair in items["series"]:
        r = pair[1]
        if r.get("pixelCopyId"):
            items["copies"].append(pair)
    manifests = []
    source_only = 0
    latest = None
    if projected and not restricted(ctl):
        for r in data["issues"]:
            items["excluded" if r["status"]=="EXCLUDED" else "held"].append((r,))
        items["orphans"] = [(r,) for r in data["orphanRecords"]]
        items["patientLabs"] = [(r,) for r in data["patientLabs"]]
    intake = ctl.stage and ctl.stage["stage"]=="intake" and not ctl.stage["stageVersion"]
    if not public and (not ctl.stage or intake):
        from app.intake_review import inspect_fields
        selected = {s["id"] for s in data["sources"]} if projected and inspect_fields(ctl) else set()
        args = (tid,batch,batch)
        for key,name,raw in conn.execute("""SELECT batch_id,package_name,manifest_json FROM import_batches
                WHERE tenant_id=? AND (?='' OR batch_id=?) ORDER BY rowid DESC""", args):
            if projected and key not in selected:
                continue
            if not latest:
                latest = {"batchId": key, "name": name}
            for f in json.loads(raw):
                note = f.get("detail","")
                if note.startswith("MIMIC-IV labevents"):
                    from app.unlinked_labs import registered
                    if "仅保留在原件中" in note and registered(ctl,key):
                        note = note.replace("未关联行仅保留在原件中","未关联行已补登记至接入复核")
                    manifests.append((name,f["rowCount"],note))
                    if "仅保留在原件中" in note:
                        stored, = conn.execute("SELECT count(*) FROM raw_labs WHERE tenant_id=? AND batch_id=?", (tid,key)).fetchone()
                        source_only += max(0,f["rowCount"]-stored)
        items["sources"] = manifests
    if not public and not projected:
        if not pages:
            for key,status in conn.execute("""SELECT h.record_id,coalesce(d.status,'OPEN') FROM intake_holds h
                    LEFT JOIN intake_decisions d ON h.tenant_id=d.tenant_id AND h.decision=d.id
                    WHERE h.tenant_id=? AND (?='' OR h.batch_id=?) ORDER BY h.rowid""", args):
                if status not in ("LINKED","PATIENT_ONLY"):
                    items["excluded" if status == "EXCLUDED" else "held"].append((key,))
        items["orphans"] = [(r,) for r in data["orphanRecords"] if not batch or r["batchId"]==batch]
    counts = {k:len(v) for k,v in items.items() if v}
    if pages:
        counts.update(pages.counts)
        for status,n in conn.execute("""SELECT d.status,count(*) FROM intake_holds h
                LEFT JOIN intake_decisions d ON h.tenant_id=d.tenant_id AND h.decision=d.id
                WHERE h.tenant_id=? GROUP BY d.status""", (tid,)):
            if status not in ("LINKED","PATIENT_ONLY"):
                name = "excluded" if status == "EXCLUDED" else "held"
                counts[name] = counts.get(name,0) + n
    if ctl.space and not public and not projected:
        from app.patient_labs import counts as patient_counts
        independent_labs = sum(patient_counts(ctl,batch).values())
        if independent_labs:
            counts["patientLabs"] = independent_labs
    if labs and not public and ("mapped" in counts or "unmapped" in counts):
        counts["before"] = len(items["before"])
    ready = {e["episodeId"] for e in episodes if e["episodeId"] not in independent and e["personId"] and not e.get("identityPending")}
    from app.reports import domains, scope_for
    reports = domains(scope_for(ctl), dict(counts, notes=any(radiology(n) for _,n in items["notes"])))
    summary = dict(counts=counts,groups=groups,reportDomains=reports,sourceRows=sum(m[1] for m in manifests),
                   sourceOnly=source_only,latest=latest)
    return summary, items, keys, source, checks, independent, ready


def clinical(ctl, body, batch):
    from app.reports import in_window, scope_for
    tid, conn = ctl.tid, ctl.conn
    project_scope = scope_for(ctl) if ctl.space else None
    if batch and ctl.space:
        project_scope = dict(project_scope, department="", start="", end="")
    public = ctl.actor.role == "VIEWER"
    cache = ctl.view
    view = body.get("view", "")
    simple = view in ("","browse","patients","visits","events","labs","repeat","tested","combined","pass","blocked",*BANDS)
    pages = lab_pages.overview(ctl) if not (public or batch or ctl.stage) and (simple or view.startswith("lab-")) else None
    key = batch, bool(pages)
    if cache.get("selection") != key:
        cache["dashboard"] = clinical_index(ctl, batch, pages, project_scope)
        cache.pop("lab_text", None)
        cache["selection"] = key
    summary, items, keys, source, checks, independent, ready = cache["dashboard"]
    counts = summary["counts"]
    choices = ("labs","series","notes","slides","visits","held","events","excluded","orphans")
    if view == "browse":
        view = "patients" if items["patients"] else ""
    view = view or next((k for k in choices if counts.get(k)), "events")
    if view in keys:
        labs = items["labs"]
        if pages:
            code, _, unit = keys[view]
            source = {}
            group = pages.selected(conn, item=(code,unit), source=source)
            labs = ((e,r) for e in group["episodes"] for r in e["lisDetails"])
        selected = [pair for pair in labs if lab_key(pair[1]) == keys[view]]
        summary = {**summary, "counts": {**counts, view: len(selected)}}
    elif view in BANDS + choices + ("patients","repeat","combined","assets","pass","blocked","tested","copies",
                                    "sources","mapped","unmapped","changed","before","pending","verified","patientLabs"):
        selected = items.get(view, ())
    else:
        raise RequestError(400,"当前范围没有此类明细，请返回总览重新选择")

    def person(e):
        if e.get("identityPending"):
            return "归属待核"
        return "独立资料" if e["episodeId"] in independent else e["personId"]

    def event(e):
        return row(person(e),e["anchorEventDate"], e["primaryIcd10Name"] or e["episodeCategory"],
                   modalities(e["modalitiesBitmap"]), "接入记录" if ctl.stage and ctl.stage["stage"]=="intake" else
                   "通过" if e["crossModalQcStatus"]=="PASS" else "阻断",
                   labels={2:visit_labels(e).get("diagnosisLabel","")}, episode=e["episodeId"])

    def lab(e,r,original=None):
        value = "已隐藏" if r.get("resultTextWithheld") else r.get("valueAsConcept") or r.get("valueAsNumber")
        if batch and ctl.space and isinstance(value,float):
            value = str(value).removesuffix(".0")
        def code(s):
            return s if s and s!="LOINC-UNMAPPED" else "未映射"
        codes = [code(r["loincCode"])]
        if not public:
            if original is None:
                original = source.get(r["measurementId"])
            codes.insert(0, code(original) if r.get("mappingRevision") else codes[0])
        if project_scope is not None and ("loincCode" not in project_scope.get("fields", {}).get("labs", ())
                or project_scope["department"] and project_scope["department"] != e.get("deptName")
                or not in_window(r["measureTimeShifted"],project_scope)):
            codes = ["未授权"] * len(codes)
        shown = lab_display(r)
        labels = {i:shown[k] for i,k in ((2,"displayName"), (4,"displayValue")) if k in shown}
        return row(person(e),r["measureTimeShifted"],r["localItemName"],r["localCode"],value,r["unitStd"],*codes,
                   labels=labels,
                   episode=e["episodeId"],item=r["measurementId"],tab="lis")

    from app.intake_gate import hold_guidance
    from app.patient_labs import safe_code
    from app.intake_review import inspect, inspect_fields
    fields = inspect_fields(ctl) if view in ("held","excluded") else set()
    def issue(key):
        h = key if isinstance(key,dict) else conn.execute("""SELECT h.*,d.status FROM intake_holds h LEFT JOIN intake_decisions d
            ON h.tenant_id=d.tenant_id AND h.decision=d.id WHERE h.tenant_id=? AND h.record_id=?""", (tid,key)).fetchone()
        l = h if isinstance(key,dict) else {**inspect((h,None,None),fields), **hold_guidance(h["origin"])}
        return row(l["ref"],l["line"],safe_code(l.get("code")),l.get("value"),l.get("unit"),
                   {"PENDING":"待审核","EXCLUDED":"已排除"}.get(h["status"],"待复核"),
                   l.get("reason", "此版本未保存原因"), l.get("advice", "核对原批次接入清单"))

    if view in ("labs","mapped","unmapped","changed","before") or view.startswith("lab-"):
        spec = ("患者 检验日期 检验项目 本地编码 结果 单位 " + ("LOINC" if public else "来源编码 当前LOINC"), lab)
    elif view in ("series","copies"):
        from app.reports import image_access
        scope = scope_for(ctl)
        spec = ("患者 检查日期 设备 部位 帧数 原片 脱敏副本", lambda e,r: row(person(e),r["studyDateShifted"],r["modalityCode"],
            r["bodyPartStdName"],r["instanceSliceCount"],"仅索引" if not r.get("hasPixels") else "示例" if ctl.sample else "已登记",
            "已核准" if r.get("pixelCopyId") else "无",
            labels={2:image_name(r["modalityCode"]),3:image_name(r["bodyPartStdName"])},
            episode=e["episodeId"],item=r["imageOccurrenceId"],tab="sources" if r.get("hasPixels") else "pacs",
            **image_access(e, r, scope)))
    elif view in ("notes", "pending", "verified"):
        states = {"OPEN":"待核验","DRAFT":"待确认","VERIFIED":"已核验","DISMISSED":"已排除","OUTDATED":"需重核"}
        show = note_checks.shows_status(ctl)
        def note(e, r):
            text = note_checks.readable(project_scope, e, r)
            state = [states[note_checks.status(e, r, checks)] if text else "—"] if show else []
            return row(person(e), r["noteDomain"], r["deidCleanText"][:140] if text else "未授权", *state,
                       labels={1:DOCUMENTS.get(r["noteDomain"],"临床文书")}, episode=e["episodeId"],
                       item=r["noteChunkId"], tab="emr" if text else "events",
                       check=text and show and not (ctl.stage and ctl.stage["stageVersion"]),
                       radiology=text and not public and bool(radiology(r)))
        spec = ("患者 文书类型 脱敏摘要" + (" 证据核验" if show else ""), note)
    elif view=="slides":
        spec = ("图像编号 宽度(px) 高度(px) 页码", lambda e,r: row(r["slideId"],r["widthPx"],r["heightPx"],
            f'{r["pageNumber"]} / {r["pageCount"]}',episode=e["episodeId"],item=r["slideId"],tab="sources"))
    elif view in ("patients", "repeat") or view in BANDS:
        def patient(p, es):
            ordered = sorted(es, key=lambda e: date_key(e["anchorEventDate"]))
            known = [e for e in ordered if not date_key(e["anchorEventDate"])[0]]
            last = (known or ordered)[-1]
            return row(p, last["patientGender"], last["patientAgeBand"], len(es), last["anchorEventDate"],
                       modalities(sorted({m for e in es for m in e["modalitiesBitmap"]})),
                       person=p, episode=next((e["episodeId"] for e in reversed(known or ordered)
                                               if not e.get("identityPending")), None))
        spec = ("患者代号 性别 年龄段 关联事件 最近日期 资料类型", patient)
    elif view in ("held","excluded"):
        spec = ("复核编号 原表行 项目编码 数值 单位 处理状态 隔离原因 处理建议",issue)
    elif view=="assets" and ctl.stage:
        from app.associations import FIELDS, source as asset_source
        data = ctl.clinical_state()
        owners = {a["asset"]:p for p,assets in data.get("patientAssets",{}).items() for a in assets}
        batches = {s["id"]:s["name"] for s in data["sources"]}

        def asset(e):
            ref = e["episodeId"]
            if e["pacsSeriesList"]:
                r = e["pacsSeriesList"][0]
                kind, label, key, date = "PACS", "影像检查", "imageOccurrenceId", r["studyDateShifted"]
            elif e["emrNotes"]:
                r = e["emrNotes"][0]
                kind, label, key, date = "EMR", "文书", "noteChunkId", r.get("docDateShifted")
            elif e["sourceImages"]:
                r = e["sourceImages"][0]
                kind, label, key, date = "SLIDE", "病理或图像", "slideId", e["anchorEventDate"]
            else:
                return row(ref,modalities(e["modalitiesBitmap"]),"","","",episode=ref)
            bid = r["batchId"]
            link = asset_source(dict(asset=ref,domain=kind,batchId=bid,item=r[key],date=date),
                                project_scope["fields"][FIELDS[kind]])
            return row(ref,label,link["date"],batches.get(bid,""),owners.get(ref,""),episode=ref,asset=link)

        spec = ("资料代号 资料类型 记录日期 接入批次 已确认患者", asset)
    elif view=="patientLabs":
        spec = ("患者 检验项目 检验日期 结果 单位 归属",lambda r:row(r["personId"],r.get("name") or r.get("code"),
            r.get("date"),r.get("value") if r.get("value") is not None else r.get("concept"),r.get("unit"),"仅关联患者"))
    elif view=="sources":
        spec = ("来源批次 原表行数 接入时记录",row)
    elif view=="orphans":
        spec = ("资料代号 类型 未关联原因", lambda r:row(fingerprint((tid,r["recordId"]))[:12],r["modality"],r["reason"]))
    else:
        spec = ("患者 事件日期 主要诊断或类型 资料类型 质控", event)
    group = None
    if body.get("layout")=="preview":
        from app.imaging import clinical_groups
        def group(pairs):
            return clinical_groups(ctl,pairs)
    if pages and view == "labs":
        source = {}
        term = body.get("query","").strip().casefold()
        if term:
            # Index the exact visible cells only after a search. Rehydrate just the requested page.
            if "lab_text" not in cache:
                cache["lab_text"] = list(pages.search_text(conn,lambda *args: searchable(lab(*args))))
            page = page_of([entry for entry in cache["lab_text"] if term in entry[2]], body)
            rows = [lab(e,pages.details(conn,e,i,1,source)[0]) for e,i,_ in page["rows"]]
        else:
            page = page_of(range(counts["labs"]), body)
            span = page["rows"]
            rows = [lab(e,r) for e,r in pages.page(conn,span.start,span.stop,source)]
        page.update(columns=spec[0].split(), rows=rows)
    else:
        page = table(selected, body, *spec, group)
    for r in page["rows"]:
        if r.get("episode") in ready:
            r["journey"] = True
    assist = bool(items["pending"]) and mapping_model.status(tid)["mode"] == "local"
    return dict(summary, assist=assist, view=view, table=page)


def longitudinal(ctl, body):
    db, tid, study = ctl.conn, ctl.tid, ctl.oncology["study"]
    sizes = dict(db.execute("SELECT cohort,count(*) FROM oncology_members WHERE tenant_id=? GROUP BY cohort",(tid,)))
    total, = db.execute("SELECT count(*) FROM oncology_patients WHERE tenant_id=?",(tid,)).fetchone()
    cohorts = {k:COHORTS[k] for k in sizes}
    cohort = body.get("cohort") or STUDIES[study]["cohort"]
    if study == "msk":
        cohorts = {"ALL":"全部病种 · 患者去重", **cohorts}
    if cohort not in cohorts:
        raise RequestError(400, "所选病种不在当前库中")
    sql, args = (" FROM oncology_patients p WHERE p.tenant_id=?", (tid,)) if cohort=="ALL" else (
        where_clause(study,tid,{"cohort":cohort}))
    fields = dict(diagnosis="has_diagnosis",assessed="has_assessment",surgery="has_surgery",drug="has_drug",
                  radiation="has_radiation",path="has_path",strict="followups>=2 AND issues NOT LIKE '%MULTIPLE_PRIMARIES%'"
                  ) if study=="msk" else dict(phases="has_all_phases",measured="has_path",matched="has_all_phases AND has_path")
    selection = ", ".join(f"({v}) AS {k}" for k,v in fields.items())
    patients = db.execute("SELECT p.ref,sex,age_band,stage,outcome,event_count,"+selection+sql+" ORDER BY p.ref",args).fetchall()
    counts = {k:sum(p[k] for p in patients) for k in fields}
    counts.update(patients=len(patients),course=sum(p["event_count"] for p in patients))
    view = body.get("view") or "patients"
    if view == "browse":
        view = "patients"
    if study=="ispy":
        images = db.execute("""SELECT ref,phase,modality,sequence,instances,series_key FROM oncology_series
            WHERE tenant_id=? ORDER BY ref,phase,series_key""", (tid,)).fetchall()
        counts.update(series=len(images),mr=sum(r["modality"]=="MR" for r in images),
                      seg=sum(r["modality"]=="SEG" for r in images))
    if view=="course":
        if term := body.get("query", "").strip().casefold():
            patients = [p for p in patients if term in p["ref"].casefold()]
        # Skip whole histories by indexed counts. Inflate only the patients on this page.
        page = page_of(range(sum(p["event_count"] for p in patients)),body)
        skip = (page["page"]-1)*page["size"]
        records, schema = [], schema_for(study)
        phases = {"T1": 1, "T2": 2, "T3": 3, "T4": 4, "POST": 5, "FOLLOW": 6}
        for p in patients:
            if len(records)>=page["size"]:
                break
            if skip>=p["event_count"]:
                skip -= p["event_count"]
                continue
            payload, = db.execute("SELECT payload FROM oncology_patients WHERE tenant_id=? AND ref=?", (tid,p["ref"])).fetchone()
            events = json.loads(zlib.decompress(payload))["events"]
            entries = [row(p["ref"],schema[k]["title"],ev[0]," · ".join(str(v) for v in ev[1:] if v not in ("",None)),
                           ref=p["ref"], item=f"{k}.{i}", fields=schema[k]["fields"], values=ev) for k,group in events.items() for i,ev in enumerate(group)]
            entries.sort(key=lambda r: r["cells"][2] if study == "msk" else phases.get(r["cells"][2], 7))
            records.extend(entries[skip:skip+page["size"]-len(records)])
            skip = 0
        page.update(columns=["患者代号","病程事件","相对日" if study=="msk" else "阶段","记录内容"],rows=records)
    elif study=="ispy" and view in ("series","mr","seg"):
        group = None
        if body.get("layout")=="preview":
            from app.imaging import study_groups
            def group(rows):
                return study_groups(db,tid,keys={r["series_key"] for r in rows})
        page = table([r for r in images if view=="series" or r["modality"]==view.upper()],body,
                     "患者代号 阶段 类型 序列 实例数",lambda ref,*values:row(ref,*values[:-1],ref=ref,
                     series=values[-1] if ctl.actor.role!="VIEWER" else None),group)
    else:
        if view not in fields and view!="patients":
            raise RequestError(400,"当前专题库没有此类明细")
        page = table([(p,) for p in patients if view=="patients" or p[view]],body,"患者代号 性别 年龄段 分期 结局 病程事件",
                     lambda p:row(*tuple(p)[:6],ref=p["ref"]))
        for r in page["rows"]:
            payload, = db.execute("SELECT payload FROM oncology_patients WHERE tenant_id=? AND ref=?", (tid,r["ref"])).fetchone()
            r["events"] = {k:len(v) for k,v in json.loads(zlib.decompress(payload))["events"].items() if v}
    if cohort=="ALL":
        for r in page["rows"]:
            r["cohort"], = db.execute("SELECT cohort FROM oncology_members WHERE tenant_id=? AND ref=? ORDER BY cohort LIMIT 1",
                                     (tid,r["ref"])).fetchone()
    return dict(study=study,cohorts=cohorts,cohort=cohort,counts=counts,view=view,table=page,groups=[],
                population={"ALL":total,**sizes})


def scoped_reviews(ctl, workflow):
    # 无归属的挂接、隔离单缺少授权依据。更正单须整单命中当前阶段的可见检验。
    reviews = dict(intakeReviews=0, associationReviews=0, pixelReviews=0)
    episodes = ctl.clinical_state()["episodes"]
    if workflow["intakeReviews"]:
        fields = json.loads(ctl.space["scope"])["fields"].get("labs", ())
        pending = defaultdict(list)
        for key,n,batch,lab,owner,field in ctl.conn.execute("""SELECT d.id,d.count,d.batch_id,
                json_extract(c.detail,'$.change.lab'),json_extract(c.detail,'$.change.owner'),json_extract(c.detail,'$.change.field')
                FROM intake_decisions d JOIN intake_lab_corrections c
                ON c.tenant_id=d.tenant_id AND c.decision_id=d.id
                WHERE d.tenant_id=? AND d.status='PENDING' AND d.kind='LAB_CORRECTION' AND json_valid(c.detail)""", (ctl.tid,)):
            if field in fields:
                pending[key,n].append((batch,lab,owner))
        if pending:
            wanted = {lab for rows in pending.values() for _,lab,_ in rows}
            visible = {(r["batchId"],r["measurementId"],fingerprint([ctl.tid,e["episodeId"],e["personId"]]))
                       for e in episodes if not e.get("identityPending")
                       for r in e["lisDetails"] if r["measurementId"] in wanted}
            reviews["intakeReviews"] = sum(len(rows)==n and visible.issuperset(rows) for (_,n),rows in pending.items())
    if workflow["pixelReviews"]:
        images = {s["imageOccurrenceId"] for e in episodes for s in e["pacsSeriesList"] if s.get("hasPixels")}
        reviews["pixelReviews"] = sum(key in images for key, in ctl.conn.execute(
            "SELECT pacs_id FROM pixel_jobs WHERE tenant_id=? AND status='PENDING'", (ctl.tid,)))
    workflow["reviewCount"] -= sum(workflow[k]-n for k,n in reviews.items())
    workflow.update(reviews)


def handle(ctl, body, principal=None):
    from app.stage_views import select
    body = dict(body)
    workspace = ctl
    ctl, data_scope = select(ctl,body,dashboard=True)
    source = {"modality","episodeId","seriesKey"}
    strings = {"view","cohort","batchId","since","query","layout","activeItem"} | source
    if set(body)-strings-{"size","page"} or any(
            not isinstance(body.get(k,""),str) or len(body.get(k,""))>128 for k in strings):
        raise RequestError(400,"看板参数无效")
    role = ctl.space["duty"] if ctl.space else ctl.actor.role
    limited = role in ("READ","RESEARCH")
    imaging = body.get("view")=="images"
    preview = body.get("layout")=="preview"
    if "activeItem" in body and not preview:
        raise RequestError(400,"请从当前明细打开图像")
    if (imaging or preview) and (limited or role=="VIEWER"):
        raise RequestError(403,"当前权限不含原片浏览")
    if "layout" in body and (not preview or ctl.sample or body.get("view") not in ("series","mr","seg","slides")):
        raise RequestError(400,"请在影像或切片明细中预览")
    if preview and body["view"] in ("mr","seg") and not ctl.oncology:
        raise RequestError(400,"当前库不支持此筛选")
    if (imaging and (body.get("batchId") or body.get("cohort"))) or (not imaging and
            ({"episodeId","seriesKey"}.intersection(body) or ("modality" in body and not preview))):
        raise RequestError(400,"影像浏览仅支持当前项目或科研库")
    if body.get("seriesKey") and not body.get("episodeId"):
        raise RequestError(400,"核对来源序列时须指定事件")
    if role=="VIEWER" and not ctl.published:
        raise RequestError(403,"当前科研库尚未发布或已撤回")
    batch = body.get("batchId","")
    if batch and (limited or role=="VIEWER"):
        raise RequestError(403,"当前岗位不能查看接入批次")
    if batch and not ctl.conn.execute("SELECT 1 FROM import_batches WHERE tenant_id=? AND batch_id=?",
                                     (ctl.tid,batch)).fetchone():
        raise RequestError(404,"本库未找到该接入批次")
    # Recheck membership and release on every poll. Reads must not invalidate their own revision.
    change, = ctl.conn.execute("""SELECT max(audit_id) FROM audit_chain WHERE tenant_id=? AND action_code NOT IN
        ('SEARCH','RECORD_OPEN','ONCOLOGY_SEARCH','ONCOLOGY_READ','ONCOLOGY_FRAME','DATASET_OPEN','DASHBOARD_READ','INTAKE_PATIENT_READ','REQUEST_DENIED')""",
        (ctl.tid,)).fetchone()
    revision = fingerprint([ctl.tid,ctl.actor.id,role,ctl.release["version"],ctl.release["status"],change,data_scope,
                            ctl.conn.execute("PRAGMA data_version").fetchone()[0],
                            {k:v for k,v in body.items() if k!="since"}])
    if body.get("since")==revision:
        return {"unchanged":True}
    if data_scope and not data_scope["available"]:
        result = dict(view="events",counts={},groups=[],table=dict(columns=[],**page_of([],{"size":20,**body})))
    elif imaging:
        from app.imaging import browse
        result = browse(ctl, body)
    else:
        result = {} if limited else longitudinal(ctl,body) if ctl.oncology else clinical(ctl,body,batch)
    versions = []
    if data_scope:
        result.update(dataScope=data_scope,sourceBatches=data_scope["sources"])
        if data_scope["stage"]!="intake":
            result["governanceId"] = data_scope["stageBatch"]
    elif not (limited or role=="VIEWER" or ctl.oncology or imaging):
        result["sourceBatches"] = [{"id":k,"name":n} for k,n in ctl.conn.execute(
            "SELECT batch_id,package_name FROM import_batches WHERE tenant_id=? AND (?='' OR batch_id=?) ORDER BY rowid DESC",
            (ctl.tid,batch,batch))]
        if ctl.space and not batch:
            result["governanceId"] = ctl.conn.execute(
                "SELECT governance_id FROM research_projects WHERE tenant_id=? AND project_id=?",
                (ctl.tid,ctl.space["project_id"])).fetchone()[0]
    if ctl.space and not batch and not imaging:
        if principal and not limited:
            from app.project_access import directory
            result["workflow"] = directory(ctl.conn, principal)[ctl.tid]
            if ctl.stage and role=="REVIEW" and restricted(ctl):
                scoped_reviews(ctl, result["workflow"])
        versions = [{k:d[k] for k in ("datasetId","name","versionTag","records","status","events","patients","unlinked")}
                    for d in datasets(workspace)]
    ctl.audit("DASHBOARD_READ",batch or ctl.tid,{"version":ctl.release["version"],"view":result.get("view","versions"),
              **({k:data_scope[k] for k in ("stage","stageBatch","stageVersion")} if data_scope else {})})
    return dict(revision=revision,version=ctl.release["version"],status=ctl.release["status"],limited=limited,
                versions=versions,**result)
