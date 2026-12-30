"""Compile a fixed mapping/check template against the selected, current project terms."""
import json
from collections import Counter

from app import mapping_knowledge, mapping_library as lib, mimic_loinc, standards
from app.batch_index import fingerprint
from app.governance import RequestError, positive_int, required_text

ACTIONS = ("MAP", "HOLD", "UNIT", "DEVICE", "REUSE", "LEARN")
FIELDS = ("action", "concept", "unit", "specimen", "editionId")
DEFAULT = dict(action="MAP", concept="", unit="", specimen="", editionId="")


def concepts():
    result = {}
    try:
        for alias, rows in lib.dictionary().items():
            result[alias] = rows[0]["aliases"].split("|")[0]
        for r in mimic_loinc.read("mimic_loinc.csv", mimic_loinc.DECISIONS):
            result.setdefault(r["label"].casefold(), r["label"])
    except (ValueError, OSError):
        pass
    return result


def presets(ctl):
    rows = ctl.conn.execute("""SELECT audit_id,diff_summary_json,created_at FROM audit_chain
        WHERE tenant_id=? AND action_code IN ('MAPPING_PRESET','MAPPING_RETIRE') ORDER BY audit_id""",(ctl.tid,))
    active = {}
    for key, raw, date in rows:
        v = json.loads(raw)
        if "retire" in v:
            active.pop(v["retire"], None)
        else:
            active[key] = dict(id=key, name=v["name"], rule=v["rule"], author=v["actorName"], created=date)
    return list(reversed(active.values()))


def manage(ctl, body):
    if not ctl.space or not ctl.actor.editor:
        raise RequestError(403, "请由本项目治理人员管理映射规则")
    existing = presets(ctl)
    if set(body) == {"retire"}:
        key = positive_int(body,"retire",2**63-1)
        if not any(p["id"] == key for p in existing):
            raise RequestError(409, "规则已停用或不属于当前项目")
        ctl.audit("MAPPING_RETIRE", str(key), {"retire":key})
    elif set(body) == {"name","proof"}:
        name = required_text(body,"name",2,60)
        proof = required_text(body,"proof",64,64)
        row = ctl.conn.execute("""SELECT audit_id,diff_summary_json FROM audit_chain WHERE tenant_id=?
            AND action_code='MAPPING_TRIAL' AND target_biz_id=? AND json_extract(diff_summary_json,'$.actorId')=?
            ORDER BY audit_id DESC LIMIT 1""", (ctl.tid, proof, ctl.actor.id)).fetchone()
        if not row:
            raise RequestError(409, "请先在本项目完成映射试跑")
        rule = check(json.loads(row[1])["rule"])
        if any(p["name"] == name or p["rule"] == rule for p in existing):
            raise RequestError(409, "已有同名或相同条件的规则，请直接选用")
        ctl.audit("MAPPING_PRESET", proof, dict(name=name, rule=rule, trial=row[0]))
    else:
        raise RequestError(400, "只能保存已试跑的规则条件或停用已有规则")
    return presets(ctl)


def menu(ctl):
    from app.mapping_model import status
    recent = []
    for row, in ctl.conn.execute("""SELECT diff_summary_json FROM audit_chain
            WHERE tenant_id=? AND action_code='MAPPING_TRIAL' ORDER BY audit_id DESC LIMIT 30""", (ctl.tid,)):
        rule = json.loads(row)["rule"]
        if rule not in recent:
            recent.append(rule)
    return {"concepts": sorted(set(concepts().values())), "recent": recent[:5], "model": status(ctl.tid, ctl),
            "unitCodes": sorted(set(lib.UNITS.values())), "presets": presets(ctl) if ctl.space else None}


def check(rule):
    if not isinstance(rule, dict) or set(rule) != set(FIELDS) or not all(isinstance(v, str) for v in rule.values()):
        raise RequestError(400, "规则只能包含动作、检验项目、单位、标本和词库版本")
    if (rule["action"] not in ACTIONS or rule["unit"] not in {"", *lib.UNITS.values()}
            or rule["specimen"] not in {"", *lib.SPECIMEN.values()}
            or rule["concept"] not in {"", *concepts().values()} or len(rule["editionId"]) > 96):
        raise RequestError(400, "规则条件超出支持范围，请核对预设选项")
    if rule["action"] == "DEVICE" and any(rule[k] for k in FIELDS[1:]):
        raise RequestError(400, "设备类型与检验条件不能混用")
    if rule["editionId"] and (rule["action"] not in ("MAP", "HOLD") or any(rule[k] for k in FIELDS[1:4])):
        raise RequestError(400, "诊断和手术词库不能与检验条件混用")
    return rule


def classify(t, action):
    if action == "DEVICE":
        return ("INFO", "DICOM · " + t["modality"] + "，不推断检查协议") if t.get("modality") else (
            "HOLD", "设备类型未收录，请核查 DICOM Modality")
    if action == "UNIT":
        if not t.get("ucum"):
            return "HOLD", "单位未填或有歧义"
        if t.get("warning") or t.get("caution"):
            return "HOLD", t.get("warning") or t["caution"]
        return "INFO", "UCUM · " + t["ucum"] + "，不换算结果"
    if t.get("mixed") or t.get("suspended"):
        return "HOLD", t["warning"]
    if t.get("pending"):
        return "PENDING", "已在复核中"
    if t.get("active"):
        return "ACTIVE", "已有生效映射"
    if t["history"]:
        return "HOLD", "存在退回或撤回记录，须单独复查"
    if action in ("REUSE", "LEARN"):
        if t.get("prior") and bool(t["prior"].get("learnProof")) == (action == "LEARN"):
            return "READY", mapping_knowledge.entry(t)["basis"]
        return "HOLD", t.get("knowledge", {}).get("reason", "没有同源且已核验的跨批依据")
    if t.get("knowledge", {}).get("state") == "CONFLICT":
        return "HOLD", t["knowledge"]["reason"]
    c = t.get("candidate") or {}
    if t.get("warning") and c.get("editionId") != mimic_loinc.EDITION:
        return "HOLD", t["warning"]
    if t.get("caution"):
        return "HOLD", t["caution"]
    if t.get("assessment") and not c:
        return "HOLD", t["assessment"]["reason"]
    if c.get("editionId"):
        return "READY", c["basis"]
    if t.get("omop") or c:
        return "HOLD", "仅有历史对照，请核实当前编码及适用版本"
    if t["domain"] == "PACS_PROTOCOL":
        return "HOLD", "请单独核实本院协议，设备类型不能确定协议"
    return "HOLD", "没有符合条件的已核词典候选"


def matches(t, r, names):
    if r["action"] == "DEVICE":
        return t["domain"] == "PACS_PROTOCOL"
    if r["action"] == "UNIT" or r["concept"] or r["unit"] or r["specimen"]:
        if t["domain"] != "MEASUREMENT_LIS":
            return False
    if r["concept"] and names.get(t["rawName"].strip().casefold()) != r["concept"]:
        return False
    if r["unit"] and t.get("ucum") != r["unit"]:
        return False
    spec = lib.SPECIMEN.get(t.get("sourceSpecimen", "").casefold())
    if t.get("assessment") and t.get("candidate"):
        spec = t["candidate"].get("specimen")
    return not r["specimen"] or spec == r["specimen"]


def trial(ctl, body, terms, submit=False):
    rule = check(body.get("rule"))
    preset = body.get("presetId")
    if "presetId" in body:
        positive_int(body, "presetId", 2**63-1)
        saved = next((p for p in presets(ctl) if p["id"] == preset), None)
        if not ctl.space or not saved or saved["rule"] != rule:
            raise RequestError(409, "本项目规则已停用或条件已变，请重新选择")
    reuse = rule["action"] in ("REUSE", "LEARN")
    if reuse and not ctl.space:
        raise RequestError(403, "请从独立项目试跑项目映射")
    keys = body.get("keys")
    if (not isinstance(keys, list) or not 1 <= len(keys) <= 1000 or
            any(not isinstance(k, str) or k not in terms for k in keys) or len(set(keys)) != len(keys)):
        raise RequestError(400, "请选择本项目内 1 至 1000 个不同词条")
    names, items, changes, totals = concepts(), [], [], Counter()
    selected = [terms[k] for k in keys if matches(terms[k], rule, names)]
    if rule["editionId"]:
        domain = lib.exact_icd(selected, rule["editionId"])
        selected = [t for t in selected if t["domain"] == domain]
    for t in selected:
        state, reason = classify(t, rule["action"])
        if rule["action"] == "HOLD" and state != "HOLD":
            continue
        if state == "READY":
            entry = mapping_knowledge.entry(t) if reuse else dict(t["candidate"], key=t["key"], revision=t["revision"])
            if t.get("conditionProof"):
                entry["conditionProof"] = t["conditionProof"]
            standards.proposal(t, entry)
            if preset:
                entry["presetName"] = saved["name"]
            changes.append(entry)
        totals[state] += t["count"]
        items.append({"key": t["key"], "revision": t["revision"], "state": state, "count": t["count"],
                      "reason": reason, "code": (t.get("active") or t.get("prior" if reuse else "candidate") or {}).get("stdCode", "")})
    proof = fingerprint([ctl.tid, ctl.actor.id, preset, rule, keys, items, changes])
    if submit:
        if body.get("proof") != proof:
            raise RequestError(409, "词条、规则或版本已变化，请重新试跑")
        if not ctl.conn.execute("""SELECT 1 FROM audit_chain WHERE tenant_id=? AND action_code='MAPPING_TRIAL'
                AND target_biz_id=? AND json_extract(diff_summary_json,'$.actorId')=?""",
                (ctl.tid, proof, ctl.actor.id)).fetchone():
            raise RequestError(409, "请先在本项目试跑当前规则")
        if not changes:
            raise RequestError(409, "本次没有可以送审的映射")
        return changes
    # Scope future trial receipts to their actual source batches without copying clinical rows.
    matches_by_key = {i["key"]: [terms[i["key"]]["batchId"], i["state"], i["count"]] for i in items}
    ctl.audit("MAPPING_TRIAL", proof, {"rule": rule, "presetId":preset, "terms": len(items), "rows": totals,
              "batches": sorted({terms[k]["batchId"] for k in keys}), "matches": matches_by_key})
    return {"items": items, "totals": totals, "matched": sum(totals.values()), "ready": len(changes),
            "excluded": sum(terms[k]["count"] for k in keys) - sum(totals.values()), "proof": proof}
