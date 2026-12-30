"""Opt-in registration of retained MIMIC-IV Demo rows. Never reimport linked rows."""
import hashlib
import json
from collections import Counter
from datetime import timedelta

from app import intake_review, lab_reports, lab_timing, mimic_import, patient_labs, unlinked_labs, visit_evidence
from app.batch_service import conflict, option
from app.governance import RequestError, required_text
from app.intake import token


def available(ctl):
    result = []
    for batch,name,manifest in ctl.conn.execute("""SELECT i.batch_id,i.package_name,i.manifest_json
            FROM import_batches i LEFT JOIN work_batches b ON i.tenant_id=b.tenant_id AND i.batch_id=b.item_id
            WHERE i.tenant_id=? AND NOT coalesce(b.archived,0) AND i.manifest_json LIKE '%仅保留在原件中%'""",(ctl.tid,)):
        if unlinked_labs.registered(ctl,batch):
            continue
        for doc in json.loads(manifest):
            match = unlinked_labs.COUNTS.fullmatch(doc.get("detail",""))
            if match and match[5]=="仅保留在原件中" and (n:=int(match[3])+int(match[4])):
                result.append(dict(batchId=batch,batch=name,count=n))
    return result


def pending(ctl,batch,expected):
    (_,folder,files), = unlinked_labs.sources(ctl,batch,{"localItemName"})
    staged = []
    for table in files:
        item,trusted = unlinked_labs.original(ctl.db.upload_store,folder,files,table)
        if not trusted:
            raise ValueError
        staged.append(item)
    c,tid = ctl.conn,ctl.tid
    linked = dict(c.execute("""SELECT source_record_id,lab_id FROM raw_labs WHERE tenant_id=?
        AND batch_id=? AND source_record_id GLOB 'MIMIC_IV:*'""",(tid,batch)))
    rows = []
    # No new link here, even if a matching admission has arrived since the original upload.
    remaining,counts = mimic_import.collect(staged,batch,[],[],[],{},set(),set(),rows,registered=linked)
    if (remaining or len(rows)!=expected or counts["linkedLabs"]!=len(linked) or
            counts["labRows"]!=files["labevents"][0]["rowCount"]):
        raise ValueError
    if c.execute("""WITH keys AS (SELECT value FROM json_each(?))
            SELECT 1 FROM intake_holds WHERE tenant_id=? AND record_id IN keys
            UNION ALL SELECT 1 FROM raw_labs WHERE tenant_id=? AND source_record_id IN keys LIMIT 1""",
            (json.dumps([r[0] for r in rows]),tid,tid)).fetchone():
        conflict("相关记录已在其他批次接入或复核，请先核对批次清单")
    return rows


def clocks(ctl):
    # Supplement absent timestamps only, without changing any previously reviewed decisions.
    c,tid = ctl.conn,ctl.tid
    if c.execute("""SELECT 1 FROM intake_decisions WHERE tenant_id=? AND status IN ('PENDING','LINKED','PATIENT_ONLY')
            UNION ALL SELECT 1 FROM asset_decisions WHERE tenant_id=? AND status IN ('APPROVED','PENDING') LIMIT 1""",
            (tid,tid)).fetchone():
        return {}
    missing = dict(c.execute("""SELECT v.syxh,v.batch_id FROM raw_visits v
        LEFT JOIN visit_times t USING(tenant_id,syxh)
        LEFT JOIN work_batches b ON b.tenant_id=v.tenant_id AND b.item_id=v.batch_id
        WHERE v.tenant_id=? AND v.channel='MIMIC_IV' AND t.syxh IS NULL AND NOT coalesce(b.archived,0)""",(tid,)))
    files = lab_timing.originals(ctl,set(missing.values()),only={"admissions"})
    trusted = [f for f in files if hashlib.sha256(f[3]).hexdigest()==visit_evidence.DEMO["admissions"]]
    return {k:(str(start),str(start+timedelta(seconds=duration)))
            for k,(_,start,duration) in lab_timing.stay_times(ctl,trusted).items() if k in missing}


def handle(ctl,body):
    if not ctl.actor.editor or not patient_labs.fields(ctl):
        raise RequestError(403,"需要本项目治理岗位及患者级检验授权")
    batch = required_text(body,"batchId")
    action = option(body,"action",("preview","register"))
    entry = next((r for r in available(ctl) if r["batchId"]==batch),None)
    if not entry:
        conflict("该批次已登记、已暂停或没有可补登记的检验")
    try:
        rows = pending(ctl,batch,entry["count"])
        anchors = clocks(ctl)
    except lab_reports._INVALID as exc:
        raise RequestError(409,"无法核实 MIMIC-IV Demo 2.2 原件版本、原表行号或历史收支，未登记") from exc
    match,_ = intake_review.matcher(ctl.conn,ctl.tid,patients=True,anchors=anchors)
    groups,issues = Counter(),Counter()
    eligible = 0
    for rid,kind,line,patient,at,lab in rows:
        row = dict(tenant_id=ctl.tid,batch_id=batch,record_id=rid,origin=kind,source_row=line,
                   patient=patient,observed=at,payload=json.dumps(lab))
        reason,_ = match(row)
        groups[intake_review.REASONS[reason]] += 1
        eligible += "patient_proof" in row
        if row.get("patient_issue"):
            issues[row["patient_issue"]] += 1
    proof = token([ctl.actor.id,ctl.tid,ctl.release["version"],ctl.space["revision"],batch,rows,groups,issues,eligible,anchors])
    summary = dict(entry,groups=groups,patientIssues=issues,eligible=eligible,anchors=len(anchors))
    if action=="preview":
        return dict(summary,proof=proof)
    if body.get("proof")!=proof:
        conflict("原件、授权或关联依据已变化，请重新预览")
    ctl.conn.executemany("""INSERT INTO intake_holds
        (tenant_id,batch_id,record_id,origin,source_row,patient,observed,payload) VALUES (?,?,?,?,?,?,?,?)""",
        ((ctl.tid,batch,rid,kind,line,patient,at,json.dumps(lab)) for rid,kind,line,patient,at,lab in rows))
    ctl.conn.executemany("INSERT INTO visit_times VALUES (?,?,?,?)",
                         ((ctl.tid,k,a,b) for k,(a,b) in anchors.items()))
    ctl.conn.execute("INSERT INTO intake_receipts VALUES (?,?,?,?)",(ctl.tid,"mimic:"+batch,batch,json.dumps(summary)))
    ctl.audit("INTAKE_BACKLOG",batch,dict(count=len(rows),groups=groups,eligible=eligible,anchors=len(anchors)))
    return summary
