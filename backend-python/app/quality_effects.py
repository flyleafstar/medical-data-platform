"""Project-level deltas. Persist counts and membership digests, never rows or patient identifiers."""
from collections import Counter
import json

from app.batch_index import fingerprint
from app.fusion_service import compute_tenant_multimodal_state
from app.governance import RequestError, positive_int
from app.quality_advisor import EDITION, measure, require_project
from app.quality_checks import IDENTIFIER, classify, definition, enriched, records, supported, templates


def population(episodes, domain, code=""):
    return fingerprint(sorted((ep["episodeId"], ep["personId"], r["batchId"], r[IDENTIFIER[domain]])
                              for ep in episodes for r in records(domain, ep, ep["qcContext"])
                              if not code or classify(code, r, ep.get("qcContext"))[0] in ("hits", "missed")))


def activity(ctl, episodes):
    counts = Counter(runs=0, queued=0, skipped=0, compared=0, agreed=0, suggested=0, held=0,
                     pending=0, approved=0, rejected=0, applied=0, rows=0)
    for raw, in ctl.conn.execute("SELECT items FROM mapping_runs WHERE tenant_id=?", (ctl.tid,)):
        counts["runs"] += 1
        for item in json.loads(raw):
            counts[{"WAIT":"queued","SKIP":"skipped","AGREE":"agreed","SUGGEST":"suggested","HOLD":"held"}[item["status"]]] += 1
            counts["compared"] += int(item["called"])
    applied = Counter(r["mappingRevision"] for ep in episodes for r in ep["lisDetails"] if r.get("mappingRevision"))
    for key, status in ctl.conn.execute("""SELECT id,status FROM standard_changes
            WHERE tenant_id=? AND json_extract(proposal,'$.mappingRunId') IS NOT NULL""", (ctl.tid,)):
        counts[status.lower()] += 1
        if key in applied:
            counts["applied"] += 1
            counts["rows"] += applied[key]
    return dict(counts)


def snapshot(ctl, mapped=True, state=None):
    if state is None:
        state = ctl.clinical_state() if mapped else compute_tenant_multimodal_state(ctl.conn, ctl.tid, apply_mappings=False)
    episodes = enriched(ctl, state)
    scoped = [code for code, in ctl.conn.execute("SELECT rule_code FROM qc_rules WHERE tenant_id=? ORDER BY rule_code",
                                                (ctl.tid,)) if "@" in code and supported(code)]
    stats = {}
    for code in (*templates(True), *scoped):
        result = measure(ctl.tid, code, episodes, [])[0]
        stats[code] = {**result["stats"], **result["coverage"]}
    scope = {d: population(episodes, d) for d in IDENTIFIER}
    for code, counts in stats.items():
        if counts["checked"] != counts["inputs"]:
            scope[code] = population(episodes, definition(code)[0], code)
    passed = sum(e["crossModalQcStatus"]=="PASS" for e in episodes)
    totals = dict(passed=passed, blocked=len(episodes)-passed, unlinked=len(state["orphanRecords"]),
                  copies=sum(bool(s.get("pixelCopyId")) for e in episodes for s in e["pacsSeriesList"]))
    return dict(edition=EDITION, version=ctl.release["version"], stats=stats, scope=scope, events=len(episodes), totals=totals,
                unlinked=len(state["orphanRecords"]), activity=activity(ctl, episodes) if mapped else None)


def baselines(ctl):
    return [dict(id=r[0], date=r[1], version=r[2], author=r[3], automatic=bool(r[4])) for r in ctl.conn.execute("""
        SELECT audit_id,created_at,json_extract(diff_summary_json,'$.version'),operator_name,json_extract(diff_summary_json,'$.automatic')
        FROM audit_chain WHERE tenant_id=? AND action_code='QUALITY_BASELINE' ORDER BY audit_id DESC""", (ctl.tid,))]


def previous(ctl, key):
    row = ctl.conn.execute("""SELECT diff_summary_json FROM audit_chain
        WHERE tenant_id=? AND audit_id=? AND action_code='QUALITY_BASELINE'""", (ctl.tid,key)).fetchone()
    if not row:
        raise RequestError(404, "本项目未找到该对照基线")
    return json.loads(row[0])


def handle(ctl, route, body):
    require_project(ctl)
    save = route == "POST /qc/baseline"
    if save and not ctl.actor.editor:
        raise RequestError(403, "请由治理人员保存基线")
    if set(body) - ({"proof"} if save else {"baselineId"}):
        raise RequestError(400, "只可选择本项目的基线或当前试算结果")
    history = baselines(ctl)
    if body.get("baselineId")=="latest":
        key = history[0]["id"] if history else None
    else:
        key = positive_int(body,"baselineId",2**63-1) if "baselineId" in body else None
    before = previous(ctl,key) if key else None
    after = snapshot(ctl)
    proof = fingerprint([ctl.tid, ctl.actor.id, after])
    if save:
        if body.get("proof") != proof:
            raise RequestError(409, "项目数据或治理进度已变化，请刷新后再保存")
        if not any(s["records"] for s in after["stats"].values()):
            raise RequestError(409, "暂无已关联资料，不能保存空基线")
        if history:
            last = previous(ctl,history[0]["id"])
            if all(last.get(k)==v for k,v in after.items()):
                return {"id":history[0]["id"],"existing":True}
        return {"id":ctl.audit("QUALITY_BASELINE",ctl.tid,after)["auditId"]}
    if before is None:
        before = snapshot(ctl,False)
    from app.quality_drafts import domain_allowed, hidden_rules
    from app.reports import scope_for
    fields = scope_for(ctl).get("fields", {})
    hidden = hidden_rules(ctl, after["stats"])
    rows = []
    for code, current in after["stats"].items():
        if code in hidden or not domain_allowed(code, fields):
            continue
        domain, name = definition(code)
        prior = before["stats"].get(code)
        same = bool(prior and before["edition"]==after["edition"] and prior["records"]==current["records"]
                    and before["scope"].get(code, before["scope"][domain])==after["scope"].get(code, after["scope"][domain]))
        rows.append(dict(code=code,name=name,domain=domain,before=prior,after=current,comparable=same,
                         reduction=prior["hits"]-current["hits"] if same else None))

    def totals(data):
        return dict(data, copies=0) if data and "images" not in fields else data

    metrics = after["activity"]
    return dict(proof=proof, history=history, baselineId=key, version=after["version"], events=after["events"],
                edition=after["edition"], priorEdition=before["edition"],
                unlinked=after["unlinked"], rows=rows, activityRestricted="labs" not in fields,
                activity=metrics if "labs" in fields else dict.fromkeys(metrics, 0),
                copiesRestricted="images" not in fields,
                priorTotals=totals(before.get("totals")) if key else None, totals=totals(after["totals"]))
