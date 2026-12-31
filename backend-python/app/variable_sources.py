"""Join a reviewed stay to the authenticated source rows used by a research table."""
import csv
import datetime as dt
import hashlib
from collections import Counter, defaultdict

from app import lab_timing as clock, service_timeline, stay_cohort
from app.batch_index import fingerprint
from app.care_events import validate_events
from app.governance import RequestError

GRANTS = ("treatment", "diagnosis", "followup", "service")


def event(table, r):
    if table == "增量":
        if r["domain"] == "EVENT" and r.get("operation", "UPSERT") == "UPSERT":
            return (r["visit_key"], r["patient_key"], r["event_kind"], r["event_code"],
                    r["event_value"], clock.instant(r["event_time"]))
        return
    if table == "events":
        return r["visit_id"], r["patient_id"], r["kind"], r["code"], r["value"], clock.instant(r["event_time"])
    visit = "MIMIC_H_" + r["hadm_id"].strip()
    patient = "MIMIC_P_" + r["subject_id"].strip()
    if table == "emar" and r["event_txt"] == "Administered":
        return visit, patient, "treatment", r["medication"].strip(), "Administered", clock.instant(r["charttime"])
    if table == "diagnoses_icd" and r["seq_num"] == "1" and r["icd_version"] in ("9", "10"):
        return visit, patient, "diagnosis", r["icd_code"].strip(), "ICD"+r["icd_version"], None


def care_sources(ctl, sources, grants, allowed=None):
    """所选批次决定可见事件。核实在科区间还须覆盖本次就诊的全部有效转科起点。"""
    care, transfers = set(), set()
    for key, batch, kind, ident in ctl.conn.execute("""
            SELECT c.syxh,c.batch_id,c.kind,c.id FROM raw_care_events c JOIN raw_visits v
            ON v.tenant_id=c.tenant_id AND v.syxh=c.syxh AND v.id_card=c.pat_id_card
            WHERE c.tenant_id=?""", (ctl.tid,)):
        if kind not in grants or allowed is not None and key not in allowed:
            continue
        if batch in sources:
            care.add(key)
        if kind == "service":
            transfers.add((key, batch, ident))
    return care, transfers


def events(files, grants, eligible, times, scope, *, pending=None):
    result = defaultdict(list)
    for batch, table, meta, data in files:
        if table not in ("diagnoses_icd", "emar", "events", "增量"):
            continue
        for i, row in enumerate(clock.rows(table, meta, data)):
            values = event(table, row)
            if not values:
                continue
            key, patient, kind, code, value, at = values
            ep = eligible.get(key)
            if (kind not in grants or not code or not ep or key not in times or times[key][0] != patient):
                continue
            _, start, duration = times[key]
            if table == "增量":
                # 增量的住院与明细可以分批，原件位置使用来源变更序号。
                if at is None or (kind == "diagnosis" and at != start + dt.timedelta(seconds=duration)):
                    continue
                i = row["seq"]
            elif ep["batchId"] != batch:
                continue
            seconds = duration if kind=="diagnosis" else int((at-start).total_seconds()) if at else None
            if seconds is None:
                if scope["start"] or scope["end"]:
                    continue
            else:
                if (kind=="followup" and seconds<=duration) or (kind!="followup" and not 0<=seconds<=duration):
                    continue
                # 仅核销已由原件回执、当前落地行、患者和住院时刻共同证实的起点。
                if table == "增量" and kind == "service" and value == "START" and pending:
                    pending.discard((key, batch, row.get("record_key")))
                shifted = dt.date.fromisoformat(ep["anchorEventDate"]) + ((start+dt.timedelta(seconds=seconds)).date()-start.date())
                if not stay_cohort.in_window(shifted.isoformat(), scope):
                    continue
            result[key].append(dict(kind=kind, code=code, value=value, seconds=seconds,
                                    **clock.location(batch, table, meta, i)))
    return result


def records(ctl, sources, scope, episodes, grants, codes=(), *, partial=None):
    extra = {"events"} if grants else set()
    if "treatment" in grants:
        extra.add("emar")
    if "diagnosis" in grants:
        extra.add("diagnoses_icd")
    try:
        files = list(clock.originals(ctl, sources, extra))
        addresses = {}
        times = clock.stay_times(ctl, files, addresses)
        allowed = {ep["rawSyxh"]: ep for ep in episodes}
        # The reader is scoped to one user and project. Re-read and hash the authenticated files on every request.
        basis = [(b,t,m,hashlib.sha256(data).hexdigest()) for b,t,m,data in files]
        view = ctl.view
        pending = set()
        if "service" in grants:
            _, pending = care_sources(ctl, sources, grants, allowed)
        event_key = fingerprint([basis,scope,sorted(allowed),sorted(grants),sorted(pending)])
        if view.get("eventKey") != event_key:
            observed = events(files, grants, allowed, times, scope, pending=pending)
            view.update(eventKey=event_key, tableEvents=observed, incompleteVisits={k for k,_,_ in pending})
        observed = view["tableEvents"]
        if partial is not None:
            partial.update(view["incompleteVisits"])
        elif view["incompleteVisits"]:
            # 病程可以展示孤立的获准起点，科研筛选与取值不可拿它们推算在科区间。
            observed = observed.copy()
            for key in view["incompleteVisits"]:
                observed[key] = [e for e in observed.get(key, ()) if e["kind"] != "service"]
        labs = {}
        if codes:
            token = fingerprint([sorted(codes), basis])
            if view.get("tableToken") != token:
                loc = {}
                offsets = clock.offsets(ctl, files, codes, times, loc)
                view.update(tableToken=token, tableOffsets=offsets, tableLocations=loc)
            labs = view["tableOffsets"]
            addresses.update(view["tableLocations"])
        return times, addresses, observed, labs
    except (OSError, ValueError, csv.Error, KeyError, OverflowError) as exc:
        raise RequestError(409, "无法核对科研变量原件，请检查本项目来源与时间字段") from exc


def with_course(ctl, ep, scope, *, prepared=None):
    """在当前项目内按就诊核对来源，不向历史快照追加今天的记录。"""
    grants = scope.get("variables", ())
    if (not grants or ep.get("visitTypeStd") != "INPATIENT" or ep.get("identityPending")
            or scope["department"] and scope["department"] != ep.get("deptName")
            or not stay_cohort.in_window(ep["anchorEventDate"], scope)):
        return ep
    visit = ep["rawSyxh"]
    labs = ep["lisDetails"]
    if prepared is not None:
        sources, times, events, offsets, partial = prepared
    else:
        sources = {ep["batchId"], *(r["batchId"] for r in ep["lisDetails"])}
        sources.update(r[0] for r in ctl.conn.execute(
            "SELECT DISTINCT batch_id FROM raw_care_events WHERE tenant_id=? AND syxh=?", (ctl.tid, visit)))
        sources.difference_update(r[0] for r in ctl.conn.execute(
            "SELECT item_id FROM work_batches WHERE tenant_id=? AND archived=1", (ctl.tid,)))
        codes = {r["localCode"] for r in labs} if "service" in grants else set()
        partial = set()
        times, _, events, offsets = records(ctl, sources, scope, [ep], grants, codes, partial=partial)
    if visit not in times:
        return ep
    _, start, duration = times[visit]
    observed = sorted(events.get(visit, []), key=lambda row: (row["seconds"] is None, row["seconds"], row["line"]))
    course = dict(duration=duration, events=observed)
    # 仅供融合再次按平移日期裁剪，不把入院时刻或边界放入对外的 course。
    midnight = 86400 - (start.hour * 3600 + start.minute * 60 + start.second)
    if scope["end"]:
        days = (dt.date.fromisoformat(scope["end"]) - dt.date.fromisoformat(ep["anchorEventDate"])).days
        cutoff = days * 86400 + midnight
        if cutoff <= duration:
            duration = cutoff
            course = dict(truncated=True, events=observed)
    result = dict(ep, course=course, _courseMidnight=midnight)
    if "service" not in grants:
        return result
    service_events = () if visit in partial else observed
    counts = dict.fromkeys(("matched","outside","unknown","conflict"), 0)
    totals, annotated = Counter(), []
    for lab in labs:
        if lab["batchId"] not in sources or not stay_cohort.in_window(lab["measureTimeShifted"], scope):
            annotated.append(lab)
            continue
        point = offsets.get(lab["measurementId"])
        at = point[1] if point and point[0] == visit else None
        state, event = service_timeline.assign(service_events, duration, at)
        counts[state] += 1
        item = dict(lab, serviceStatus=state)
        if at is not None:
            item["sampleSeconds"] = at
        if event:
            item["service"] = event["code"]
            totals[event["seconds"]] += 1
        annotated.append(item)
    segments = [dict(code=s["code"], start=s["start"], end=s["end"], count=totals[s["start"]])
                for s in service_timeline.timeline(service_events, duration)]
    course.update(counts=counts, segments=segments)
    result["lisDetails"] = annotated
    return result


def catalog(ctl, plan, scope):
    results = stay_cohort.options(ctl, plan, scope)
    grants = scope.get("variables", [])
    if grants:
        eligible = stay_cohort.stays(plan, scope)
        _, _, items, _ = records(ctl, plan.gov["sources"], scope, eligible, grants)
        for kind in grants:
            counts, ambiguous = Counter(), Counter()
            for rows in items.values():
                groups = defaultdict(list)
                for r in rows:
                    if r["kind"]==kind:
                        groups[r["code"]].append(r["seconds"])
                for code, stamps in groups.items():
                    if any(t is not None for t in stamps):
                        counts[code] += 1
                        if kind=="treatment" and (None in stamps or stamps.count(min(stamps))>1):
                            ambiguous[code] += 1
            results[kind] = [dict(code=name,count=n,**({"ambiguous":ambiguous[name]} if ambiguous[name] else {}))
                             for name,n in counts.most_common()]
    ctl.audit("VARIABLE_OPTIONS", plan.id, {"grants":grants})
    return results
