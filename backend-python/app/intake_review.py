"""Quarantine is separate from the clinical tables. Only an independent decision can add links."""
from collections import defaultdict
from datetime import datetime
import json

from app.batch_index import fingerprint
from app.batch_service import page_of
from app.crypto_utils import now_str
from app.governance import RequestError, required_text, positive_int
from app.identity import assignments, episode_id, person
from app.ingestion_service import insert_lab
from app.intake import token

REASONS = {
    "EXACT":"补入的就诊号与患者一致", "UNIQUE":"同患者且精确时刻仅命中一次住院",
    "MULTIPLE":"同时命中多次住院", "OUTSIDE":"采样时刻在住院范围外", "PRECISION":"缺少精确入出院或采样时刻",
    "MISSING":"没有对应患者或就诊", "CONFLICT":"患者与就诊归属冲突", "DATE":"检验日期缺失或无效",
    "SUMMARY":"汇总值缺逐项时间与单位", "DUPLICATE":"重复测量列与原列相同",
}


def instant(value):
    try:
        dt = datetime.fromisoformat(value.strip())
        if len(value.strip()) >= 16 and dt.tzinfo is None:
            return dt
    except (ValueError, AttributeError):
        pass


def matcher(ctl):
    visits = ctl.conn.execute("""SELECT v.*, t.admitted, t.discharged, b.archived FROM raw_visits v
        LEFT JOIN visit_times t USING(tenant_id,syxh)
        LEFT JOIN work_batches b ON b.tenant_id=v.tenant_id AND b.item_id=v.batch_id
        WHERE v.tenant_id=?""",(ctl.tid,)).fetchall()
    groups, unresolved = assignments(ctl.conn,ctl.tid,visits)
    records, windows, owners = {}, defaultdict(list), defaultdict(set)
    for digest, rows in groups.items():
        for v in rows:
            key, patient = v["syxh"],v["id_card"]
            if not patient or patient.startswith("UNLINKED_") or v["channel"]=="ASSET":
                continue
            owners[patient].add(digest)
            if v["archived"] or episode_id(ctl.tid,key) in unresolved:
                continue
            entry = (key,episode_id(ctl.tid,key),person(digest),instant(v["admitted"]),instant(v["discharged"]))
            records[key] = (patient,entry)
            if v["visit_type"] == "INPATIENT":
                windows[patient].append(entry)

    def match(r):
        kind,patient = r["origin"],r["patient"]
        if kind in ("SUMMARY","DUPLICATE"):
            visit = json.loads(r["payload"]).get("syxh") or r["record_id"].partition(":")[0]
            found = records.get(visit)
            return kind,found[1] if found and found[0]==patient else None
        if kind not in ("WINDOW","VISIT"):
            return kind,None
        if len(owners[patient])>1:
            return "CONFLICT",None
        if kind=="VISIT":
            found = records.get(json.loads(r["payload"])["syxh"])
            if not found:
                return "MISSING",None
            return ("EXACT",found[1]) if patient and found[0]==patient else ("CONFLICT",None)
        candidates = windows.get(patient)
        if not candidates:
            return "MISSING",None
        at = instant(r["observed"])
        if not at or any(not v[3] or not v[4] or v[4]<v[3] for v in candidates):
            return "PRECISION",None
        hits = [v for v in candidates if v[3]<=at<=v[4]]
        if len(hits)==1:
            return "UNIQUE",hits[0]
        return ("MULTIPLE" if hits else "OUTSIDE"),None
    return match


def pending(ctl, batch=None, decision=None):
    sql = "SELECT * FROM intake_holds WHERE tenant_id=? AND decision IS ?"
    params = [ctl.tid,decision]
    if batch:
        sql += " AND batch_id=?"
        params.append(batch)
    match = matcher(ctl)
    for row in ctl.conn.execute(sql+" ORDER BY record_id",params):
        kind,target = match(row)
        yield row,kind,target


def overview(ctl):
    names = dict(ctl.conn.execute("SELECT batch_id,package_name FROM import_batches WHERE tenant_id=?",(ctl.tid,)))
    totals = defaultdict(int)
    for row,kind,_ in pending(ctl):
        totals[row["batch_id"],kind] += 1
    groups = [dict(batchId=b,batch=names[b],kind=k,label=REASONS[k],count=n) for (b,k),n in totals.items()]
    history = [dict(id=r["id"],batchId=r["batch_id"],batch=names[r["batch_id"]],kind=r["kind"],label=REASONS[r["kind"]],
                    count=r["count"],action=r["action"],status=r["status"],reason=r["reason"],comment=r["comment"],
                    created=r["created"],reviewed=r["reviewed"]) for r in ctl.conn.execute(
        "SELECT * FROM intake_decisions WHERE tenant_id=? ORDER BY id DESC",(ctl.tid,))]
    return {"groups":groups,"history":history}


def record_ref(row):
    return fingerprint([row["tenant_id"],row["batch_id"],row["record_id"]])[:24]


def digest(items):
    return fingerprint([[r["record_id"],r["payload"],r["observed"],k,str(t)] for r,k,t in items])


def inspect(item):
    row,_,target = item
    lab = json.loads(row["payload"])
    out = dict(ref=record_ref(row),line=row["source_row"],code=lab["local_code"],unit=lab.get("unit",""),value=lab.get("val"))
    if target:
        out.update(episodeId=target[1],personId=target[2])
        if target[3] and instant(row["observed"]):
            out["minutesFromAdmission"] = int((instant(row["observed"])-target[3]).total_seconds()/60)
    return out


def handle(ctl, route, body):
    if route=="GET /intake/issues":
        return overview(ctl)
    c,tid,actor = ctl.conn,ctl.tid,ctl.actor
    now = now_str()
    decision = None
    if "decisionId" in body:
        key = positive_int(body,"decisionId",2**63-1)
        decision = c.execute("SELECT * FROM intake_decisions WHERE tenant_id=? AND id=?",(tid,key)).fetchone()
        if not decision:
            raise RequestError(404,"未找到本项目的复核单")
        batch,kind = decision["batch_id"],decision["kind"]
    else:
        batch,kind = required_text(body,"batchId"),required_text(body,"kind")
        key = None
    if route=="POST /intake/review":
        if not decision or not actor.reviewer or actor.id==decision["author"]:
            raise RequestError(403,"请由另一名项目审核人复核")
        if decision["status"]!="PENDING":
            raise RequestError(409,"这张复核单已处理")
    items = [i for i in pending(ctl,batch,key) if decision or i[1]==kind]
    proof = digest(items)
    receipt = token([tid,actor.id,key,batch,kind,proof])
    stale = bool(decision and decision["proof"]!=proof)
    linkable = bool(items) and not stale and all(t and k in ("EXACT","UNIQUE") for _,k,t in items)
    if route=="POST /intake/inspect":
        result = page_of(items,body)
        result["rows"] = [inspect(i) for i in result["rows"]]
        return {**result,"proof":receipt,"canLink":linkable,"stale":stale}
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
        if action not in ("LINK","EXCLUDE") or action=="LINK" and not linkable:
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
        if approve and (stale or body.get("proof")!=receipt or len(items)!=decision["count"]):
            raise RequestError(409,"请重新核对明细，来源已变化的申请须退回")
        status = "RETURNED"
        if not approve:
            c.execute("UPDATE intake_holds SET decision=NULL WHERE tenant_id=? AND decision=?",(tid,key))
        elif decision["action"]=="LINK":
            if not linkable:
                raise RequestError(409,"当前记录已不能唯一关联")
            for row,_,target in items:
                lab = json.loads(row["payload"])
                lab["syxh"] = target[0]
                insert_lab(c,tid,batch,lab,now)
            status = "LINKED"
        else:
            status = "EXCLUDED"
        c.execute("UPDATE intake_decisions SET status=?,reviewer=?,reviewed=?,comment=? WHERE tenant_id=? AND id=?",
                  (status,actor.id,now,required_text(body,"comment",2,300),tid,key))
        if status=="LINKED":
            c.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)",(ctl.tid,decision["author"]))
            ctl.changed("INTAKE_LINK")
    ctl.audit("INTAKE_"+status,str(key),dict(batchId=batch,kind=kind,count=len(items)))
    return {"id":key,"status":status,"count":len(items)}
