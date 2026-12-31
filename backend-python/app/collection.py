"""Reconcile independent source lists with selected receipts. Never persist raw external keys."""
import hashlib
import json
import re
import zlib
from collections import Counter
from datetime import date

from app import file_inputs, intake_review, lab_reports, patient_labs, unlinked_labs
from app.asset_events import remap_uid
from app.batch_index import fingerprint
from app.batch_service import conflict, option, page_of
from app.crypto_utils import now_str
from app.governance import RequestError, positive_int, required_text
from app.identity import episode_id
from app.intake import token
from app.intake_gate import is_missing
from app.lab_replay import source_key
from app.qc_origin import scope_for

KINDS = ("HIS","LIS","PACS","MIMIC_HIS","MIMIC_LIS","FILE")
ISSUES = ("missing","extra","unknown","repeat","lost")
FILTERS = ("issues",*ISSUES,"matched","original","held","patient","excluded","all")


def expected_keys(tid,kind,text):
    if not isinstance(text,str) or len(text.encode())>16*1024*1024:
        raise ValueError("请上传 16 MiB 以内的 UTF-8 来源清单")
    lines = []
    headers,records = file_inputs.parse_csv(text.encode(),line_numbers=lines)
    if headers!=["record_key"] and not (kind=="LIS" and headers==["source_system","record_key"]):
        raise ValueError("请使用清单模板，禁止提交患者资料或检查结果")
    if not records or len(records)>200000:
        raise ValueError("每份清单须有 1 至 200,000 个键")
    expected = {}
    for row,line in zip(records,lines,strict=True):
        raw = key = row["record_key"]
        if kind=="LIS":
            key = source_key(tid,{**row,"source_record_id":raw})
        elif kind=="PACS":
            key = remap_uid(raw,tid) if re.fullmatch(r"\d+(?:\.\d+)+",raw) and len(raw)<=64 else ""
        elif kind=="FILE":
            key = raw.lower() if re.fullmatch("[a-fA-F0-9]{64}",raw) else ""
        elif kind.startswith("MIMIC_"):
            key = raw if raw.isdecimal() else ""
        if is_missing(raw) or not key or not raw.isprintable() or len(raw)>256:
            raise ValueError(f"第 {line} 行业务键无效")
        ref = fingerprint([tid,kind,key])
        if ref in expected:
            raise ValueError(f"清单第 {line} 行与第 {expected[ref]} 行重复，请核对对账粒度")
        expected[ref] = line
    return expected


def dispositions(conn,tid):
    held = conn.execute("""SELECT h.batch_id,h.record_id,d.status FROM intake_holds h LEFT JOIN intake_decisions d
        ON h.tenant_id=d.tenant_id AND h.decision=d.id WHERE h.tenant_id=?""",(tid,))
    labels = {"PATIENT_ONLY":"patient","EXCLUDED":"excluded","LINKED":"matched"}
    reopened = set(intake_review.link_failures(conn,tid)) | patient_labs.failures(conn,tid).keys()
    return {(batch,k):"held" if k in reopened else labels.get(v,"held") for batch,k,v in held}


def received(ctl,kind,batch,manifest,holds):
    c,tid = ctl.conn,ctl.tid
    args = tid,batch
    if kind in ("HIS","MIMIC_HIS"):
        for key,channel in c.execute("SELECT syxh,channel FROM raw_visits WHERE tenant_id=? AND batch_id=? AND channel<>'ASSET'",args):
            if channel=="MIMIC_IV" and kind=="MIMIC_HIS":
                yield key.removeprefix("MIMIC_H_"),None,"matched"
            elif kind=="HIS" and channel=="OFFLINE_PACKAGE_ZIP":
                yield key,None,"matched"
    elif kind=="LIS":
        for key,line,rid in c.execute("""SELECT r.source_key,r.source_row,h.record_id
            FROM intake_lab_rows r
            LEFT JOIN intake_holds h ON h.tenant_id=r.tenant_id AND h.batch_id=r.batch_id AND h.record_id=r.lab_id
            LEFT JOIN raw_labs l ON l.tenant_id=r.tenant_id AND l.batch_id=r.batch_id AND l.lab_id=r.lab_id
            WHERE r.tenant_id=? AND r.batch_id=? AND (l.lab_id IS NOT NULL OR h.record_id IS NOT NULL)""",args):
            yield key,line,holds.get((batch,rid),"matched")
        for _ in c.execute("""SELECT 1 FROM raw_labs l WHERE l.tenant_id=? AND l.batch_id=?
            AND l.source_record_id NOT GLOB 'MIMIC_IV:*' AND NOT EXISTS
            (SELECT 1 FROM intake_lab_rows r WHERE r.tenant_id=l.tenant_id AND r.lab_id=l.lab_id)""",args):
            yield None,None,"unknown"
    elif kind=="MIMIC_LIS":
        registered = {k for k, in c.execute("SELECT source_record_id FROM raw_labs WHERE tenant_id=? AND batch_id=?",args)}
        for _,folder,files in unlinked_labs.sources(ctl,batch,()):
            rows,_ = unlinked_labs.read(ctl.db.upload_store,folder,files,"labevents")
            for line,r in rows:
                key = r["labevent_id"].strip()
                rid = "MIMIC_IV:"+key
                yield key,line,holds.get((batch,rid),"matched" if rid in registered else "original")
    elif kind=="PACS":
        missing = set(manifest[0].get("unkeyedSeries",[])) if manifest else set()
        for uid,rid,path in c.execute("SELECT series_uid,pacs_id,storage_rel_path FROM raw_pacs_series WHERE tenant_id=? AND batch_id=?",args):
            known = path or manifest and "unkeyedSeries" in manifest[0] and rid not in missing
            yield uid if known else None,None,"matched"
    else:
        store = ctl.db.upload_store
        root = store.root / tid / batch
        if root.parts!=(*store.root.parts,tid,batch):
            raise ValueError
        for line,f in enumerate(manifest,1):
            path = root/f["relativePath"]
            if not path.is_relative_to(root) or ".." in path.parts:
                raise ValueError
            try:
                stamp = lab_reports.signature(path)
            except FileNotFoundError:
                yield None,line,"lost"
                continue
            raw = store.read(path)
            if len(raw)!=f["size"] or stamp!=lab_reports.signature(path):
                raise ValueError
            yield hashlib.sha256(raw).hexdigest(),line,"matched"


def compare(ctl,kind,keys,batches):
    seen,details = set(),[]
    holds = dispositions(ctl.conn,ctl.tid) if kind in ("LIS","MIMIC_LIS") else {}
    for idx,(batch,manifest) in enumerate(batches.items()):
        for key,line,status in received(ctl,kind,batch,manifest,holds):
            ref = fingerprint([ctl.tid,kind,key]) if key else ""
            if not ref:
                status = "lost" if status=="lost" else "unknown"
            elif ref in seen:
                status = "repeat"
            elif ref not in keys:
                status = "extra"
            if ref:
                seen.add(ref)
            details.append([status,keys.get(ref),idx,line,ref[:12]])
    for ref,line in keys.items():
        if ref not in seen:
            details.append(["missing",line,None,None,ref[:12]])
    counts = Counter(r[0] for r in details)
    counts.update(expected=len(keys),received=len(details)-counts["missing"]-counts["lost"],found=len(keys)-counts["missing"])
    status = "UNVERIFIED" if counts["unknown"]+counts["lost"] else "DIFFERENCES" if counts["missing"]+counts["extra"]+counts["repeat"] else "MATCHED"
    return dict(counts=counts,status=status),details


def pack(data):
    return zlib.compress(json.dumps(data,separators=(",",":")).encode(),1)


def visible_keys(ctl,kind,sources):
    """按当前接入投影核实归属。文件级校验值不能证明其中每一行的科室和日期。"""
    if kind=="FILE":
        return
    from app.stage_views import materialize
    archived = intake_review.archived_sources(ctl.conn,ctl.tid)
    batches = {b:"" for b in sources if b not in archived}
    if not batches:
        return
    view = materialize(ctl,"intake",batches,None)
    episodes = [ep for ep in view["episodes"] if not ep["identityPending"] and not ep["_independent"]]
    args = ctl.tid,json.dumps(list(batches))
    if kind in ("HIS","MIMIC_HIS"):
        visits = {(ep["batchId"],ep["episodeId"]) for ep in episodes}
        channel = "MIMIC_IV" if kind=="MIMIC_HIS" else "OFFLINE_PACKAGE_ZIP"
        for batch,key in ctl.conn.execute("""SELECT batch_id,syxh FROM raw_visits WHERE tenant_id=?
                AND batch_id IN (SELECT value FROM json_each(?)) AND channel=?""",(*args,channel)):
            if (batch,episode_id(ctl.tid,key)) in visits:
                yield batch,key.removeprefix("MIMIC_H_") if kind=="MIMIC_HIS" else key,None
    elif kind=="PACS":
        series = {(r["batchId"],r["imageOccurrenceId"]) for ep in episodes for r in ep["pacsSeriesList"]}
        for batch,rid,key in ctl.conn.execute("""SELECT batch_id,pacs_id,series_uid FROM raw_pacs_series
                WHERE tenant_id=? AND batch_id IN (SELECT value FROM json_each(?))""",args):
            if (batch,rid) in series:
                yield batch,key,None
    else:
        labs = {(r["batchId"],r["measurementId"]) for ep in episodes for r in ep["lisDetails"]}
        prefix = "MIMIC_IV:" if kind=="MIMIC_LIS" else "LIS:"
        for batch,rid,key in ctl.conn.execute("""SELECT batch_id,lab_id,source_record_id FROM raw_labs
                WHERE tenant_id=? AND batch_id IN (SELECT value FROM json_each(?))""",args):
            if (batch,rid) in labs and rid in view["reports"] and key.startswith(prefix):
                yield batch,key.removeprefix("MIMIC_IV:"),view["reports"][rid]["line"]


def report(ctl,info,rows,body,keys):
    choice = option(body,"filter",FILTERS,"issues")
    selected = rows if choice=="all" else [r for r in rows if r[0]==choice or choice=="issues" and r[0] in ISSUES]
    if unlinked_labs.row_limited(ctl):
        # 仅裁剪展示，历史明细也按当前授权核实。整批统计和保存凭据保持原样。
        info.update(restricted=True,canBackfill=False)
        indices = {b:i for i,b in enumerate(info["sources"])}
        visible = set()
        for batch,key,line in visible_keys(ctl,info["kind"],info["sources"]):
            ref = fingerprint([ctl.tid,info["kind"],key])
            visible.add((keys.get(ref),indices[batch],line,ref[:12]))
        selected = [r for r in selected if r[0] in ("matched","extra","repeat") and tuple(r[1:]) in visible]
    return dict(page_of(selected,body),**info)


def handle(ctl,body):
    c,tid = ctl.conn,ctl.tid
    action = option(body,"action",("history","preview","save","detail"),"history")
    scope = scope_for(ctl)
    if not scope:
        raise RequestError(403,"无法核实项目授权范围")
    fields = scope["fields"]
    limited = unlinked_labs.row_limited(ctl)
    allowed = ["FILE"]
    if "visits" in fields or any("episodeId" in values for values in fields.values()):
        allowed.extend(("HIS","MIMIC_HIS"))
    if "labs" in fields:
        allowed.extend(("LIS","MIMIC_LIS"))
    if "images" in fields:
        allowed.append("PACS")
    if action=="history":
        history = [dict(json.loads(r[0]),id=r[1],created=r[2],previous=r[3],latest=bool(r[4])) for r in c.execute(
            """SELECT summary,id,created,previous,NOT EXISTS(SELECT 1 FROM collection_checks b
            WHERE b.tenant_id=a.tenant_id AND b.previous=a.id) FROM collection_checks a
            WHERE tenant_id=? ORDER BY id DESC""",(tid,))]
        return dict(page_of([r for r in history if r["kind"] in allowed],body),canEdit=ctl.actor.editor,
                    kinds=allowed,restricted=limited,canBackfill=ctl.actor.editor and not limited)
    prior = None
    if "id" in body:
        if limited and action!="detail":
            raise RequestError(403,"当前项目范围无法核实缺收记录的归属，不能通过历史清单补采")
        ident = positive_int(body,"id",2**53-1)
        prior = c.execute("SELECT * FROM collection_checks WHERE tenant_id=? AND id=?",(tid,ident)).fetchone()
        if not prior or prior["kind"] not in allowed:
            raise RequestError(404,"当前项目找不到该次对账")
        latest = not c.execute("SELECT 1 FROM collection_checks WHERE tenant_id=? AND previous=?",(tid,ident)).fetchone()
    if action=="detail":
        if not prior:
            raise ValueError("请选择历史对账")
        keys = json.loads(zlib.decompress(prior["expected"])) if limited else None
        return report(ctl,dict(json.loads(prior["summary"]),id=ident,latest=latest,created=prior["created"],previous=prior["previous"]),
                      json.loads(zlib.decompress(prior["details"])),body,keys)
    if not ctl.actor.editor:
        raise RequestError(403,"请由项目负责人或治理人员核对采集清单")
    sources = body.get("sources")
    if not isinstance(sources,list) or not 1<=len(sources)<=256 or not all(isinstance(s,str) for s in sources):
        raise ValueError("请选择 1 至 256 个接入批次")
    batches = {k:json.loads(raw) for k,raw in c.execute("""SELECT i.batch_id,i.manifest_json FROM import_batches i
        LEFT JOIN work_batches b ON b.tenant_id=i.tenant_id AND b.item_id=i.batch_id
        WHERE i.tenant_id=? AND i.source_type<>'INCREMENTAL' AND NOT coalesce(b.archived,0)
        AND i.batch_id IN (SELECT value FROM json_each(?)) ORDER BY i.batch_id""",(tid,json.dumps(sources)))}
    if len(batches)!=len(sources):
        conflict("只能选择本项目未归档的文件接入批次，增量视图请在增量接入中对账")
    if prior:
        if not latest or not set(json.loads(prior["sources"])).issubset(sources):
            conflict("请从最新结果复核并保留原来的批次")
        kind,through = prior["kind"],prior["through"]
        keys = json.loads(zlib.decompress(prior["expected"]))
    else:
        kind = option(body,"kind",KINDS)
        if kind not in allowed:
            raise RequestError(403,"该类记录不在项目授权范围内")
        try:
            through = date.fromisoformat(required_text(body,"through",10,10)).isoformat()
        except ValueError as exc:
            raise ValueError("请填写有效的清单覆盖日期") from exc
        keys = expected_keys(tid,kind,body.get("manifest"))
    try:
        info,details = compare(ctl,kind,keys,batches)
    except lab_reports._INVALID as exc:
        raise RequestError(409,"无法核实原件或清单，请检查文件及所属批次") from exc
    info.update(kind=kind,through=through,sources=list(batches))
    digest = fingerprint([tid,info,keys,details])
    proof = token([ctl.actor.id,digest,prior["id"] if prior else None])
    if action=="preview":
        return report(ctl,dict(info,proof=proof),details,body,keys)
    if proof!=body.get("proof"):
        conflict("清单、批次或接收状态已变化，请重新核对")
    current = c.execute("""SELECT id FROM collection_checks a WHERE tenant_id=? AND digest=?
        AND (? IS NULL OR id=?) AND NOT EXISTS(SELECT 1 FROM collection_checks b
        WHERE b.tenant_id=a.tenant_id AND b.previous=a.id) ORDER BY id DESC LIMIT 1""",
        (tid,digest,body.get("id"),body.get("id"))).fetchone()
    if current:
        return dict(id=current[0],unchanged=True)
    key = c.execute("""INSERT INTO collection_checks(tenant_id,previous,kind,through,sources,expected,details,summary,digest,actor,created)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",(tid,prior["id"] if prior else None,kind,through,json.dumps(info["sources"]),
        pack(keys),pack(details),json.dumps(info),digest,ctl.actor.id,now_str())).lastrowid
    ctl.audit("COLLECTION_CHECK",str(key),dict(info,previous=prior["id"] if prior else None))
    return dict(id=key,unchanged=False)
