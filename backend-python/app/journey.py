"""患者时间轴只串联本库中主索引明确的就诊。原件仍走原有授权接口。"""
import math
import re
from collections import defaultdict

from app.lab_conditions import profile, profile_id, project_episode, scoped_labs, visible_conditions
from app.lab_reference import missing_unit
from app.clinical_labels import DOCUMENTS, SPECIMENS, image_name, lab_display, lab_name, mimic_id, visit_labels
from app.visit_evidence import visit_proof
from app.dataset_service import published_episode
from app.governance import RequestError
from app import note_checks


def independent(ctl, ep):
    return ep.get("visitTypeStd") == "独立资料" or ep["episodeId"] in ctl.unlinked_events


def radiology(note):
    return note.get("sectionStdCode") in ("FINDINGS","RADIOLOGY","IMPRESSION") or (
        note.get("noteDomain") == "EMR_JSON" and re.search(
            r"\bcategory\s*:\s*(?:radiology|diagnostic imaging)\b",note.get("deidCleanText") or "",re.I))


def date_key(date):
    return (not bool(re.match(r"^\d{4}-\d\d-\d\d", date or "")), date or "")


def trends(visits, wanted, measurement, clocks=None):
    clocks = clocks or {}
    groups = defaultdict(list)
    labels = {}
    for ep in visits:
        for lab in ep["lisDetails"]:
            value = lab.get("valueAsNumber")
            if value is None or not math.isfinite(value) or lab.get("resultTextWithheld"):
                continue
            # A comparator or a text result is not an exact measurement.
            try:
                if float(lab.get("valueAsConcept") or value) != value:
                    continue
            except ValueError:
                continue
            date = lab["measureTimeShifted"]
            if date_key(date)[0] or missing_unit(lab.get("unitStd")):
                continue
            visible = profile(lab)
            group = lab.get("_profile", visible)
            labels[group] = visible
            groups[group].append([date, value, ep["episodeId"], lab["measurementId"]])
    choices, points, matched = [], [], ""
    for condition in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        group = groups[condition]
        if len(group) < 2:
            continue
        ident = profile_id(condition)
        key = labels[condition]
        name = lab_name(*key[:2], mimic=all(mimic_id(p[3]) for p in group))
        choices.append(dict(id=ident, code=key[0], name=name, unit=key[2],
                            specimen=SPECIMENS.get(key[3], key[3]),
                            source=key[6], method=key[4], loinc=key[5], count=len(group)))
        if measurement and any(v[3] == measurement for v in group):
            matched = ident
        if wanted == ident or (not wanted and (not points or matched == ident)):
            points = sorted(group, key=lambda v: (v[0], clocks.get(v[3], "~")))
    if wanted and not points:
        raise RequestError(409, "指标已变化，请重新打开病程")
    return choices, points, wanted or matched or (choices[0]["id"] if choices else "")


def lab_clocks(ctl, visits, scope):
    from app.lab_reports import provenance
    from app.stay_cohort import in_window
    if "measureTimeShifted" not in scope.get("fields", {}).get("labs", ()):
        return {}
    proof = provenance(ctl)
    return {row["measurementId"]: clock for ep in visits
            if not scope["department"] or scope["department"] == ep["deptName"]
            for row in ep["lisDetails"] if in_window(row["measureTimeShifted"], scope)
            and (clock := proof.get(row["measurementId"], {}).get("clock"))}


def course(ctl, episodes, body, *, pages=None, projected_scope=None):
    from app.reports import scope_for, in_window
    if (set(body) - {"episodeId", "trend", "version", "measurementId"} or
            any(not isinstance(body.get(k, ""), str) for k in ("episodeId","trend","measurementId"))):
        raise RequestError(400, "请从当前范围打开单次就诊")
    target = next((e for e in episodes if e["episodeId"] == body.get("episodeId")), None)
    if not target or independent(ctl, target):
        raise RequestError(404, "没有可关联的就诊，独立资料请查看文件明细")
    if target.get("identityPending"):
        raise RequestError(409, "患者归属待复核，暂不汇总病程")
    public = ctl.actor.role == "VIEWER"
    visits = [e for e in episodes if e["personId"] == target["personId"]
              and not e.get("identityPending") and not independent(ctl, e)]
    if public:
        # 查询视图不传来源标识，但仍须分开不同来源的同码结果。
        sources = {}
        projected = []
        for original in visits:
            visit = published_episode(original)
            for lab, raw in zip(visit["lisDetails"], original["lisDetails"], strict=True):
                if source := raw.get("labSource"):
                    lab["labSource"] = sources.setdefault(source, f"来源 {len(sources)+1}")
            projected.append(visit)
        visits = projected
    if pages:
        visits = pages.patient(ctl.conn, visits)
    visits.sort(key=lambda e: date_key(e["anchorEventDate"]))
    original_scope = scope_for(ctl)
    scope = projected_scope or original_scope
    if ctl.space and not (ctl.stage or projected_scope):
        visits = [dict(e, lisDetails=scoped_labs(e, scope)) for e in visits]
    clocks = lab_clocks(ctl, visits, scope)
    checks = ctl.clinical_state()["checks"] if ctl.stage else {} if public else note_checks.current(ctl)
    def document(e, n):
        text = note_checks.readable(scope if ctl.space else None, e, n)
        return dict(id=n["noteChunkId"], kind=n["noteDomain"], title=DOCUMENTS.get(n["noteDomain"], "临床文书"),
                    text=n["deidCleanText"][:180] if text else "", radiology=text and not public and bool(radiology(n)),
                    status=note_checks.status(e,n,checks) if text and note_checks.shows_status(ctl) else None)

    timeline = []
    for e in visits:
        entry = {k: e[k] for k in ("episodeId", "anchorEventDate", "primaryIcd10Name", "primaryIcd10Code",
                                    "primaryProcName", "deptName", "patientAgeBand", "patientGender", "crossModalQcStatus")}
        entry.update(**visit_labels(e), modalities=e.get("modalitiesBitmap", []), labs=len(e["lisDetails"]), images=len(e["pacsSeriesList"]), notes=len(e["emrNotes"]),
                     slides=len(e.get("sourceImages", [])))
        if not e["primaryIcd10Name"] or e["primaryIcd10Name"] == "未提供诊断":
            entry["exam"] = "、".join(dict.fromkeys(" · ".join(filter(None, (image_name(r["bodyPartStdName"]), image_name(r["modalityCode"]))))
                                                 for r in e["pacsSeriesList"]))
        timeline.append(entry)
        if e["episodeId"] != target["episodeId"]:
            continue
        target = e
        highlight = body.get("measurementId")
        rows = project_episode(e, scope)["lisDetails"] if ctl.space else e["lisDetails"]
        labs = sorted(rows, key=lambda r: (r["measurementId"] != highlight,
                                                     date_key(r["measureTimeShifted"]), clocks.get(r["measurementId"], "~")))
        details = dict(
            proof=visit_proof(ctl, e),
            labs=[dict(id=r["measurementId"], date=r["measureTimeShifted"], name=r.get("displayName",r["localItemName"]), unit=r["unitStd"],
                       result="已隐藏" if r.get("resultTextWithheld") else r.get("displayValue") or r["valueAsConcept"] or r["valueAsNumber"],
                       clock=clocks.get(r["measurementId"], ""), code=r["localCode"], flag=r["abnormalFlag"])
                  for r in map(lab_display, labs[:5])],
            notes=[document(e,n) for n in e["emrNotes"]],
            images=[dict(id=r["imageOccurrenceId"], modality=image_name(r["modalityCode"]), site=image_name(r["bodyPartStdName"]),
                         date=r["studyDateShifted"], frames=r["instanceSliceCount"], pixels=bool(r.get("hasPixels")))
                    for r in e["pacsSeriesList"]],
            slides=[dict(id=r["slideId"], page=r["pageNumber"], pages=r["pageCount"]) for r in e.get("sourceImages", [])],
        )
    allowed = scope.get("fields", {}) if scope and (not scope["department"] or scope["department"]==target["deptName"]) else {}
    if not public and scope.get("variables"):
        from app.variable_sources import with_course
        if observed := (target if ctl.stage or projected_scope else with_course(ctl, target, scope)).get("course"):
            details["course"] = dict(observed, grants=scope["variables"])

    def included(domain, rows, date):
        return "episodeId" in allowed.get(domain, ()) and any(in_window(r[date], scope) for r in rows)

    reports = details["reports"] = []
    if included("labs", target["lisDetails"], "measureTimeShifted"):
        reports.append("labs")
    if (included("images", target["pacsSeriesList"], "studyDateShifted") or
            "deidCleanText" in allowed.get("notes", ()) and
            included("notes", filter(radiology, target["emrNotes"]), "docDateShifted")):
        reports.append("images")
    if not public and not ctl.sample and (details["images"] or details["slides"]):
        from app.imaging import clinical_groups
        details["exams"] = clinical_groups(ctl, ((target,s) for field in ("pacsSeriesList","sourceImages")
                                                for s in target.get(field,())))
    fields = set(allowed.get("labs", ()))
    show_trend = not ctl.space or {"valueAsNumber", "unitStd", "measureTimeShifted"} <= fields
    choices, points, trend = trends(visits if show_trend else (), body.get("trend"), body.get("measurementId"), clocks)
    if ctl.space:
        choices = [visible_conditions(choice, fields) for choice in choices]
        for choice in choices:
            if "localItemName" not in fields:
                choice["name"] = ""
            if "localCode" not in fields:
                choice["code"] = ""
    from app.associations import patient_assets
    assets = patient_assets(ctl,target["personId"],original_scope)
    ctl.audit("RECORD_OPEN", target["episodeId"], {"view": "journey", "visits": len(visits)})
    return dict(person=target["personId"], timeline=timeline, details=details, choices=choices, points=points, assets=assets,
                clocks={p[3]: clocks[p[3]] for p in points if p[3] in clocks}, trend=trend)
