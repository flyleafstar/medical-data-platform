"""One independent review per series, with proof of each displayed frame and immutable prior jobs."""
import json
import uuid
from collections import defaultdict

from app import pixel_copy
from app.batch_index import fingerprint
from app.crypto_utils import now_str
from app.governance import RequestError, positive_int, required_text


def check(ok, message, status=409):
    if not ok:
        raise RequestError(status,message)


def images(ctl, key=None):
    sql = """SELECT p.pacs_id,p.tenant_id,p.batch_id,p.modality,p.slice_count,p.frame_index_json,
                    i.package_name,b.archived FROM raw_pacs_series p
             JOIN import_batches i USING(tenant_id,batch_id) LEFT JOIN work_batches b
             ON b.tenant_id=p.tenant_id AND b.item_id=p.batch_id
             WHERE p.tenant_id=? AND p.frame_index_json<>'[]'"""
    return ctl.conn.execute(sql+" AND p.pacs_id=?",(ctl.tid,key)) if key is not None else ctl.conn.execute(sql,(ctl.tid,))


def current(ctl,body,*,revoke=False):
    job = ctl.conn.execute("SELECT * FROM pixel_jobs WHERE tenant_id=? AND id=?",
                            (ctl.tid,required_text(body,"jobId"))).fetchone()
    check(job,"本项目没有该影像复核单",404)
    series = images(ctl,job["pacs_id"]).fetchone()
    check(series and (not series["archived"] or revoke),"来源批次已归档或不可用")
    return job,series


def frames(ctl,key):
    return ctl.conn.execute("""SELECT f.*,v.stamp=f.stamp AS seen FROM pixel_frames f
        LEFT JOIN pixel_views v ON f.job_id=v.job_id AND f.frame=v.frame AND v.actor=?
        WHERE f.job_id=? ORDER BY f.frame""",(ctl.actor.id,key)).fetchall()


def listing(ctl):
    history = defaultdict(list)
    for j in ctl.conn.execute("SELECT * FROM pixel_jobs WHERE tenant_id=? ORDER BY rowid DESC",(ctl.tid,)):
        history[j["pacs_id"]].append(dict(jobId=j["id"],status=j["status"],created=j["created"],
            mine=j["author"]==ctl.actor.id,reviewed=j["reviewed"],comment=j["comment"],
            revoked=j["revoked"],revokeReason=j["revoke_reason"]))
    out = []
    for s in images(ctl):
        if s["archived"]:
            continue
        key = s["pacs_id"]
        jobs = history[key]
        job = jobs[0] if jobs else dict(jobId="",status="NEW",mine=False)
        rows = frames(ctl,job["jobId"]) if jobs else []
        out.append(dict(seriesId=key,batchId=s["batch_id"],batch=s["package_name"],modality=s["modality"],
            frames=s["slice_count"],scanned=[r["frame"] for r in rows],seen=[r["frame"] for r in rows if r["seen"]],
            flagged=[r["frame"] for r in rows if json.loads(r["masks"])["auto"]],history=jobs[1:],**job))
    return {"series":out}


def prepare(ctl, body):
    job,series = current(ctl,body)
    n = positive_int(body,"frame",series["slice_count"])
    action = body.get("action")
    if action not in ("scan","view","edit"):
        raise ValueError("请选择扫描、核对或修正")
    edit = job["status"]=="OPEN" and ctl.actor.editor and job["author"]==ctl.actor.id
    review = job["status"]=="PENDING" and ctl.actor.reviewer and job["author"]!=ctl.actor.id
    check(edit or action=="view" and (review or job["status"]=="APPROVED"),"当前复核阶段或账号无权查看或修改影像",403)
    row = ctl.conn.execute("SELECT * FROM pixel_frames WHERE job_id=? AND frame=?",(job["id"],n)).fetchone()
    if action=="edit":
        check(row and row["stamp"]==body.get("stamp"),"请先打开当前帧，已有遮盖可能已变更")
    if not edit:
        check(row,"尚未完成全部帧的扫描")
    plan = json.loads(row["masks"]) if row else None
    if row:
        check(row["stamp"]==fingerprint(plan),"影像遮盖记录校验失败")
    return dict(job=job["id"],series=dict(series),frame=n,plan=plan,status=job["status"],actor=ctl.actor.id)


def finish(ctl, task, work):
    before,(plan,display) = work
    check(before==task,"影像或遮盖已变化，请重新打开")
    c,key,n = ctl.conn,task["job"],task["frame"]
    stamp = fingerprint(plan)
    if task["plan"]!=plan:
        c.execute("INSERT OR REPLACE INTO pixel_frames VALUES (?,?,?,?)",(key,n,json.dumps(plan),stamp))
    if display:
        c.execute("INSERT OR REPLACE INTO pixel_views VALUES (?,?,?,?,?)",(key,n,ctl.actor.id,stamp,now_str()))
    ctl.audit("PIXEL_VIEW" if display else "PIXEL_SCAN",key,
              dict(frame=n,stamp=stamp,detected=len(plan["auto"]),added=len(plan["manual"]),skipped=len(plan["skip"])))
    return dict(frame=n,stamp=stamp,large=pixel_copy.large(plan),**{k:v for k,v in plan.items() if k!="source"},**display)


def handle(ctl,route,body):
    if route=="GET /pixels":
        return listing(ctl)
    c,actor,now = ctl.conn,ctl.actor,now_str()
    if route=="POST /pixels/start":
        check(actor.editor,"请由治理人员发起",403)
        s = images(ctl,required_text(body,"seriesId")).fetchone()
        check(s and not s["archived"],"没有可用的原始 DICOM 序列",404)
        prior = c.execute("SELECT * FROM pixel_jobs WHERE tenant_id=? AND pacs_id=? ORDER BY rowid DESC LIMIT 1",
                          (ctl.tid,s["pacs_id"])).fetchone()
        check(not prior or prior["status"] in ("RETURNED","REVOKED"),"已有进行中或已复核的副本")
        key,status = uuid.uuid4().hex,"OPEN"
        c.execute("INSERT INTO pixel_jobs (id,tenant_id,pacs_id,author,created) VALUES (?,?,?,?,?)",
                  (key,ctl.tid,s["pacs_id"],actor.id,now))
        if prior and prior["status"]=="RETURNED":
            c.execute("INSERT INTO pixel_frames SELECT ?,frame,masks,stamp FROM pixel_frames WHERE job_id=?",(key,prior["id"]))
    else:
        revoke = route=="POST /pixels/revoke"
        job,s = current(ctl,body,revoke=revoke)
        key = job["id"]
        submit = route=="POST /pixels/submit"
        if submit:
            check(actor.editor and actor.id==job["author"],"仅发起人可提交",403)
            check(job["status"]=="OPEN","该单已提交")
            status = "PENDING"
        else:
            check(actor.reviewer and actor.id!=job["author"],"须由另一名项目审核人操作",403)
            check(job["status"]==("APPROVED" if revoke else "PENDING"),"复核状态已变化")
            comment = required_text(body,"comment",2,300)
            status = "REVOKED" if revoke else {"APPROVE":"APPROVED","RETURN":"RETURNED"}.get(body.get("decision"))
            check(status,"请选择通过或退回",400)
        if status in ("PENDING","APPROVED"):
            rows = frames(ctl,key)
            check(body.get("confirmed") is True and len(rows)==s["slice_count"] and all(r["seen"] for r in rows),
                  "须在当前账号逐帧打开并确认脱敏结果")
            for r in rows:
                plan = json.loads(r["masks"])
                check(r["stamp"]==fingerprint(plan),"遮盖记录已更新，请重新核对")
                check(not pixel_copy.large(plan) or plan["reason"],f"第 {r['frame']} 帧遮盖过大，请修正或填写说明后再保存")
        if submit:
            c.execute("UPDATE pixel_jobs SET status=?,submitted=? WHERE id=?",(status,now,key))
        elif revoke:
            c.execute("UPDATE pixel_jobs SET status=?,revoked=?,revoke_reason=? WHERE id=?",(status,now,comment,key))
        else:
            copy = pixel_copy.copy_id(job,rows) if status=="APPROVED" else None
            c.execute("UPDATE pixel_jobs SET status=?,reviewer=?,reviewed=?,comment=?,copy_id=? WHERE id=?",
                      (status,actor.id,now,comment,copy,key))
        if status in ("APPROVED","REVOKED"):
            c.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)",(ctl.tid,job["author"]))
            ctl.changed("PIXEL_"+status)
    ctl.audit("PIXEL_"+status,key,dict(seriesId=s["pacs_id"],frames=s["slice_count"]))
    return {"jobId":key,"status":status}


def approved_copy(ctl,key):
    job = ctl.conn.execute("SELECT * FROM pixel_jobs WHERE tenant_id=? AND copy_id=? AND status='APPROVED'",
                            (ctl.tid,key)).fetchone()
    check(job,"脱敏副本尚未复核或已撤销")
    series = images(ctl,job["pacs_id"]).fetchone()
    records = frames(ctl,job["id"])
    check(series and not series["archived"] and len(records)==series["slice_count"]
          and key==pixel_copy.copy_id(job,records),"副本与原审核清单不一致")
    return series,records


def approved_frame(ctl,series,r,n):
    plan = json.loads(r["masks"])
    check(r["frame"]==n and fingerprint(plan)==r["stamp"],"遮盖或帧顺序已变更")
    check(not pixel_copy.large(plan) or plan["reason"],"大范围遮盖尚未确认")
    raw = pixel_copy.indexed_frame(ctl.db,ctl.tid,series,n)
    check(plan["source"]==pixel_copy.sha(raw),"原帧校验失败，请重新复核")
    clean = pixel_copy.redact(pixel_copy.render(raw),plan)
    check(plan["result"]==pixel_copy.sha(clean),"副本校验失败，请重新复核")
    return clean


def write_copies(ctl,archive,rows):
    """Only explicitly frozen, still-approved copies can enter a dual-reviewed ZIP."""
    manifest = []
    for key in dict.fromkeys(r["pixelCopyId"] for r in rows):
        series,records = approved_copy(ctl,key)
        for n,r in enumerate(records,1):
            clean = approved_frame(ctl,series,r,n)
            check(archive.fp.tell()+len(clean)<=128*1024**2,"图像超过 128 MiB，请缩小取数范围",413)
            path = f"pixels/{key}/{n:05}.png"
            archive.writestr(path,clean,compress_type=0)
            manifest.append(dict(path=path,sha256=pixel_copy.sha(clean)))
    return manifest
