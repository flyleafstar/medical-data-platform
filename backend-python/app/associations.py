"""Keep independent records intact. A reviewed association only changes the working projection."""
from collections import Counter, defaultdict
import json

from app.batch_index import fingerprint
from app.batch_service import conflict, option, page_of
from app.crypto_utils import now_str, patient_offset, shift_date_str
from app.governance import RequestError, required_text
from app.asset_events import historical
from app.identity import assignments, conflicted, episode_id, person
from app.intake import token
from app.intake_gate import is_missing
from app.visit_window import policy_for, bounds, position

DOMAINS = {"独立影像索引":"PACS", "独立影像检查":"PACS", "独立文书":"EMR","独立病理或图像资料":"SLIDE"}
FIELDS = {"PACS":"images","EMR":"notes","SLIDE":"slides"}
BASIS = ("来源检查申请与就诊一致", "原始报告与就诊记录互证", "来源系统已确认归属")
KEEP = ("仅能确认患者", "未能核实就诊", "原关联依据已撤回")


def inventory(conn, tid):
    visits = conn.execute("""SELECT v.*,t.discharged,b.archived FROM raw_visits v
        LEFT JOIN visit_times t USING(tenant_id,syxh)
        LEFT JOIN work_batches b ON v.tenant_id=b.tenant_id AND v.batch_id=b.item_id
        WHERE v.tenant_id=? ORDER BY v.admit_date,v.syxh""",(tid,)).fetchall()
    legacy = historical(conn,tid)
    visits.extend(legacy.values())
    policies = conn.execute("SELECT * FROM fusion_policies WHERE tenant_id=? ORDER BY policy_id",(tid,)).fetchall()
    groups, unresolved = assignments(conn,tid,visits)
    conflicts = conflicted(conn,tid,groups)
    studies,explicit,items = {},defaultdict(set),{}
    real = {v["syxh"] for v in visits if v["channel"]!="ASSET"}
    for uid,key,rid in conn.execute("SELECT study_uid,syxh,pacs_id FROM raw_pacs_series WHERE tenant_id=? ORDER BY pacs_id",(tid,)):
        if key in real:
            explicit[uid].add(key)
        elif key or ("PACS",rid) in legacy:
            key = key or legacy["PACS",rid]["syxh"]
            studies[key] = uid
            items.setdefault(episode_id(tid,key),rid)
    for key,rid in conn.execute("SELECT syxh,doc_id FROM raw_emr_docs WHERE tenant_id=? ORDER BY doc_id",(tid,)):
        if key not in real and (key or ("EMR",rid) in legacy):
            items.setdefault(episode_id(tid,key or legacy["EMR",rid]["syxh"]),rid)
    for key,rid in conn.execute("SELECT episode_id,slide_id FROM pathology_slides WHERE tenant_id=? ORDER BY page_number",(tid,)):
        items.setdefault(key,rid)
    split = defaultdict(set)
    for digest,rows in groups.items():
        for v in rows:
            split[v["id_card"]].add(digest)
    result = {}
    for digest,rows in groups.items():
        offset = patient_offset(digest)
        stays = [v for v in rows if v["channel"] not in ("ASSET","MIMIC_IV") and not v["archived"] and v["admit_date"]
                 and not is_missing(v["id_card"]) and episode_id(tid,v["syxh"]) not in unresolved]
        for r in rows:
            if r["channel"]!="ASSET" or r["source_table"] not in DOMAINS:
                continue
            key,day = episode_id(tid,r["syxh"]),r["admit_date"]
            domain = DOMAINS[r["source_table"]]
            identified = (not is_missing(r["id_card"]) and key not in unresolved and
                          len(split[r["id_card"]])==1 and person(digest) not in conflicts)
            study = studies.get(r["syxh"])
            source = explicit.get(study)
            candidates = []
            for v in stays if identified else ():
                if source and source!={v["syxh"]}:
                    continue
                start,end,before,after = bounds(v,policy_for(v["dept_name"],policies),domain)
                if v["visit_type"]=="INPATIENT" and not v["discharged"]:
                    continue
                label = position(day,(start,end,before,after))
                if label:
                    candidates.append(dict(episodeId=episode_id(tid,v["syxh"]),batchId=v["batch_id"],label=label,
                        start=shift_date_str(start,offset),end=shift_date_str(end,offset) if end else "",
                        before=before,after=after))
            row = dict(asset=key,item=items.get(key,""),batchId=r["batch_id"],domain=domain,personId=person(digest) if identified else "",
                       date=shift_date_str(day,offset) if day else "",candidates=candidates,archived=bool(r["archived"]))
            if study:
                row["study"] = fingerprint([tid,study])
            result[key] = row
    return result


def latest(conn,tid):
    return {r["asset"]:r for r in conn.execute("""SELECT * FROM asset_decisions
        WHERE tenant_id=? AND status IN ('APPROVED','RECHECK') ORDER BY id""",(tid,))}


def valid(row,decision):
    return row and not row["archived"] and decision["status"]=="APPROVED" and decision["digest"]==fingerprint(row)


def source(row,fields):
    date = ("studyDateShifted" if row["domain"]=="PACS" else "anchorEventDate") in fields
    item = row["item"] if row["domain"]!="EMR" or "deidCleanText" in fields else ""
    return dict(asset=row["asset"],domain=row["domain"],batchId=row["batchId"],item=item,date=row["date"] if date else "")


def kept_assets(ctl,scope,selected=None):
    if not ctl.space or not scope or any(scope[k] for k in ("start","end","department")):
        return {}
    kept = [d for d in latest(ctl.conn,ctl.tid).values() if d["basis"]==KEEP[0] and not d["target"]
            and (selected is None or d["asset"] in selected)]
    if not kept:
        return {}
    rows = inventory(ctl.conn,ctl.tid)
    result = defaultdict(list)
    for decision in kept:
        row = rows.get(decision["asset"])
        if valid(row,decision) and row["personId"]:
            fields = scope["fields"].get(FIELDS[row["domain"]],())
            if {"personId","episodeId"}.issubset(fields):
                result[row["personId"]].append(dict(source(row,fields),decision=decision["id"]))
    return result


def patient_assets(ctl,patient,scope):
    assets = ctl.clinical_state().get("patientAssets",{}) if ctl.stage else kept_assets(ctl,scope)
    return sorted(assets.get(patient,()),key=lambda r:r["date"],reverse=True)


def reviewed(conn,tid):
    prior = latest(conn,tid)
    if not prior:
        return {}
    rows = inventory(conn,tid)
    return {key:d["target"] for key,d in prior.items() if d["target"] and valid(rows.get(key),d)}


def recheck(ctl):
    prior = latest(ctl.conn,ctl.tid)
    if not prior:
        return
    rows = inventory(ctl.conn,ctl.tid)
    for key,d in prior.items():
        if d["status"]=="APPROVED" and not valid(rows.get(key),d):
            ctl.conn.execute("UPDATE asset_decisions SET status='RECHECK' WHERE id=?", (d["id"],))
            ctl.audit("ASSOCIATION_RECHECK",str(d["id"]),dict(asset=key,batchId=d["batch_id"]))


def handle(ctl,body):
    from app.project_scope import ProjectIndex
    c,tid,actor = ctl.conn,ctl.tid,ctl.actor
    action = option(body,"action",("list","propose","approve","return"),"list")
    scope = json.loads(ctl.space["scope"])
    if scope["department"] or scope["start"] or scope["end"]:
        raise RequestError(403,"当前项目有科室或日期限制，独立资料无法按就诊范围核验")
    project = ctl.space["project_id"]
    gid = c.execute("SELECT governance_id FROM research_projects WHERE tenant_id=? AND project_id=?",
                    (tid,project)).fetchone()[0]
    if not gid or gid!=body.get("batchId"):
        conflict("当前治理批次已变化，请重新选择")
    records = inventory(c,tid)
    if not records and action=="list":
        return dict(page_of([],body),counts={})
    batch = ProjectIndex(ctl).items[gid]
    allowed = set(batch["sources"])
    previous = latest(c,tid)
    authors = {r[0] for r in c.execute("SELECT user_id FROM project_members WHERE tenant_id=? AND duty IN ('OWNER','GOVERN')",(tid,))}
    linked = defaultdict(dict)
    for key,d in previous.items():
        current = records.get(key)
        if valid(current,d) and d["target"] and current.get("study"):
            linked[current["study"]][key] = d["target"]
    log = defaultdict(list)
    for item in c.execute("SELECT * FROM asset_decisions WHERE tenant_id=? ORDER BY id DESC",(tid,)):
        log[item["asset"]].append(item)
    output = []
    for ref,row in records.items():
        if row["batchId"] not in allowed:
            continue
        domain = FIELDS[row["domain"]]
        fields = scope["fields"].get(domain,())
        if not {"personId","episodeId"}.issubset(fields):
            continue
        history = log[ref]
        last = history[0] if history else None
        pending = last and last["status"]=="PENDING"
        prior = previous.get(ref)
        target = prior["target"] if prior and valid(row,prior) else ""
        status = ("PENDING" if pending else "LINKED" if target else "RECHECK" if prior and not valid(row,prior)
                  else "KEPT" if prior else "CANDIDATE" if row["candidates"] else "INDEPENDENT")
        proof = token([tid,gid,actor.id,row,last["id"] if last else None,status,sorted(allowed)])
        can_visit = {"personId","episodeId"}.issubset(scope["fields"].get("visits",()))
        choices = [v for v in row["candidates"] if v["batchId"] in allowed and can_visit]
        other = {eid for key,eid in linked.get(row.get("study"),{}).items() if key!=ref}
        outside = len(choices)!=len(row["candidates"])
        public = source(row,fields)
        dates = "anchorEventDate" in scope["fields"].get("visits",())
        shown = [dict(v,start=v["start"] if dates else "",end=v["end"] if dates else "",
                      label=v["label"] if dates and public["date"] else "时间窗内")
                 for v in choices if not other or other=={v["episodeId"]}]
        active = not batch["inactive"] and not row["archived"]
        can_review = bool(pending and actor.reviewer and actor.id!=last["author"])
        allowed_ids = {v["episodeId"] for v in shown}
        stale = bool(pending and (last["author"] not in authors or outside or last["digest"]!=fingerprint(row)
                     or last["target"] and last["target"] not in allowed_ids))
        moves = [dict(id=d["id"],status=d["status"],basis=d["basis"],target=d["target"] if d["target"] in allowed_ids else "",
                      hidden=bool(d["target"] and d["target"] not in allowed_ids),
                      created=d["created"],reviewed=d["reviewed"]) for d in history]
        output.append(dict(public,personId=row["personId"],candidates=shown,history=moves,proof=proof,status=status,
                           target=target if target in allowed_ids else "",outside=outside,
                           canReview=can_review,canPropose=bool(active and actor.editor and not pending and not outside),stale=stale))
        if action=="list" or body.get("asset")!=ref:
            continue
        if body.get("proof")!=proof:
            conflict("患者、候选就诊或复核状态已变化，请刷新")
        if action=="propose":
            if not active or pending or not actor.editor:
                raise RequestError(403,"请由项目负责人或治理人员提交，待审期间不可重复操作")
            target_id = required_text(body,"target",0,64)
            if outside or target_id and target_id not in allowed_ids:
                conflict("只能选择同患者且纳入当前治理范围的候选就诊")
            if target_id and target_id==target:
                conflict("该资料已关联至所选就诊")
            basis = option(body,"basis",BASIS if target_id else KEEP)
            if basis==KEEP[0] and not row["personId"]:
                raise ValueError("尚未核实患者，不能选择仅确认患者")
            ident = c.execute("""INSERT INTO asset_decisions(tenant_id,batch_id,asset,target,digest,basis,author,created)
                 VALUES (?,?,?,?,?,?,?,?)""",(tid,row["batchId"],ref,target_id,fingerprint(row),basis,actor.id,now_str())).lastrowid
            result = "PENDING"
        else:
            if not can_review:
                raise RequestError(403,"请由另一名项目审核人复核")
            if action=="approve" and (stale or not active):
                conflict("来源或归属依据已变化，请先退回")
            ident = last["id"]
            result = "APPROVED" if action=="approve" else "RETURNED"
            c.execute("UPDATE asset_decisions SET status=?,reviewer=?,reviewed=? WHERE id=?",
                      (result,actor.id,now_str(),ident))
            if result=="APPROVED" and last["target"]!=target:
                c.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)",(tid,last["author"]))
                ctl.changed("ASSOCIATION")
        ctl.audit("ASSOCIATION_"+result,str(ident),dict(batchId=gid,asset=ref))
        return dict(id=ident,status=result)
    if action!="list":
        raise RequestError(404,"本批次未找到可操作的独立资料")
    counts = Counter(r["status"] for r in output)
    selected = option(body,"status",{"","CANDIDATE","PENDING","RECHECK","LINKED","INDEPENDENT","KEPT"})
    query = required_text(body,"query",0,80).casefold() if "query" in body else ""
    result = [r for r in output if (not selected or r["status"]==selected)
              and query in (r["asset"]+" "+r["personId"]).casefold()]
    result.sort(key=lambda r:(r["status"] not in ("PENDING","RECHECK"),r["date"],r["asset"]))
    return dict(page_of(result,body),counts=counts,basis=BASIS,keep=KEEP)
