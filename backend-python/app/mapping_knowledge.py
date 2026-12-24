"""Live project knowledge. Rebuild from independent decisions, never copy patient rows or apply silently."""
from collections import defaultdict
import json

from app import mapping_library as lib, mimic_loinc
from app.batch_index import fingerprint
from app.governance import RequestError, required_text

FIELDS = ("domain", "localCode", "rawName", "unit", "sourceSpecimen", "sourceMethod")
LABELS = {"rawName": "名称", "unit": "单位", "sourceSpecimen": "标本", "sourceMethod": "方法"}
EVIDENCE = ("stdCode", "stdName", "editionId", "version", "sha256")


def state(t, name, reason):
    t["knowledge"] = {"state": name, "reason": reason}


def evidence(t, verify):
    a = t["active"]
    if not a.get("editionId"):
        return "REFERENCE", "人工填写，未核词库，仅供查阅"
    try:
        verify(t, a)
    except (RequestError, ValueError, OSError):
        return "CONFLICT", "词库版本、适用性或核对依据已变化"
    if a["editionId"] == mimic_loinc.EDITION:
        return "SAMPLE", "公开样本核对结果只适用于原版数据"
    if t.get("pending") or t.get("warning") or t.get("mixed"):
        return "CONFLICT", "原项有待审变更或来源冲突，暂停推荐"
    if a.get("priorId"):
        return "LINKED", "引用项目映射并经复核，后续建议仍以原始依据为准"
    if (not t["localCode"] or not t["rawName"] or t.get("native")
            or t["domain"] == "MEASUREMENT_LIS" and a["editionId"] != lib.EDITION):
        return "REFERENCE", "仅保留原批次核对结果"
    return "VERIFIED", "已核对词库与来源，可供同一接口的新批次试跑"


def difference(t, base, feeds):
    if not feeds.get(t["batchId"]) or feeds[t["batchId"]] != feeds.get(base["batchId"]):
        return "同码的接入接口不同或未经核验"
    diff = [f"{label}不同（{base.get(k) or '空'} → {t.get(k) or '空'}）" for k, label in LABELS.items()
            if base.get(k, "") != t.get(k, "")]
    return "、".join(diff) or "同码缺少可复用的词库依据"


def annotate(ctl, terms, verify, features=None):
    feeds = dict(ctl.conn.execute("SELECT DISTINCT run_id,feed FROM feed_events WHERE tenant_id=?", (ctl.tid,)))
    groups, codes, seeds_by_id = defaultdict(list), {}, {}
    for t in terms.values():
        feed = feeds.get(t["batchId"])
        if feed:
            groups[(feed, *(t.get(k, "") for k in FIELDS))].append(t)
        if t.get("active"):
            code = (t["domain"], t["localCode"])
            if code not in codes or codes[code]["active"]["id"] < t["active"]["id"]:
                codes[code] = t
            kind, reason = evidence(t, verify)
            if kind == "VERIFIED" and not feed:
                kind, reason = "REFERENCE", "未关联到可核验的增量接口，仅供查阅"
            state(t, kind, reason)
            if kind == "VERIFIED":
                seeds_by_id[t["active"]["id"]] = t
        elif t.get("pending"):
            state(t, "PENDING", "等待独立复核")
        elif t["history"]:
            state(t, "INACTIVE", "已退回或撤回，仅保留历史")
    for group in groups.values():
        active = [t for t in group if t.get("active")]
        results = {tuple(t["active"].get(k) for k in EVIDENCE) for t in active}
        conflict = len(results) > 1 or any(t["knowledge"]["state"] == "CONFLICT" for t in active)
        seeds = [t for t in active if t["knowledge"]["state"] == "VERIFIED"]
        seed = max(seeds, key=lambda s: s["active"]["id"], default=None)
        for t in group:
            if conflict:
                state(t, "CONFLICT", "相同来源已有不同结论或依据变化，暂停推荐")
                continue
            if (t.get("active") or not seed or any(h["status"] != "PENDING" for h in t["history"])
                    or t.get("pending") and not t["pending"].get("priorId")):
                continue
            source = seed["active"]
            if (t.get("mixed") or t.get("warning") or t.get("native")
                    or t["domain"] == "MEASUREMENT_LIS" and not lab_match(t, source)):
                state(t, "CONFLICT", "来源声明、单位或检验条件不支持沿用")
                continue
            t["prior"] = {**{k: source[k] for k in EVIDENCE}, "id": source["id"],
                          "batchId": seed["batchId"], "key": seed["key"], "support": len(seeds)}
            if not t.get("pending"):
                state(t, "READY", "同一接口、原项、标本、方法和单位一致，仍须独立复核")
    vocabulary = learn(ctl, terms, feeds)
    if features is not None:
        features["vocabulary"] = vocabulary
    for t in terms.values():
        proposal = t.get("pending") or t.get("active") or {}
        origin = proposal.get("priorId")
        if origin:
            base = seeds_by_id.get(origin)
            if not base or base["knowledge"]["state"] != "VERIFIED" or (
                    t.get("pending") and (t.get("prior", {}).get("id") != origin
                    or t.get("prior", {}).get("learnProof") != proposal.get("learnProof"))):
                state(t, "CONFLICT", f"原审批 #{origin} 已变化，须重新核实")
        if "knowledge" not in t and t["localCode"] and not t.get("mimic") and t["domain"] != "PACS_PROTOCOL":
            base = codes.get((t["domain"], t["localCode"]))
            if base:
                state(t, "CONFLICT", difference(t, base, feeds))


def lab_match(t, source):
    candidate = t.get("candidate") or {}
    if candidate.get("editionId") == lib.EDITION:
        return all(candidate.get(k) == source.get(k) for k in EVIDENCE)
    # A local alias must still have one unambiguous anchor in the current dictionary.
    return bool(t.get("alternatives") and lib.alias_match(t, source["stdCode"]))


def entry(t):
    prior = t["prior"]
    learned = prior.get("learnProof")
    reason = f'院内术语换码 {prior["localCode"]} → {t["localCode"]}' if learned else "同源跨批核对"
    return dict(key=t["key"], revision=t["revision"], priorId=prior["id"],
                basis=f'项目映射 #{prior["id"]} · {reason}', **{k:prior[k] for k in (*EVIDENCE, "learnProof") if k in prior})


def check(t, change):
    prior = t.get("prior") or {}
    if (type(change.get("priorId")) is not int or change["priorId"] != prior.get("id")
            or any(change.get(k) != prior.get(k) for k in (*EVIDENCE, "learnProof"))):
        raise RequestError(409, "项目映射或来源已变化，请退回后重新核对")


def learn(ctl, terms, feeds):
    """Collect independent LIS decisions by label, not code. Never train on a previous reuse."""
    names, codes = defaultdict(list), defaultdict(set)
    for t in terms.values():
        feed = feeds.get(t["batchId"])
        if not feed or t["domain"] != "MEASUREMENT_LIS" or not t["localCode"]:
            continue
        signature = (feed, t["rawName"].strip().casefold(), t["unit"], t.get("sourceSpecimen"), t.get("sourceMethod"))
        names[signature].append(t)
        codes[feed, t["localCode"]].add(signature)
    if not names:
        return []
    settings = {}
    for key, stamp, log in ctl.conn.execute("""SELECT target_biz_id,audit_id,diff_summary_json FROM audit_chain
            WHERE tenant_id=? AND action_code='TERM_LEARNING' ORDER BY audit_id""", (ctl.tid,)):
        settings[key] = dict(json.loads(log), stamp=stamp)
    entries = []
    for signature, group in names.items():
        roots = [t for t in group if t.get("knowledge", {}).get("state") == "VERIFIED"]
        if not roots:
            continue
        key = fingerprint([ctl.tid, signature])
        config = settings.get(key, {})
        seed = max(roots, key=lambda t:t["active"]["id"])
        source = seed["active"]
        active = [t for t in group if t.get("active")]
        conflict = any(t["knowledge"]["state"] not in ("VERIFIED","LINKED")
                       or any(t["active"].get(k) != source.get(k) for k in EVIDENCE)
                       or len(codes[signature[0],t["localCode"]]) != 1 for t in active)
        blocked = {t["localCode"] for t in group if not t.get("active") and
                   any(h["status"] != "PENDING" for h in t["history"])}
        ids = sorted(t["active"]["id"] for t in roots)
        paused = config.get("paused", False)
        proof = fingerprint([key, ids, config.get("stamp"), conflict, sorted(blocked)])
        entry = dict(key=key, proof=proof, source=seed["key"], feed=signature[0], approvals=ids,
                     paused=paused, conflict=conflict, reason=config.get("reason",""), ready=[],
                     applied=[t["key"] for t in active if t["active"].get("learnProof")])
        entries.append(entry)
        for t in group:
            if (t.get("active") or t.get("prior") or t["batchId"] == seed["batchId"]
                    or t["localCode"] == seed["localCode"] or t.get("pending") and not t["pending"].get("learnProof")):
                continue
            if (paused or conflict or t["localCode"] in blocked or t.get("native") or t.get("warning")
                    or t.get("mixed") or len(codes[signature[0], t["localCode"]]) != 1 or not lab_match(t, source)):
                if not t["history"]:
                    state(t, "CONFLICT", "院内术语已暂停，或原码、来源及复核依据不一致")
                continue
            t["prior"] = dict(id=source["id"], batchId=seed["batchId"], key=seed["key"], support=len(roots),
                              localCode=seed["localCode"], learnProof=proof, **{k:source[k] for k in EVIDENCE})
            if not t.get("pending"):
                state(t, "LEARNED", "同接口、名称、标本、方法和单位一致，原码不同，请单独试跑并复核")
                entry["ready"].append(t["key"])
    return sorted(entries, key=lambda e:(-len(e["ready"]),e["key"]))


def configure(ctl, entries, body):
    if not ctl.space or not ctl.actor.editor:
        raise RequestError(403, "请由本项目治理人员管理换码建议")
    if set(body) != {"key","proof","paused","reason"} or type(body["paused"]) is not bool:
        raise RequestError(400, "请指定本项目词条、操作和原因")
    entry = next((x for x in entries if x["key"] == body["key"]), None)
    if not entry or body["proof"] != entry["proof"] or entry["paused"] == body["paused"]:
        raise RequestError(409, "原审批或换码设置已变化，请刷新词表")
    ctl.audit("TERM_LEARNING", entry["key"], dict(paused=body["paused"], reason=required_text(body,"reason",4,160)))
    return {"paused": body["paused"]}
