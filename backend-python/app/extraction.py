"""Project cohorts store membership. Only an explicit projection becomes an immutable snapshot."""
import datetime as dt
import json
import math
import uuid

from app import project_labels, research_table, snapshots, stay_cohort, variable_sources
from app.stay_cohort import in_window
from app.lab_conditions import delivery, same_test, check_profile
from app.batch_index import fingerprint
from app.batch_service import conflict, option, page_of
from app.crypto_utils import now_str
from app.dataset_service import published_episode, save_selected_dataset
from app.governance import RequestError, required_text
from app.project_scope import Plan, ProjectIndex

# Fields allowed for both predicates and projection. No raw identifiers, paths or source files.
FIELDS = {
    "visits": "personId episodeId anchorEventDate deptName patientGender patientAgeBand primaryIcd10Code primaryIcd10Name primaryProcIcd9 primaryProcName",
    "labs": "personId episodeId measureTimeShifted localCode localItemName valueAsNumber valueAsConcept unitStd loincCode loincStdName specimen method rangeLow rangeHigh abnormalFlag alignmentSource",
    "notes": "personId episodeId anchorEventDate noteDomain deidCleanText",
    "images": "personId episodeId studyDateShifted modalityCode bodyPartStdName lateralityStd instanceSliceCount alignmentSource pixelDeidVerified pixelCopyId",
    "slides": "personId episodeId anchorEventDate widthPx heightPx pageNumber pageCount",
    "study": "personId sex age_band stage outcome event_count followups has_diagnosis has_drug has_surgery has_radiation has_path",
}
SCHEMA = {k: v.split() for k,v in FIELDS.items()}
DETAIL = {"labs": ("lisDetails", "measurementId"), "images": ("pacsSeriesList", "imageOccurrenceId"),
          "notes": ("emrNotes", "noteChunkId"), "slides": ("sourceImages", "slideId")}


def columns(values, allowed):
    if not isinstance(values, list) or not values or any(not isinstance(f, str) or f not in allowed for f in values):
        raise ValueError("请明确选择项目获准的字段")
    if len(set(values)) != len(values):
        raise ValueError("字段重复")
    return values


def dates(data):
    start, end = data.get("start", ""), data.get("end", "")
    for value in (start, end):
        if not isinstance(value, str) or value and dt.date.fromisoformat(value).isoformat() != value:
            raise ValueError("请输入有效日期")
    if start and end and start > end:
        raise ValueError("开始日期不能晚于结束日期")
    return start, end


def limits(data):
    if not isinstance(data, dict) or set(data) - {"fields","department","start","end","variables"}:
        raise ValueError("请指定申请使用的数据范围")
    fields = data.get("fields")
    if not isinstance(fields, dict) or not fields or not fields.keys() <= SCHEMA.keys():
        raise ValueError("请明确可使用的记录类型")
    for k, names in fields.items():
        columns(names, SCHEMA[k])
    start, end = dates(data)
    department = required_text(data, "department", 0, 80) if "department" in data else ""
    if "study" in fields and (start or end or department or len(fields) != 1):
        raise ValueError("专题项目独立立项，按研究自身的时间口径取数")
    scope = {"fields":fields,"start":start,"end":end,"department":department}
    if "variables" in data:
        stay_cohort.authorize(scope)
        scope["variables"] = columns(data["variables"], variable_sources.GRANTS)
    return scope


def rule(data, scope):
    if not isinstance(data, dict) or set(data) - {"domain","code","unit","minimum","maximum","query","start","end","encounter","profile"}:
        raise ValueError("请核对入组规则")
    domain = option(data, "domain", scope["fields"])
    start, end = dates(data)
    if domain == "study" and (start or end):
        raise ValueError("专题数据仅按原研究队列筛选")
    q = {"domain": domain, "start": start, "end": end}
    if start and start < scope["start"] or end and scope["end"] and end > scope["end"]:
        raise ValueError("筛选日期超出项目批准范围")
    if "query" in data:
        q["query"] = required_text(data, "query", 0, 120)
    for k, field in (("code","localCode"),("unit","unitStd"),("minimum","valueAsNumber"),("maximum","valueAsNumber")):
        if k not in data:
            continue
        if field not in scope["fields"][domain]:
            raise ValueError("不能用未批准的字段筛选")
        if k in ("code","unit"):
            q[k] = required_text(data, k, 1, 80)
        elif type(data[k]) in (int, float) and math.isfinite(data[k]):
            q[k] = data[k]
        else:
            raise ValueError("数值范围有误")
    if ("minimum" in q or "maximum" in q) and not ("unit" in q and "code" in q):
        raise ValueError("比较检验数值前请指定项目编码和单位")
    if q.get("minimum", -math.inf) > q.get("maximum", math.inf):
        raise ValueError("下限不能超过上限")
    if "encounter" in data:
        q["encounter"] = stay_cohort.validate(data["encounter"], q, scope)
        if "profile" in data:
            q["profile"] = required_text(data, "profile", 20, 20)
    elif "profile" in data:
        raise ValueError("请按住院选择检测条件")
    return q


def matches(row, date, spec):
    if not in_window(date, spec):
        return False
    if spec.get("code") and row.get("localCode") != spec["code"]:
        return False
    if spec.get("unit") and row.get("unitStd") != spec["unit"]:
        return False
    if "minimum" in spec or "maximum" in spec:
        value = row.get("valueAsNumber")
        if value is None or not spec.get("minimum", -math.inf) <= value <= spec.get("maximum", math.inf):
            return False
    return not spec.get("query") or any(spec["query"].casefold() in str(v).casefold()
                                        for v in row.values() if v is not None)


def records(idx, key, domain, scope, sources, selected=None):
    """Yield only approved values from source batches covered by this review."""
    x = idx.x
    ep = x.cases[key]
    if idx.ctl.oncology:
        if domain == "study":
            yield key, "", {f: key if f == "personId" else ep[f] for f in scope["fields"][domain]}
        return
    if domain == "study" or scope["department"] and scope["department"] != ep.get("deptName"):
        return
    # A frozen version rechecks only its selected rows. Cohort matching still sees the full visit.
    if domain != "labs":
        ep = {**ep, "lisDetails": []}
    elif selected is not None:
        ep = {**ep, "lisDetails": [r for r in ep["lisDetails"] if r["measurementId"] in selected]}
    public = published_episode(ep, lab_fields=scope["fields"].get("labs", ()))
    if domain == "visits":
        items = [(key, public)] if ep.get("batchId") in sources and ep.get("visitTypeStd") != "独立资料" else []
    else:
        group, ident = DETAIL[domain]
        if domain == "slides":
            items = ((r[ident],r) for r in ep[group] if x.slide_sources.get(r[ident]) in sources)
        else:
            allowed = {r[ident] for r in ep[group] if r.get("batchId") in sources}
            items = ((r[ident],r) for r in public[group] if r[ident] in allowed)
    for rid, item in items:
        date = item.get("measureTimeShifted") or item.get("studyDateShifted") or public.get("anchorEventDate")
        if in_window(date, scope):
            yield rid, date, {f: item.get(f, public.get(f)) for f in scope["fields"][domain]}


def population(ctl, members, indexed):
    # Each unlinked file has its own placeholder identity for storage only.
    unlinked = len(ctl.unlinked_events.intersection(members))
    return {"patients":indexed - unlinked, "events":len(members), "unlinked":unlinked}


def basic(ctl, plan, scope, criteria, preview):
    members, patients, count = [], set(), 0
    if "minimum" in criteria or "maximum" in criteria:
        pair = criteria["code"], criteria["unit"]
        cases = (plan.idx.x.cases[k] for k in plan.target if not scope["department"]
                 or plan.idx.x.cases[k].get("deptName")==scope["department"])
        check_profile(stay_cohort.items_for(cases, scope, plan.gov["sources"], pair), *pair)
    for key in sorted(plan.target):
        hits = sum(matches(r, d, criteria) for _,d,r in records(
            plan.idx, key, criteria["domain"], scope, plan.gov["sources"]))
        if hits:
            members.append(key)
            patients.add(key if ctl.oncology else plan.idx.x.cases[key]["personId"])
            count += hits
    if not count:
        raise ValueError("没有命中已通过复核且在授权范围内的记录")
    counts = population(ctl, members, len(patients))
    data = {"criteria":criteria, **counts, "hits":count}
    if preview:
        ctl.audit("COHORT_PREVIEW", plan.id, counts)
    return data, members


def find_cohort(ctl, plan, body, scope, preview):
    if preview and body.get("view")=="variable-options":
        return variable_sources.catalog(ctl,plan,scope)
    if preview and body.get("view") == "items":
        return stay_cohort.options(ctl, plan, scope)
    criteria = rule(body.get("criteria"), scope)
    if "encounter" in criteria:
        data, members = stay_cohort.screen(ctl, plan, scope, criteria, body, preview)
    else:
        data, members = basic(ctl, plan, scope, criteria, preview)
    if preview:
        return data
    name = required_text(body, "name", 1, 80)
    if ctl.conn.execute("SELECT 1 FROM project_cohorts WHERE tenant_id=? AND name=?", (ctl.tid,name)).fetchone():
        conflict("名单名称已存在，请另存新版")
    key = "LIST_" + uuid.uuid4().hex
    ctl.conn.execute("INSERT INTO project_cohorts VALUES (?,?,?,?,?,?,?,?)",
                     (ctl.tid,key,name,json.dumps(data),plan.proof,json.dumps(members),now_str(),ctl.actor.name))
    ctl.audit("COHORT_SAVED", key, data)
    return {"id":key, "name":name, **data}


def project_rows(idx, members, scope, spec, criteria, sources, keep=None):
    """Group projected rows by event. Row keys and linkage stay inside the protected manifest."""
    domain, fields, mode = spec["domain"], spec["fields"], spec["rows"]
    if domain == "labs" and not set(fields).issubset(scope["fields"].get("labs", ())):
        conflict("检验字段授权范围已变化，请按当前范围重新取数")
    screening = "encounter" in criteria
    if screening:
        stay_cohort.authorize(scope)
        times, source = stay_cohort.timing(idx.ctl, sources, criteria)
        if criteria.get("timeSource", "") != source:
            conflict("住院或检验时间依据已变化，请重新入组")
    for key in members:
        if key not in idx.x.valid:
            conflict("原成员已不再通过质控，请重新核验")
        ep = idx.x.cases[key]
        if screening:
            decision, values, hits = stay_cohort.assess(ep, scope, sources, criteria, times)
            if not hits:
                conflict("住院取值依据已变化，请重新入组")
        elif keep is not None and mode != "hit" and not any(
            matches(r, d, criteria) for _, d, r in records(idx, key, criteria["domain"], scope, sources)
        ):
            conflict("原入组条件已不满足，请按最新资料重新入组")
        pairs = {}
        same = {r["measurementId"] for r in ep["lisDetails"] if same_test(r, criteria)} if mode=="item" else set()
        selected = keep[key] if keep is not None else None
        for rid, date, row in records(idx, key, domain, scope, sources, selected):
            if selected is not None and rid not in selected:
                continue
            if mode == "hit" and (rid not in hits if screening else not matches(row, date, criteria)):
                continue
            if mode == "item" and rid not in same:
                continue
            if in_window(date, spec):
                if "pixelCopyId" in fields and not row.get("pixelCopyId"):
                    conflict("所选序列存在未复核或已撤销的像素副本，请先逐帧复核或去掉副本字段")
                pairs[rid] = {f: row[f] for f in fields}
        if pairs:
            entry = {"episodeId":key, "personId":key if idx.ctl.oncology else ep["personId"],
                     "_selected":dict(sorted(pairs.items()))}
            if screening:
                entry["_decision"] = fingerprint([decision, values])
            revisions = set()
            if domain == "visits":
                if any(f.startswith("primaryIcd") for f in fields):
                    revisions.add(ep.get("diagnosisRevision"))
                if any(f.startswith("primaryProc") for f in fields):
                    revisions.add(ep.get("procedureRevision"))
            elif domain == "labs" and {"loincCode","loincStdName","specimen","method"}.intersection(fields):
                revisions.update(r.get("mappingRevision") for r in ep["lisDetails"] if r["measurementId"] in pairs)
            if any(revisions):
                entry["_mappingRevisions"] = sorted(filter(None, revisions))
            yield entry


def specification(data, scope, criteria):
    if not isinstance(data, dict) or set(data) != {"fields","domain","rows","start","end","period"}:
        raise ValueError("请明确记录、字段与时间范围")
    domain = option(data, "domain", scope["fields"])
    columns(data["fields"], scope["fields"][domain])
    mode = option(data, "rows", ("hit","item","all"))
    if mode != "all" and domain != criteria["domain"]:
        raise ValueError("取其他类型的记录请明确选择入组事件范围")
    if mode == "item" and (domain != "labs" or not criteria.get("code") or not criteria.get("unit")):
        raise ValueError("同项取数需要检验项目编码及单位")
    start, end = dates(data)
    period = option(data, "period", ("event","window"))
    if period == "window" and (not start or not end or domain == "study") or period == "event" and (start or end):
        raise ValueError("请选择同次事件或填写完整日期区间")
    if start and (start < scope["start"] or scope["end"] and end > scope["end"]):
        raise ValueError("取数日期超出项目批准范围")
    return data


def run(ctl, route, body):
    idx = ProjectIndex(ctl)
    pid = ctl.space["project_id"]
    plan = Plan(idx, idx.projects[pid])
    if not plan.ready or body.get("token") != plan.token or body.get("projectId") != pid:
        conflict("治理与融合需要统一复核，或项目已更新，请刷新")
    scope = json.loads(ctl.space["scope"])
    if route in ("POST /projects/cohort", "POST /projects/preview-cohort"):
        return find_cohort(ctl, plan, body, scope, route.endswith("/preview-cohort"))
    key = required_text(body, "cohortId")
    cohort = ctl.conn.execute("SELECT * FROM project_cohorts WHERE tenant_id=? AND cohort_id=?",
                              (ctl.tid,key)).fetchone()
    if not cohort or cohort["evidence"] != plan.proof:
        conflict("入组名单已失效或不属于本项目，请重新选人")
    saved = json.loads(cohort["criteria"])
    criteria = saved["criteria"]
    members = json.loads(cohort["members"])
    if route == "POST /projects/participants":
        if "episodeId" in body:
            if "encounter" not in criteria or body["episodeId"] not in members:
                raise RequestError(404, "这次住院不在当前名单中")
            stay_cohort.authorize(scope)
            check = {**body, "preview": saved["screenProof"], "group": "included"}
            report, _ = stay_cohort.screen(ctl, plan, scope, criteria, check, True)
            return report["page"]
        allowed = scope["fields"][criteria["domain"]]
        fields = [k for k in ("personId","episodeId") if k in allowed]
        if not fields:
            raise RequestError(403, "项目未申请查看患者或事件代号")
        page = page_of(members, body)
        def participant(member):
            patient = member if ctl.oncology else idx.x.cases[member]["personId"]
            values = {"personId":patient, "episodeId":member}
            return {f:values[f] for f in fields}
        ctl.audit("COHORT_OPEN", key, {"page":page["page"]})
        return {**page, "fields":fields, "rows":[participant(m) for m in page["rows"]]}
    selection = body.get("selection")
    study = isinstance(selection,dict) and selection.get("domain")=="analysis"
    if study:
        reviewed = sorted(plan.target)
        if "encounter" in criteria:
            _, current = stay_cohort.screen(ctl,plan,scope,criteria,{"preview": saved["screenProof"]},True)
        else:
            _, current = basic(ctl,plan,scope,criteria,False)
        if current!=members:
            conflict("入组名单与预览不符，请重新选人")
        spec, selected = research_table.project(idx,members,scope,selection,plan.gov["sources"],reviewed)
    else:
        spec = specification(selection,scope,criteria)
        selected = list(project_rows(idx, members, scope, spec, criteria, plan.gov["sources"]))
    if not selected:
        raise ValueError("取数范围内没有可用记录")
    rows = [r for ep in selected for r in ep["_selected"].values()]
    filters = {"projectId":pid, "fromBatch":plan.gov["id"], "batchStep":"govern", "cohortId":key,
               "cohort":plan.gov["cohort"], "criteria":criteria, "selection":spec, "sources":plan.gov["sources"]}
    if study:
        filters["reviewed"] = reviewed
    review = delivery(selected, idx.x.cases, spec, scope) if spec["domain"]=="labs" else None
    if review:
        filters["delivery"] = {k:v for k,v in review.items() if k not in ("groups","blocked")}
    proof = fingerprint([plan.proof,filters,selected])
    if route == "POST /projects/preview-extract":
        ctl.audit("EXTRACT_PREVIEW",key,{"records":len(rows),"fields":spec["fields"]})
        counts = population(ctl, [e["episodeId"] for e in selected], len({e["personId"] for e in selected}))
        if study:
            if "proof" in body and body["proof"]!=proof:
                conflict("取值依据已变化，请重新预览")
            table = research_table.view(ctl,selected,spec,body,key,proof)
            return {**counts,**table,"proof":proof}
        page = {**counts, "total":len(rows), "rows":rows[:10], "fields":spec["fields"], "proof":proof}
        basis = {"batches": filters["sources"]}
        if (spec["domain"] == "labs" and "localItemName" not in spec["fields"]
                and project_labels.REVIEW_FIELDS.issubset(spec["fields"]) and any(e.get("_mappingRevisions") for e in selected[:10])):
            basis["mappings"] = snapshots.basis(ctl.conn, ctl.tid, selected[:10], False, filters)["mappings"]
        return {**page, **project_labels.page(spec, page, selected, basis),
                **({"delivery":review} if review else {})}
    if review and review.get("blocked"):
        conflict(review["blocked"][0])
    if body.get("preview") != proof or body.get("confirm") is not True:
        conflict("请先预览当前清单并核对取数结果")
    name, tag = required_text(body,"name",1,80), required_text(body,"versionTag",1,32)
    if not name.isprintable() or not tag.isprintable():
        raise ValueError("名称和版本号不能包含控制字符")
    ds = save_selected_dataset(ctl.db,ctl.conn,ctl.tid,name,tag,"按批准的项目取数清单冻结",filters,
                               ctl.actor.name,selected)
    did, ts = ds["datasetId"], now_str()
    ctl.conn.execute("INSERT INTO project_versions VALUES(?,?,?,?,?,?)",
                     (ctl.tid,did,pid,plan.proof,ctl.release["version"],ts))
    ctl.conn.execute("""INSERT INTO dataset_releases(tenant_id,dataset_id,frozen_by,manifest_hash,updated_at)
                      VALUES (?,?,?,?,?)""",(ctl.tid,did,ctl.actor.id,ds["stats"]["snapshot"]["sha256"],ts))
    item = idx.catalog.add(did,"dataset",name,[plan.gov["id"]],plan.gov["sources"],ctl.actor.name,ts,
                           refs=set(ds["episodeIds"]),version=tag,cohort=plan.gov["cohort"])
    idx.catalog.save(item,{"custom":True,"parents":[plan.gov["id"]]},"CREATE","按项目取数清单冻结")
    ctl.audit("PROJECT_FREEZE",pid,{"datasetId":did,"cohortId":key,"detail":f"冻结 {name} · {tag}，{len(rows)} 行"})
    return {"projectId":pid,"datasetId":did,"total":len(rows),"revision":1}
