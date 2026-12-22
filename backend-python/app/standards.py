"""源词条按库、批次、类型、原码、原名和单位隔离。复核通过后才覆盖读视图。"""
from collections import defaultdict
import csv
import hashlib
import io
import json
import re

from app import mimic_loinc, terminology
from app.governance import RequestError, required_text, utc_now
from app.lab_reference import references, valid_loinc

SYSTEMS = {
    "CONDITION": ("ICD-10", r"[A-Z][0-9]{2}[A-Za-z0-9]{0,4}(?:\.[A-Za-z0-9]{1,12})?"),
    "PROCEDURE": ("ICD-9-CM-3", r"[0-9]{2}(?:\.[0-9][a-zA-Z0-9]{0,11}|[0-9]{1,5})?"),
    "MEASUREMENT_LIS": ("LOINC", r"[0-9]{1,7}-[0-9]"),
    "PACS_PROTOCOL": ("本院影像协议", r"[A-Za-z0-9][A-Za-z0-9._/-]{0,62}"),
}
FIELDS = "domain batchId localCode rawName unit".split()

# The last three columns describe source declarations, not reviewed mappings.
INVENTORY = """
SELECT 'CONDITION', batch_id, local_diag_code, local_diag_name, '', count(*),
       min(CASE WHEN channel='MIMIC_IV' THEN local_diag_code ELSE '' END), '', 0
FROM raw_visits WHERE tenant_id=? AND channel<>'ASSET' GROUP BY 2,3,4
UNION ALL
SELECT 'PROCEDURE', batch_id, local_proc_code, local_proc_name, '', count(*), '', '', 0
FROM raw_visits WHERE tenant_id=? AND channel<>'ASSET' GROUP BY 2,3,4
UNION ALL
SELECT 'MEASUREMENT_LIS', batch_id, local_code, local_name, unit, count(*),
       CASE WHEN min(loinc_code)=max(loinc_code) THEN nullif(min(loinc_code),'LOINC-UNMAPPED') END, min(loinc_std_name), min(source_record_id GLOB 'MIMIC_IV:*')
FROM raw_labs WHERE tenant_id=? GROUP BY 2,3,4,5
UNION ALL
SELECT 'PACS_PROTOCOL', batch_id, modality, raw_series_desc, '', count(*),
       CASE WHEN min(std_protocol_code)=max(std_protocol_code) THEN min(std_protocol_code) END, min(std_protocol_name), 0
FROM raw_pacs_series WHERE tenant_id=? GROUP BY 2,3,4
ORDER BY 6 DESC,1,2,3,4,5
"""


def approved(conn, tid):
    result = {}
    for revision, raw in conn.execute(
        "SELECT id,proposal FROM standard_changes WHERE tenant_id=? AND status='APPROVED' ORDER BY id", (tid,)
    ):
        item = json.loads(raw)
        key = tuple(item[k] for k in FIELDS)
        if item["action"] == "CLEAR":
            result.pop(key, None)
        else:
            result[key] = {**item, "id": revision}
    return result


def term_key(tid, domain, batch, local, raw, unit=""):
    if not raw and (not local or domain == "PACS_PROTOCOL"):
        return None
    return hashlib.sha256(json.dumps([tid, domain, batch, local, raw, unit]).encode()).hexdigest()


def contexts(ctl, terms):
    from app.incremental import lab_context
    context = lab_context(ctl.conn, ctl.tid)
    if not context:
        return
    profiles = defaultdict(set)
    for key, batch, code, name, unit in ctl.conn.execute("""SELECT lab_id,batch_id,local_code,local_name,unit
            FROM raw_labs WHERE tenant_id=? AND batch_id GLOB 'DELTA_*'""", (ctl.tid,)):
        attrs = context.get(key, {})
        profiles[term_key(ctl.tid, "MEASUREMENT_LIS", batch, code, name, unit)].add(
            (attrs.get("specimen", ""), attrs.get("method", "")))
    for key, variants in profiles.items():
        if key not in terms:
            continue
        if len(variants) > 1:
            terms[key].update(mixed=True, warning="同批同码的标本或方法不一致，须分批核实")
        else:
            spec, method = next(iter(variants))
            terms[key].update(sourceSpecimen=spec, sourceMethod=method)


def suggest(terms):
    # Identical source labels from other batches are hints only.
    groups = defaultdict(list)
    for t in terms.values():
        fields = ("domain", "localCode", "rawName", "unit", "sourceSpecimen", "sourceMethod")
        if t["localCode"] and not t.get("mixed"):
            groups[tuple(t.get(k) for k in fields)].append(t)
    for group in groups.values():
        approved = {(a["stdCode"], a["editionId"]): a for t in group
                    if (a := t.get("active")) and a.get("editionId") and a["editionId"] != mimic_loinc.EDITION}
        if len(approved) == 1:
            value = next(iter(approved.values()))
            for t in group:
                if not t.get("active") and not t.get("pending"):
                    t["prior"] = {k: value[k] for k in ("stdCode", "stdName", "version", "editionId", "id")}


def inventory(ctl):
    refs, source = references()
    terms, batches = {}, defaultdict(dict)
    for *identity, count, code, name, mimic in ctl.conn.execute(INVENTORY, (ctl.tid,) * 4):
        domain, batch, local, raw, unit = identity
        key = term_key(ctl.tid, *identity)
        if not key:
            continue
        item = dict(zip(FIELDS, identity))
        item.update(key=key, system=SYSTEMS[domain][0], count=count, revision=0, history=[])
        if code:
            item["native"] = {"stdCode": code, "stdName": name or raw}
        if mimic:
            item.update(refs.get((local, raw, unit), {}))
            batches[batch][local, raw, unit] = item
        terms[key] = item
    source += mimic_loinc.annotate(ctl, batches)
    contexts(ctl, terms)
    groups = defaultdict(list)
    for item in terms.values():
        if item["localCode"] and item["domain"] != "PACS_PROTOCOL":
            groups[(item["batchId"], item["domain"], item["localCode"])].append(item)
    for group in groups.values():
        reasons = []
        if len({t["unit"] for t in group}) > 1:
            reasons.append("同一原码有多个单位，需分别核对")
        if len({t["rawName"] for t in group}) > 1:
            reasons.append("同一原码有多个名称，需核对同义项")
        if reasons:
            for item in group:
                item["warning"] = " · ".join(filter(None, [item.get("warning"), *reasons]))
    for row in ctl.conn.execute("SELECT * FROM standard_changes WHERE tenant_id=? ORDER BY id", (ctl.tid,)):
        item = terms.get(row["term_key"])
        if not item:
            continue
        proposal = json.loads(row["proposal"])
        change = {**{k: v for k, v in proposal.items() if k not in FIELDS},
                  "id": row["id"], "status": row["status"], "submitted": row["submitted"],
                  "author": row["author_name"], "reviewer": row["reviewer_name"],
                  "reviewed": row["reviewed"], "reason": row["reason"]}
        item["revision"] = change["id"]
        item["history"].append(change)
        if row["status"] == "APPROVED":
            item["active"] = change if change["action"] != "CLEAR" else None
        elif row["status"] == "PENDING":
            item["pending"] = change
            item["canReview"] = ctl.actor.reviewer and row["author"] != ctl.actor.id
    suggest(terms)
    return terms, source


def proposal(term, entry):
    if not term or type(entry.get("revision")) is not int or entry["revision"] != term["revision"]:
        raise RequestError(409, "源词条或版本已变化，请刷新页面并重新下载模板")
    if term.get("pending"):
        raise RequestError(409, "此条已有待复核变更")
    action = entry.get("action", "MAP")
    result = {k: term[k] for k in FIELDS}
    result.update(action=action, system=term["system"], basis=required_text(entry, "basis", 2, 300))
    if action == "CLEAR" and term.get("active"):
        return result
    if action != "MAP":
        raise RequestError(400, "只能撤回当前生效的人工映射")
    if term.get("mixed"):
        raise RequestError(409, "同批存在不同标本或方法，不能共用一项映射")
    if entry.get("editionId") == mimic_loinc.EDITION:
        result.update(mimic_loinc.lookup(term, entry))
        if term.get("active"):
            raise RequestError(409, "已生效的词条请单独核实后修订")
    elif "editionId" in entry:
        result.update(terminology.lookup(term["domain"], entry))
        for source, key, label in (("sourceSpecimen", "specimen", "标本"), ("sourceMethod", "method", "方法")):
            if term.get(source) and result[key] and term[source].casefold() != result[key].casefold():
                raise RequestError(400, label + "与词典不一致，不能直接映射")
    else:
        code = required_text(entry, "stdCode", 1, 64)
        check = term.get("assessment")
        if check and code == check["reference"] and check["refStatus"] in ("DEPRECATED", "DISCOURAGED"):
            raise RequestError(400, "旧码已废弃或不推荐使用，请重新核对")
        if not re.fullmatch(SYSTEMS[term["domain"]][1], code, re.ASCII):
            raise RequestError(400, f"{term['system']} 编码格式不正确")
        if term["system"] == "LOINC" and not valid_loinc(code):
            raise RequestError(400, "LOINC 校验位错误，请核对标准编码")
        name = required_text(entry, "stdName", 1, 160)
        version = required_text(entry, "version", 1, 48)
        if "@" in version:
            raise RequestError(400, "请从匹配的词库选码")
        if any(not value.isprintable() for value in (name, version)):
            raise RequestError(400, "名称和版本中不能有控制字符")
        result.update(stdCode=code, stdName=name, version=version)
    if term.get("active") and all(term["active"].get(k) == result.get(k) for k in ("stdCode", "stdName", "version", "editionId")):
        raise RequestError(409, "与当前映射相同，无需重复提交")
    return result


COLUMNS = ["词条键", "修订号", "类型", "批次", "原编码", "原名称", "单位", "标准体系", "标准编码", "显示名称", "标准版本", "映射依据"]


def cell(value):
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def template_row(t):
    return [t["key"], str(t["revision"]), *(cell(t[k]) for k in FIELDS), t["system"]]


def template(ctl, terms, keys, *, prepared=False):
    if not isinstance(keys, list) or not 1 <= len(keys) <= 1000:
        raise RequestError(400, "每次可下载 1 至 1000 条源词条")
    if any(not isinstance(k, str) or k not in terms for k in keys) or len(set(keys)) != len(keys):
        raise RequestError(400, "请确认词条属于本库且未重复选择")
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(COLUMNS)
    for key in keys:
        term = terms[key]
        fields = [""] * 4
        if prepared:
            value = term.get("candidate") or {}
            if term["history"] or value.get("editionId") != mimic_loinc.EDITION:
                raise RequestError(409, "仅可下载未提交过且已核对的映射，请刷新")
            fields = [cell(value[k]) for k in ("stdCode", "stdName", "editionId", "basis")]
        writer.writerow(template_row(term) + fields)
    ctl.audit("MAPPING_TEMPLATE", ctl.tid, {"terms": len(keys)})
    return {"text": text.getvalue()}


def read_template(terms, raw):
    if not isinstance(raw, str) or len(raw) > 2_000_000 or "\ufffd" in raw:
        raise RequestError(400, "请使用 2 MB 以内的 UTF-8 模板")
    entries = []
    books = {b["id"]: b["sha256"] for b in terminology.editions()} if "@" in raw else {}
    books[mimic_loinc.EDITION] = mimic_loinc.TERMS
    try:
        rows = csv.reader(io.StringIO(raw.lstrip("\ufeff")), strict=True)
        if next(rows, None) != COLUMNS:
            raise RequestError(400, "表头不匹配，请使用本库导出的 CSV 模板")
        for i, row in enumerate(rows, 2):
            if not row or not any(row):
                continue
            if len(row) != len(COLUMNS):
                raise RequestError(400, f"模板第 {i} 行列数不符")
            if not any(row[8:]):
                continue
            term = terms.get(row[0])
            if not term or template_row(term) != row[:8]:
                raise RequestError(409, f"第 {i} 行来源不一致或版本已变化，请重新下载模板")
            entry = dict(key=row[0], revision=term["revision"], stdCode=row[8], stdName=row[9],
                         version=row[10], basis=row[11])
            if "@" in row[10]:
                if row[10] not in books:
                    raise RequestError(400, f"第 {i} 行词库版本未安装")
                entry.update(editionId=row[10], sha256=books[row[10]])
                if row[10] == mimic_loinc.EDITION:
                    entry.update(reviewHash=mimic_loinc.DECISIONS)
            entries.append(entry)
    except csv.Error as exc:
        raise RequestError(400, "CSV 格式有误") from exc
    return entries


def verify(term, change):
    if change.get("editionId") == mimic_loinc.EDITION:
        expected = mimic_loinc.lookup(term, change)
        if any(change.get(k) != v for k, v in expected.items()):
            raise RequestError(409, "核对依据已变化，请退回后重新提交")
    else:
        terminology.verify({**change, "domain": term["domain"]})


def report(ctl, terms, keys):
    if (not isinstance(keys, list) or not 1 <= len(keys) <= 50 or
            any(not isinstance(k, str) or k not in terms for k in keys) or len(set(keys)) != len(keys)):
        raise RequestError(400, "请在本库选择最多 50 项")
    text = io.StringIO()
    writer = csv.writer(text)
    assessed = any(terms[k].get("assessment") for k in keys)
    extra = ["核对结论", "拟用 LOINC", "拟用名称", "核对版本", "标本系统", "方法", "示例单位", "核对依据",
             "旧对照码", "旧码现名", "旧码状态", "生效名称"] if assessed else []
    writer.writerow(["批次", "类型", "原码", "原名称", "单位", "源记录", "状态", "依据或待处理原因", "标准码", "标准版本"] + extra)
    for key in keys:
        term = terms[key]
        active = term.get("active") or {}
        tip = term.get("warning")
        assessment = term.get("assessment")
        candidate = term.get("candidate") if assessment else None
        details = [""] * len(extra)
        if assessment:
            details = ["已核对" if candidate else "待复核", *((candidate or {}).get(k, "") for k in
                       ("stdCode", "stdName", "version", "specimen", "method", "standardUnit")),
                       assessment["reason"], assessment["reference"], assessment["refName"], assessment["refStatus"],
                       active.get("stdName", "")]
        if term.get("pending"):
            reason = "已有待复核变更"
        elif active.get("editionId"):
            try:
                verify(term, active)
                reason = ""
            except RequestError as exc:
                reason = str(exc)
        elif active:
            reason = "已人工复核，未核词库"
        elif assessment:
            reason = "已核对，尚未生效" if candidate else assessment["reason"]
        elif term.get("prior"):
            reason = "有跨批次候选，需核实适用性"
        elif term.get("candidate"):
            reason = "仅有参考候选，待核版本、标本、方法和单位"
        elif term.get("native"):
            reason = "仅有来源声明，需核实编码体系和版本"
        else:
            reason = "未提供已核对的标准编码"
        writer.writerow([cell(value) for value in [term["batchId"], term["domain"], term["localCode"],
            term["rawName"], term["unit"], str(term["count"]), "待核实" if reason else "已核实",
            " · ".join(filter(None, [reason or active["editionId"], tip])), active.get("stdCode", ""), active.get("version", ""), *details]])
    ctl.audit("MAPPING_REPORT", ctl.tid, {"terms": len(keys)})
    return {"text": text.getvalue()}


def handle(ctl, route, body):
    if route == "GET /standards/editions":
        return terminology.editions()
    if route == "POST /standards/search":
        return terminology.search(body)
    if route == "POST /standards/report":
        return report(ctl, inventory(ctl)[0], body.get("keys"))
    if route == "GET /standards/catalog":
        terms, reference = inventory(ctl)
        return {"items": list(terms.values()), "reference": reference}
    if route not in ("POST /standards/template", "POST /standards/preview", "POST /standards/submit", "POST /standards/review"):
        raise RequestError(404, "未知的标准映射操作")
    review = route.endswith("/review")
    if not (ctl.actor.reviewer if review else ctl.actor.editor):
        raise RequestError(403, "无权执行此次映射操作")
    terms, _ = inventory(ctl)
    if route.endswith("/template"):
        return template(ctl, terms, body.get("keys"), prepared=body.get("prepared") is True)
    entries = read_template(terms, body["csv"]) if "csv" in body else body.get("entries")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 1000:
        raise RequestError(400, "请选择 1 至 1000 条映射")
    changes = {}
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or entry["key"] in changes:
            raise RequestError(400, f"第 {index} 项缺少词条标识或存在重复")
        key = entry["key"]
        term = terms.get(key)
        if review:
            if (not term or not term.get("pending") or type(entry.get("revision")) is not int
                    or term["revision"] != entry["revision"]):
                raise RequestError(409, "待复核版本已变化，请刷新")
            if not term["canReview"]:
                raise RequestError(403, "提交人不能复核自己的映射")
            changes[key] = term["pending"]
        else:
            try:
                changes[key] = proposal(term, entry)
                if "csv" in body and entry.get("editionId"):
                    if entry["stdName"] and entry["stdName"] != changes[key]["stdName"]:
                        raise RequestError(400, "显示名称与词典原名不一致")
                    entry.update(changes[key])
            except RequestError as exc:
                raise RequestError(exc.status, f"第 {index} 项 · {exc}") from exc
    impact = {"terms": len(changes), "rows": sum(terms[key]["count"] for key in changes)}
    if route.endswith("/preview"):
        return {**impact, "entries": entries} if "csv" in body else impact

    now = utc_now().isoformat()
    user = ctl.actor
    if review:
        status = body.get("decision")
        if status not in ("APPROVED", "REJECTED"):
            raise RequestError(400, "请选择通过或退回")
        reason = required_text(body, "reason", 2)
        for key, change in changes.items():
            if status == "APPROVED" and change.get("editionId"):
                verify(terms[key], change)
            updated = ctl.conn.execute("""
                UPDATE standard_changes SET status=?,reviewer=?,reviewer_name=?,reviewed=?,reason=?
                WHERE tenant_id=? AND id=? AND status='PENDING' AND author<>?
            """, (status, user.id, user.name, now, reason, ctl.tid, change["id"], user.id))
            if updated.rowcount != 1:
                raise RequestError(409, "复核状态已变更")
            if status == "APPROVED":
                ctl.conn.execute("""INSERT OR IGNORE INTO workspace_editors
                    SELECT tenant_id,author FROM standard_changes WHERE id=?""", (change["id"],))
        if status == "APPROVED":
            ctl.changed("/standards/review")
    else:
        status = "PENDING"
        for key, change in changes.items():
            change["id"] = ctl.conn.execute("""INSERT INTO standard_changes
                (tenant_id,term_key,proposal,status,author,author_name,submitted) VALUES (?,?,?,?,?,?,?)""",
                (ctl.tid, key, json.dumps(change, ensure_ascii=False), status, user.id, user.name, now)).lastrowid
    ctl.audit("MAPPING_" + status, ctl.tid, {**impact, "revisions": [c["id"] for c in changes.values()]})
    return impact
