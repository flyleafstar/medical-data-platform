"""Clinical report browser. Read only the current workspace, never expand a frozen version."""
from collections import Counter, defaultdict
import json
import re

from app.batch_index import fingerprint
from app.batch_service import option, page_of
from app.clinical_labels import SPECIMENS, TITLES, image_name, lab_display
from app.dataset_service import published_episode
from app.extraction import SCHEMA, limits
from app.fusion_service import timeline_report
from app.governance import RequestError
from app.imaging import clinical_groups
from app.journey import independent, radiology
from app.lab_reports import provenance
from app.stay_cohort import in_window


def scope_for(ctl):
    if not (ctl.actor.editor or ctl.actor.reviewer) or ctl.oncology:
        return {}
    if ctl.space:
        from app.project_access import live
        if ctl.space["duty"] not in ("OWNER", "GOVERN", "REVIEW") or not live(ctl.space):
            return {}
        scope = limits(json.loads(ctl.space["scope"]))
        # 阶段数据在隐藏科室、日期列前已逐行裁剪。隐藏的列不能再拿来判定归属。
        return dict(scope, department="", start="", end="") if ctl.stage else scope
    return dict(fields=SCHEMA, department="", start="", end="")


def domains(scope, counts):
    fields = scope.get("fields", {})
    result = []
    if "labs" in fields:
        if counts.get("labs"):
            result.append("labs")
        if counts.get("sources") and not any(scope[k] for k in ("department","start","end")) and (
                set(fields["labs"]) & {"localCode","localItemName","unitStd","valueAsNumber","valueAsConcept"}):
            result.append("unlinked")
    if ("images" in fields and counts.get("series") or
            "deidCleanText" in fields.get("notes", ()) and counts.get("notes")):
        result.append("images")
    return result


def header(ctl, ep, fields, batch, key, date):
    linked = not independent(ctl, ep) and not ep.get("identityPending")
    banner = {k:ep.get(k) for k in ("deptName","patientGender","patientAgeBand") if not ctl.space and linked}
    return dict(banner, id=fingerprint([ctl.tid, ep["episodeId"], batch, key])[:20],
                person=ep["personId"] if linked and "personId" in fields else "",
                episode=ep["episodeId"] if "episodeId" in fields else "",
                independent=not linked, batch=batch, date=date, status=ep["crossModalQcStatus"])


def lab_sheets(ctl, ep, scope, proof):
    fields = scope["fields"].get("labs", ())
    groups = {}
    if not fields or not ep["lisDetails"]:
        return
    # Reuse the export whitelist for numeric/qualitative results. No unreviewed free text.
    safe = published_episode(ep, lab_fields=fields)["lisDetails"]
    for raw, row in zip(ep["lisDetails"], safe, strict=True):
        if not in_window(row["measureTimeShifted"], scope):
            continue
        item = row["measurementId"]
        evidence = proof.get(item, {})
        batch = raw["batchId"]
        key = batch, evidence.get("group", item)
        date = row["measureTimeShifted"] if "measureTimeShifted" in fields else ""
        if key not in groups:
            groups[key] = dict(header(ctl, ep, fields, batch, key[1], date),
                               kind=evidence.get("kind", "single"), labs=[])
            if not ctl.space:
                groups[key].update({k:evidence[k] for k in ("title","issuedClock","offsetDays") if k in evidence})
        lab = lab_display({k: row[k] for k in fields if k in row}, evidence.get("publicLabel"))
        if "valueAsConcept" in fields and row.get("resultTextWithheld"):
            lab["withheld"] = True
        if "specimen" in fields and evidence.get("specimen"):
            lab["specimen"] = SPECIMENS.get(evidence["specimen"], evidence["specimen"])
        if "abnormalFlag" in fields and evidence.get("flagSource"):
            lab["flagSource"] = evidence["flagSource"]
        if date and evidence.get("clock"):
            lab["clock"] = evidence["clock"]
        if "loincCode" in fields and row.get("mappingRevision"):
            lab["revision"] = row["mappingRevision"]
            lab["edition"] = row.get("standardEdition") or row.get("standardVersion")
        if {"rangeLow","rangeHigh"} <= set(fields) and re.fullmatch(
                r"(?:<=?|>=?|≤|≥)\s*[+\-]?\d+(?:\.\d+)?|阴性|未检出|NEGATIVE", raw.get("refRange") or ""):
            lab["reference"] = raw["refRange"]
        if evidence:
            lab.update(line=evidence["line"], source=evidence["source"])
        groups[key]["labs"].append(dict(lab, item=item))
    for sheet in groups.values():
        labs = sheet["labs"]
        sheet["clock"] = labs[0].get("clock","")
        sheet["title"] = sheet.get("title") or "、".join(dict.fromkeys(
            r.get("displayName") or r.get("localItemName") or r.get("localCode") or
            r.get("loincCode") or "检验项目" for r in labs[:3]))
        sheet["abnormal"] = sum(r.get("abnormalFlag") in ("HIGH","LOW","ABNORMAL","H","L","CRITICAL_PANIC") for r in labs)
        yield sheet


def study_note(ep, scope):
    if ep.get("alignmentMethod") != "STUDY_TIMELINE" or "deidCleanText" not in scope["fields"].get("notes", ()):
        return None
    visible = [s for s in ep["pacsSeriesList"] if in_window(s["studyDateShifted"], scope)]
    note = timeline_report(ep["batchId"], ep["alignmentMethod"], visible, ep["emrNotes"])
    if note and note.get("deidCleanText") and in_window(note["docDateShifted"], scope):
        return note


def image_access(ep, item, scope):
    if (not scope or not scope["fields"].get("images") or not in_window(item["studyDateShifted"], scope)
            or scope["department"] and scope["department"] != ep.get("deptName")):
        return {}
    text = "deidCleanText" in scope["fields"].get("notes", ())
    paired = text and bool(item.get("findings") or item.get("impression") or study_note(ep, scope))
    return dict(imageSheetAvailable=True, reportAvailable=paired)


def image_sheets(ctl, ep, scope):
    fields = scope["fields"]
    images, notes = fields.get("images", ()), fields.get("notes", ())
    text = "deidCleanText" in notes
    groups = defaultdict(list)
    for s in ep["pacsSeriesList"]:
        if images and in_window(s["studyDateShifted"], scope):
            groups[s["batchId"], s["studyInstanceUid"] or s["imageOccurrenceId"],
                   s["studyDateShifted"], bool(s.get("hasPixels"))].append(s)
    attached = set()
    for (batch, uid, day, stored), series in groups.items():
        date = day if "studyDateShifted" in images else ""
        entry = header(ctl, ep, images, batch, [uid,day,stored], date)
        names = [tuple(s[k] for k in ("modalityCode","bodyPartStdName") if k in images and s[k]) for s in series]
        title = " / ".join(dict.fromkeys(" · ".join(map(image_name, pair)) for pair in names)) or "影像检查"
        entry["aliases"] = [" · ".join(pair) for pair in names]
        parts = defaultdict(list)
        for i,s in enumerate(series, 1):
            if text and (s.get("findings") or s.get("impression")):
                parts[s["findings"],s["impression"]].append(i)
        sections = [dict(findings=f, impression=p, sequences=seq if len(seq)<len(series) else [])
                    for (f,p),seq in parts.items()]
        if len(groups) == 1 and (note := study_note(ep, scope)):
            sections.append(dict(findings=note["deidCleanText"], doc=note["noteChunkId"]))
            attached.add(note["noteChunkId"])
        exam, = clinical_groups(ctl, ((ep,s) for s in series))
        exam.update(person=entry["person"],episode=entry["episode"],date=date)
        for s,raw in zip(exam["series"], series, strict=True):
            if ctl.sample or not {"modalityCode","instanceSliceCount","episodeId"} <= set(images):
                s["available"] = False
            if ctl.space:
                s["sequence"] = image_name(raw["bodyPartStdName"]) if "bodyPartStdName" in images else ""
                if "modalityCode" not in images:
                    s.pop("modality")
                    s.pop("modalityLabel")
                if "instanceSliceCount" not in images:
                    s.pop("frames")
                if "pixelCopyId" not in images:
                    s.pop("copy")
        yield dict(entry, kind="findings" if any(s.get("doc") for s in sections) else
                   "report" if sections else "index", title=title, sections=sections, exam=exam)
    for n in ep["emrNotes"]:
        if (not text or n["noteChunkId"] in attached or not radiology(n) or not in_window(n["docDateShifted"], scope)):
            continue
        entry = header(ctl, ep, notes, n["batchId"],n["noteChunkId"],
                       n["docDateShifted"] if "anchorEventDate" in notes else "")
        yield dict(entry, kind="document", title="影像报告文书",
                   sections=[dict(narrative=n["deidCleanText"], doc=n["noteChunkId"])])


def index(ctl, domain, scope):
    view = ctl.view
    proof = provenance(ctl) if domain=="labs" else None
    key = "sheets", domain
    if key in view and view[key][0] is proof and view[key][1] == scope:
        return view[key][2]
    from app.stage_fields import visit_in_scope
    result = []
    for ep in ctl.clinical_state()["episodes"]:
        if not visit_in_scope(ep,scope):
            continue
        sheets = lab_sheets(ctl,ep,scope,proof) if domain=="labs" else image_sheets(ctl,ep,scope)
        for sheet in sheets:
            labs = sheet.get("labs",())
            series = sheet.get("exam",{}).get("series",())
            sections = sheet.get("sections",())
            items = [r["item"] for r in labs] + [s["seriesKey"] for s in series] + [
                s["doc"] for s in sections if s.get("doc")]
            sheet.update(count=len(labs) or len(series), pixels=any(s["available"] for s in series))
            words = sheet.pop("aliases", [])
            if labs and sheet["title"] in TITLES:
                words.append(sheet["title"])
                sheet["title"] = TITLES[sheet["title"]]
            summary = {k:v for k,v in sheet.items() if k not in ("labs","exam","sections")}
            words.extend(sheet[k] for k in ("date","title","person","episode"))
            words.extend(str(r[k]) for r in labs for k in ("localCode","localItemName","displayName","displayValue",
                         "loincCode","unitStd","valueAsConcept","valueAsNumber") if r.get(k) not in (None, ""))
            words.extend(v for s in sections for k,v in s.items() if k in ("findings","impression","narrative") and v)
            result.append((summary,sheet,items," ".join(words).casefold()))
    result.sort(key=lambda x:(x[0]["date"],x[0].get("clock","")), reverse=True)
    view[key] = proof, scope, result
    return result


def first_series(sheet, item, term):
    series = sheet["exam"]["series"]
    if any(s["seriesKey"] == item for s in series):
        return item
    sections = sheet["sections"]
    if sections:
        hit = next((s for s in sections if term and any(term in (s.get(k) or "").casefold()
                    for k in ("findings","impression"))), sections[0])
        if hit.get("sequences"):
            return series[hit["sequences"][0]-1]["seriesKey"]
    return next((s["seriesKey"] for s in series if s["available"]), series[0]["seriesKey"])


def read(ctl, body, domain, scope):
    term = body.get("query","").strip().casefold()
    wanted = option(body, "filter", ("","abnormal","specimen","report","single") if domain=="labs" else
                    ("","linked","text","index","document","report","findings"))
    rows = [r for r in index(ctl,domain,scope) if (not term or term in r[3] or term == r[0]["id"]) and
            (not body.get("batchId") or r[0]["batch"]==body["batchId"]) and
            (not body.get("episodeId") or r[0]["episode"]==body["episodeId"]) and
            (not body.get("personId") or r[0]["person"]==body["personId"])]
    counts = Counter(r[0]["kind"] for r in rows)
    counts["abnormal"] = sum(bool(r[0].get("abnormal")) for r in rows)
    counts["text"] = len(rows)-counts["index"] if domain=="images" else 0
    counts["linked"] = sum(r[0]["pixels"] and r[0]["kind"]!="index" for r in rows)
    counts["all"] = len(rows)
    if wanted:
        def match(r):
            s = r[0]
            if wanted=="abnormal":
                return bool(s["abnormal"])
            if wanted in ("linked","text"):
                return s["kind"]!="index" and (wanted=="text" or s["pixels"])
            return s["kind"]==wanted
        rows = [r for r in rows if match(r)]
    focus = None
    if "item" in body or "id" in body:
        hits = [r for r in rows if ("item" not in body or body["item"] in r[2])
                and ("id" not in body or body["id"]==r[0]["id"])]
        if len(hits)!=1:
            raise RequestError(404, "该记录不在当前报告范围内，请返回列表重新选择")
        focus = hits[0]
    page = page_of(rows, body, focus=focus)
    selected = focus[1] if focus else page["rows"][0][1] if page["rows"] else None
    if selected and selected.get("exam") and selected["pixels"]:
        selected = dict(selected, initialSeries=first_series(selected, body.get("item"), term))
    return dict(page, rows=[r[0] for r in page["rows"]], counts=counts,
                records=sum(r[0]["count"] for r in rows), selected=selected)


def handle(ctl, body):
    from app.stage_views import select
    body = dict(body)
    ctl, stage = select(ctl,body)
    scope = scope_for(ctl)
    if not scope:
        raise RequestError(403,"当前岗位不能浏览项目报告")
    domain = option(body,"domain",("labs","images","unlinked"))
    keys = {"domain","query","batchId"}
    if domain!="unlinked":
        keys.update(("filter","episodeId","personId","item","id"))
    if set(body)-keys-{"page","size","version"} or any(not isinstance(body[k],str) or len(body[k])>160
            or not body[k].strip() and k not in ("query","filter") for k in keys&body.keys()):
        raise RequestError(400,"报告检索条件无效")
    if type(body.get("version")) is not int or body["version"] != ctl.release["version"]:
        raise RequestError(409,"数据已更新，请刷新后查看报告")
    if "batchId" in body and not ctl.conn.execute(
            "SELECT 1 FROM import_batches WHERE tenant_id=? AND batch_id=?", (ctl.tid,body["batchId"])).fetchone():
        raise RequestError(404,"当前项目没有这个接入批次")
    if domain=="unlinked":
        if stage and (stage["stage"]!="intake" or stage["stageVersion"]):
            raise RequestError(409,"请在当前接入批次核对未关联原表记录")
        from app.unlinked_labs import listing
        data = listing(ctl, body)
    else:
        if domain not in domains(scope,{"labs":1,"series":1,"notes":1}):
            raise RequestError(403,"项目尚未获批此类报告的查看范围")
        data = read(ctl,body,domain,scope)
    if ctl.space:
        fields = scope["fields"]
        data["columns"] = fields.get("labs" if domain!="images" else "images", [])
        if domain=="images":
            data["textAllowed"] = "deidCleanText" in fields.get("notes", ())
    target = (data.get("selected") or {}).get("id")
    ctl.audit("RECORD_OPEN" if target else "SEARCH", target or ctl.tid,
              dict(view=domain+"Reports", rows=data["total"],version=body["version"]))
    return data
