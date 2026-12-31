"""历史科研库的人工关联。原始记录和已有决定不随提案改变。"""
from app.associations import BASIS, KEEP
from app.batch_index import fingerprint
from app.batch_service import conflict, option
from app.crypto_utils import now_str
from app.fusion_service import save_manual_fusion_link
from app.governance import RequestError, positive_int, required_text
from app.intake import token
from app.intake_review import archived_sources

FIELDS = {"LIS":("lisDetails","measurementId","raw_labs","lab_id"),
          "EMR":("emrNotes","noteChunkId","raw_emr_docs","doc_id"),
          "PACS":("pacsSeriesList","imageOccurrenceId","raw_pacs_series","pacs_id")}


def handle(ctl, body):
    c,tid,actor = ctl.conn,ctl.tid,ctl.actor
    pending = c.execute("""SELECT * FROM fusion_reviews WHERE tenant_id=? AND status='PENDING'
                           ORDER BY id""",(tid,)).fetchall()
    if body is None and not pending:
        return dict(pending=[],basis=BASIS)
    state = ctl.clinical_state()
    visits = {e["episodeId"]:e for e in state["episodes"] if not e.get("identityPending") and e["visitTypeStd"]!="独立资料"}
    orphans = {(r["modality"],r["recordId"]):r for r in state["orphanRecords"]}
    archived = archived_sources(c,tid)
    holds = {(i["modalitiesInvolved"],i["recordKey"]) for i in state["qcIssues"] if i.get("detached")}

    def evidence(mod,key,target,action):
        ep = visits.get(target)
        if not ep or ep["batchId"] in archived:
            return None
        field,col,table,pk = FIELDS[mod]
        raw = c.execute(f"SELECT * FROM {table} WHERE tenant_id=? AND {pk}=?",(tid,key)).fetchone()
        if not raw or raw["batch_id"] in archived:
            return None
        if action=="LINK":
            if (mod,key) in holds:
                return None
            row = orphans.get((mod,key))
            if not row or target not in row["candidateEpisodeIds"] or row["personId"]!=ep["personId"]:
                return None
        else:
            row = next((x for x in ep[field] if x[col]==key),None)
        if not row:
            return None
        return fingerprint([tid,mod,key,target,action,ep["personId"],ep["batchId"],ep["anchorEventDate"],row,dict(raw)])

    def current(r):
        return evidence(r["modality"],r["record_id"],r["episode_id"],r["action"])

    def proof(r):
        return token([tid,actor.id,r["id"],r["digest"],r["basis"],ctl.release["version"]])

    if body is None:
        return dict(basis=BASIS,pending=[dict(id=r["id"], action=r["action"], episodeId=r["episode_id"],
            modality=r["modality"],recordId=r["record_id"],basis=r["basis"],created=r["created"],
            stale=current(r)!=r["digest"],canReview=actor.reviewer and actor.id!=r["author"],proof=proof(r))
            for r in pending])
    action = option(body,"action",("LINK","UNLINK","APPROVE","RETURN"))
    if action in ("LINK","UNLINK"):
        if not actor.editor:
            raise RequestError(403,"需要科研库编辑权限")
        mod = option(body,"modality",FIELDS)
        key,target = required_text(body,"recordId"),required_text(body,"episodeId")
        if action=="LINK" and (mod,key) in holds:
            conflict("原关联有待复核的质控工单，请先完成独立复核")
        digest = evidence(mod,key,target,action)
        if not digest:
            raise ValueError("未找到可复核的同患者来源与目标就诊")
        basis = option(body,"basis",BASIS if action=="LINK" else KEEP)
        if any(r["modality"]==mod and r["record_id"]==key for r in pending):
            conflict("本条记录已有待复核申请")
        ident = c.execute("""INSERT INTO fusion_reviews
            (tenant_id,modality,record_id,episode_id,action,basis,digest,author,created)
            VALUES (?,?,?,?,?,?,?,?,?)""",(tid,mod,key,target,action,basis,digest,actor.id,now_str())).lastrowid
        status = "PENDING"
    else:
        if not actor.reviewer:
            raise RequestError(403,"需要独立审核人")
        ident = positive_int(body,"id",2**63-1)
        r = next((p for p in pending if p["id"]==ident),None)
        if not r:
            conflict("待复核申请已变化，请刷新")
        if r["author"]==actor.id:
            raise RequestError(403,"不能复核自己的申请")
        if body.get("proof")!=proof(r) or action=="APPROVE" and current(r)!=r["digest"]:
            conflict("来源、归属或版本已变化，请刷新核对或退回")
        status = "APPROVED" if action=="APPROVE" else "RETURNED"
        if status=="APPROVED":
            save_manual_fusion_link(ctl.db,tid,r["episode_id"],r["modality"],r["record_id"],
                                    r["action"],actor.name,r["basis"])
            c.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)",(tid,r["author"]))
            ctl.changed("FUSION_LINK")
        c.execute("UPDATE fusion_reviews SET status=?,reviewer=?,reviewed=? WHERE id=? AND tenant_id=?",
                  (status,actor.id,now_str(),ident,tid))
    ctl.audit("FUSION_"+status,str(ident),dict(action=action))
    return dict(id=ident,status=status)
