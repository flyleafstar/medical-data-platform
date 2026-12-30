"""批次对账只统计该批来源。原表行、检验行、词条、就诊和快照分别计数。"""
from collections import Counter, defaultdict
import json
import zlib

from app import snapshots
from app.governance import RequestError
from app.unlinked_labs import COUNTS, registered


def lab_sources(ctl, sources):
    result = {}
    for batch, raw in ctl.conn.execute("SELECT batch_id,manifest_json FROM import_batches WHERE tenant_id=?", (ctl.tid,)):
        if batch not in sources:
            continue
        for doc in json.loads(raw):
            for f in doc.get("sheets", [doc]):
                if f.get("modality") != "LIS" or "rowCount" not in f:
                    continue
                match = COUNTS.fullmatch(f.get("detail",""))
                if not match and "tableIndex" not in f:
                    continue  # 字典表或无可核对明细的旧导入
                account = result.setdefault(batch, Counter())
                account["input"] += f["rowCount"]
                if match:
                    account["missingVisit"] += int(match[3])
                    account["unknownVisit"] += int(match[4])
                    if match[5]=="仅保留在原件中" and not registered(ctl,batch):
                        account["original"] += int(match[3])+int(match[4])
    for batch, meta in ctl.conn.execute("""SELECT target_biz_id, diff_summary_json FROM audit_chain
            WHERE tenant_id=? AND action_code='LOCAL_RESEARCH_UPLOAD'""", (ctl.tid,)):
        if batch in result and (stats := json.loads(meta).get("labReplay")):
            result[batch].update({k:stats.get(k,0) for k in ("duplicates","unkeyed","suspected")})
    for batch, status, n in ctl.conn.execute("""SELECT batch_id,status,count(*) FROM intake_decisions
            WHERE tenant_id=? AND kind='LAB_CORRECTION' GROUP BY batch_id,status""",(ctl.tid,)):
        if batch in result:
            result[batch]["corrections"] += n
            if status=="PENDING":
                result[batch]["pendingCorrections"] += n
    return result


def account(ctl, item, report):
    labs = lab_sources(ctl, report["sources"])
    covered = Counter()
    linked = {r["ref"] for r in report["rows"] if r["domain"]=="LIS" and not r.get("allocation")}
    for r in report["rows"]:
        if r["domain"]=="HIS":
            r["hasLabs"] = r["ref"] in linked
            covered["withLabs" if r["hasLabs"] else "withoutLabs"] += 1
        if r["domain"]=="LIS" and r["batch"] in labs:
            labs[r["batch"]][r.get("allocation","linked")] += 1
        elif r.get("allocation") and r["batch"] in labs:
            labs[r["batch"]][r["allocation"]] += 1
        if r["domain"]=="LIS":
            key = "passed" if report["cases"][r["ref"]]["passed"] else "blocked"
            covered[key] += 1
    for counts in labs.values():
        counts["difference"] = counts["input"]-sum(counts[k] for k in (
            "duplicates","original","linked","standalone","patientOnly","orphan","open","review","excluded"))
    terms = defaultdict(Counter)
    for t in report["terms"].values():
        summary = terms[t["domain"]]
        flag = "active" if t["revision"] else t["state"].lower()
        summary[flag] += 1
        summary[flag+"Rows"] += t["count"]
        summary["terms"] += 1
        summary["records"] += t["count"]
        if t.get("assessment"):
            summary["assessed"] += 1
            summary["assessedActive" if t["revision"] else "assessedMissing"] += 1
        if t["pending"] and t["revision"]:
            summary["changes"] += 1
    return dict(labs=labs, terms=terms, covered=covered, owner=item.get("owner",""),
                jobs=item.get("projectJobs",[]))


def deliveries(ctl, batch):
    from app.version_release import datasets
    if not ctl.space:
        return []
    fields = ("datasetId","name","versionTag","status","patients","events","unlinked","records")
    return [dict({k:v[k] for k in fields if k in v}, domain=v["selection"]["domain"],
                 columns=len(v["selection"]["fields"]))
            for v in datasets(ctl) if v.get("batchId")==batch]


def filter_versions(ctl, rows):
    """执行历史的关联名单仍须按当前岗位过滤，不改写保存的证据。"""
    from app.version_release import state, visible
    if not ctl.space:
        return
    ids = {d["id"] for row in rows for d in (row.get("case") or {}).get("datasets", [])}
    allowed = {key for key in ids if (r := state(ctl,key)) and visible(ctl,r)}
    for row in rows:
        case = row.get("case")
        if case and case.get("datasets"):
            row["case"] = dict(case, datasets=[d for d in case["datasets"] if d["id"] in allowed])


def selected_row(ctl, dataset, ref):
    """只在打开相关的追溯记录时核验快照，不把数值写入批次执行历史。"""
    meta = dataset["stats"].get("snapshot")
    if not meta or meta["kind"]=="study":
        return None
    manifest = snapshots.read(ctl.conn, ctl.tid, dataset, metadata=True)
    if manifest["basis"]["criteria"] != snapshots.digest(snapshots.encoded(dataset["filterCriteria"])):
        raise RequestError(409, "快照取数依据已变化")
    payload = snapshots.read(ctl.conn, ctl.tid, dataset)
    ep = next((r for r in json.loads(zlib.decompress(payload)) if r["episodeId"]==ref), None)
    if not ep or snapshots.digest(snapshots.encoded(ep)) != manifest["rows"].get(ref):
        raise RequestError(409, "冻结记录无法核验")
    return ep


def uses(ctl, row, case, current):
    from app.dataset_service import list_research_datasets
    from app.extraction import DETAIL
    from app.version_release import state as release_state, visible
    if not case or not case.get("datasets"):
        return []
    by_id = {d["datasetId"]:d for d in list_research_datasets(ctl.db,ctl.tid)}
    key = current.get("recordId")
    domain = {"LIS":"labs","EMR":"notes","PACS":"images","PATH":"slides","HIS":"visits"}.get(row["domain"])
    items = []
    for entry in case["datasets"]:
        ds = by_id.get(entry["id"])
        release = release_state(ctl,entry["id"]) if ctl.space else None
        if ctl.space and (not release or not visible(ctl,release)):
            continue
        state = "历史证据不足"
        variables = []
        if ds and key and domain:
            try:
                if release and release["manifest_hash"]!=ds["stats"]["snapshot"]["sha256"]:
                    raise RequestError(409,"发布依据与快照不符")
                ep = selected_row(ctl,ds,row["ref"])
                if ep and "_selected" in ep:
                    spec = ds["filterCriteria"]["selection"]
                    if spec["domain"]=="analysis" and domain=="labs":
                        from app.lab_reports import provenance
                        src = provenance(ctl).get(key)
                        if src:
                            variables = [name for name, trace in ep["_trace"].items() if any(
                                all(r.get(k)==src[k] for k in ("batch","source","line")) for r in trace["sources"])]
                            state = "已用于变量" if variables else "关联未直接采用"
                    elif spec["domain"]==domain and key in ep["_selected"]:
                        state = "已采用"
                    else:
                        state = "关联未直接采用"
                elif ep:
                    if domain=="visits":
                        state = "已采用"
                    else:
                        field, ident = DETAIL[domain]
                        state = "已采用" if any(r.get(ident)==key for r in ep.get(field,())) else "关联未直接采用"
            except (RequestError, KeyError, ValueError, zlib.error):
                state = "快照无法核验"
        items.append(dict(entry, use=state, variables=variables, status=release["status"] if release else ""))
    return items
