"""Select the observation within each reviewed inpatient stay before testing its value."""
from collections import Counter

from app.batch_index import fingerprint
from app.batch_service import conflict, option, page_of
from app.governance import RequestError, required_text
from app.intake_gate import is_missing
from app.lab_conditions import profile, profile_id, same_test, check_profile
from app.clinical_labels import lab_name
from app.lab_timing import timing
from app.lab_reference import missing_unit

REQUIRED = {"personId", "episodeId", "measureTimeShifted", "localCode", "unitStd", "valueAsNumber"}
GROUPS = ("included", "excluded", "unknown")
PICKS = {"any", "first", "last", "min", "max"}
STEPS = {
    "value": ("noLabs", "noItem", "unit", "condition", "noValue"), "precision": ("noTime",),
    "stay": ("outside",), "window": ("window",), "unique": ("tie",), "threshold": ("noneMet", "otherMet")
}


def authorize(scope):
    if not REQUIRED.issubset(scope["fields"].get("labs", ())):
        raise RequestError(403, "按住院筛选需要获批的患者代号、事件代号、检验时间、项目编码、单位和数值")


def validate(spec, rule, scope):
    authorize(scope)
    if (not isinstance(spec, dict) or rule["domain"] != "labs" or rule.get("query")
            or not {"minimum", "maximum"}.intersection(rule)):
        raise ValueError("按住院筛选请指定检验项目、单位和至少一个数值界限")
    window = option(spec, "window", ("linked", "stay", "hours"))
    option(spec, "pick", PICKS)
    keys = {"window", "pick"}
    if window == "hours":
        keys.update(("fromHour", "toHour"))
        a, b = spec.get("fromHour"), spec.get("toHour")
        if type(a) is not int or type(b) is not int or not 0 <= a < b <= 8760:
            raise ValueError("入院后小时数须为 0 到 8760 的整数，结束须晚于开始")
    if set(spec) != keys:
        raise ValueError("请核对住院时间窗与取值方式")
    return spec


def in_window(date, spec):
    if not spec["start"] and not spec["end"]:
        return True
    return bool(date and date[:4].isdecimal() and spec["start"] <= date[:10] <= (spec["end"] or "9999-12-31"))


def _visits(plan, scope):
    if plan.idx.ctl.oncology:
        return
    sources = plan.gov["sources"]
    for key in sorted(plan.target):
        ep = plan.idx.x.cases[key]
        if (ep.get("batchId") in sources
                and (not scope["department"] or ep["deptName"] == scope["department"])
                and in_window(ep["anchorEventDate"], scope)):
            yield ep


def stays(plan, scope):
    return (ep for ep in _visits(plan, scope) if ep.get("visitTypeStd") == "INPATIENT")


def labs(ep, scope, sources):
    for lab in ep["lisDetails"]:
        if lab["batchId"] in sources and in_window(lab["measureTimeShifted"], scope):
            yield lab


def items_for(episodes, scope, sources, pair=None):
    fields = scope["fields"]["labs"]
    groups = Counter()
    for ep in episodes:
        for r in labs(ep, scope, sources):
            code, unit = r["localCode"], r["unitStd"]
            if not code or missing_unit(unit) or r["valueAsNumber"] is None or pair and pair != (code, unit):
                continue
            groups[profile(r)] += 1
    variants = Counter((k[0],k[2]) for k in groups)
    items = {}
    for key, n in groups.items():
        code, name, unit, specimen, method, standard, source, edition = key
        item = dict(code=code, unit=unit, name=name if "localItemName" in fields else "",
                    loinc=standard if "loincCode" in fields else "", count=n)
        if item["name"]:
            item["displayName"] = lab_name(code, name, mimic=source=="MIMIC-IV")
        if "specimen" in fields and specimen:
            item["specimen"] = specimen
        if "method" in fields and method:
            item["method"] = method
        if item["loinc"] and edition:
            item["standardEdition"] = edition
        token = ""
        if variants[code, unit]>1:
            token = item["profile"] = profile_id(key)
        items[code,unit,token] = item
    return items


def options(ctl, plan, scope):
    authorize(scope)
    episodes, missing = [], 0
    for ep in _visits(plan, scope):
        kind = ep.get("visitTypeStd")
        if kind == "INPATIENT":
            episodes.append(ep)
        elif (is_missing(kind, "item") and ep["alignmentMethod"] not in ("STANDALONE", "STUDY_TIMELINE", "SAME_DAY_STUDY")
              and ep["episodeId"] not in ctl.unlinked_events):
            missing += 1
    items = items_for(episodes, scope, plan.gov["sources"])
    ctl.audit("COHORT_ITEMS", plan.id, {"items": len(items)})
    return dict(stays=len(episodes), missingVisitType=missing,
                items=sorted(items.values(), key=lambda r: (-r["count"], r["code"], r["unit"])))


def assess(ep, scope, sources, rule, times):
    """Never rank by row ID, upload order or shifted day. Keep excluded candidates for inspection."""
    spec = rule["encounter"]
    window, pick = spec["window"], spec["pick"]
    values, eligible, selected = [], [], []
    if not rule.get("profile"):
        variants = {profile(r) for r in labs(ep, scope, sources) if same_test(r, rule) and r["valueAsNumber"] is not None}
        if len(variants)>1:
            raise RequestError(409, "检测条件不一致，请按条件拆分后重新入组")
    has_labs = False
    for lab in labs(ep, scope, sources):
        date = lab["measureTimeShifted"]
        if not in_window(date, rule):
            continue
        has_labs = True
        if lab["localCode"] != rule["code"]:
            continue
        rid, value = lab["measurementId"], lab["valueAsNumber"]
        stay, seconds, duration, origin = times.get(rid, (None, None, None, None))
        if stay != ep["rawSyxh"]:
            seconds = None
        row = dict(id=rid, date=date, seconds=seconds, value=value, unit=lab["unitStd"])
        if seconds is not None:
            row["clock"] = origin
        if "loincCode" in scope["fields"]["labs"]:
            row["loinc"] = lab["loincCode"]
        values.append(row)
        if row["unit"] != rule["unit"]:
            row["why"] = "unit"
        elif not same_test(lab, rule):
            row["why"] = "condition"
        elif value is None:
            row["why"] = "noValue"
        elif seconds is None and (window != "linked" or pick in ("first", "last")):
            row["why"] = "noTime"
        elif window != "linked" and not 0 <= seconds <= duration:
            row["why"] = "outside"
        elif window == "hours" and not spec["fromHour"] * 3600 <= seconds < spec["toHour"] * 3600:
            row["why"] = "window"
        else:
            row["why"] = "unused"
            row["meets"] = rule.get("minimum", -float("inf")) <= value <= rule.get("maximum", float("inf"))
            eligible.append(row)
    values.sort(key=lambda r: (r["seconds"] is None, r["seconds"] or 0, r["date"]))
    reasons = {r["why"] for r in values}
    matched = [r for r in eligible if r["meets"]]
    group, reason = "unknown", "noItem" if has_labs else "noLabs"
    if "noTime" in reasons and not (pick == "any" and matched):
        reason = "noTime"
    elif not eligible:
        reason = next((k for k in ("window", "outside", "noValue", "condition", "unit") if k in reasons), reason)
    elif pick == "any":
        selected = matched
        for row in eligible:
            row["why"] = "chosen" if row["meets"] else "below"
        group, reason = ("included", "meets") if selected else ("excluded", "noneMet")
    else:
        field = "seconds" if pick in ("first", "last") else "value"
        extremum = min if pick in ("first", "min") else max
        target = extremum(r[field] for r in eligible)
        choices = [r for r in eligible if r[field] == target]
        if len(choices) > 1:
            reason = "tie"
            for row in choices:
                row["why"] = "tie"
        else:
            chosen = choices[0]
            chosen["why"] = "chosen"
            if chosen["meets"]:
                group, reason, selected = "included", "meets", choices
            else:
                group, reason = "excluded", "otherMet" if matched else "noneMet"
    return dict(episodeId=ep["episodeId"], personId=ep["personId"], group=group, reason=reason,
                valid=len(eligible), records=len(values), hits=len(selected)), values, [r["id"] for r in selected]


def public(row):
    return {k: v for k, v in row.items() if k != "id"}


def decision(stay, values):
    chosen = next((r for r in values if r["why"] == "chosen"), None)
    return dict(group=stay["group"], reason=stay["reason"], hits=stay["hits"],
                chosen=public(chosen) if chosen and stay["hits"] <= 1 else None)


def screen(ctl, plan, scope, rule, body, preview):
    sources = plan.gov["sources"]
    pair = rule["code"], rule["unit"]
    items = items_for(stays(plan, scope), scope, sources, pair)
    check_profile(items, *pair, rule.get("profile", ""))
    spec = rule["encounter"]
    compare = option(body, "compare", {""} | (PICKS - {spec["pick"]}) if preview else {""})
    counts = dict(both=0, current=0, other=0, neither=0)
    side = option(body, "side", {"", *counts} if compare else {""})
    times, source = timing(ctl, sources, rule)
    if compare:
        alternative = dict(rule, encounter=dict(spec, pick=compare))
        other_times = times if source else timing(ctl, sources, alternative)[0]
    if source:
        rule = {**rule, "timeSource": source}
    groups = {k: dict(events=0, patients=set()) for k in GROUPS}
    reasons, people, rows, members, decisions = Counter(), set(), [], [], []
    valid = hits = records = same = all_labs = 0
    focus = required_text(body, "episodeId", 1, 160) if "episodeId" in body else ""
    evidence = None
    for ep in stays(plan, scope):
        stay, values, selected = assess(ep, scope, sources, rule, times)
        group, reason = stay["group"], stay["reason"]
        groups[group]["events"] += 1
        groups[group]["patients"].add(stay["personId"])
        reasons[reason] += 1
        people.add(stay["personId"])
        records += len(values)
        valid += stay["valid"]
        if selected:
            members.append(stay["episodeId"])
            hits += len(selected)
            for r in labs(ep, scope, sources):
                all_labs += 1
                same += same_test(r, rule)
        decisions.append((stay, fingerprint(values)))
        entry = dict(stay, **decision(stay, values))
        if compare:
            other, candidates, matches = assess(ep, scope, sources, alternative, other_times)
            bucket = ("both" if matches else "current") if selected else ("other" if matches else "neither")
            counts[bucket] += 1
            entry.update(side=bucket, alternative=dict(pick=compare, **decision(other, candidates)))
        rows.append(entry)
        if stay["episodeId"] == focus:
            if compare:
                chosen = {r["id"] for r in candidates if r["why"] == "chosen"}
                values = [dict(r, compared=True) if r["id"] in chosen else r for r in values]
            evidence = dict(stay=entry, **page_of([public(r) for r in values], body))
    for stats in groups.values():
        stats["patients"] = len(stats["patients"])
    remaining, steps = rows, []
    for step, removed in STEPS.items():
        n = len(remaining)
        remaining = [r for r in remaining if r["reason"] not in removed]
        if len(remaining) < n or step == "threshold":
            steps.append(dict(step=step, removed=n-len(remaining), events=len(remaining),
                              patients=len({r["personId"] for r in remaining})))
    summary = dict(events=len(rows), patients=len(people), groups=groups, reasons=reasons, steps=steps,
                   records=records, valid=valid, rows=dict(hit=hits, item=same, all=all_labs))
    data = dict(criteria=rule, **groups["included"], unlinked=0, hits=hits, screening=summary)
    proof = fingerprint([plan.proof, rule, decisions, summary])
    if not preview or "preview" in body:
        if body.get("preview") != proof:
            conflict("入组条件或依据已变化，请重新预览住院队列")
    if not preview:
        if not members:
            raise ValueError("没有符合条件的住院，不能保存空名单")
        return {**data, "screenProof": proof}, members
    if compare:
        data["comparison"] = dict(pick=compare, **counts)
    step = option(body, "removed", {"", *STEPS})
    group = option(body, "group", ("", *GROUPS))
    reason = option(body, "reason", {"", *reasons})
    search = required_text(body, "search", 0, 80).casefold() if "search" in body else ""
    filtered = [r for r in rows if (not group or r["group"] == group) and (not reason or r["reason"] == reason)
                and (not step or r["reason"] in STEPS[step]) and (not side or r["side"] == side)
                and (not search or search in r["episodeId"].casefold() or search in r["personId"].casefold())]
    if focus and (not evidence or not any(r["episodeId"] == focus for r in filtered)):
        raise RequestError(404, "当前筛选范围没有这次住院")
    page = evidence or page_of(filtered, body)
    ctl.audit("COHORT_EVIDENCE" if focus else "COHORT_PREVIEW", focus or plan.id,
              dict(projectId=plan.id, proof=proof, group=group, reason=reason, removed=step,
                   compare=compare, side=side, events=len(filtered), page=page["page"]))
    return {**data, "criteria": {k:v for k,v in rule.items() if k!="timeSource"},
            "preview": proof, "page": page}, members
