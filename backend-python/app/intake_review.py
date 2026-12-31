"""Quarantine is separate from the clinical tables. Only an independent decision can add links."""
from collections import defaultdict
import json

from app.batch_index import fingerprint
from app.batch_service import option, page_of
from app.crypto_utils import now_str
from app.governance import RequestError, required_text, positive_int
from app.identity import assignments, conflicted, episode_id, person
from app.ingestion_service import insert_lab
from app.intake import token
from app.intake_gate import INVALID, exact_moment as instant, hold_guidance
from app.qc_origin import scope_for
from app import lab_corrections, patient_labs, unlinked_labs

REASONS = {
    "EXACT":"补入的就诊号与患者一致", "UNIQUE":"同患者且精确时刻仅命中一次住院",
    "MULTIPLE":"同时命中多次住院", "OUTSIDE":"采样时刻在住院范围外", "PRECISION":"缺少精确入出院或采样时刻",
    "MISSING":"没有对应患者或就诊", **{key: details[0] for key, details in INVALID.items()},
    "SUMMARY":"汇总值缺逐项时间与单位", "DUPLICATE":"重复测量列与原列相同",
}


def archived_sources(conn, tid):
    return {r[0] for r in conn.execute("SELECT item_id FROM work_batches WHERE tenant_id=? AND archived=1",(tid,))}


def _possible_stay(entry, start, end, at, day):
    """只排除确定不相交的住院，时间倒置或精度不足的候选留待核对。"""
    admitted, discharged = entry[3:]
    if admitted and discharged:
        return discharged < admitted or admitted <= at <= discharged
    if start and end and end < start:
        return True
    after_start = admitted <= at if admitted else not start or start <= day
    before_end = at <= discharged if discharged else not end or day <= end
    return after_start and before_end


def matcher(conn,tid,*,patients=False,anchors=None):
    visits = conn.execute("""SELECT v.id,v.syxh,v.id_card,v.channel,v.visit_type,v.visit_source,v.admit_date,v.discharge_date,
        v.pat_name,v.sex_name,v.birth_date,t.admitted,t.discharged,b.archived FROM raw_visits v
        LEFT JOIN visit_times t USING(tenant_id,syxh)
        LEFT JOIN work_batches b ON b.tenant_id=v.tenant_id AND b.item_id=v.batch_id
        WHERE v.tenant_id=?""",(tid,)).fetchall()
    groups, unresolved = assignments(conn,tid,visits)
    blocked = conflicted(conn,tid,groups)
    archived = archived_sources(conn,tid)
    mimic = {v["syxh"] for v in visits if v["channel"]=="MIMIC_IV"}
    sources = {v["syxh"]:v["visit_source"] for v in visits}
    records, windows, owners = {}, defaultdict(list), defaultdict(set)
    for digest, rows in groups.items():
        for v in rows:
            key, patient = v["syxh"],v["id_card"]
            if not patient or patient.startswith("UNLINKED_") or v["channel"]=="ASSET":
                continue
            owners[patient].add(digest)
            if v["archived"] or episode_id(tid,key) in unresolved:
                continue
            admitted,discharged = (anchors or {}).get(key,(v["admitted"],v["discharged"]))
            start, end = instant(admitted),instant(discharged)
            if start and str(start.date())!=v["admit_date"] or end and str(end.date())!=v["discharge_date"]:
                start = end = None
            entry = (key,episode_id(tid,key),person(digest),start,end)
            records[key] = (patient,entry)
            if v["visit_type"] == "INPATIENT":
                windows[digest].append((entry,v["admit_date"],v["discharge_date"] if discharged else None))

    def match(r):
        kind,patient = r["origin"],r["patient"]
        if kind in ("SUMMARY","DUPLICATE"):
            visit = json.loads(r["payload"]).get("syxh") or r["record_id"].partition(":")[0]
            found = records.get(visit)
            return kind,found[1] if found and found[0]==patient else None
        if kind not in ("WINDOW","VISIT"):
            return kind,None
        if r["batch_id"] in archived:
            return "MISSING",None
        if len(owners[patient])>1:
            return "CONFLICT",None
        is_mimic = r["record_id"].startswith("MIMIC_IV:")
        lab = json.loads(r["payload"])
        source = lab.get("visit_source", "")
        if kind=="VISIT":
            found = records.get(lab["syxh"])
            if not found:
                return "MISSING",None
            owner, entry = found
            if (not patient or owner!=patient or entry[2] in blocked or (entry[0] in mimic)!=is_mimic
                    or source is None or sources[entry[0]] is None
                    or source and sources[entry[0]] and source!=sources[entry[0]]):
                return "CONFLICT",None
            return "EXACT",entry
        candidates = windows.get(next(iter(owners[patient]),None))
        if not candidates:
            return "MISSING",None
        at = instant(r["observed"])
        day = at.date().isoformat() if at else ""
        hits = [v for v,start,end in candidates if not at or _possible_stay(v,start,end,at,day)]
        # 无法定位任何住院时，仍须防止凭异源患者号单独关联患者。
        relevant = hits or [v for v,_,_ in candidates]
        if source is None or any(sources[v[0]] not in ("", source) for v in relevant):
            return "CONFLICT",None
        if not at or any(not v[3] or not v[4] or v[4]<v[3] for v in hits):
            return "PRECISION",None
        if any(v[2] in blocked or (v[0] in mimic)!=is_mimic for v in hits):
            return "CONFLICT",None
        if len(hits)==1:
            return "UNIQUE",hits[0]
        if hits and isinstance(r,dict):
            r["candidates"] = sorted(v[1] for v in hits)
            r["candidate_proof"] = fingerprint(sorted(map(str,hits)))
        return ("MULTIPLE" if hits else "OUTSIDE"),None
    if not patients:
        return match,records
    attach = patient_labs.candidates(tid,groups,owners,records,blocked,archived)
    def with_patient(row):
        kind,target = match(row)
        attach(row,kind)
        return kind,target
    return with_patient,records


def link_failures(conn, tid, *, excluded=False, save_legacy=False):
    """Check old database decisions on read too. Only a new approval can clear a reopened link."""
    if not conn.execute("SELECT 1 FROM intake_decisions WHERE tenant_id=? AND status='LINKED'", (tid,)).fetchone():
        return {}
    match,records = matcher(conn,tid)
    failed, legacy = {}, defaultdict(list)
    for r in conn.execute("""SELECT h.*,d.status,d.kind AS old_kind,d.proof AS group_proof,d.count AS group_count,
            p.proof AS row_proof,p.episode_id,p.decision AS prior,
            l.syxh AS visit,l.pat_id_card AS owner,json_extract(h.payload,'$.lab_id') AS lab_id
        FROM intake_holds h LEFT JOIN intake_decisions d ON d.tenant_id=h.tenant_id AND d.id=h.decision
        LEFT JOIN intake_link_proofs p ON p.tenant_id=h.tenant_id AND p.record_id=h.record_id AND p.decision=(
            SELECT max(decision) FROM intake_link_proofs WHERE tenant_id=h.tenant_id AND record_id=h.record_id)
        LEFT JOIN raw_labs l ON l.tenant_id=h.tenant_id AND l.batch_id=h.batch_id AND l.lab_id=json_extract(h.payload,'$.lab_id')
        WHERE h.tenant_id=? AND (d.status='LINKED' OR p.decision IS NOT NULL) ORDER BY h.record_id""", (tid,)):
        if not excluded and r["status"] in ("EXCLUDED",patient_labs.ACTION):
            continue
        row = dict(r,prior=r["prior"] or r["decision"],
                   episode_id=r["episode_id"] or (episode_id(tid,r["visit"]) if r["visit"] else ""))
        kind, target = match(row) if r["visit"] and r["owner"]==r["patient"] else ("CONFLICT", None)
        item = row,kind,target
        if r["status"]!="LINKED" or not target or target[0]!=r["visit"]:
            failed[r["record_id"]] = item
        if r["status"]=="LINKED":
            if r["row_proof"] is None:
                legacy[r["decision"]].append(item)
            elif r["row_proof"]!=digest([item]):
                failed[r["record_id"]] = item
    # A later overlap can leave the original targets intact. Trust reconstructed rows
    # only when the whole original decision still verifies against its stored digest.
    for items in legacy.values():
        row = items[0][0]
        original = [(r,r["old_kind"],records[r["visit"]][1]) for r,_,_ in items if r["visit"] in records]
        if len(original)!=row["group_count"] or digest(original)!=row["group_proof"]:
            failed.update((i[0]["record_id"],i) for i in items)
        elif save_legacy:
            conn.executemany("INSERT INTO intake_link_proofs VALUES (?,?,?,?,?)",
                [(tid,i[0]["record_id"],row["decision"],i[2][1],digest([i])) for i in original])
    return failed


def link_issues(ctl):
    issues = link_failures(ctl.conn,ctl.tid)
    issues.update(patient_labs.failures(ctl.conn,ctl.tid))
    return {key:kind for key,(_,kind,_) in issues.items()}


def reopen(ctl):
    patient_labs.reopen(ctl,patient_labs.failures(ctl.conn,ctl.tid))
    changes = defaultdict(list)
    for row,kind,_ in link_failures(ctl.conn,ctl.tid,save_legacy=True).values():
        if row["status"]!="LINKED":
            continue
        key = row["decision"]
        ctl.conn.execute("INSERT OR IGNORE INTO intake_link_proofs VALUES (?,?,?,?,?)",
                         (ctl.tid,row["record_id"],key,row["episode_id"],""))
        ctl.conn.execute("UPDATE intake_holds SET decision=NULL WHERE tenant_id=? AND record_id=? AND decision=?",
                         (ctl.tid,row["record_id"],key))
        changes[key,kind].append(record_ref(row))
    for (key,kind),refs in changes.items():
        ctl.audit("INTAKE_RECHECK",str(key),dict(kind=kind,count=len(refs),proof=fingerprint(sorted(refs))))


def pending(ctl, failures, batch=None, decision=None, *, patients=False):
    sql = """SELECT h.*,p.decision AS prior_patient,p.person_id AS previous_person FROM intake_holds h
        LEFT JOIN intake_patient_proofs p ON p.tenant_id=h.tenant_id AND p.record_id=h.record_id AND p.decision=(
            SELECT max(decision) FROM intake_patient_proofs WHERE tenant_id=h.tenant_id AND record_id=h.record_id)
        WHERE h.tenant_id=? AND (h.decision IS ?
        OR EXISTS (SELECT 1 FROM intake_link_proofs l WHERE l.tenant_id=h.tenant_id
            AND l.record_id=h.record_id AND l.decision=?)
        OR EXISTS (SELECT 1 FROM intake_patient_proofs l WHERE l.tenant_id=h.tenant_id
            AND l.record_id=h.record_id AND l.decision=?))"""
    params = [ctl.tid,decision,decision,decision]
    if batch:
        sql += " AND h.batch_id=?"
        params.append(batch)
    match,_ = matcher(ctl.conn,ctl.tid,patients=patients)
    for row in ctl.conn.execute(sql+" ORDER BY h.record_id",params):
        prior = failures.get(row["record_id"])
        if prior:
            row = dict(row,**prior[0])
            if prior[1]=="CONFLICT":
                yield row,prior[1],None
                continue
        elif patients:
            row = dict(row)
        yield row,*match(row)
    if decision is None:
        # A pre-upgrade database may have received no writes since its evidence changed.
        for row,kind,target in failures.values():
            if row["status"] in ("LINKED",patient_labs.ACTION) and (not batch or row["batch_id"]==batch):
                if patients and kind!="CONFLICT":
                    kind,target = match(row)
                yield row,kind,target


def overview(ctl):
    if unlinked_labs.row_limited(ctl):
        return dict(restricted=True, groups=[], history=[],
                    corrections=lab_corrections.history(ctl) if scope_for(ctl) else [])
    names = dict(ctl.conn.execute("SELECT batch_id,package_name FROM import_batches WHERE tenant_id=?",(ctl.tid,)))
    failures = link_failures(ctl.conn,ctl.tid)
    patient_failures = patient_labs.failures(ctl.conn,ctl.tid)
    totals = defaultdict(int)
    for row,kind,_ in pending(ctl,failures | patient_failures):
        totals[row["batch_id"],kind] += 1
    archived = archived_sources(ctl.conn,ctl.tid)
    groups = [dict(batchId=b,batch=names[b],kind=k,label="来源批次已归档" if b in archived else REASONS[k],count=n)
              for (b,k),n in totals.items()]
    reopened = defaultdict(int)
    for row,_,_ in failures.values():
        reopened[row["prior"]] += 1
    for row,_,_ in patient_failures.values():
        reopened[row["decision"]] += 1
    for key,n in ctl.conn.execute("""SELECT p.decision,count(*) FROM intake_patient_proofs p
            JOIN intake_holds h USING(tenant_id,record_id)
            LEFT JOIN intake_decisions d ON h.tenant_id=d.tenant_id AND h.decision=d.id
            WHERE p.tenant_id=? AND (h.decision IS NULL OR d.status='PENDING')
            AND p.decision=(SELECT max(decision) FROM intake_patient_proofs
                WHERE tenant_id=p.tenant_id AND record_id=p.record_id)
            AND NOT EXISTS (SELECT 1 FROM intake_link_proofs l WHERE l.tenant_id=p.tenant_id
                AND l.record_id=p.record_id AND l.decision>p.decision) GROUP BY p.decision""",(ctl.tid,)):
        reopened[key] += n
    history = [dict(id=r["id"],batchId=r["batch_id"],batch=names[r["batch_id"]],kind=r["kind"],label=REASONS[r["kind"]],
                    count=r["count"],action=r["action"],status="RECHECK" if r["id"] in reopened else r["status"],
                    recheckCount=reopened.get(r["id"],0),superseded=r["superseded"],reason=r["reason"],comment=r["comment"],
                    created=r["created"],reviewed=r["reviewed"]) for r in ctl.conn.execute(
        """SELECT d.*,sum(CASE WHEN p.decision IS NOT NULL AND h.decision IS NOT p.decision THEN 1 ELSE 0 END) AS superseded
        FROM intake_decisions d LEFT JOIN (
            SELECT tenant_id,record_id,decision FROM intake_link_proofs WHERE tenant_id=?
            UNION ALL SELECT tenant_id,record_id,decision FROM intake_patient_proofs WHERE tenant_id=?
        ) p ON p.tenant_id=d.tenant_id AND p.decision=d.id
        LEFT JOIN intake_holds h ON h.tenant_id=p.tenant_id AND h.record_id=p.record_id
        WHERE d.tenant_id=? AND d.kind!='LAB_CORRECTION' GROUP BY d.id ORDER BY d.id DESC""",(ctl.tid,)*3)]
    result = dict(restricted=False, groups=groups, history=history, corrections=lab_corrections.history(ctl))
    if patient_labs.fields(ctl):
        if ctl.actor.editor:
            from app.backlog import available
            result["backlog"] = available(ctl)
        result["patientLabs"] = any(r["action"]==patient_labs.ACTION and r["count"]>r["superseded"]
                                    and r["status"] in (patient_labs.ACTION, "RECHECK") for r in history)
    if failures:
        from app.version_release import link_impact
        result["impact"] = link_impact(ctl,failures)
        if ctl.space["duty"]=="GOVERN":
            result["impact"]["versions"] = []
        else:
            ids = {v["cohortId"] for v in result["impact"]["versions"]}
            result["impact"]["cohorts"] = [name for k,name in ctl.conn.execute(
                "SELECT cohort_id,name FROM project_cohorts WHERE tenant_id=?",(ctl.tid,)) if k in ids]
    return result


def record_ref(row):
    return fingerprint([row["tenant_id"],row["batch_id"],row["record_id"]])[:24]


def digest(items):
    return fingerprint([[r["record_id"],r["payload"],r["observed"],k,
                         r["candidate_proof"] if not t and "candidate_proof" in r.keys() else str(t)] for r,k,t in items])


def inspect_fields(ctl):
    try:
        return unlinked_labs.permitted(ctl)
    except RequestError:
        return set()


def inspect(item, fields=None, *, paused=False):
    row,kind,target = item
    row = dict(row)
    lab = json.loads(row["payload"])
    out = dict(ref=record_ref(row),line=row["source_row"])
    if type(lab.get("source_table")) is int:
        out["table"] = lab["source_table"]
    if fields is None:
        return dict(out,code="",value=None,unit="")
    if paused or row["origin"] in INVALID or kind in INVALID:
        return out
    if "personId" in fields and row.get("patient_issue"):
        out["patientIssue"] = row["patient_issue"]
    if "personId" in fields and row.get("patient_proof"):
        out.update(patient_labs.detail(row,fields),canPatientOnly=True)
    else:
        if "localCode" in fields and patient_labs.safe_code(lab["local_code"],row.get("patient"),lab.get("syxh")):
            out["code"] = lab["local_code"]
        if "valueAsNumber" in fields and lab.get("val") is not None:
            out["value"] = lab["val"]
        if "valueAsConcept" in fields and row.get("concept"):
            out["concept"] = row["concept"]
        if "unitStd" in fields and lab.get("unit"):
            out["unit"] = lab["unit"]
    if row.get("prior_patient"):
        out["previousPatientDecision"] = row["prior_patient"]
        if "personId" in fields:
            out["previousPersonId"] = row.get("previous_person")
    if row.get("prior"):
        out["previousDecision"] = row["prior"]
        if "episodeId" in fields:
            out["previousEpisodeId"] = row["episode_id"]
    if "episodeId" in fields and row.get("candidates"):
        out.update(candidates=row["candidates"][:6],candidateCount=len(row["candidates"]))
    if target:
        if "personId" in fields:
            out["personId"] = target[2]
        if "episodeId" in fields:
            out["episodeId"] = target[1]
            if "measureTimeShifted" in fields and target[3] and instant(row["observed"]):
                out["minutesFromAdmission"] = int((instant(row["observed"])-target[3]).total_seconds()/60)
    return out


def issue_reader(ctl, fields):
    """当前看板与新快照共用复核判断。原始隔离原因及已保存版本保持不变。"""
    match = failures = None
    archived = archived_sources(ctl.conn,ctl.tid)

    def read(row):
        nonlocal match, failures
        kind = row["origin"]
        paused = row["batch_id"] in archived
        if not paused and kind in ("VISIT","WINDOW"):
            if match is None:
                match, _ = matcher(ctl.conn,ctl.tid)
                failures = link_failures(ctl.conn,ctl.tid)
            prior = failures.get(row["record_id"])
            kind = "CONFLICT" if prior and prior[1]=="CONFLICT" else match(row)[0]
        detail = inspect((row,kind,None),fields,paused=paused)
        guidance = hold_guidance(kind if kind in INVALID else row["origin"])
        if paused:
            guidance = dict(reason="来源批次已归档",advice="恢复后重新核对归属")
        elif kind != row["origin"]:
            guidance["reason"] = REASONS[kind]
            if kind in ("EXACT","UNIQUE"):
                guidance["advice"] = "核对候选就诊和原表，复核通过后方可关联"
        return dict(ref=detail["ref"],line=detail["line"],code=detail.get("code"),
                    value=detail.get("value"),unit=detail.get("unit"),status=row["status"],**guidance)

    return read


def handle(ctl, route, body):
    if route=="GET /intake/issues":
        return overview(ctl)
    limited = unlinked_labs.row_limited(ctl)
    patient_view = route=="POST /intake/inspect" and body.get("view")=="patientLabs"
    if patient_view and not limited:
        from app.stage_views import select
        body = dict(body)
        ctl, _ = select(ctl,body)
        return patient_labs.listing(ctl,body)
    c,tid,actor = ctl.conn,ctl.tid,ctl.actor
    now = now_str()
    decision = key = None
    if "decisionId" in body and not patient_view:
        key = positive_int(body,"decisionId",2**63-1)
        decision = c.execute("""SELECT * FROM intake_decisions WHERE tenant_id=? AND id=?
            AND (NOT ? OR kind='LAB_CORRECTION')""",(tid,key,limited)).fetchone()
        if decision and decision["kind"]=="LAB_CORRECTION" and (not limited or scope_for(ctl)):
            return lab_corrections.review(ctl, route, body, decision)
    if limited:
        raise RequestError(403,"无法核实隔离记录所属科室或研究日期，当前项目范围不允许查看或复核")
    if key is not None:
        if not decision:
            raise RequestError(404,"未找到本项目的复核单")
        batch,kind = decision["batch_id"],decision["kind"]
    else:
        batch,kind = required_text(body,"batchId"),required_text(body,"kind")
    if route=="POST /intake/review":
        if not decision or not actor.reviewer or actor.id==decision["author"]:
            raise RequestError(403,"请由另一名项目审核人复核")
        if decision["status"]!="PENDING":
            raise RequestError(409,"这张复核单已处理")
    author_lost = bool(decision and decision["status"]=="PENDING" and not c.execute(
        """SELECT 1 FROM project_members WHERE tenant_id=? AND user_id=?
           AND duty IN ('OWNER','GOVERN') AND role IN ('ADMIN','OPERATOR')""",(tid,decision["author"])).fetchone())
    if route=="POST /intake/review" and body.get("decision")=="APPROVE" and author_lost:
        raise RequestError(409,"申请人已无本项目治理权限，请退回后由现任治理人员重新申请")
    paused = batch in archived_sources(c,tid)
    if paused and route=="POST /intake/propose":
        raise ValueError("来源批次已归档，恢复后才能发起复核")
    fields = inspect_fields(ctl)
    patient_allowed = "personId" in fields
    link_allowed = patient_allowed and "episodeId" in fields
    failures = link_failures(c,tid) | patient_labs.failures(c,tid)
    if route=="POST /intake/propose" and any(r["status"] in ("LINKED",patient_labs.ACTION) for r,_,_ in failures.values()):
        from app.version_release import recheck
        recheck(ctl)
        failures = link_failures(c,tid)
    items = sorted((i for i in pending(ctl,failures,batch,key,patients=True) if decision or i[1]==kind),
                   key=lambda i:i[0]["record_id"])
    group = option(body,"patientFilter",("","eligible","other"))
    total = len(items)
    available = sum("patient_proof" in r for r,_,_ in items) if patient_allowed else 0
    if group:
        if decision or not patient_allowed or kind not in patient_labs.KINDS:
            raise RequestError(403,"当前复核范围不支持患者级筛选")
        if route=="POST /intake/propose" and (group!="eligible" or body.get("action")!=patient_labs.ACTION):
            raise ValueError("筛选后仅支持对符合条件的记录申请患者级关联")
        items = [i for i in items if ("patient_proof" in i[0])==(group=="eligible")]
    patient_proof = patient_labs.digest(items)
    patient_action = bool(decision and decision["action"]==patient_labs.ACTION)
    proof = patient_proof if patient_action else digest(items)
    previous = [(r.get("prior"),r.get("prior_patient")) for r,_,_ in items if r.get("prior") or r.get("prior_patient")]
    request = [decision[k] for k in ("author","action","count","reason","created")] if decision else None
    receipt = token([tid,actor.id,key,batch,kind,request,proof,patient_proof,previous,sorted(fields),group])
    scope_lost = decision and decision["status"]=="PENDING" and (
        patient_action and not patient_allowed or decision["action"]=="LINK" and not link_allowed)
    stale = bool(decision and (paused or author_lost or scope_lost or decision["proof"]!=proof or len(items)!=decision["count"] or any(
        r["decision"]!=key or decision["status"] in ("LINKED",patient_labs.ACTION) and r["record_id"] in failures for r,_,_ in items)))
    linkable = link_allowed and bool(items) and not stale and all(t and k in ("EXACT","UNIQUE") for _,k,t in items)
    if route=="POST /intake/inspect":
        result = page_of(items,body)
        result["rows"] = [inspect(i,fields,paused=paused) for i in result["rows"]]
        eligible = 0 if stale or group=="other" else available
        if patient_action or any(r.get("canPatientOnly") or r.get("previousPatientDecision") for r in result["rows"]):
            ctl.audit("INTAKE_PATIENT_INSPECT",batch,dict(decisionId=key,count=len(result["rows"]),
                      proof=fingerprint([r["ref"] for r in result["rows"]])))
        return {**result,"proof":receipt,"canLink":linkable,"stale":stale,"paused":paused,
                "groupCount":total,"patientFilter":group,"available":0 if stale else available,
                "canPatientOnly":bool(eligible and eligible==len(items)),"patientOnlyCount":eligible}
    if route=="POST /intake/propose":
        if decision or not actor.editor:
            raise RequestError(403,"请由治理人员发起复核")
        if not items or receipt!=body.get("proof"):
            raise RequestError(409,"待核记录或候选就诊已变化，请重新预览")
        if "selected" in body:
            refs = body["selected"]
            if not isinstance(refs,list) or not 1<=len(refs)<=500 or not all(isinstance(x,str) for x in refs):
                raise ValueError("请勾选 1 至 500 条记录")
            selected = set(refs)
            items = [i for i in items if record_ref(i[0]) in selected]
            if len(items)!=len(refs):
                raise RequestError(409,"所选记录与当前明细不一致")
            proof = digest(items)
        action = body.get("action")
        if action==patient_labs.ACTION:
            if not patient_allowed:
                raise RequestError(403,"项目未获准查看患者级检验")
            if not all(r.get("patient_proof") for r,_,_ in items):
                raise ValueError("仅缺少就诊号、患者归属唯一且有合格结果的未关联检验可申请仅关联患者")
            proof = patient_labs.digest(items)
        elif action not in ("LINK","EXCLUDE") or action=="LINK" and not linkable:
            raise ValueError("只有患者和就诊依据唯一的记录可以申请关联")
        key = c.execute("""INSERT INTO intake_decisions
            (tenant_id,batch_id,kind,action,reason,count,proof,author,created) VALUES (?,?,?,?,?,?,?,?,?)""",
            (tid,batch,kind,action,required_text(body,"reason",4,300),len(items),proof,actor.id,now)).lastrowid
        c.executemany("UPDATE intake_holds SET decision=? WHERE tenant_id=? AND record_id=? AND decision IS NULL",
                      [(key,tid,r["record_id"]) for r,_,_ in items])
        status = "PENDING"
    else:
        approve = body.get("decision")=="APPROVE"
        if not approve and body.get("decision")!="RETURN":
            raise ValueError("请选择通过或退回")
        if approve and (stale or body.get("proof")!=receipt):
            raise RequestError(409,"请重新核对明细，来源已变化的申请须退回")
        status = "RETURNED"
        if not approve:
            c.execute("UPDATE intake_holds SET decision=NULL WHERE tenant_id=? AND decision=?",(tid,key))
        elif patient_action:
            if not patient_allowed or not all(r.get("patient_proof") for r,_,_ in items):
                raise RequestError(409,"患者归属、结果或授权已变化，请退回复核")
            c.executemany("INSERT INTO intake_patient_proofs VALUES (?,?,?,?,?)",
                          [(tid,r["record_id"],key,r["person"],r["patient_proof"]) for r,_,_ in items])
            status = patient_labs.ACTION
        elif decision["action"]=="LINK":
            if not linkable:
                raise RequestError(409,"当前记录已不能唯一关联")
            for item in items:
                row,_,target = item
                lab = json.loads(row["payload"])
                if "prior" in row:
                    c.execute("UPDATE raw_labs SET syxh=? WHERE tenant_id=? AND batch_id=? AND lab_id=?",
                              (target[0],tid,batch,lab["lab_id"]))
                else:
                    lab["syxh"] = target[0]
                    insert_lab(c,tid,batch,lab,now)
                c.execute("INSERT INTO intake_link_proofs VALUES (?,?,?,?,?)",
                          (tid,row["record_id"],key,target[1],digest([item])))
            status = "LINKED"
        else:
            status = "EXCLUDED"
        c.execute("UPDATE intake_decisions SET status=?,reviewer=?,reviewed=?,comment=? WHERE tenant_id=? AND id=?",
                  (status,actor.id,now,required_text(body,"comment",2,300),tid,key))
        if status in ("LINKED",patient_labs.ACTION) or status=="EXCLUDED" and any(r["record_id"] in failures for r,_,_ in items):
            c.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)",(ctl.tid,decision["author"]))
            ctl.changed({patient_labs.ACTION:"INTAKE_PATIENT_ONLY","LINKED":"INTAKE_LINK","EXCLUDED":"INTAKE_EXCLUDE"}[status])
        if status in ("LINKED",patient_labs.ACTION,"EXCLUDED"):
            from app.stage_views import capture
            capture(ctl, "intake", batch)
    prior = sorted({p for r,_,_ in items for p in (r.get("prior"),r.get("prior_patient")) if p})
    ctl.audit("INTAKE_"+status,str(key),dict(batchId=batch,kind=kind,count=len(items),previous=prior,
              action=decision["action"] if decision else action,proof=proof))
    return {"id":key,"status":status,"count":len(items)}
