"""One statistical row per approved inpatient stay, with reproducible cell evidence."""
import datetime as dt
import math
import re
from collections import defaultdict
from decimal import Decimal

from app import stay_cohort, variable_sources
from app.batch_index import fingerprint
from app.batch_service import conflict, page_of
from app.governance import RequestError, required_text

METRICS = {"first":"入院首次", "baseline":"治疗前基线", "after":"治疗后首次", "delta":"变化量", "pct":"变化率"}
REASONS = {
    "no_lab":"同项同单位无可用数值", "time":"无法核定原始时间", "window":"窗口内无有效数值",
    "tie":"并列记录无法唯一选择", "no_treatment":"未见符合定义的治疗执行", "zero":"基线为零，无法计算变化率",
    "no_diagnosis":"未见明确的出院主诊断", "unknown":"未观察到符合条件的随访，结局未知",
    "identity":"患者关联存在疑义", "overflow":"计算结果超出支持的数值范围",
}


def specification(data, scope, items):
    if not isinstance(data, dict) or set(data) != {"domain", "plan"} or data["domain"] != "analysis":
        raise ValueError("请核对研究表定义")
    plan = data["plan"]
    if not isinstance(plan, dict) or set(plan)-{"labs","treatment","firstHours","beforeHours","afterHours","diagnosis","outcome","days"}:
        raise ValueError("研究表定义有误")
    labs = plan.get("labs")
    if not isinstance(labs, list) or not 1 <= len(labs) <= 12:
        raise ValueError("请选取 1 至 12 组检验变量")
    if type(plan.get("diagnosis",False)) is not bool:
        raise ValueError("请确认是否纳入出院诊断")
    tx, outcome = plan.get("treatment",""), plan.get("outcome","")
    if any(not isinstance(s,str) or len(s)>160 or not s.isprintable() for s in (tx,outcome)):
        raise ValueError("请从已核验来源选择治疗和随访")
    if outcome and outcome!="readmission" and not re.fullmatch(r"event:[A-Za-z0-9_.-]{1,48}",outcome):
        raise ValueError("请核对随访指标")
    for name in ("firstHours","beforeHours","afterHours","days"):
        n = plan.get(name)
        if type(n) is not int or not 1 <= n <= (3650 if name=="days" else 8760):
            raise ValueError("请输入有效的整小时或随访天数")
    required = [k for k,v in zip(variable_sources.GRANTS,(tx,plan.get("diagnosis"),outcome)) if v]
    if not set(required) <= set(scope.get("variables",())):
        raise RequestError(403,"变量来源超出本项目批准范围")
    dictionary = {}
    def add(key, label, rule, unit="", kind="number"):
        if key in dictionary:
            raise ValueError("变量名重复")
        dictionary[key] = dict(label=label, rule=rule, unit=unit, type=kind)
    add("personId","患者代号","项目内已核验患者",kind="string")
    add("episodeId","事件代号","每次符合条件的住院一行",kind="string")
    if tx:
        add("tx_hours","首次治疗","入院至首次明确执行 "+tx+" 的小时数，限住院期间","h")
    rules = {
        "first":f"距入院 [0, {plan['firstHours']}) 小时的首个有效值",
        "baseline":f"首次执行前 {plan['beforeHours']} 小时内末次有效值，含左端，不含执行时刻",
        "after":f"首次执行后 {plan['afterHours']} 小时内首个有效值，不含执行时刻，含右端",
        "delta":"治疗后首次 − 治疗前基线", "pct":"100 × (治疗后首次 − 治疗前基线) / 治疗前基线，保留 6 位小数",
    }
    codes, names = set(), set()
    for lab in labs:
        if not isinstance(lab,dict) or set(lab)!={"key","code","unit","metrics"}:
            raise ValueError("请核对检验变量")
        key, code, unit = (required_text(lab,k,1,80) for k in ("key","code","unit"))
        if (not re.fullmatch(r"[a-z][a-z0-9_]{0,23}",key) or key in names or (code,unit) in codes
                or any(lab[k]!=lab[k].strip() or not lab[k].isprintable() for k in ("code","unit","key"))):
            raise ValueError("变量前缀用小写字母开头，最多 24 位，不可重复选择同项同单位")
        codes.add((code,unit))
        names.add(key)
        metrics = lab["metrics"]
        if not isinstance(metrics,list) or not metrics or not all(isinstance(m,str) and m in METRICS for m in metrics):
            raise ValueError("请勾选至少一种可用取值")
        if not tx and any(m!="first" for m in metrics):
            raise ValueError("治疗前后变量需要明确的治疗执行记录")
        item = items.get((code,unit))
        if not item:
            conflict("当前范围内未找到所选检验和单位")
        name = item["name"] or {"2345-7":"葡萄糖","2160-0":"肌酐"}.get(item["loinc"],key)
        lab_id = code+" · "+unit+(" · LOINC "+item["loinc"] if item["loinc"] else "")
        for m in metrics:
            field = key+"_"+m
            add(field, name+" · "+METRICS[m], lab_id+" · "+rules[m], "%" if m=="pct" else unit)
            if item["loinc"]:
                dictionary[field]["loinc"] = item["loinc"]
    if plan.get("diagnosis"):
        add("dx_system","诊断体系","出院主诊断原始编码体系",kind="string")
        add("dx_code","出院主诊断","取 diagnoses_icd 顺序号 1 或明确登记的出院主诊断，保留原码",kind="string")
    if outcome:
        title = "首次再住院（仅计观察到的事件）" if outcome=="readmission" else outcome[6:]+" 末次登记结局，采用原表 0/1"
        rule = f"出院后 (0, {plan['days']}] 天 · "+title+"，未观察到留空"
        add("followup","随访结局",rule,kind="integer")
        add("followup_days","距出院天数",rule,"d")
    return dict(domain="analysis",rows="analysis",period="event",start="",end="",schemaVersion=1,
                plan=plan, fields=list(dictionary), dictionary=dictionary)


def pick(rows, missing, latest=False):
    if not rows:
        return None, missing, []
    if any(x["seconds"] is None for x in rows):
        return None, "time", [x for x in rows if x["seconds"] is None and "line" in x]
    target = (max if latest else min)(r["seconds"] for r in rows)
    chosen = [r for r in rows if r["seconds"]==target]
    return (chosen[0], "", []) if len(chosen)==1 else (None, "tie", chosen)


def lab_cells(plan, lab, values, tx, add):
    treatment, tx_reason, candidates = tx
    key = lab["key"]
    start = treatment["seconds"] if treatment else None
    def result(metric):
        if metric!="first" and start is None:
            return None, tx_reason, candidates
        if any(v["seconds"] is None for v in values):
            return pick(values,"time")
        if metric=="first":
            within = lambda s: 0 <= s < plan["firstHours"]*3600
        elif metric=="baseline":
            within = lambda s: start-plan["beforeHours"]*3600 <= s < start
        else:
            within = lambda s: start < s <= start+plan["afterHours"]*3600
        return pick([v for v in values if within(v["seconds"])], "window" if values else "no_lab", metric=="baseline")

    before, left, earlier = result("baseline")
    after, right, later = result("after")
    for m in lab["metrics"]:
        if m in ("delta","pct"):
            sources = [before, treatment, after]
            reason = left or right
            disputed = earlier if left else later
            value = None
            if not reason:
                baseline = Decimal(str(before["value"]))
                change = Decimal(str(after["value"])) - baseline
                if m=="pct" and not baseline:
                    reason = "zero"
                else:
                    value = float(change) if m=="delta" else float(f"{change * 100 / baseline:.6f}")
                    if not math.isfinite(value):
                        value, reason = None, "overflow"
        else:
            chosen, reason, disputed = result(m)
            sources = [chosen] if m=="first" else [treatment, chosen]
            value = chosen["value"] if chosen else None
        add(key+"_"+m, value, reason, *sources, candidates=disputed)


def project(idx, members, scope, data, sources, reviewed):
    ctl = idx.ctl
    stay_cohort.authorize(scope)
    episodes = {k:idx.x.cases[k] for k in sorted(set(reviewed) & idx.x.valid)}
    eligible = {k:ep for k,ep in episodes.items()
                if ep.get("visitTypeStd")=="INPATIENT" and ep["batchId"] in sources
                and (not scope["department"] or ep["deptName"]==scope["department"])
                and stay_cohort.in_window(ep["anchorEventDate"],scope)}
    if not set(members)<=eligible.keys():
        conflict("名单含未获批或无法核验的住院，请重新按住院筛选")
    spec = specification(data,scope,stay_cohort.items_for(eligible.values(),scope,sources))
    plan = spec["plan"]
    tx, outcome = plan.get("treatment"), plan.get("outcome")
    needs = {key for key,on in zip(variable_sources.GRANTS,(tx,plan.get("diagnosis"),outcome)) if on}
    requested = {(l["code"],l["unit"]) for l in plan["labs"]}
    times, locations, events, offsets = variable_sources.records(
        ctl, sources, scope, eligible.values(), needs, {code for code,_ in requested})
    if tx and not any(r["kind"]=="treatment" and r["code"]==tx and r["seconds"] is not None for a in events.values() for r in a):
        conflict("批准范围内未找到该治疗的执行时间")
    if outcome and outcome!="readmission" and not any(r["kind"]=="followup" and r["code"]==outcome[6:] for a in events.values() for r in a):
        conflict("批准范围内未找到该随访指标")
    by_person = defaultdict(list)
    for ep in eligible.values():
        if not ep.get("identityPending"):
            by_person[ep["personId"]].append(ep)
    entries = []
    for key in members:
        ep = eligible[key]
        visit = ep["rawSyxh"]
        row, trace = {}, {}
        anchor = locations.get(visit)
        if not anchor:
            conflict("无法定位住院原件，请核对接入记录")
        def add(field, value, reason="", *refs, candidates=()):
            row[field] = value
            trace[field] = dict(reason=reason, sources=[ref for ref in refs if ref])
            if candidates:
                trace[field].update(alternatives=candidates[:6],candidateCount=len(candidates))
        add("personId",ep["personId"],"",anchor)
        add("episodeId",key,"",anchor)
        observed = events.get(visit,[])
        execution = pick([r for r in observed if r["kind"]=="treatment" and r["code"]==tx], "no_treatment")
        if visit not in times:
            execution = None, "time", []
        treatment, issue, tied = execution
        if tx:
            add("tx_hours",round(treatment["seconds"]/3600,6) if treatment else None,issue,treatment,candidates=tied)
        values = defaultdict(list)
        for r in stay_cohort.labs(ep, scope, sources):
            pair = r["localCode"],r["unitStd"]
            if pair not in requested or r["valueAsNumber"] is None:
                continue
            rid = r["measurementId"]
            origin, seconds, duration, _ = offsets.get(rid,(None,None,None,None))
            if origin != visit:
                seconds = None
            if seconds is not None and not 0<=seconds<=duration:
                continue
            values[pair].append(dict(kind="lab",code=pair[0],unit=pair[1],value=r["valueAsNumber"],
                                     seconds=seconds,**locations.get(rid,{})))
        for lab in plan["labs"]:
            lab_cells(plan,lab,values[lab["code"],lab["unit"]],execution,add)
        if plan.get("diagnosis"):
            dx, error, tied = pick([r for r in observed if r["kind"]=="diagnosis"],"no_diagnosis" if visit in times else "time")
            for f,k in (("dx_system","value"),("dx_code","code")):
                add(f,dx[k] if dx else None,error,dx,candidates=tied)
        if outcome:
            opts, tied = [], []
            if visit not in times:
                issue = "time"
            elif ep.get("identityPending") and outcome=="readmission":
                issue = "identity"
            else:
                patient, start, duration = times[visit]
                end = start+dt.timedelta(seconds=duration)
                if outcome=="readmission":
                    for future in by_person[ep["personId"]]:
                        ref = future["rawSyxh"]
                        if ref not in times or times[ref][0]!=patient:
                            continue
                        delay = int((times[ref][1]-end).total_seconds())
                        if 0<delay<=plan["days"]*86400:
                            opts.append(dict(kind="readmission",seconds=delay,value=1,**locations[ref]))
                else:
                    for r in observed:
                        if r["kind"]=="followup" and r["code"]==outcome[6:] and 0<r["seconds"]-duration<=plan["days"]*86400:
                            opts.append(dict(r,seconds=r["seconds"]-duration,value=int(r["value"])))
                follow,issue,tied = pick(opts, "unknown",outcome!="readmission")
            if issue:
                follow = None
            add("followup",follow["value"] if follow else None,issue,follow,candidates=tied)
            add("followup_days",round(follow["seconds"]/86400,6) if follow else None,issue,follow,candidates=tied)
        basis = [[v for k in sorted(values) for v in values[k]], observed, times[visit][2] if visit in times else None]
        entries.append(dict(episodeId=key,personId=ep["personId"],_selected={key:row},_trace=trace,
                            _anchor=anchor,_inputs=fingerprint(basis)))
    return spec, entries


def view(ctl, entries, spec, body, key, proof=None):
    rows = [ep["_selected"][ep["episodeId"]] for ep in entries]
    fields = spec["fields"]
    if "field" in body:
        if ctl.space["duty"] not in ("OWNER","RESEARCH","REVIEW"):
            raise RequestError(403,"查询岗只能查看已发布表，不能回查源记录")
        if proof and proof!=body.get("proof"):
            conflict("取值依据已变化，请重新预览")
        field, at = required_text(body,"field",1,60), required_text(body,"episodeId",1,160)
        found = next((ep for ep in entries if ep["episodeId"]==at),None)
        if not found or field not in fields:
            raise RequestError(404,"当前版本没有这项记录或变量")
        evidence = found["_trace"][field]
        ctl.audit("VARIABLE_TRACE",key,{"episodeId":at,"field":field})
        return dict(episodeId=at,personId=found["personId"],field=field,value=found["_selected"][at][field],
                    column=spec["dictionary"][field], anchor=found["_anchor"], sources=evidence["sources"],
                    alternatives=evidence.get("alternatives",[]), candidateCount=evidence.get("candidateCount",0),
                    reason=REASONS.get(evidence["reason"],""), traceId=fingerprint([key,at,field,evidence])[:20])
    missing = {f:sum(row[f] is None for row in rows) for f in fields}
    search = required_text(body,"search",0,80).casefold() if "search" in body else ""
    focus = body.get("missing","")
    filled = body.get("filled","")
    if focus not in ("", *fields) or filled not in ("","*",*fields) or (focus and filled):
        raise ValueError("请核对变量筛选条件")
    filtered = [r for r in rows if (not focus or r[focus] is None)
                and (not filled or (None not in r.values() if filled=="*" else r[filled] is not None))
                and (not search or search in r["episodeId"].casefold() or search in r["personId"].casefold())]
    page = page_of(filtered,{"size":10,**body})
    return dict(fields=fields, dictionary=spec["dictionary"], missing=missing,
                people=len({r["personId"] for r in filtered}), count=len(rows), complete=sum(None not in row.values() for row in rows), **page)


def supplement(ds):
    spec = ds["filterCriteria"]["selection"]
    dictionary = dict(version=spec["schemaVersion"],unit="inpatient_stay", fields=spec["dictionary"],
                      definition=spec["plan"],missing="CSV 空字段和 JSON null 表示无法取值。未见再住院不代表未发生。")
    lineage = []
    for ep in ds["_entries"]:
        at = ep["episodeId"]
        lineage.append({"episodeId":at,"cells":{f:dict(reason=c["reason"],
            traceId=fingerprint([ds["datasetId"],at,f,c])[:20]) for f,c in ep["_trace"].items()}})
    return {**dictionary,"reasons":REASONS}, lineage
