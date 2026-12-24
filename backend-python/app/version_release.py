"""Publication and grants belong to one frozen dataset, independent of the live workspace revision."""
import csv
import io
import json
import zipfile
import zlib

from app import snapshots
from app.batch_service import conflict, page_of
from app.crypto_utils import now_str
from app.dataset_service import list_research_datasets
from app.extraction import project_rows
from app.governance import RequestError, positive_int, required_text


def state(ctl, key):
    return ctl.conn.execute("SELECT * FROM dataset_releases WHERE tenant_id=? AND dataset_id=?",
                            (ctl.tid,key)).fetchone()


def visible(ctl, row):
    return row["status"] == "PUBLISHED" or ctl.space["duty"] in ("OWNER","RESEARCH","REVIEW")


def datasets(ctl):
    releases = {r["dataset_id"]:r for r in ctl.conn.execute(
        "SELECT * FROM dataset_releases WHERE tenant_id=?", (ctl.tid,))}
    result = []
    for ds in list_research_datasets(ctl.db, ctl.tid):
        r = releases.get(ds["datasetId"])
        if not r or not visible(ctl,r):
            continue
        stats, criteria = ds["stats"], ds["filterCriteria"]
        info = {k:ds[k] for k in ("datasetId","name","versionTag","createdAt","archived")}
        info.update(status=r["status"], revision=r["revision"], records=stats["snapshot"]["records"],
                    patients=stats["patientCount"], events=stats["episodeCount"], selection=criteria["selection"])
        if ctl.space["duty"] != "READ":
            info.update(cohortId=criteria["cohortId"], batchId=criteria["fromBatch"], criteria=criteria["criteria"],
                        reviewer=r["reviewer"], comment=r["comment"], sha256=r["manifest_hash"],
                        mappings=stats["snapshot"]["mappings"],
                        canPublish=ctl.space["duty"] == "REVIEW" and r["frozen_by"] != ctl.actor.id
                        and r["status"] != "PUBLISHED" and not ds["archived"])
        result.append(info)
    return result


def load(ctl, key, *, published=True, index=None):
    """Recheck only contributing records. An unrelated addition cannot rewrite an old snapshot."""
    from app.project_scope import ProjectIndex
    r = state(ctl,key)
    if not r or not visible(ctl,r):
        raise RequestError(404, "当前项目未找到可用版本")
    if published and r["status"] != "PUBLISHED":
        conflict("请先发布该数据集版本")
    ds = next((d for d in list_research_datasets(ctl.db,ctl.tid) if d["datasetId"] == key), None)
    if not ds or ds.get("projectId") != ctl.space["project_id"] or ds["archived"]:
        conflict("版本未关联项目或已归档")
    criteria = ds["filterCriteria"]
    meta = ds["stats"]["snapshot"]
    if meta["kind"] != "projection" or r["manifest_hash"] != meta["sha256"]:
        conflict("发布依据与快照不符")
    manifest = snapshots.read(ctl.conn, ctl.tid, ds, metadata=True)
    if manifest["basis"]["criteria"] != snapshots.digest(snapshots.encoded(criteria)):
        conflict("取数清单已发生变化")
    frozen = json.loads(zlib.decompress(snapshots.read(ctl.conn,ctl.tid,ds)))
    keep = {ep["episodeId"]:ep["_selected"] for ep in frozen}
    idx = index or ProjectIndex(ctl)
    for bid in [*criteria["sources"], criteria["fromBatch"]]:
        if not (batch := idx.items.get(bid)) or batch["inactive"]:
            conflict("来源或治理批次已停用")
    rows = project_rows(idx,keep,json.loads(ctl.space["scope"]),criteria["selection"],
                        criteria["criteria"],criteria["sources"],keep)
    if {ep["episodeId"]:snapshots.digest(snapshots.encoded(ep)) for ep in rows} != manifest["rows"]:
        conflict("已选记录发生更正、撤回或归属变化，请核对后另存新版")
    fields = criteria["selection"]["fields"]
    data = [{f:row[f] for f in fields} for ep in frozen for row in ep["_selected"].values()]
    return ds, data


def withdraw(ctl, key, status, comment):
    ctl.conn.execute("""UPDATE dataset_releases SET status=?,revision=revision+1,reviewer=?,comment=?,updated_at=?
                      WHERE tenant_id=? AND dataset_id=?""",
                     (status,ctl.actor.name,comment,now_str(),ctl.tid,key))
    ctl.conn.execute("""UPDATE controlled_exports SET status='REVOKED',artifact=NULL
                     WHERE tenant_id=? AND dataset_id=? AND status IN ('APPROVED','PENDING_FIRST','PENDING_SECOND')""",
                     (ctl.tid,key))
    ctl.audit("DATASET_"+status,key,{"comment":comment,"revision":state(ctl,key)["revision"]})


def recheck(ctl):
    from app.project_scope import Plan, ProjectIndex
    published = ctl.conn.execute("SELECT dataset_id FROM dataset_releases WHERE tenant_id=? AND status='PUBLISHED'",
                                 (ctl.tid,)).fetchall()
    reviewed = ctl.conn.execute("""SELECT 1 FROM project_tasks WHERE tenant_id=?
        AND (state IN ('APPROVED','SUBMITTED') OR (state='WORKING' AND evidence<>''))""", (ctl.tid,)).fetchone()
    if not (published or reviewed):
        return
    idx = ProjectIndex(ctl)
    if reviewed:
        pid = ctl.space["project_id"]
        for t in Plan(idx, idx.projects[pid]).active:
            if t["state"] == "OUTDATED" or t["risk"] and t["state"] in ("APPROVED", "SUBMITTED", "WORKING"):
                msg = "批次内容或关联发生变化，请重新治理与复核"
                ctl.conn.execute("""UPDATE project_tasks SET state='RETURNED', revision=revision+1,
                    feedback=?, updated_at=? WHERE tenant_id=? AND task_id=?""", (msg,now_str(),ctl.tid,t["id"]))
                ctl.audit("PROJECT_OUTDATED",pid,{"taskId":t["id"],"detail":msg})
    for key, in published:
        try:
            load(ctl,key,index=idx)
        except RequestError as exc:
            withdraw(ctl,key,"SUSPENDED",str(exc))


def handle(ctl, route, body):
    if route == "GET /datasets":
        return datasets(ctl)
    key = required_text(body,"datasetId")
    row = state(ctl,key)
    if not row or not visible(ctl,row):
        raise RequestError(404, "当前项目未找到该数据集版本")
    if route == "POST /projects/content":
        ds, rows = load(ctl,key,published=False)
        ctl.audit("DATASET_OPEN",key,{"revision":row["revision"], "page":body.get("page",1)})
        return {**page_of(rows,body),"fields":ds["filterCriteria"]["selection"]["fields"]}
    if row["revision"] != positive_int(body,"revision",2**63-1):
        conflict("此版本已处理，请刷新")
    comment = required_text(body,"comment")
    if route == "POST /release/revoke":
        if row["status"] != "PUBLISHED":
            conflict("该版本未发布")
        withdraw(ctl,key,"REVOKED",comment)
    else:
        if row["status"] == "PUBLISHED":
            conflict("该版本已发布")
        if row["frozen_by"] == ctl.actor.id or ctl.conn.execute(
                "SELECT 1 FROM workspace_editors WHERE tenant_id=? AND user_id=?", (ctl.tid,ctl.actor.id)).fetchone():
            raise RequestError(403, "请由未编辑资料和冻结版本的审核人发布")
        load(ctl,key,published=False)
        ctl.conn.execute("""UPDATE dataset_releases SET status='PUBLISHED',revision=revision+1,
            reviewer=?,comment=?,updated_at=? WHERE tenant_id=? AND dataset_id=?""",
            (ctl.actor.name,comment,now_str(),ctl.tid,key))
        ctl.audit("DATASET_PUBLISHED",key,{"revision":row["revision"]+1,"comment":comment,"sha256":row["manifest_hash"]})
    return next(d for d in datasets(ctl) if d["datasetId"]==key)


def artifact(ds, rows, fmt):
    fields = ds["filterCriteria"]["selection"]["fields"]
    if fmt in ("jsonl","zip"):
        lines = b"".join(snapshots.encoded(row)+b"\n" for row in rows)
        if fmt == "jsonl":
            return lines
    def cell(v):
        return "'" + v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(fields)
    writer.writerows([cell(r[f]) for f in fields] for r in rows)
    table = buf.getvalue().encode("utf-8-sig")
    if fmt == "csv":
        return table
    output = io.BytesIO()
    with zipfile.ZipFile(output,"w",zipfile.ZIP_DEFLATED) as z:
        z.writestr("records.jsonl",lines)
        z.writestr("records.csv",table)
        z.writestr("manifest.json",snapshots.encoded({"format":"lingshu-selection-v1","datasetId":ds["datasetId"],
            "versionTag":ds["versionTag"],"fields":fields,"records":len(rows),
            "snapshot":ds["stats"]["snapshot"]["sha256"],"jsonl":snapshots.digest(lines),"csv":snapshots.digest(table)}))
    return output.getvalue()
