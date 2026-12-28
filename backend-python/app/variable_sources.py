"""Join a reviewed stay to the authenticated source rows used by a research table."""
import csv
import datetime as dt
import hashlib
import re
from collections import Counter, defaultdict

from app import lab_timing as clock, stay_cohort
from app.batch_index import fingerprint
from app.governance import RequestError

GRANTS = ("treatment", "diagnosis", "followup")


def validate_events(rows, visits):
    by_visit = {v["syxh"]: v for v in visits if v["visit_type"] == "INPATIENT"}
    for n, r in enumerate(rows, 2):
        v = by_visit.get(r["visit_id"])
        if not (v and r["patient_id"] and v["id_card"] == r["patient_id"]):
            raise ValueError(f"科研事件第 {n} 行与同批住院、患者不匹配")
        start, end, at = map(clock.instant, (v["admitted"], v["discharged"], r["event_time"]))
        kind, code, value = r["kind"], r["code"], r["value"]
        if not (start and end and start <= end and at and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,47}|[0-9.]{1,12}", code)):
            raise ValueError(f"科研事件第 {n} 行请核对编码和完整时间")
        if not (kind == "treatment" and value == "GIVEN" and start <= at <= end
                or kind == "diagnosis" and value in ("ICD9", "ICD10") and at == end
                or kind == "followup" and value in ("0", "1") and at > end):
            raise ValueError(f"科研事件第 {n} 行类型、执行状态或相对出院时间不符")


def event(table, r):
    if table == "events":
        return r["visit_id"], r["patient_id"], r["kind"], r["code"], r["value"], clock.instant(r["event_time"])
    visit = "MIMIC_H_" + r["hadm_id"].strip()
    patient = "MIMIC_P_" + r["subject_id"].strip()
    if table == "emar" and r["event_txt"] == "Administered":
        return visit, patient, "treatment", r["medication"].strip(), "Administered", clock.instant(r["charttime"])
    if table == "diagnoses_icd" and r["seq_num"] == "1" and r["icd_version"] in ("9", "10"):
        return visit, patient, "diagnosis", r["icd_code"].strip(), "ICD"+r["icd_version"], None


def events(files, grants, eligible, times, scope):
    result = defaultdict(list)
    for batch, table, meta, data in files:
        if table not in ("diagnoses_icd", "emar", "events"):
            continue
        for i, row in enumerate(clock.rows(table, meta, data)):
            values = event(table, row)
            if not values:
                continue
            key, patient, kind, code, value, at = values
            ep = eligible.get(key)
            if (kind not in grants or not code or not ep or ep["batchId"] != batch
                    or key not in times or times[key][0] != patient):
                continue
            _, start, duration = times[key]
            seconds = duration if kind=="diagnosis" else int((at-start).total_seconds()) if at else None
            if seconds is None:
                if scope["start"] or scope["end"]:
                    continue
            else:
                if (kind=="followup" and seconds<=duration) or (kind!="followup" and not 0<=seconds<=duration):
                    continue
                shifted = dt.date.fromisoformat(ep["anchorEventDate"]) + ((start+dt.timedelta(seconds=seconds)).date()-start.date())
                if not stay_cohort.in_window(shifted.isoformat(), scope):
                    continue
            result[key].append(dict(kind=kind, code=code, value=value, seconds=seconds,
                                    **clock.location(batch, table, meta, i)))
    return result


def records(ctl, sources, scope, episodes, grants, codes=()):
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
        event_key = fingerprint([basis,scope,sorted(allowed),sorted(grants)])
        if view.get("eventKey") != event_key:
            view.update(eventKey=event_key, tableEvents=events(files, grants, allowed, times, scope))
        labs = {}
        if codes:
            token = fingerprint([sorted(codes), basis])
            if view.get("tableToken") != token:
                loc = {}
                offsets = clock.offsets(ctl, files, codes, times, loc)
                view.update(tableToken=token, tableOffsets=offsets, tableLocations=loc)
            labs = view["tableOffsets"]
            addresses.update(view["tableLocations"])
        return times, addresses, view["tableEvents"], labs
    except (OSError, ValueError, csv.Error, KeyError, OverflowError) as exc:
        raise RequestError(409, "无法核对科研变量原件，请检查本项目来源与时间字段") from exc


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
