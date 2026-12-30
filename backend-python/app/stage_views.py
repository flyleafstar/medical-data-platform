"""总览和下钻共用同一个项目范围。只有接入、完成治理、复核通过才能留存版本。"""
from copy import copy
import json

from app import lab_pages, note_checks, stage_versions
from app.batch_index import fingerprint
from app.governance import RequestError
from app.project_scope import Plan, ProjectIndex
from app.reports import scope_for

KEYS = ("stage", "stageBatch", "stageVersion", "scopeDigest")
STAGES = ("intake", "govern", "fusion")


def enabled(ctl):
    return bool(ctl.space and not ctl.oncology and ctl.space["duty"] in ("OWNER", "GOVERN", "REVIEW")
                and "study" not in json.loads(ctl.space["scope"])["fields"])


def issues(ctl, sources, scope):
    from app.intake_review import inspect_fields, issue_reader
    if "labs" not in scope["fields"]:
        return []
    fields = inspect_fields(ctl)
    if not fields:
        return []
    read = issue_reader(ctl, fields)
    result = []
    for row in ctl.conn.execute("""SELECT h.*,d.status FROM intake_holds h LEFT JOIN intake_decisions d
            ON h.tenant_id=d.tenant_id AND h.decision=d.id WHERE h.tenant_id=? ORDER BY h.rowid""", (ctl.tid,)):
        if row["batch_id"] not in sources or row["status"] in ("LINKED", "PATIENT_ONLY"):
            continue
        result.append(read(row))
    return result


def materialize(ctl, stage, names, refs, *, pages=None):
    from app.stage_events import events
    from app.stage_fields import project
    from app.stage_intake import original
    from app.lab_reports import provenance

    scope = scope_for(ctl)
    if not scope:
        raise RequestError(403, "当前项目没有可查看范围")
    if pages and (pages.tid != ctl.tid or stage != "intake" or refs is not None):
        raise RequestError(409, "检验索引与当前接入范围不符")
    sources = set(names)
    state = pages.state if pages else ctl.clinical_state()
    # 独立检验批次也需保留就诊锚点。按批定位后只在 original 中展开一次检验原值。
    deferred = {key for key, in ctl.conn.execute("""SELECT DISTINCT syxh FROM raw_labs
        WHERE tenant_id=? AND batch_id IN (SELECT value FROM json_each(?))""",
        (ctl.tid,json.dumps(sorted(sources))))} if pages else set()
    rows = events(ctl, sources, refs, scope, fused=stage=="fusion", state=state, deferred=deferred)
    images = {(s["batchId"],s["imageOccurrenceId"]):s for e in rows for s in e["pacsSeriesList"]}
    timelines = {e["episodeId"] for e in rows if e.get("alignmentMethod")=="STUDY_TIMELINE"}
    if stage == "intake":
        # 独立检验批次可用已核对就诊的科室做授权判断，不能把该次就诊并入本批。
        departments = {e["episodeId"]:e["deptName"] for e in rows}
        rows = original(ctl, rows, sources, pages=pages)
        for ep in rows:
            ep.setdefault("deptName", departments.get(ep["episodeId"],""))
    notes = note_checks.current(ctl) if stage != "intake" else {}
    status = {r["noteChunkId"]:note_checks.status(ep,r,notes) for ep in rows for r in ep["emrNotes"]
              if r["noteChunkId"] in notes}
    rows = project(ctl, rows, scope, stage)
    # 仅凭同批、同序列的已脱敏检查分组和正文配对，不把原始 UID 写进版本。
    visible = scope["fields"]
    pixels = {"episodeId","modalityCode","instanceSliceCount"} <= set(visible.get("images", ()))
    for ep in rows:
        if ep["episodeId"] in timelines:
            ep["alignmentMethod"] = "STUDY_TIMELINE"
        for item in ep["pacsSeriesList"]:
            raw = images.get((item["batchId"],item["imageOccurrenceId"]),{})
            if uid := raw.get("studyInstanceUid"):
                item["studyInstanceUid"] = fingerprint([ctl.tid,item["batchId"],uid])
            item["hasPixels"] = pixels and bool(raw.get("hasPixels"))
            if "deidCleanText" in visible.get("notes", ()):
                item.update({k:raw.get(k,"") for k in ("findings","impression")})
    labs = {r["measurementId"] for ep in rows for r in ep["lisDetails"]}
    evidence = {}
    if labs:
        fields = scope["fields"].get("labs", ())
        keep = {"line", "source", "kind", "group"}
        for k, name in (("measureTimeShifted","clock"), ("localItemName","publicLabel"),
                        ("abnormalFlag","flagSource"), ("specimen","specimen")):
            if k in fields:
                keep.add(name)
        evidence = {k:{n:v for n,v in meta.items() if n in keep} for k,meta in provenance(ctl).items() if k in labs}
    checks = {r["noteChunkId"]: dict(source=note_checks.source(ep,r),status=status[r["noteChunkId"]])
              for ep in rows for r in ep["emrNotes"] if r["noteChunkId"] in status}
    orphans = []
    if stage != "fusion":
        domains = {"LIS":"labs","EMR":"notes","PACS":"images"}
        orphans = [dict(recordId=fingerprint([ctl.tid,r["recordId"]]), modality=r["modality"],
                        reason=r["reason"], batchId=r["batchId"]) for r in state["orphanRecords"]
                   if r["batchId"] in sources and domains.get(r["modality"]) in scope["fields"]]
    from app import patient_labs
    independent = []
    if stage!="fusion" and (fields := patient_labs.fields(ctl)):
        independent = [r for r in patient_labs.visible(ctl,fields) if r["batchId"] in sources]
    from app.associations import kept_assets
    detached = {ep["episodeId"] for ep in rows if ep["_independent"]}
    return dict(episodes=rows, orphanRecords=orphans, reports=evidence, checks=checks, patientLabs=independent,
                patientAssets=kept_assets(ctl,scope,detached) if detached else {},
                issues=[] if stage=="fusion" else issues(ctl,sources,scope),
                sources=[dict(id=k,name=v) for k,v in names.items()])


def capture(ctl, stage, batch, plan=None):
    if not enabled(ctl):
        return
    if stage=="intake":
        name, = ctl.conn.execute("SELECT package_name FROM import_batches WHERE tenant_id=? AND batch_id=?",
                                 (ctl.tid,batch)).fetchone()
        payload = materialize(ctl, stage, {batch:name}, None)
    else:
        name = plan.gov["name"]
        names = {k:plan.idx.items[k]["name"] for k in plan.gov["sources"]}
        payload = materialize(ctl,stage,names,plan.target if stage=="fusion" else plan.total)
    return stage_versions.save(ctl,stage,batch,name,payload)


def catalog(ctl):
    # 未绑定治理批次时只需接入目录。治理及复核签名始终核对完整值。
    bound, = ctl.conn.execute("SELECT governance_id FROM research_projects WHERE tenant_id=? AND project_id=?",
                              (ctl.tid,ctl.space["project_id"])).fetchone()
    scope = json.loads(ctl.space["scope"])
    restricted = any(scope.get(k) for k in ("variables", "start", "end"))
    pages = None if bound or restricted else lab_pages.overview(ctl)
    idx = ProjectIndex(ctl, state=pages.state if pages else None)
    plan = Plan(idx,idx.projects[ctl.space["project_id"]])
    inputs = {k:v["name"] for k,v in idx.items.items() if v["step"]=="ingest" and not v["inactive"]}
    gov = plan.gov
    governed = bool(gov and not gov["inactive"] and not gov["stale"] and plan.active and
                    all(j["phase"] in ("FUSION","REVIEW") and j["state"]!="OUTDATED" for j in plan.active))
    default = "fusion" if plan.ready else "govern" if governed else "intake"
    return dict(inputs=inputs, gov=gov, default=default, governed=governed, ready=plan.ready,
                govern=plan.total, fusion=plan.target, pages=pages)


def select(ctl, body, *, dashboard=False):
    """只为本次读取选择数据，授权与项目状态由请求入口逐次检查。"""
    args = {k:body.pop(k) for k in KEYS if k in body}
    if not args and (not dashboard or body.get("batchId") or not enabled(ctl)):
        return ctl, None
    if not enabled(ctl):
        raise RequestError(403,"当前项目或岗位不可查看数据阶段")
    if any(not isinstance(v,str) or len(v)>128 or v.strip()!=v for v in args.values()) or (
            args and args.get("stage") not in STAGES) or body.get("batchId") or body.get("cohort") or (
            "termKey" in body or "datasetId" in body or "split" in body):
        raise RequestError(400,"项目、数据阶段或批次参数不匹配")
    cache = ctl.view
    if "stageCatalog" not in cache:
        cache["stageCatalog"] = catalog(ctl)
    c = cache["stageCatalog"]
    stage = args.get("stage", c["default"])
    intake = stage=="intake"
    gov = c["gov"]
    current = "" if intake or not gov else gov["id"]
    bid = args.get("stageBatch") or current
    version = args.get("stageVersion","")
    names = c["inputs"]
    batches = dict(names) if intake else {current:gov["name"]} if current else {}
    for row in stage_versions.batches(ctl,stage):
        batches.setdefault(row["id"],row["name"])
    if bid and bid not in batches or version and not bid:
        raise RequestError(404,"当前项目和阶段没有此批次")
    history = stage_versions.versions(ctl,stage,bid) if bid else []
    live = bool((bid in names if bid else names) if intake else
                bid==current and (c["ready"] if stage=="fusion" else c["governed"]))
    if not live and bid and bid!=current and not version and history:
        version = history[0]["id"]
    saved = next((v for v in history if v["id"]==version),None)
    if version and not saved:
        raise RequestError(404,"当前批次没有此版本，请重新选择")
    available = bool(saved or live)
    message = ""
    if not available:
        message = {"intake":"当前没有可用接入记录。","govern":"此批次尚未完成有效治理，请先核对治理任务。",
                   "fusion":"此批次尚未通过有效的融合复核。完成统一复核后，在这里查看融合成果。"}[stage]
    elif not version and bid and not history:
        message = "仅显示当前可核验的数据。此批次未留存该阶段的历史内容。"
    key = stage, bid, version
    if cache.get("stageKey") != key:
        if not available:
            data = dict(episodes=[], orphanRecords=[], reports={}, checks={}, issues=[], sources=[], patientLabs=[])
        elif saved:
            from app import patient_labs
            from app.dataset_service import public_lab_concept

            data = stage_versions.load(ctl,stage,bid,version)
            # 旧版本曾把数字和比较式混入定性列。只裁剪验签后的读取副本。
            fields = scope_for(ctl)["fields"].get("labs", ())
            if data.get("patientLabs"):
                data["patientLabs"] = patient_labs.project_results(data["patientLabs"], patient_labs.fields(ctl))
            for ep in data["episodes"]:
                if "valueAsNumber" not in fields:
                    for lab in ep["lisDetails"]:
                        lab["valueAsNumber"] = None
                        lab["valueAsConcept"] = (public_lab_concept(lab.get("valueAsConcept"))
                                                 if "valueAsConcept" in fields else None)
                for series in ep["pacsSeriesList"]:
                    series["hasPixels"] = False
        elif intake:
            data = materialize(ctl,stage,{bid:names[bid]} if bid else names,None,pages=c["pages"])
        else:
            data = materialize(ctl,stage,{k:names[k] for k in gov["sources"]},c[stage])
        digest = fingerprint([ctl.tid, key, available, data])
        cache.update(stageKey=key,stageRead=dict(clinical=data, digest=digest))
    view = cache["stageRead"]
    if not dashboard and (not available or not args.get("scopeDigest")):
        raise RequestError(409, "请从当前数据视图打开明细")
    if "scopeDigest" in args and args["scopeDigest"] != view["digest"]:
        raise RequestError(409, "查看范围已变化，请刷新后重新打开明细")
    info = dict(stage=stage,stageBatch=bid,stageVersion=version,available=available,message=message,live=live,
                versions=history, selectedVersionLabel=saved["name"] if saved else "当前数据",
                sources=view["clinical"]["sources"],defaultStage=c["default"],digest=view["digest"],
                batches=[dict(id=k,name=v) for k,v in batches.items()])
    scoped = copy(ctl)
    scoped.stage = info
    scoped.stage_view = view
    scoped.unlinked_events = {e["episodeId"] for e in view["clinical"]["episodes"] if e.get("_independent")}
    return scoped, info
