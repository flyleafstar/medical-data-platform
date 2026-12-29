"""患者时间轴只串联本库中主索引明确的就诊。原件仍走原有授权接口。"""
import math
import re
from collections import defaultdict

from app.batch_index import fingerprint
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


def trends(visits, wanted, measurement):
    groups = defaultdict(list)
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
            if date_key(date)[0] or not lab.get("unitStd"):
                continue
            key = tuple(lab.get(k) or "" for k in ("localCode", "localItemName", "unitStd", "specimen", "method", "loincCode"))
            groups[key].append([date, value, ep["episodeId"], lab["measurementId"]])
    choices, points, matched = [], [], ""
    for key in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        group = groups[key]
        if len(group) < 2:
            continue
        ident = fingerprint(key)[:20]
        name = lab_name(*key[:2], mimic=all(mimic_id(p[3]) for p in group))
        choices.append(dict(id=ident, code=key[0], name=name, unit=key[2],
                            specimen=SPECIMENS.get(key[3], key[3]),
                            method=key[4], loinc=key[5], count=len(group)))
        if measurement and any(v[3] == measurement for v in group):
            matched = ident
        if wanted == ident or (not wanted and (not points or matched == ident)):
            points = sorted(group, key=lambda v: v[0])
    if wanted and not points:
        raise RequestError(409, "指标已变化，请重新打开病程")
    return choices, points, wanted or matched or (choices[0]["id"] if choices else "")


def course(ctl, episodes, body, *, pages=None):
    if (set(body) - {"episodeId", "trend", "version", "measurementId"} or
            any(not isinstance(body.get(k, ""), str) for k in ("episodeId","trend","measurementId"))):
        raise RequestError(400, "请从当前范围打开单次就诊")
    target = next((e for e in episodes if e["episodeId"] == body.get("episodeId")), None)
    if not target or independent(ctl, target):
        raise RequestError(404, "没有可关联的就诊，独立资料请查看文件明细")
    if target.get("identityPending"):
        raise RequestError(409, "患者归属待复核，暂不汇总病程")
    public = ctl.actor.role == "VIEWER"
    visits = [published_episode(e) if public else e for e in episodes
              if e["personId"] == target["personId"] and not e.get("identityPending") and not independent(ctl, e)]
    if pages:
        visits = pages.patient(ctl.conn, visits)
    visits.sort(key=lambda e: date_key(e["anchorEventDate"]))
    checks = {} if public else note_checks.current(ctl)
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
        labs = sorted(e["lisDetails"], key=lambda r: (r["measurementId"] != highlight,
                                                     date_key(r["measureTimeShifted"])))
        details = dict(
            proof=visit_proof(ctl, e),
            labs=[dict(id=r["measurementId"], date=r["measureTimeShifted"], name=r.get("displayName",r["localItemName"]), unit=r["unitStd"],
                       result="已隐藏" if r.get("resultTextWithheld") else r.get("displayValue") or r["valueAsConcept"] or r["valueAsNumber"],
                       code=r["localCode"], flag=r["abnormalFlag"]) for r in map(lab_display, labs[:5])],
            notes=[dict(id=n["noteChunkId"], kind=n["noteDomain"], title=DOCUMENTS.get(n["noteDomain"], "临床文书"),
                        text=n["deidCleanText"][:180],
                        radiology=not public and bool(radiology(n)), status=None if public else note_checks.status(e, n, checks)) for n in e["emrNotes"]],
            images=[dict(id=r["imageOccurrenceId"], modality=image_name(r["modalityCode"]), site=image_name(r["bodyPartStdName"]),
                         date=r["studyDateShifted"], frames=r["instanceSliceCount"], pixels=bool(r.get("hasPixels")))
                    for r in e["pacsSeriesList"]],
            slides=[dict(id=r["slideId"], page=r["pageNumber"], pages=r["pageCount"]) for r in e.get("sourceImages", [])],
        )
    from app.reports import scope_for, in_window
    scope = scope_for(ctl)
    allowed = scope.get("fields", {}) if scope and (not scope["department"] or scope["department"]==target["deptName"]) else {}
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
    choices, points, trend = trends(visits, body.get("trend"), body.get("measurementId"))
    ctl.audit("RECORD_OPEN", target["episodeId"], {"view": "journey", "visits": len(visits)})
    return dict(person=target["personId"], timeline=timeline, details=details, choices=choices, points=points, trend=trend)
