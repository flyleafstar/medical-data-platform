"""源词条按库、批次、类型、原码、原名和单位隔离。复核通过后才覆盖读视图。"""
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
import re

from app import mapping_knowledge, mapping_library, mimic_loinc, terminology
from app.governance import RequestError, required_text, utc_now
from app.batch_index import fingerprint
from app.lab_reference import references, valid_loinc
from app.clinical_labels import lab_name

SYSTEMS = {
    "CONDITION": ("ICD-10", r"[A-Z][0-9]{2}[A-Za-z0-9]{0,4}(?:\.[A-Za-z0-9]{1,12})?"),
    "PROCEDURE": ("ICD-9-CM-3", r"[0-9]{2}(?:\.[0-9][a-zA-Z0-9]{0,11}|[0-9]{1,5})?"),
    "MEASUREMENT_LIS": ("LOINC", r"[0-9]{1,7}-[0-9]"),
    "PACS_PROTOCOL": ("本院影像协议", r"[A-Za-z0-9][A-Za-z0-9._/-]{0,62}"),
}
FIELDS = "domain batchId localCode rawName unit".split()
SOURCE_TYPES = {"CONDITION": "visits", "PROCEDURE": "visits", "MEASUREMENT_LIS": "labs", "PACS_PROTOCOL": "images"}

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
    # 已核映射只覆盖原检测条件。条件变化后保留审批历史，读视图停止套用。
    checked = {term_key(tid, *k): dict(zip(FIELDS, k)) for k, v in result.items() if v.get("conditionProof")}
    if checked:
        contexts(conn, tid, checked)
        for item in checked.values():
            k = tuple(item[field] for field in FIELDS)
            if item.get("conditionProof") != result[k]["conditionProof"]:
                del result[k]
    return result


def term_key(tid, domain, batch, local, raw, unit=""):
    if not raw and (not local or domain == "PACS_PROTOCOL"):
        return None
    return hashlib.sha256(json.dumps([tid, domain, batch, local, raw, unit]).encode()).hexdigest()


def contexts(conn, tid, terms):
    """同批同原码作为冲突边界，不能先按原名或单位拆开而隐去冲突。"""
    from app.incremental import lab_context
    context = lab_context(conn, tid)
    groups = defaultdict(set)
    for key, batch, code, name, unit, native in conn.execute("""
            SELECT lab_id,batch_id,local_code,local_name,unit,loinc_code
            FROM raw_labs WHERE tenant_id=?""", (tid,)):
        if not code:
            continue
        attrs = context.get(key, {})
        source = attrs.get("labSource", "")
        groups[batch,code].add((name, unit, attrs.get("specimen", ""), attrs.get("method", ""),
                                source, native if native and native!="LOINC-UNMAPPED" else ""))
    for t in terms.values():
        if t["domain"]!="MEASUREMENT_LIS" or t.get("mimic") or t.get("scopePartial"):
            continue
        variants = groups.get((t["batchId"], t["localCode"]))
        if not variants:
            continue
        if len(variants)>1:
            labels = ("名称", "单位", "标本", "方法", "来源", "来源标准码")
            split = [k for k,values in zip(labels, zip(*variants)) if len(set(values))>1]
            t.update(mixed=True, splitBy=split, conditionCount=len(variants),
                     warning="同批同码的" + "、".join(split) + "不一致，须按差异条件拆分批次后重新核对")
            continue
        profile, = variants
        name, unit, specimen, method, source, _ = profile
        if (name, unit) != (t["rawName"], t["unit"]):
            continue
        t.update(sourceSpecimen=specimen, sourceMethod=method,
                 conditionProof=fingerprint([tid, t["batchId"], t["localCode"], profile]))
        if source:
            t["labSource"] = source


def suggest(terms):
    # Identical source labels from other batches are hints only.
    groups = defaultdict(list)
    for t in terms.values():
        fields = ("domain", "localCode", "rawName", "unit", "sourceSpecimen", "sourceMethod")
        if t["localCode"] and not t.get("mixed"):
            groups[tuple(t.get(k) for k in fields)].append(t)
    for group in groups.values():
        approved = {(a["stdCode"], a["editionId"]): a for t in group
                    if (a := t.get("active")) and a.get("editionId") and a["editionId"] not in (mimic_loinc.EDITION, mapping_library.EDITION)}
        if len(approved) == 1:
            value = next(iter(approved.values()))
            for t in group:
                if not t.get("active") and not t.get("pending"):
                    t["prior"] = {k: value[k] for k in ("stdCode", "stdName", "version", "editionId", "id")}


def source_scope(ctl):
    """按获批类型开放治理词条。仅科室或日期受限时才需逐行核对归属。"""
    if not ctl.space:
        return SYSTEMS.keys(), None
    scope = json.loads(ctl.space["scope"])
    domains = {domain for domain, kind in SOURCE_TYPES.items() if scope["fields"].get(kind)}
    return domains, scope if any(scope.get(k) for k in ("department", "start", "end")) else None


def visible_counts(ctl, scope):
    """先核对就诊科室和平移入院日，再核对每条检验、影像的平移日期。"""
    from app.stage_fields import _day
    from app.stay_cohort import in_window

    fields, counts = scope["fields"], Counter()
    for ep in ctl.clinical_state()["episodes"]:
        if scope["department"] and scope["department"] != ep.get("deptName"):
            continue
        if not in_window(_day(ep.get("anchorEventDate")), scope):
            continue
        if (fields.get("visits") and "HIS" in ep["modalitiesBitmap"] and ep["visitTypeStd"] != "独立资料"
                and ep["episodeId"] not in ctl.unlinked_events):
            counts["CONDITION", ep["batchId"], ep["localDiagCode"], ep["localDiagName"], ""] += 1
            counts["PROCEDURE", ep["batchId"], ep["localProcCode"], ep["localProcName"], ""] += 1
        if fields.get("labs"):
            for lab in ep["lisDetails"]:
                if in_window(_day(lab["measureTimeShifted"]), scope):
                    counts["MEASUREMENT_LIS", lab["batchId"], lab["localCode"], lab["localItemName"], lab["unitStd"]] += 1
        if fields.get("images"):
            for image in ep["pacsSeriesList"]:
                if in_window(_day(image["studyDateShifted"]), scope):
                    counts["PACS_PROTOCOL", image["batchId"], image["modalityCode"], image["rawSeriesDesc"], ""] += 1
    return counts


def inventory(ctl, features=None):
    refs, source = references()
    terms, batches = {}, defaultdict(dict)
    rows = ctl.conn.execute(INVENTORY, (ctl.tid,) * 4)
    domains, scope = source_scope(ctl)
    partial = set()
    if scope:
        counts = visible_counts(ctl, scope)
        rows = list(rows)
        # 检验按同批同码核对。只看见部分条件时不能引用全组证据或提交覆盖全组的映射。
        partial = {r[1:3] for r in rows if r[0] == "MEASUREMENT_LIS" and counts[r[:5]] != r[5]}
        rows.sort(key=lambda r: (-counts[r[:5]], r[:5]))
    for *identity, total, code, name, mimic in rows:
        domain, batch, local, raw, unit = identity
        if domain not in domains:
            continue
        count = counts[tuple(identity)] if scope else total
        if not count or count > total:
            continue
        key = term_key(ctl.tid, *identity)
        if not key:
            continue
        item = dict(zip(FIELDS, identity))
        item.update(key=key, system=SYSTEMS[domain][0], count=count, revision=0, history=[])
        terms[key] = item
        if domain == "MEASUREMENT_LIS":
            item["displayName"] = lab_name(local, raw, mimic=bool(mimic))
        if count != total or (domain == "MEASUREMENT_LIS" and (batch, local) in partial):
            item.update(scopePartial=True, warning="当前授权不足以核实整个词条，请拆分来源后再核对")
            continue
        if code:
            item["native"] = {"stdCode": code, "stdName": name or raw}
        if mimic:
            item["mimic"] = True
            item.update(refs.get((local, raw, unit), {}))
            batches[batch][local, raw, unit] = item
    source += mimic_loinc.annotate(ctl, batches)
    if "MEASUREMENT_LIS" in domains:
        contexts(ctl.conn, ctl.tid, terms)
    groups = defaultdict(list)
    for item in terms.values():
        if scope:
            item.get("assessment", {}).pop("isolated", None)
        if item["localCode"] and item["domain"] != "PACS_PROTOCOL" and not item.get("mixed"):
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
    retired, visible_changes = {}, set()
    for row in ctl.conn.execute("SELECT * FROM standard_changes WHERE tenant_id=? ORDER BY id", (ctl.tid,)):
        key = row["term_key"]
        item = terms.get(key)
        if scope and (not item or item.get("scopePartial")):
            continue
        if not item and (features is None or not ctl.space):
            continue
        proposal = json.loads(row["proposal"])
        if proposal["domain"] not in domains:
            continue
        change = {**{k: v for k, v in proposal.items() if k not in FIELDS},
                  "id": row["id"], "status": row["status"], "submitted": row["submitted"],
                  "author": row["author_name"], "reviewer": row["reviewer_name"],
                  "reviewed": row["reviewed"], "reason": row["reason"]}
        if scope:
            # 换码说明会引用原码。保留复核所需的关联号，隐藏范围外的来源和历史行数。
            if change.get("priorId") and change["priorId"] not in visible_changes:
                change.pop("priorCode", None)
                change.pop("priorBatch", None)
                change["basis"] = "原映射来源不在当前可核实范围内"
            if change.get("reviewRows") != item["count"]:
                change.pop("reviewRows", None)
            visible_changes.add(change["id"])
        if not item:
            hidden = retired.setdefault(key, {**{k: proposal[k] for k in FIELDS}, "system": proposal["system"],
                "key": key, "retired": True, "count": 0, "history": [], "knowledge": {
                    "state": "INACTIVE", "reason": "增量更正后原批次已无此项，只保留历史"}})
            hidden["revision"] = change["id"]
            hidden["history"].append(change)
            continue
        item["revision"] = change["id"]
        item["history"].append(change)
        if row["status"] == "APPROVED":
            item["active"] = change if change["action"] != "CLEAR" else None
        elif row["status"] == "PENDING":
            item["pending"] = change
            item["canReview"] = ctl.actor.reviewer and row["author"] != ctl.actor.id
    for term in terms.values():
        active = term.get("active") or {}
        if active.get("conditionProof") and active["conditionProof"] != term.get("conditionProof"):
            term["warning"] = term.get("warning") or "原映射的检测条件已变化，暂停套用，请撤销后重新核对"
            term["suspended"] = True
    capacities = mapping_library.annotate(terms)
    if features is not None:
        features.update(capacities)
        if retired:
            features["retired"] = list(retired.values())
    if ctl.space:
        mapping_knowledge.annotate(ctl, terms, verify, features)
        linked = [t["pending"] for t in terms.values() if t.get("pending", {}).get("presetId")]
        if linked:
            from app.mapping_rules import presets
            active = {p["id"] for p in presets(ctl)}
            for change in linked:
                if change["presetId"] not in active:
                    change["stalePreset"] = True
    else:
        suggest(terms)
    return terms, source


def proposal(term, entry, ctl=None):
    if not term or type(entry.get("revision")) is not int or entry["revision"] != term["revision"]:
        raise RequestError(409, "源词条或版本已变化，请刷新页面并重新下载模板")
    if term.get("scopePartial"):
        raise RequestError(409, term["warning"])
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
        raise RequestError(409, term.get("warning") or "同批检测条件不一致，请拆分后核对")
    lab = term["domain"] == "MEASUREMENT_LIS" and not term.get("mimic")
    if lab:
        if term.get("warning") or term.get("native") or term.get("knowledge",{}).get("state")=="CONFLICT":
            raise RequestError(409, term.get("warning") or "已有来源声明或冲突，请先核实")
        if (not term.get("conditionProof") or not term.get("sourceSpecimen") or not term.get("sourceMethod")
                or term["sourceSpecimen"].startswith("待核") or term["sourceMethod"].startswith("待核")
                or not term.get("ucum") or not term["rawName"]):
            raise RequestError(409, "缺少可核实的名称、标本、方法或单位")
        if "conditionProof" in entry and entry["conditionProof"] != term["conditionProof"]:
            raise RequestError(409, "来源检测条件已变化，请重新核对")
        result.update(conditionProof=term["conditionProof"], reviewRows=term["count"])
    if "priorId" in entry:
        mapping_knowledge.check(term, entry)
        result.update(priorId=entry["priorId"], priorBatch=term["prior"]["batchId"])
        if "learnProof" in entry:
            result.update(learnProof=entry["learnProof"], priorCode=term["prior"]["localCode"])
    if entry.get("editionId") == mimic_loinc.EDITION:
        result.update(mimic_loinc.lookup(term, entry))
        if term.get("active"):
            raise RequestError(409, "已生效的词条请单独核实后修订")
    elif entry.get("editionId") == mapping_library.EDITION:
        if term.get("active"):
            raise RequestError(409, "已有生效版本，请单独核实后修订")
        result.update(mapping_library.lookup(term, entry, ctl))
    elif "editionId" in entry:
        result.update(terminology.lookup(term["domain"], entry))
        if lab and (result["system"]!="LOINC" or not result["method"] or not result["specimen"]
                    or result["stdName"].casefold()!=term["rawName"].casefold()
                    or mapping_library.ucum(result["standardUnit"])!=term["ucum"]):
            raise RequestError(409, "请核对版本词典中的名称、标本、方法与单位")
        for source, key, label in (("sourceSpecimen", "specimen", "标本"), ("sourceMethod", "method", "方法")):
            if term.get(source) and result[key] and term[source].casefold() != result[key].casefold():
                raise RequestError(400, label + "与词典不一致，不能直接映射")
    else:
        if lab:
            candidate = term.get("candidate") or {}
            if not candidate or any(entry.get(k) != candidate[k] for k in ("stdCode", "stdName", "version")):
                raise RequestError(409, "检验映射缺少匹配的版本词典依据，请从当前候选核对")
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
    books[mapping_library.EDITION] = mapping_library.DIGEST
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
    if change.get("editionId") in (mimic_loinc.EDITION, mapping_library.EDITION):
        table = mapping_library if change["editionId"] == mapping_library.EDITION else mimic_loinc
        expected = table.lookup(term, change)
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
        tip = term.get("warning") or term.get("caution")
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
            term["rawName"], term["unit"], str(term["count"]), "待核实" if reason or term.get("suspended") else "已核实",
            " · ".join(filter(None, [reason or active["editionId"], tip])), active.get("stdCode", ""), active.get("version", ""), *details]])
    ctl.audit("MAPPING_REPORT", ctl.tid, {"terms": len(keys)})
    return {"text": text.getvalue()}


def retire_missing(ctl):
    rows = list(ctl.conn.execute("""SELECT id,term_key FROM standard_changes WHERE tenant_id=?
                                  AND status='PENDING'""", (ctl.tid,)))
    if not rows:
        return
    # 只有源项物理消失才退回待审变更。超出当前授权范围不等于被更正删除。
    terms = {term_key(ctl.tid, *r[:5]) for r in ctl.conn.execute(INVENTORY, (ctl.tid,) * 4)}
    missing = [rid for rid, key in rows if key not in terms]
    if missing:
        ctl.conn.executemany("""UPDATE standard_changes SET status='REJECTED',reviewer_name='系统',
            reviewed=?,reason='增量更正后原批次已无此词条' WHERE tenant_id=? AND id=? AND status='PENDING'""",
            [(utc_now().isoformat(), ctl.tid, rid) for rid in missing])
        ctl.audit("MAPPING_SOURCE_RETIRED", ctl.tid, {"revisions": missing})


def run_visible(terms, items):
    """比对保存了当时的原词和计数。只有整批仍在授权范围内才可回看。"""
    from app.mapping_runs import source
    for row in items:
        term = terms.get(row["key"])
        if not term or term["count"] != row.get("count") or (term.get("scopePartial") and source(term) != row.get("proof")):
            return False
    return True


def handle(ctl, route, body):
    if route == "GET /standards/editions":
        return terminology.editions()
    if route == "POST /standards/search":
        return terminology.search(body)
    if route == "POST /standards/report":
        return report(ctl, inventory(ctl)[0], body.get("keys"))
    from app import mapping_runs
    if route == "POST /standards/batch":
        return mapping_runs.create(ctl, body)
    if route == "POST /standards/batch/view":
        domains, scope = source_scope(ctl)
        if "MEASUREMENT_LIS" not in domains:
            raise RequestError(404, "当前项目中找不到这次批量比对")
        run = mapping_runs.read(ctl, body)
        if scope and not run_visible(inventory(ctl)[0], run["items"]):
            raise RequestError(404, "当前项目中找不到这次批量比对")
        return run
    if route == "POST /standards/presets":
        from app.mapping_rules import manage
        return manage(ctl, body)
    if route == "POST /standards/learning":
        features = {}
        inventory(ctl, features)
        return mapping_knowledge.configure(ctl, features.get("vocabulary", []), body)
    if route == "GET /standards/catalog":
        from app import mapping_rules
        features = mapping_rules.menu(ctl) if ctl.actor.editor else {}
        terms, reference = inventory(ctl, features)
        if ctl.space:
            domains, scope = source_scope(ctl)
            features["runs"] = mapping_runs.summaries(ctl) if "MEASUREMENT_LIS" in domains else []
            if features["runs"] and scope:
                visible = {rid for rid, items in ctl.conn.execute(
                    "SELECT id,items FROM mapping_runs WHERE tenant_id=?", (ctl.tid,))
                    if run_visible(terms, json.loads(items))}
                features["runs"] = [r for r in features["runs"] if r["id"] in visible]
        return {"items": list(terms.values()), "reference": reference, "features": features}
    if route not in ("POST /standards/trial", "POST /standards/template", "POST /standards/preview", "POST /standards/submit", "POST /standards/review"):
        raise RequestError(404, "未知的标准映射操作")
    review = route.endswith("/review")
    if not (ctl.actor.reviewer if review else ctl.actor.editor):
        raise RequestError(403, "无权执行此次映射操作")
    terms, _ = inventory(ctl)
    if route.endswith("/template"):
        return template(ctl, terms, body.get("keys"), prepared=body.get("prepared") is True)
    plan = body.get("plan")
    batch = body.get("batch")
    if batch is not None:
        if set(body)!={"batch"} or not route.endswith(("/submit", "/preview")):
            raise RequestError(400, "请只提交本次批量比对的选择")
        entries = mapping_runs.entries(ctl, batch, terms)
    elif route.endswith("/trial") or plan is not None:
        from app import mapping_rules
        if route.endswith("/trial"):
            return mapping_rules.trial(ctl, body, terms)
        if not route.endswith("/submit") or not isinstance(plan, dict) or "entries" in body or "csv" in body:
            raise RequestError(400, "请选择一份独立的试跑结果")
        entries = mapping_rules.trial(ctl, plan, terms, submit=True)
    else:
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
                if not batch and {"mappingRunId","comparisonId","sourceProof"}.intersection(entry):
                    raise RequestError(400, "请通过批量比对结果提交")
                if "priorId" in entry and not plan:
                    raise RequestError(400, "请先试跑项目映射，确认范围后再送审")
                changes[key] = proposal(term, entry, ctl)
                if batch:
                    changes[key].update({k:entry[k] for k in ("mappingRunId","comparisonId","sourceProof")})
                if plan:
                    changes[key]["trial"] = plan["proof"]
                    if "presetId" in plan:
                        changes[key].update(presetId=plan["presetId"], presetName=entry["presetName"])
                if "csv" in body and entry.get("editionId"):
                    if entry["stdName"] and entry["stdName"] != changes[key]["stdName"]:
                        raise RequestError(400, "显示名称与词典原名不一致")
                    entry.update(changes[key])
            except RequestError as exc:
                raise RequestError(exc.status, f"第 {index} 项 · {exc}") from exc
    impact = {"terms": len(changes), "rows": sum(terms[key]["count"] for key in changes)}
    if route.endswith("/preview"):
        return {**impact, "entries": entries} if "csv" in body or batch else impact

    now = utc_now().isoformat()
    user = ctl.actor
    if review:
        status = body.get("decision")
        if status not in ("APPROVED", "REJECTED"):
            raise RequestError(400, "请选择通过或退回")
        reason = required_text(body, "reason", 2)
        for key, change in changes.items():
            if status == "APPROVED" and change["action"] == "MAP" and terms[key]["domain"] == "MEASUREMENT_LIS":
                t = terms[key]
                if not t.get("mimic") and (not t.get("conditionProof") or t.get("mixed") or t.get("warning")
                        or t["conditionProof"] != change.get("conditionProof") or t["count"] != change.get("reviewRows")):
                    raise RequestError(409, "来源检测条件或范围已变化，请退回后重新核对")
                if not t.get("mimic") and not change.get("editionId"):
                    candidate = t.get("candidate") or {}
                    if any(change.get(k) != candidate.get(k) for k in ("stdCode", "stdName", "version")):
                        raise RequestError(409, "手填检验映射与当前版本词典不一致，请退回后重新核对")
            if status == "APPROVED" and change.get("stalePreset"):
                raise RequestError(409, "送审所用的项目规则已停用，请退回后重新试跑")
            if status == "APPROVED" and change.get("editionId"):
                if change.get("mappingRunId") and (change["sourceProof"] != mapping_runs.source(terms[key])
                        or terms[key].get("knowledge",{}).get("state")=="CONFLICT"):
                    raise RequestError(409, "批量比对后来源或核对依据发生了变化，请退回重新核对")
                if "priorId" in change:
                    mapping_knowledge.check(terms[key], change)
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
        if batch:
            ctl.conn.execute("UPDATE mapping_runs SET submitted=? WHERE tenant_id=? AND id=?", (now,ctl.tid,batch["id"]))
            impact["mappingRunId"] = batch["id"]
        for key, change in changes.items():
            change["id"] = ctl.conn.execute("""INSERT INTO standard_changes
                (tenant_id,term_key,proposal,status,author,author_name,submitted) VALUES (?,?,?,?,?,?,?)""",
                (ctl.tid, key, json.dumps(change, ensure_ascii=False), status, user.id, user.name, now)).lastrowid
    ctl.audit("MAPPING_" + status, ctl.tid, {**impact, "revisions": [c["id"] for c in changes.values()],
                                           **({"trial": plan["proof"]} if plan else {})})
    return impact
