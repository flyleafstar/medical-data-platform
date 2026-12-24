"""Small resumable, local-only comparison batches. Each step is one ordinary model request."""
import json

from app import mapping_assist, mapping_model, mapping_rules, standards
from app.batch_index import fingerprint
from app.governance import RequestError, positive_int, required_text, utc_now


def allow(ctl, write=True):
    if not ctl.space or write and not ctl.actor.editor:
        raise RequestError(403, "请由本项目治理人员执行批量比对")


def source(t):
    return fingerprint([t.get(k) for k in ("key", "count", "candidate", "native", "alternatives", "sourceSpecimen",
                                           "sourceMethod", "mixed", "caution", "warning", "assessment")])


def item(t, aliases):
    entry = dict(key=t["key"], revision=t["revision"], count=t["count"], proof=source(t),
                 status="WAIT", called=False, readonly=bool(t.get("active")), alias=bool(t.get("alternatives")))
    entry["term"] = {k: t[k] for k in ("batchId", "localCode", "rawName", "unit")}
    if t.get("candidate"):
        entry["reference"] = t["candidate"]
    why = ""
    if t.get("pending") or t.get("native") or t["history"] and not t.get("active"):
        why = "已有来源编码、待审或历史变更，请单独处理"
    elif t.get("prior") or t.get("knowledge", {}).get("state") == "CONFLICT":
        why = "请先核对项目映射库中的依据或冲突"
    elif t.get("active"):
        known = t.get("candidate") or {}
        if not known.get("editionId") or t["active"].get("editionId") != known["editionId"] or t["active"].get("stdCode") != known["stdCode"]:
            why = "已有生效映射，缺少相同版本的可比候选"
    elif entry["alias"]:
        if not aliases:
            why = "未选择在本机核对院内别名"
    else:
        state, reason = mapping_rules.classify(t, "MAP")
        if state != "READY":
            why = reason
    if why:
        entry.update(status="SKIP", message=why)
    return entry


def create(ctl, body):
    allow(ctl)
    cfg = mapping_model.status(ctl.tid)
    if cfg["mode"] != "local":
        raise RequestError(403, "批量比对只使用本机模型，外部服务须在单条详情中确认")
    keys = body.get("keys")
    if (set(body) != {"keys","aliases"} or type(body["aliases"]) is not bool or not isinstance(keys,list)
            or not 1 <= len(keys) <= 50 or not all(isinstance(k,str) for k in keys) or len(set(keys)) != len(keys)):
        raise RequestError(400, "请选取 1 至 50 个不同的检验词条并确认别名范围")
    terms = standards.inventory(ctl)[0]
    if any(k not in terms or terms[k]["domain"] != "MEASUREMENT_LIS" for k in keys):
        raise RequestError(409, "请重新选取本项目内的检验词条")
    items = [item(terms[k], body["aliases"]) for k in keys]
    key = ctl.conn.execute("""INSERT INTO mapping_runs(tenant_id,owner,author,model,version,created,items)
        VALUES (?,?,?,?,?,?,?)""", (ctl.tid,ctl.actor.id,ctl.actor.name,cfg["model"],ctl.release["version"],
                                  utc_now().isoformat(),json.dumps(items,ensure_ascii=False))).lastrowid
    ctl.audit("MAPPING_RUN", str(key), {"terms":len(items), "aliases":body["aliases"], "model":cfg["model"],
                                       "queued":sum(t["status"]=="WAIT" for t in items)})
    return read(ctl, {"id":key})


def summaries(ctl):
    return [dict(r) for r in ctl.conn.execute("""SELECT id,author,created,model,submitted,json_array_length(items) AS total,
        (SELECT count(*) FROM json_each(items) WHERE json_extract(value,'$.status')='WAIT') AS waiting
        FROM mapping_runs WHERE tenant_id=? ORDER BY id DESC""", (ctl.tid,))]


def read(ctl, body):
    allow(ctl, False)
    key = positive_int(body,"id",2**63-1)
    r = ctl.conn.execute("SELECT * FROM mapping_runs WHERE tenant_id=? AND id=?", (ctl.tid,key)).fetchone()
    if not r:
        raise RequestError(404, "当前项目中找不到这次批量比对")
    items = json.loads(r["items"])
    states = dict(ctl.conn.execute("""SELECT term_key,status FROM standard_changes
        WHERE tenant_id=? AND json_extract(proposal,'$.mappingRunId')=?""", (ctl.tid,key)))
    for t in items:
        if t["key"] in states:
            t["review"] = states[t["key"]]
    return dict(id=key, mine=r["owner"]==ctl.actor.id, author=r["author"], created=r["created"], model=r["model"],
                stale=r["version"]!=ctl.release["version"], submitted=r["submitted"], items=items,
                waiting=sum(t["status"]=="WAIT" for t in items))


def writable(ctl, body):
    allow(ctl)
    run = read(ctl,body)
    if not run["mine"]:
        raise RequestError(403, "只有发起人可以继续本批或提交")
    if run["submitted"] or run["stale"]:
        raise RequestError(409, "本批已送审或数据版本已变化，请查看历史并按需重新比对")
    cfg = mapping_model.status(ctl.tid)
    if cfg["mode"] != "local" or cfg["model"] != run["model"]:
        raise RequestError(409, "本机模型已变化，请重新比对")
    return run


def current(terms, row):
    t = terms.get(row["key"])
    if not t or t["revision"] != row["revision"] or source(t) != row["proof"] or t.get("prior") or (
            t.get("knowledge",{}).get("state")=="CONFLICT"):
        raise RequestError(409, "词条、来源或词库依据已变化，请重新比对")
    return t


def prepare(ctl, body):
    if set(body) != {"id","key"}:
        raise RequestError(400, "请按本批的顺序执行比对")
    run = writable(ctl, body)
    first = next((r for r in run["items"] if r["status"]=="WAIT"), None)
    if not first or first["key"] != body["key"]:
        raise RequestError(409, "本批进度已变化，请重新打开")
    term = current(standards.inventory(ctl)[0], first)
    task = mapping_assist.compare(ctl,term,first["alias"])
    if "skip" in task or task["mode"]!="local":
        raise RequestError(409, "候选或本机模型已变化，请重新核对")
    task["context"].update(runId=run["id"],actor=ctl.actor.id)
    return task


def finish(ctl, task, answer):
    ctx = task["context"]
    run = read(ctl, {"id":ctx["runId"]})
    if "value" not in answer:
        ctl.audit("MAPPING_RUN_PAUSED",str(run["id"]),{"model":run["model"]})
        return {**run,"paused":answer.get("error","本次未取得结果，可稍后继续")}
    result = mapping_assist.finish(ctl,task,answer)
    row = next(i for i in run["items"] if i["key"]==ctx["key"])
    row.update({k:result[k] for k in ("status","message","called","code","options","comparisonId") if k in result})
    if row["status"]=="SUGGEST":
        row["suggestion"] = result["suggestion"]
    run["waiting"] -= 1
    ctl.conn.execute("UPDATE mapping_runs SET items=? WHERE tenant_id=? AND id=?",
                     (json.dumps(run["items"],ensure_ascii=False),ctl.tid,run["id"]))
    return run


def entries(ctl, batch, terms):
    if not isinstance(batch,dict) or set(batch)!={"id","selected"} or not isinstance(batch["selected"],list):
        raise RequestError(400, "请选择已核对的比对结果")
    run = writable(ctl,batch)
    if run["waiting"]:
        raise RequestError(409, "请先完成本批比对")
    rows = {t["key"]:t for t in run["items"]}
    selected = batch["selected"]
    if not 1<=len(selected)<=len(rows):
        raise RequestError(400, "请至少选取一条本批候选")
    result = []
    for choice in selected:
        if not isinstance(choice,dict) or set(choice)-{"key","basis"}:
            raise RequestError(400, "提交时仅选择已核对项及独立依据")
        row = rows.pop(required_text(choice,"key"),None)
        if not row or row["readonly"] or row["status"] not in ("AGREE","SUGGEST"):
            raise RequestError(409, "只允许送审本批中未生效、无分歧且不重复的候选")
        t = current(terms,row)
        if row["status"]=="SUGGEST":
            proposed = dict(row["suggestion"],basis=required_text(choice,"basis",8,300))
        else:
            proposed = t["candidate"]
        if proposed["stdCode"] != row["code"]:
            raise RequestError(409, "模型与原始依据不一致")
        result.append(dict(proposed,key=t["key"],revision=t["revision"],mappingRunId=run["id"],
                           comparisonId=row["comparisonId"],sourceProof=row["proof"]))
    return result
