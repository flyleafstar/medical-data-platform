"""把当前列表已经授权、筛选过的明细组织为检查、序列和帧。"""
from collections import Counter
import json
import zlib

from app.batch_index import fingerprint
from app.batch_service import page_of
from app.clinical_labels import image_name
from app.fusion_service import compute_tenant_multimodal_state
from app.governance import RequestError
from app.oncology_service import imaging_series


def directory(conn, spaces):
    for w in spaces:
        if w.get("sourceUnavailable") or w.get("isSample") or w.get("oncologyStudy") == "msk":
            continue
        if w.get("projectId") and (not w["available"] or w["projectDuty"] not in ("OWNER", "GOVERN", "REVIEW")):
            continue
        arg = (w["tenantId"],)
        if w.get("projectId"):
            scope = json.loads(conn.execute("SELECT scope FROM project_spaces WHERE tenant_id=?", arg).fetchone()[0])
            if any(scope.get(k) for k in ("department","start","end")):
                continue
            fields = scope["fields"]
            if not ("images" in fields or "slides" in fields or "study" in fields):
                continue
        if w.get("oncologyStudy") == "ispy":
            series, stored = conn.execute("""SELECT count(*),count(nullif(checksum,''))
                FROM oncology_series WHERE tenant_id=?""", arg).fetchone()
            slides = 0
        else:
            series, stored = conn.execute("""SELECT count(*),count(nullif(storage_rel_path,''))
                FROM raw_pacs_series WHERE tenant_id=?""", arg).fetchone()
            slides, = conn.execute("""SELECT count(*) FROM pathology_slides
                WHERE tenant_id=? AND storage_rel_path!=''""", arg).fetchone()
        if w.get("projectId"):
            if "images" not in fields and "study" not in fields:
                series = stored = 0
            if "slides" not in fields:
                slides = 0
        if series or slides:
            w["imaging"] = dict(series=series, stored=stored, slides=slides)


def sources(episodes):
    return {(e["episodeId"], e["personId"], s["imageOccurrenceId"]): s
            for e in episodes for s in e["pacsSeriesList"]}


def source_for(index, e, s):
    """A frozen row can point to the same live series. Never add another row or expose its raw fields."""
    if index is None:
        return s
    current = index.get((e["episodeId"], e["personId"], s["imageOccurrenceId"]))
    if current and all(current[k] == s[k] for k in ("modalityCode", "instanceSliceCount", "studyDateShifted")):
        return current
    return {}


def clinical_groups(ctl, pairs, index=None):
    groups = {}
    batches = None
    for e, s in pairs:
        eid = e["episodeId"]
        linked = e["visitTypeStd"] != "独立资料" and eid not in ctl.unlinked_events and not e.get("identityPending")
        info = dict(person=e["personId"] if linked else "独立资料", episode=eid,
                    journey=linked, split=e.get("split"), series=[])
        if "slideId" in s:
            if index is None and not ctl.space and ctl.actor.role != "VIEWER":
                if batches is None:
                    batches = {(episode, slide): batch for episode, slide, batch in ctl.conn.execute(
                        "SELECT episode_id,slide_id,batch_id FROM pathology_slides WHERE tenant_id=?", (ctl.tid,))}
                info["slideBatch"] = batches.get((eid, s["slideId"]))
            groups[("slide",eid,s["slideId"])] = dict(info, date=e["anchorEventDate"], image=s)
            continue
        src = source_for(index,e,s)
        key = (eid, src.get("studyInstanceUid") or s["imageOccurrenceId"])
        exam = groups.setdefault(key, dict(info, date=s["studyDateShifted"]))
        exam["series"].append(dict(seriesKey=s["imageOccurrenceId"], modality=s["modalityCode"],
            modalityLabel=image_name(s["modalityCode"]), sequence=image_name(s["stdProtocolName"] or s["bodyPartStdName"]),
            frames=s["instanceSliceCount"],
            available=bool(src.get("hasPixels")), copy=bool(s.get("pixelCopyId"))))
    return identified(ctl.tid,groups)


def study_groups(conn, tid, refs=None, keys=None):
    groups = {}
    for s in imaging_series(conn, tid):
        ref = s.pop("ref")
        if (refs is not None and ref not in refs) or (keys is not None and s['seriesKey'] not in keys):
            continue
        e = groups.setdefault((ref,s["exam"]), dict(person=ref, date=s["phase"], series=[]))
        e["series"].append(s)
    # 同一读取连接可能指向历史快照，长径仅归到已确认的患者和试验阶段。
    refs = sorted({ref for ref, _ in groups})
    for ref, payload in conn.execute("""SELECT ref,payload FROM oncology_patients
            WHERE tenant_id=? AND ref IN (SELECT value FROM json_each(?))""", (tid, json.dumps(refs))):
        events = json.loads(zlib.decompress(payload))["events"]
        exams = events.get("mr", ())
        phases = Counter(r[0] for r in exams)
        for phase, exam, *_ in exams:
            entry = groups.get((ref, exam))
            if entry and phase in ("T1", "T2", "T3", "T4") and all(s["phase"] == phase for s in entry["series"]):
                entry["stage"] = dict(exams=phases[phase],
                                      values=[v for p, v in events.get("diameter", ()) if p == phase and v is not None])
    return identified(tid,groups)


def identified(tid, groups):
    return [dict(info, id=fingerprint([tid,*key])[:16]) for key,info in groups.items()]


def gallery(rows, body):
    kind = body.get("modality","")
    if not isinstance(kind,str) or len(kind)>32:
        raise RequestError(400,"影像类型无效")
    term = body.get("query","").strip().casefold()
    if term:
        rows = [e for e in rows if term in " ".join([e["person"], e["date"] or "", e["id"], e.get("episode",""),
                e.get("image",{}).get("slideId",""), *(s["modality"]+" "+(s["sequence"] or "") for s in e["series"])]).casefold()]
    exams = [e for e in rows if e["series"]]
    slides = [e for e in rows if "image" in e]
    scans = [s for e in exams for s in e["series"]]
    multiple = [e for e in exams if len(e["series"])>1]
    if kind=="slides":
        selected = slides
    elif kind=="multi":
        selected = sorted(multiple, key=lambda e: (-len(e["series"]), sum(s["modality"]=="SEG" for s in e["series"])))
    elif kind:
        selected = [e for e in exams if any(s["modality"]==kind for s in e["series"])]
    else:
        selected = exams
    focus = None
    if item := body.get("activeItem"):
        focus = next((e for e in selected if e.get("image",{}).get("slideId")==item or
                      any(s["seriesKey"]==item for s in e["series"])), None)
        if not focus:
            raise RequestError(404,"当前范围没有这项图像，请返回明细重新选择")
    return dict(table=page_of(selected,body,focus=focus), modalities=Counter(s["modality"] for s in scans),
                counts=dict(exams=len(exams),series=len(scans),multi=len(multiple),slides=len(slides),
                            stored=sum(bool(s["available"]) for s in scans)))


def browse(ctl, body):
    """Compatibility for earlier workspace clients. Versioned views use their own scoped queries."""
    if ctl.sample:
        raise RequestError(400,"示例库不提供真实原片")
    if ctl.oncology:
        rows = study_groups(ctl.conn,ctl.tid)
    else:
        episodes = ctl.clinical_state()["episodes"]
        rows = clinical_groups(ctl, ((e,s) for e in episodes for key in ("pacsSeriesList","sourceImages")
                                     for s in e.get(key,())))
    if body.get("episodeId"):
        key = body.get("seriesKey")
        rows = [e for e in rows if e.get("episode")==body["episodeId"] and e["series"]
                and (not key or any(s["seriesKey"]==key for s in e["series"]))]
    return dict(view="images",**gallery(rows,body))
