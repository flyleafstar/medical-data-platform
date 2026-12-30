"""从已授权的同批次判定行做分组和留存对比，不回查今天的患者或词典。"""
from collections import Counter, defaultdict

from app.batch_service import option
from app.governance import required_text
from app.oncology_schema import COHORTS

GROUPS = ("hits", "missed", "inapplicable", "insufficient")


def subject(case, ref):
    if case.get("separate") or not case.get("alias"):
        return ref
    return case["alias"]


def item_for(row, case):
    if row.get("term"):
        return row["term"]
    if row["domain"] == "STUDY":
        return case.get("cohort") or "STUDY"
    if row.get("sourceIcd"):
        return "ICD-" + " · ".join(row["sourceIcd"])
    return row.get("name") or row["domain"]


def title(data, item):
    term = data["terms"].get(item)
    if term:
        return dict(name=term.get("displayName") or term["name"] or term["code"], code=term["code"],
                    unit=term["unit"], unitAssessment=term.get("unitAssessment"), batch=term["batch"])
    names = {"EMR_JSON": "结构化文书", "EMR_PDF_OCR": "扫描识别文书", "EMR_PDF": "电子文书"}
    return dict(name=COHORTS.get(item) or names.get(item) or item)


def breakdown(data, code, body, selected):
    by = option(body, "by", ("items", "patients", "records"), "records")
    item, patient = (required_text(body, k, 1, 160) if k in body else "" for k in ("item", "patient"))
    cases = data["cases"]
    items, patients, events = set(), set(), set()
    buckets, reasons = {}, Counter()
    rows, separate, independent = [], set(), 0
    for row in selected:
        ref = row["ref"]
        case = cases[ref]
        term, who = item_for(row, case), subject(case, ref)
        if item and item != term or patient and patient != who:
            continue
        rows.append(row)
        items.add(term)
        if case.get("separate"):
            separate.add(ref)
            independent += 1
        else:
            patients.add(who)
            events.add(ref)
        reason = row["reasons"][code]
        reasons[reason] += 1
        if by == "records":
            continue
        key = term if by == "items" else who
        if key not in buckets:
            info = title(data, term) if by == "items" else dict(name=case.get("separate") or who)
            buckets[key] = dict(key=key, **info, count=0, reasons=Counter(), items=set(), events=set(),
                                patients=set(), independent=0)
        b = buckets[key]
        b["count"] += 1
        b["reasons"][reason] += 1
        b["items"].add(term)
        if case.get("separate"):
            b["independent"] += 1
        else:
            b["patients"].add(who)
            b["events"].add(ref)
    info = dict(records=len(rows), patients=len(patients), events=len(events), items=len(items),
                independent=independent, separate=len(separate), reasons=reasons)
    if item and rows:
        info["item"] = title(data, item)
    if patient and rows:
        info["patient"] = cases[rows[0]["ref"]].get("separate") or patient
    if by == "records":
        return rows, info
    for b in buckets.values():
        for k in ("items", "patients", "events"):
            b[k] = len(b[k])
    return sorted(buckets.values(), key=lambda b: (-b["count"], b["name"], b["key"])), info


def compare(before, after, code):
    prior = before["rules"].get(code)
    result = dict(edition=before["edition"], before={k: prior.get(k) for k in ("inputs", *GROUPS)} if prior else None)
    if not prior:
        return dict(**result, note="当次未执行此规则。"), {}
    rule = after["rules"][code]
    if (before["edition"] != after["edition"] or prior["domain"] != rule["domain"]
            or prior["condition"] != rule["condition"] or not prior.get("reasons") and prior["inputs"]):
        return dict(**result, note="规则版本或判定条件不同，仅列当时数量，不计算变化。"), {}
    if prior["inputs"] != rule["inputs"] or not rule["inputs"]:
        return dict(**result, note="输入记录数不同或本批无输入，不计算变化。"), {}

    def groups(report):
        reasons = report["rules"][code]["reasons"]
        for row in report["rows"]:
            if row["domain"] == rule["domain"]:
                ref = row["ref"]
                case = report["cases"][ref]
                yield (row["id"], ref, case.get("alias"), case.get("separate")), reasons[row["reasons"][code]]["group"]

    previous = dict(groups(before))
    matrix, prior_by_id = defaultdict(Counter), {}
    if len(previous) == rule["inputs"]:
        for key, now in groups(after):
            old = previous.pop(key, None)
            if not old:
                break
            matrix[old][now] += 1
            prior_by_id[key[0]] = old
        if len(prior_by_id) == rule["inputs"] and not previous:
            return dict(**result, matrix=matrix), prior_by_id
    return dict(**result, note="记录或患者归属发生变化，不能按相同记录比较。"), {}
