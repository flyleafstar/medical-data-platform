"""项目三阶段共用的只读字段投影。调用方先核对项目、版本和来源批次。"""
import datetime as dt
import json
import re
from collections import Counter

from app import service_timeline
from app.dataset_service import published_episode
from app.extraction import DETAIL, SCHEMA
from app.lab_conditions import FIELDS as CONDITIONS
from app.stay_cohort import in_window
from app.variable_sources import GRANTS

DOMAINS = {"labs": ("LIS", "measureTimeShifted"), "notes": ("EMR", "docDateShifted"),
           "images": ("PACS", "studyDateShifted"), "slides": ("PATHOLOGY", "anchorEventDate")}
NUMERIC = {"valueAsNumber", "valueAsConcept", "rangeLow", "rangeHigh", "instanceSliceCount",
           "pixelDeidVerified", "widthPx", "heightPx", "pageNumber", "pageCount"}
LOCAL = {"primaryIcd10Code": "localDiagCode", "primaryIcd10Name": "localDiagName",
         "primaryProcIcd9": "localProcCode", "primaryProcName": "localProcName"}


def _day(value):
    try:
        return dt.date.fromisoformat((value or "")[:10]).isoformat()
    except (ValueError, TypeError):
        return ""


def visit_in_scope(ep, scope):
    return ((not scope.get("department") or ep.get("deptName") == scope["department"])
            and in_window(_day(ep.get("anchorEventDate")), scope))


def _fields(row, domain, allowed):
    result = {}
    for key in SCHEMA[domain]:
        if key in ("episodeId", "personId") or key == "anchorEventDate" and domain != "visits":
            continue
        default = None if key in NUMERIC else ""
        value = row.get(key) if key in allowed else None
        if key in ("anchorEventDate", "measureTimeShifted", "studyDateShifted"):
            value = _day(value)
        result[key] = value if isinstance(value, (str, int, float)) else default
    return result


def _current(ep):
    return "rawSyxh" in ep or "_independent" not in ep or "_hasVisit" not in ep


def _source(ctl, labs, include_name):
    ids = [r["measurementId"] for r in labs if "_sourceLoinc" not in r]
    if not ids:
        return {}
    return {(batch, ident): (code, name) for batch, ident, code, name in ctl.conn.execute(
        """SELECT batch_id,lab_id,loinc_code,CASE WHEN ? THEN loinc_std_name ELSE '' END FROM raw_labs
           WHERE tenant_id=? AND lab_id IN (SELECT value FROM json_each(?))""",
        (include_name, ctl.tid, json.dumps(ids)))}


def project_labs(rows, allowed, source, stage, service):
    safe = published_episode(dict(lisDetails=rows, emrNotes=[], pacsSeriesList=[]), lab_fields=allowed)["lisDetails"]
    for raw, public in zip(rows, safe, strict=True):
        lab = _fields(public, "labs", allowed)
        lab.update(measurementId=raw["measurementId"], batchId=raw.get("batchId", ""))
        if type(raw.get("line")) is int:
            lab["line"] = raw["line"]
        if public.get("resultTextWithheld"):
            lab["resultTextWithheld"] = True
        if "loincCode" in allowed:
            code, name = source.get((lab["batchId"], lab["measurementId"]), (None, ""))
            lab["_sourceLoinc"] = raw.get("_sourceLoinc", code)
            if stage == "intake":
                lab["loincCode"] = lab["_sourceLoinc"] or ""
                if "loincStdName" in allowed and "_sourceLoinc" not in raw:
                    lab["loincStdName"] = name
            elif raw.get("mappingRevision"):
                for key in ("mappingRevision", "standardVersion", "standardEdition"):
                    if key in raw:
                        lab[key] = raw[key]
        elif stage == "intake" and raw.get("mappingRevision"):
            lab["loincStdName"] = ""
        if "localItemName" not in allowed and lab["loincStdName"] == raw.get("localItemName"):
            lab["loincStdName"] = ""
        # 趋势按 labSource 分组。条件未全授权时只用本行匿名号隔离，避免隐藏条件被合并或反推。
        if {"valueAsNumber", "unitStd", "measureTimeShifted"} <= allowed:
            if not allowed.issuperset(CONDITIONS):
                lab["labSource"] = lab["measurementId"]
            elif re.fullmatch(r"(?:来源|增量)·[0-9a-f]{12}", raw.get("labSource") or ""):
                lab["labSource"] = raw["labSource"]
        if service and type(raw.get("sampleSeconds")) is int and "measureTimeShifted" in allowed:
            lab["sampleSeconds"] = raw["sampleSeconds"]
        if stage == "detail":
            lab.pop("_sourceLoinc", None)
            if service:
                lab.update({k:raw[k] for k in ("service", "serviceStatus") if k in raw})
        yield lab


def _course(ep, grants, labs, scope, has_visit):
    course = ep["course"]
    truncated = bool(course.get("truncated"))
    duration = course.get("duration")
    if truncated:
        duration = max((s["end"] for s in course.get("segments", ())), default=None)
    cutoff = None
    if scope["end"]:
        days = (dt.date.fromisoformat(scope["end"]) - dt.date.fromisoformat(ep["anchorEventDate"][:10])).days
        # 截止日次日零点不含。旧投影缺入院时刻时，仅使用已裁剪的末段或可证明的最短窗口。
        midnight = ep.get("_courseMidnight")
        exact = type(midnight) is int and 1 <= midnight <= 86400
        cutoff = days * 86400 + (midnight if exact else 1)
        if truncated and duration is not None and days * 86400 < duration <= (days + 1) * 86400:
            cutoff = min(cutoff, duration) if exact else duration
            duration = cutoff
        elif duration is not None and duration >= cutoff:
            truncated, duration = True, cutoff if exact else None
    events = []
    for row in course.get("events", ()):
        if row.get("kind") not in grants:
            continue
        at = row.get("seconds")
        if (scope["start"] or cutoff) and (type(at) is not int or at < 0 or cutoff and at >= cutoff):
            continue
        event = {k: row[k] for k in ("kind", "code", "value", "batch")
                 if k in row and isinstance(row[k], (str, int, type(None)))}
        event["seconds"] = at if type(at) is int else None
        if type(row.get("line")) is int:
            event["line"] = row["line"]
        event["table"] = "增量" if row.get("table") == "增量" else "events"
        events.append(event)
    result = dict(grants=grants, events=events)
    # 独立事件可借用同一就诊的核验时钟，不能因此展示未选 HIS 的出院边界。
    if has_visit:
        if truncated:
            result["truncated"] = True
        elif type(duration) is int:
            result["duration"] = duration
    if "service" in grants:
        # 缺批或缺时刻回执时仍可展示已选事件，但不能从零散起点补出在科区间。
        segments = service_timeline.timeline(events, duration) if course.get("segments") else []
        counts = dict.fromkeys(("matched", "outside", "unknown", "conflict"), 0)
        totals = Counter()
        for lab in labs:
            state, event = service_timeline.assign(events, duration, lab.get("sampleSeconds"))
            if event and not segments:
                state, event = "unknown", None
            lab["serviceStatus"] = state
            counts[state] += 1
            if event:
                lab["service"] = event["code"]
                totals[event["seconds"]] += 1
        result.update(counts=counts, segments=[
            dict(code=s["code"], start=s["start"], end=s["end"], count=totals[s["start"]])
            for s in segments] if has_visit else [])
    return result


def project(ctl, episodes, scope, stage, *, deferred=False):
    """只消费已按批次、授权时间裁剪的病程，绝不从当前全库补查历史事件。"""
    if stage not in ("intake", "govern", "fusion"):
        raise ValueError("未知数据阶段")
    fields = scope.get("fields", {})
    if not fields:
        return []
    selected = []
    for ep in episodes:
        if scope.get("department") and scope["department"] != ep.get("deptName"):
            continue
        independent = ep.get("visitTypeStd") == "独立资料" or ep.get("_independent", False)
        if "_independent" not in ep:
            independent = independent or ep["episodeId"] in ctl.unlinked_events
        if stage == "fusion" and (independent or ep.get("identityPending")
                                  or ep.get("crossModalQcStatus") == "CONFLICT_BLOCKED"):
            continue
        in_stay = not independent and in_window(_day(ep.get("anchorEventDate")), scope)
        own = ep.get("_hasVisit", "HIS" in ep.get("modalitiesBitmap", ()))
        has_visit = bool(in_stay and own and fields.get("visits"))
        rows = {}
        for domain, (_, date) in DOMAINS.items():
            key, _ = DETAIL[domain]
            rows[domain] = []
            if fields.get(domain):
                rows[domain] = [r for r in ep.get(key, ()) if in_window(
                    _day(ep.get(date) if domain == "slides" else r.get(date)), scope)]
        has_course = stage == "fusion" and in_stay and ep.get("course", {}).get("events")
        if has_visit or has_course or any(rows.values()) or deferred and fields.get("labs") and ep.get("lisMetricCount"):
            selected.append((ep, independent, in_stay, has_visit, rows))

    allowed = set(fields.get("labs", ()))
    source = {}
    if "loincCode" in allowed:
        # 既往投影即使缺证，也不能用今天同号的检验刷新。
        current = (r for ep, *_, rows in selected if _current(ep) for r in rows["labs"])
        source = _source(ctl, current, stage == "intake" and "loincStdName" in allowed)
    output = []
    for ep, independent, in_stay, has_visit, rows in selected:
        grants = []
        if stage == "fusion" and in_stay and ep.get("course"):
            grants = [k for k in GRANTS if k in scope.get("variables", ())]
        visit = fields.get("visits", ()) if has_visit else ()
        item = _fields(ep, "visits", visit)
        if stage == "intake" and _current(ep):
            for key, local in LOCAL.items():
                if key in visit:
                    item[key] = ep.get(local) or ""
        qc = ep.get("crossModalQcStatus")
        batch = ep.get("batchId", "")
        if not has_visit and not any(r.get("batchId") == batch for group in rows.values() for r in group):
            batch = ""
        item.update(episodeId=ep["episodeId"], personId=ep["personId"], batchId=batch,
                    visitOccurrenceId=ep.get("visitOccurrenceId", "") if has_visit else "",
                    _hasVisit=has_visit, _independent=independent, identityPending=bool(ep.get("identityPending")),
                    visitTypeStd="独立资料" if independent else "", episodeCategory="独立资料" if independent else "就诊",
                    crossModalQcStatus=qc if stage != "intake" and qc in ("PASS", "CONFLICT_BLOCKED") else "",
                    modalitiesBitmap=["HIS"] if has_visit else [])
        item["lisDetails"] = list(project_labs(rows["labs"], allowed, source, stage, "service" in grants))
        for domain in ("notes", "images", "slides"):
            key, ident = DETAIL[domain]
            item[key] = []
            for raw in rows[domain]:
                row = _fields(raw, domain, fields[domain])
                row.update({ident: raw[ident]}, batchId=raw.get("batchId", ""))
                if domain == "notes":
                    row.update(docDateShifted=_day(raw.get("docDateShifted")) if "anchorEventDate" in fields[domain] else "",
                               ocrRevision=None)
                elif domain == "images":
                    row.update(studyInstanceUid="", stdProtocolName="", sliceThicknessMm=None)
                elif "anchorEventDate" in fields[domain]:
                    item["anchorEventDate"] = _day(ep.get("anchorEventDate"))
                item[key].append(row)
        item["modalitiesBitmap"].extend(mod for domain, (mod, _) in DOMAINS.items() if item[DETAIL[domain][0]])
        item.update(lisMetricCount=len(item["lisDetails"]), emrDocumentCount=len(item["emrNotes"]),
                    pathologySlideCount=len(item["sourceImages"]))
        if deferred and allowed and ep.get("lisMetricCount"):
            item["lisMetricCount"] = ep["lisMetricCount"]
            item["modalitiesBitmap"].append("LIS")
        if grants:
            item["course"] = _course(ep, grants, item["lisDetails"], scope, has_visit)
        if not item["modalitiesBitmap"]:
            if not item.get("course", {}).get("events"):
                continue
            item["modalitiesBitmap"].append("EVENT")
        output.append(item)
    return output
