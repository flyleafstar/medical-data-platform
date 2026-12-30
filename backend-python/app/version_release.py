"""Publication and grants belong to one frozen dataset, independent of the live workspace revision."""
import base64
import csv
import io
import json
import zipfile
import zlib

from app import project_labels, snapshots
from app.batch_service import conflict, page_of
from app.crypto_utils import now_str
from app.dataset_service import list_research_datasets
from app.extraction import population, project_rows
from app import research_table
from app.governance import RequestError, positive_int, required_text


def release_row(ctl, key):
    return ctl.conn.execute("SELECT * FROM dataset_releases WHERE tenant_id=? AND dataset_id=?",
                            (ctl.tid,key)).fetchone()


def link_impact(ctl, failures):
    """An affected batch reopens its governance task. Recheck actual rows for each frozen version."""
    from app.project_scope import ProjectIndex
    idx = ProjectIndex(ctl)
    sources = {r["batch_id"] for r,_,_ in failures.values()}
    episodes = {r["episode_id"] for r,_,_ in failures.values()}
    tasks = [dict(id=t["task_id"],title=t["title"]) for t in idx.tasks[ctl.space["project_id"]]
             if t["state"]!="CANCELLED" and sources.intersection(idx.items.get(t["batch_id"],{}).get("sources",()))]
    versions = []
    for ds in list_research_datasets(ctl.db,ctl.tid):
        criteria = ds["filterCriteria"]
        if (not episodes.intersection(ds["episodeIds"]) or not sources.intersection(criteria.get("sources",()))
                or criteria["criteria"]["domain"]!="labs" and criteria["selection"]["domain"] not in ("analysis","labs")):
            continue
        r = release_row(ctl,ds["datasetId"])
        if not r:
            continue
        try:
            verify(ctl,r,ds,idx,False)
        except RequestError:
            versions.append(dict(datasetId=ds["datasetId"],name=ds["name"],versionTag=ds["versionTag"],cohortId=criteria["cohortId"]))
    return dict(count=len(failures),tasks=tasks,versions=versions)


def blocked(ctl):
    """Old databases can still store PUBLISHED even though their linkage proof no longer holds."""
    from app.intake_review import link_failures
    view = ctl.view
    if "blocked_links" not in view:
        failures = link_failures(ctl.conn,ctl.tid,excluded=True)
        view["blocked_links"] = {r["datasetId"] for r in link_impact(ctl,failures)["versions"]} if failures else set()
    return view["blocked_links"]


def state(ctl, key):
    row = release_row(ctl,key)
    if row and row["status"]=="PUBLISHED" and key in blocked(ctl):
        return dict(row,status="SUSPENDED")
    return row


def visible(ctl, row):
    return row["status"] == "PUBLISHED" or ctl.space["duty"] in ("OWNER","RESEARCH","REVIEW")


def can_publish(ctl):
    return ctl.space["duty"] == "REVIEW" and not ctl.conn.execute(
        "SELECT 1 FROM workspace_editors WHERE tenant_id=? AND user_id=?", (ctl.tid,ctl.actor.id)).fetchone()


def datasets(ctl):
    independent = can_publish(ctl)
    releases = {r["dataset_id"]:r for r in ctl.conn.execute(
        "SELECT * FROM dataset_releases WHERE tenant_id=?", (ctl.tid,))}
    result = []
    invalid = blocked(ctl)
    for ds in list_research_datasets(ctl.db, ctl.tid):
        r = releases.get(ds["datasetId"])
        if r and r["status"]=="PUBLISHED" and ds["datasetId"] in invalid:
            r = dict(r,status="SUSPENDED")
        if not r or not visible(ctl,r):
            continue
        stats, criteria = ds["stats"], ds["filterCriteria"]
        info = {k:ds[k] for k in ("datasetId","name","versionTag","createdAt","archived")}
        info.update(status=r["status"], revision=r["revision"], records=stats["snapshot"]["records"],
                    selection=criteria["selection"], **population(ctl, ds["episodeIds"], stats["patientCount"]))
        if "delivery" in criteria:
            info["delivery"] = criteria["delivery"]
        elif criteria["selection"]["domain"]=="labs":
            info["delivery"] = {"purpose":"历史版本未留存数值交付检查，请先核对单位及检测条件。"}
        if ctl.space["duty"] != "READ":
            info.update(cohortId=criteria["cohortId"], batchId=criteria["fromBatch"], criteria=criteria["criteria"],
                        reviewer=r["reviewer"], comment=r["comment"], sha256=r["manifest_hash"],
                        mappings=stats["snapshot"]["mappings"],
                        canPublish=independent and ds["datasetId"] not in invalid and r["frozen_by"] != ctl.actor.id
                        and r["status"] != "PUBLISHED" and not ds["archived"])
        result.append(info)
    return result


def load(ctl, key, *, published=True, index=None, preview=False):
    """Recheck only contributing records. An unrelated addition cannot rewrite an old snapshot."""
    r = release_row(ctl,key) if index else state(ctl,key)
    if not r or not visible(ctl,r):
        raise RequestError(404, "当前项目未找到可用版本")
    if published and r["status"] != "PUBLISHED":
        conflict("请先发布该数据集版本")
    ds = next((d for d in list_research_datasets(ctl.db,ctl.tid) if d["datasetId"] == key), None)
    if not ds or ds.get("projectId") != ctl.space["project_id"] or ds["archived"]:
        conflict("版本未关联项目或已归档")
    return verify(ctl,r,ds,index,preview)


def verify(ctl, r, ds, index, preview):
    from app.project_scope import ProjectIndex
    criteria = ds["filterCriteria"]
    meta = ds["stats"]["snapshot"]
    if meta["kind"] != "projection" or r["manifest_hash"] != meta["sha256"]:
        conflict("发布依据与快照不符")
    manifest = snapshots.read(ctl.conn, ctl.tid, ds, metadata=True)
    if manifest["basis"]["criteria"] != snapshots.digest(snapshots.encoded(criteria)):
        conflict("取数清单已发生变化")
    frozen = json.loads(zlib.decompress(snapshots.read(ctl.conn,ctl.tid,ds)))
    keep = {ep["episodeId"]:ep["_selected"] for ep in frozen}
    selection = criteria["selection"]
    # Ranking a stay needs every candidate, even when the frozen table contains a single result.
    if preview and "encounter" not in criteria["criteria"] and selection["domain"] == "labs" and selection["rows"] in ("hit","item"):
        from app.lab_pages import overview
        if pages := overview(ctl):
            rule = criteria["criteria"]
            item = (rule["code"],rule["unit"]) if selection["rows"] == "item" else None
            index = ProjectIndex(ctl, state=pages.selected(ctl.conn, keep, item=item))
    idx = index or ProjectIndex(ctl)
    for bid in [*criteria["sources"], criteria["fromBatch"]]:
        if not (batch := idx.items.get(bid)) or batch["inactive"]:
            conflict("来源或治理批次已停用")
    scope = json.loads(ctl.space["scope"])
    if selection["domain"]=="analysis":
        # A lab may have admitted the stay to the cohort without appearing in the projected variables.
        if criteria["criteria"]["domain"]=="labs":
            screen = dict(domain="labs",rows="hit",fields=[],start="",end="")
            members = project_rows(idx,keep,scope,screen,criteria["criteria"],criteria["sources"])
            if sum(1 for _ in members)!=len(keep):
                conflict("研究表的检验入组依据已变化，请重新核验")
        data = dict(domain="analysis",plan=selection["plan"])
        # 仅已核验的冻结清单可指定历史算法，外部请求不接受此参数。
        current, rows = research_table.project(idx,keep,scope,data,criteria["sources"],criteria["reviewed"],
                                               schema_version=selection.get("schemaVersion"))
        if current != selection:
            conflict("研究表定义或检验映射已变化，请重新核对")
        ds["_entries"] = frozen
    else:
        rows = project_rows(idx,keep,scope,selection,criteria["criteria"],criteria["sources"],keep)
    if {ep["episodeId"]:snapshots.digest(snapshots.encoded(ep)) for ep in rows} != manifest["rows"]:
        conflict("已选记录发生更正、撤回或归属变化，请核对后另存新版")
    if preview and selection["domain"] == "labs":
        ds["_labContext"] = (frozen, manifest["basis"])
    fields = criteria["selection"]["fields"]
    data = [{f:row[f] for f in fields} for ep in frozen for row in ep["_selected"].values()]
    return ds, data


def withdraw(ctl, key, status, comment):
    prior = release_row(ctl,key)
    by, note = (prior["reviewer"], prior["comment"]) if status=="SUSPENDED" else (ctl.actor.name,comment)
    ctl.conn.execute("""UPDATE dataset_releases SET status=?,revision=revision+1,reviewer=?,comment=?,updated_at=?
                      WHERE tenant_id=? AND dataset_id=?""",
                     (status,by,note,now_str(),ctl.tid,key))
    ctl.conn.execute("""UPDATE controlled_exports SET status='REVOKED',artifact=NULL
                     WHERE tenant_id=? AND dataset_id=? AND status IN ('APPROVED','PENDING_FIRST','PENDING_SECOND')""",
                     (ctl.tid,key))
    ctl.audit("DATASET_"+status,key,{"comment":comment,"revision":prior["revision"]+1})


def recheck(ctl):
    from app.project_scope import Plan, ProjectIndex
    from app.intake_review import reopen
    from app.associations import recheck as check_assets
    reopen(ctl)
    check_assets(ctl)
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
        ds, rows = load(ctl,key,published="copyId" in body,preview=True)
        selection = ds["filterCriteria"]["selection"]
        fields = selection["fields"]
        preview = row["status"]=="PUBLISHED" and selection["domain"]=="images" and "pixelCopyId" in fields
        if "copyId" in body:
            from app.pixel_service import approved_copy, approved_frame
            copy = required_text(body,"copyId")
            if not preview or not any(r["pixelCopyId"]==copy for r in rows):
                raise RequestError(404,"当前版本未包含该脱敏副本")
            series, records = approved_copy(ctl,copy)
            n = positive_int(body,"frame",len(records))
            png = approved_frame(ctl,series,records[n-1],n)
            ctl.audit("DATASET_OPEN",key,{"revision":row["revision"],"copyId":copy,"frame":n})
            return dict(frame=n,frames=len(records),png=base64.b64encode(png).decode("ascii"))
        ctl.audit("DATASET_OPEN",key,{"revision":row["revision"], "page":body.get("page",1)})
        if selection["domain"]=="analysis":
            return research_table.view(ctl,ds["_entries"],selection,body,key)
        page = page_of(rows, body)
        labels = project_labels.page(selection, page, *ds.get("_labContext", ()))
        return {**page, "fields": fields, **labels, **({"previewCopies": True} if preview else {})}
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
        if row["frozen_by"] == ctl.actor.id or not can_publish(ctl):
            raise RequestError(403, "请由未编辑资料和冻结版本的审核人发布")
        load(ctl,key,published=False)
        ctl.conn.execute("""UPDATE dataset_releases SET status='PUBLISHED',revision=revision+1,
            reviewer=?,comment=?,updated_at=? WHERE tenant_id=? AND dataset_id=?""",
            (ctl.actor.name,comment,now_str(),ctl.tid,key))
        ctl.audit("DATASET_PUBLISHED",key,{"revision":row["revision"]+1,"comment":comment,"sha256":row["manifest_hash"]})
    return next(d for d in datasets(ctl) if d["datasetId"]==key)


def artifact(ds, rows, fmt, ctl=None):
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
        extra = {k:ds["filterCriteria"][k] for k in ("delivery",) if k in ds["filterCriteria"]}
        if ds["filterCriteria"]["selection"]["domain"]=="analysis":
            dictionary, lineage = research_table.supplement(ds)
            for name, raw in (("dictionary.json",snapshots.encoded(dictionary)),
                              ("lineage.jsonl",b"".join(snapshots.encoded(r)+b"\n" for r in lineage))):
                z.writestr(name,raw)
                extra[name] = snapshots.digest(raw)
        if "pixelCopyId" in fields:
            from app.pixel_service import write_copies
            extra = {"pixelFormat":"display-only-png-8bit", "pixels":write_copies(ctl,z,rows)}
        z.writestr("manifest.json",snapshots.encoded({**extra,"format":"lingshu-selection-v1","datasetId":ds["datasetId"],
            "versionTag":ds["versionTag"],"fields":fields,"records":len(rows),
            "snapshot":ds["stats"]["snapshot"]["sha256"],"jsonl":snapshots.digest(lines),"csv":snapshots.digest(table)}))
    return output.getvalue()
