"""Batch-scoped rule evidence. Historical receipts never read today's records or patient text."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import zlib

from app import mapping_rules, quality_advisor, quality_checks as qc, standards
from app.batch_index import Index
from app.batch_service import Catalog, option, page_of
from app.governance import RequestError, positive_int, required_text
from app.intake_review import REASONS
from app.oncology_service import ISSUES

CONDITIONS = {
    "STD-DIAG": "关联就诊的主诊断编码为空。仅检查是否提供，不判定临床语义。",
    "STD-LAB": "检验 LOINC 缺失、格式或校验位不通过。格式合格不代表语义正确。",
    "LAB-UNIT": "检验有数值，但单位为空或为短横线。",
    "LAB-UCUM": "数值型检验有单位，但本地 UCUM 对照未收录。只作提示。",
    "LAB-VALUE": "没有数值，结果文本也为空或被来源隐藏。",
    "LAB-RANGE": "参考上下限都存在，且下限大于上限。",
    "STD-PACS": "已关联序列的检查协议编码为空。",
    "PACS-TYPE": "设备类型不在本地 DICOM 对照中，不据此判断协议。",
    "EMR-TEXT": "文书经过去标识后没有可用正文。",
}
COMPARABLE = {"STD-LAB": "loincCode", "STD-PACS": "stdProtocolCode", "STD-DIAG": "primaryIcd10Code"}
REQUIRED = {
    "IDENTITY-SPLIT": ("HIS", "患者归属核实", "同一来源患者键出现多个归属，需由主索引纠错确认。"),
    "EMR-OCR-REVIEW": ("EMR", "扫描文书复核", "扫描件存在尚未核对的识别页或未读页，核验原页后重新计算。"),
}
TRIAL = "试跑"
ACTIVE = "正式"
UNIT = {"HIS": "就诊", "LIS": "检验", "PROC": "手术", "EMR": "文书", "PACS": "影像",
        "PATH": "病理与图像", "STUDY": "专题患者", "HOLD": "接入异常", "UNLINKED": "待关联"}


def rule(code, domain, name, condition, kind, severity="", **extra):
    return dict(code=code, domain=domain, name=name, condition=condition, kind=kind, severity=severity,
                inputs=0, checked=0, hits=0, events=0, **extra)


def rules_for(ctl):
    config = {r["rule_code"]: r for r in ctl.conn.execute(
        "SELECT * FROM qc_rules WHERE tenant_id=? ORDER BY rule_code", (ctl.tid,))}
    history = quality_advisor.histories(ctl)
    extra = sorted(k for k in config.keys() | history.keys() if "@" in k and qc.supported(k))
    for code in (*qc.BUILTIN, *qc.CHECKS, *extra):
        base, _, local = code.partition("@")
        if base in qc.ADVISORY and not ctl.space:
            continue
        domain, name = qc.definition(code)
        cfg = config.get(code)
        builtin = code in qc.BUILTIN
        enabled = bool(cfg and cfg["enabled"] and (builtin or cfg["engine_expr_type"] == "LOCAL"))
        condition = qc.BUILTIN[code][2] if builtin else CONDITIONS[base]
        past = history.get(code, [])
        decisions = [{k: change.get(k) for k in ("id", "status", "enabled", "basis", "reason", "author",
                                                 "reviewer", "submitted", "reviewed")} for change in past]
        yield rule(code, domain, name, condition, ACTIVE if enabled else TRIAL,
                   cfg["severity"] if cfg else "", builtin=builtin, configured=bool(cfg),
                   local=local, pending=bool(past and past[0]["status"] == "PENDING"),
                   history=decisions, updated=cfg["updated_at"] if cfg else "")
    for code, spec in REQUIRED.items():
        yield rule(code, *spec, "强制", "BLOCKER" if code == "IDENTITY-SPLIT" else "WARNING")


def source_info(ctl, ids):
    result = {}
    for row in ctl.conn.execute("SELECT * FROM import_batches WHERE tenant_id=?", (ctl.tid,)):
        if row["batch_id"] not in ids:
            continue
        files = [{k: f[k] for k in ("detail", "rowCount", "modality", "mappingStatus", "fieldMapping",
                                    "templateId", "unmappedColumns") if k in f}
                 for f in json.loads(row["manifest_json"] or "[]") if isinstance(f, dict)]
        result[row["batch_id"]] = dict(name=row["package_name"], created=row["created_at"],
                                       operator=row["created_by"], count=row["parsed_record_cnt"],
                                       template=row["template_name"], files=files)
    return result


def mapping_history(ctl, sources):
    rows = ctl.conn.execute("""SELECT audit_id,operator_name,created_at,diff_summary_json FROM audit_chain
        WHERE tenant_id=? AND action_code='MAPPING_TRIAL' ORDER BY audit_id DESC""", (ctl.tid,))
    for key, name, date, raw in rows:
        info = json.loads(raw)
        if sources.isdisjoint(info.get("batches", ())):
            continue
        matches = {k: v[1:] for k, v in info["matches"].items() if v[0] in sources}
        yield dict(id=key, author=name, date=date, rule=info["rule"], presetId=info["presetId"],
                   matched=len(matches), rows=sum(m[1] for m in matches.values()), items=matches)


def applied_by(active):
    if not active:
        return ""
    source = active.get("editionId") or active["system"] + " · " + active["version"]
    if active.get("presetName"):
        return f'{active["presetName"]} · {source}'
    if active.get("priorId"):
        return "项目复用 · " + source
    return source


def applied_groups(terms):
    groups = {}
    for t in terms:
        name = t["appliedBy"]
        if name:
            g = groups.setdefault(name, dict(name=name, terms=0, rows=0))
            g["terms"] += 1
            g["rows"] += t["count"]
    return sorted(groups.values(), key=lambda g: (-g["rows"], g["name"]))


def term_details(t):
    active = t.get("active") or {}
    state, reason = mapping_rules.classify(t, "MAP")
    history = [{k: item.get(k) for k in ("id", "action", "status", "stdCode", "stdName", "version",
                "editionId", "basis", "reason", "author", "reviewer", "submitted", "reviewed",
                "presetName", "mappingRunId", "priorId")} for item in t["history"]]
    return dict(key=t["key"], domain=t["domain"], batch=t["batchId"], code=t["localCode"], name=t["rawName"],
                unit=t["unit"], system=t["system"], count=0, state=state, reason=reason,
                source=(t.get("native") or {}).get("stdCode", ""), target=active.get("stdCode", ""),
                targetName=active.get("stdName", ""), revision=active.get("id"), version=active.get("version", ""),
                appliedBy=applied_by(active),
                pending=bool(t.get("pending")), history=history, caution=t.get("warning") or t.get("caution"),
                candidate=(t.get("candidate") or {}).get("stdCode", ""), method=t.get("sourceMethod"),
                specimen=t.get("sourceSpecimen") or active.get("specimen"), ucum=t.get("ucum"))


class Evidence:
    def __init__(self, catalog, item):
        self.ctl = ctl = catalog.ctl
        self.sources = set(item["sources"])
        self.refs = catalog.refs[item["id"]]
        self.rows, self.terms, self.rules, self.cases = [], {}, {}, {}
        self.events = defaultdict(set)
        self.details = {}
        self.issues = defaultdict(dict)
        self.lookup = {}
        self.study = catalog.study
        if self.study:
            self.oncology(catalog, item["cohort"])
        else:
            self.clinical(catalog.index)
        for code, check in self.rules.items():
            check["events"] = len(self.events[code])
        self.versions(catalog)
        self.report = dict(presets=mapping_rules.presets(ctl) if ctl.space and not self.study else [],
                           trials=list(mapping_history(ctl, self.sources)) if not self.study else [],
                           batch=item["id"], name=item["name"], step=item["step"], sources=source_info(ctl, self.sources),
                           study=self.study, version=ctl.release["version"], edition=quality_advisor.EDITION,
                           signature=item["signature"], rules=self.rules, terms=self.terms, cases=self.cases,
                           rows=self.rows, totals=totals(self.rows, self.cases, self.rules, self.terms))

    def versions(self, catalog):
        for item in catalog.items.values():
            if item["step"] != "dataset":
                continue
            for ref in self.refs & catalog.refs[item["id"]]:
                self.cases[ref].setdefault("datasets", []).append(
                    dict(id=item["id"], name=item["name"], version=item.get("version", "")))

    def add(self, domain, batch, ref, key, term=None, **attrs):
        # Source visit identifiers, DICOM UIDs, document text and lab values stay outside the receipt.
        rid = sha256(f"{self.ctl.tid}|{domain}|{batch}|{key}".encode()).hexdigest()[:24]
        row = dict(id=rid, domain=domain, batch=batch, ref=ref, checked=[], hits=[], **attrs)
        if term:
            row["term"] = term["key"]
            self.terms[term["key"]]["count"] += 1
            if term.get("active"):
                row["changed"] = True
        self.rows.append(row)
        return row

    def evaluate(self, row, code, result, issue=None):
        check = self.rules[code]
        check["inputs"] += 1
        if result is None:
            return
        check["checked"] += 1
        row["checked"].append(code)
        if result:
            check["hits"] += 1
            self.events[code].add(row["ref"])
            row["hits"].append(code)
            if issue:
                row.setdefault("issues", {})[code] = issue

    def oncology(self, catalog, cohort):
        msk = {"NO_DIAGNOSIS", "NO_ASSESSMENT", "MULTIPLE_PRIMARIES", "INDETERMINATE"}
        applicable = [k for k in ISSUES if (k in msk) == (self.study == "msk")]
        for code in applicable:
            self.rules[code] = rule(code, "STUDY", ISSUES[code], "专题导入质控标记 · " + ISSUES[code],
                                    "专题", "BLOCKER" if code == "IMAGE_PENDING" else "WARNING")
        groups = sorted(catalog.index.cohorts, key=lambda k: (k != catalog.primary, k))
        for ref in sorted(self.refs):
            case = catalog.index.cases[ref]
            group = cohort or next((k for k in groups if ref in catalog.index.cohorts[k]), "")
            self.cases[ref] = dict(passed=ref in catalog.index.valid, alias=ref, link="专题来源关联", cohort=group)
            row = self.add("STUDY", self.ctl.oncology["batch_id"], ref, ref, name=ref,
                           before="专题来源患者", after=f'{case["event_count"]} 条病程 · {catalog.index.series.get(ref, 0)} 个序列')
            found = case["issues"].split(",")
            for code in applicable:
                self.evaluate(row, code, code in found)

    def clinical(self, index):
        state = index.state
        self.rules = {r["code"]: r for r in rules_for(self.ctl)}
        by_domain = defaultdict(list)
        for check in self.rules.values():
            by_domain[check["domain"]].append(check)
        for issue in state["qcIssues"]:
            # A project check opens one issue for several rows in the same event.
            code = issue["ruleCode"]
            key = issue["recordKey"] if code in ("EMR-OCR-REVIEW", "LOINC-UNIT-008", "DQD-PLAUS-029") else ""
            self.issues[issue["episodeId"], code][key] = dict(status=issue["status"],
                by=issue["resolvedBy"], at=issue["resolvedAt"])
        for t in standards.inventory(self.ctl)[0].values():
            if t["batchId"] in self.sources:
                self.lookup[tuple(t[k] for k in standards.FIELDS)] = t
                self.terms[t["key"]] = term_details(t)
        # One local term can contain a mix of declared codes. Compare the actual source row.
        original = {
            "LIS": dict(index.rows("""SELECT lab_id,loinc_code FROM raw_labs WHERE tenant_id=?
                AND loinc_code NOT IN ('', 'LOINC-UNMAPPED')""")),
            "PACS": dict(index.rows("""SELECT pacs_id,std_protocol_code FROM raw_pacs_series
                WHERE tenant_id=? AND std_protocol_code<>''""")),
        }
        for code in COMPARABLE:
            self.rules[code].update(beforeHits=0, resolved=0, introduced=0)
        for ref in sorted(self.refs):
            ep = index.cases[ref]
            self.cases[ref] = dict(alias=ep["personId"], passed=ref in index.valid, link=ep["alignmentMethod"])
            context = state["qcContext"][ref]
            for domain, checks in by_domain.items():
                rows = ep[qc.DETAILS[domain]] if domain in qc.DETAILS else [ep] if "HIS" in ep["modalitiesBitmap"] else []
                for r in rows:
                    batch = r["batchId"]
                    if batch not in self.sources:
                        continue
                    key = r[qc.IDENTIFIER[domain]]
                    term = self.lookup.get(qc.source_item(domain, r))
                    row = self.add(domain, batch, ref, key, term)
                    self.describe(row, r)
                    self.details.setdefault(row["id"], {})["recordId"] = key
                    for check in checks:
                        code = check["code"]
                        if code in qc.BUILTIN:
                            result = qc.builtin_result(code, r, context)
                        elif code in REQUIRED:
                            result = (key in self.issues[ref, code] if domain == "EMR" else bool(ep.get("identityPending")))
                            if domain == "EMR" and r["noteDomain"] != "EMR_PDF_OCR":
                                result = None
                        else:
                            local = check["local"]
                            result = qc.CHECKS[code.partition("@")[0]][2](r) if not local or r["localCode"] == local else None
                        if code in COMPARABLE:
                            source = context["sourceDiagnosis"] if domain == "HIS" else original[domain].get(key, "")
                            if source:
                                row["sourceCode"] = source
                            previous = qc.CHECKS[code][2]({COMPARABLE[code]: source})
                            check["beforeHits"] += int(previous)
                            if previous != result:
                                row["delta"] = "resolved" if previous else "introduced"
                                check[row["delta"]] += 1
                        issue = self.issues.get((ref, code), {}) if result and check["kind"] != TRIAL else {}
                        self.evaluate(row, code, result, issue.get(key) or issue.get(""))
            proc = self.lookup.get(("PROCEDURE", ep["batchId"], ep["localProcCode"], ep["localProcName"], ""))
            if proc:
                self.add("PROC", ep["batchId"], ref, ref, proc)
        self.exceptions(index)
        self.terms = {k: t for k, t in self.terms.items() if t["count"]}

    def describe(self, row, r):
        domain = row["domain"]
        if domain == "LIS":
            self.details[row["id"]] = dict(value=r["valueAsNumber"], date=r["measureTimeShifted"],
                                           alignment=r["alignmentSource"])
        elif domain == "HIS" and "term" not in row:
            row.update(name="就诊", before="未提供诊断", after="待补充")
        elif domain == "EMR":
            n = r["redactionCount"]
            row.update(name=r["noteDomain"], before="原文受保护", changed=bool(n or r["ocrRevision"]),
                       after=f'去标识 {n} 处 · OCR 修订 {r["ocrRevision"]}')
        elif domain == "PACS":
            row.update(pixel="复核副本" if r.get("pixelCopyId") else "已核验" if r["pixelDeidVerified"]
                       else "像素待核" if r["hasPixels"] else "仅索引", series=r["instanceSliceCount"])
            if r.get("pixelCopyId"):
                row["changed"] = True
            if "term" not in row:
                row.update(name=r["modalityCode"], before="未提供协议名", after=r["stdProtocolCode"] or "待核对")

    def exceptions(self, index):
        for key, batch, ref, tiled in index.rows(
                "SELECT slide_id,batch_id,episode_id,tiled FROM pathology_slides WHERE tenant_id=? ORDER BY slide_id"):
            if batch in self.sources and ref in self.refs:
                self.add("PATH", batch, ref, key, name="切片" if tiled else "图像",
                         before="原件受保护", after="已关联" if key in index.slide_sources else "缺少可读文件")
        for batch in sorted(self.sources):
            for key in index.orphans[batch]:
                self.add("UNLINKED", batch, "", key, name="待关联资料", before="已接入", after="尚未关联就诊")
        for key, batch, line, status, kind, decision in index.rows("""
                SELECT h.record_id,h.batch_id,h.source_row,d.status,d.kind,d.id
                FROM intake_holds h LEFT JOIN intake_decisions d ON h.tenant_id=d.tenant_id AND h.decision=d.id
                WHERE h.tenant_id=? ORDER BY h.batch_id,h.source_row"""):
            if batch in self.sources and status != "LINKED":
                state = {"EXCLUDED": "已排除", "PENDING": "待复核"}.get(status, "待处置")
                self.add("HOLD", batch, "", key, name=f"来源第 {line} 行", before=REASONS.get(kind, "接入异常"),
                         after=f"{state} · 复核单 #{decision}" if decision else state)


def totals(rows, cases, rules, terms):
    formal = {k for k, c in rules.items() if c["kind"] != TRIAL}
    mapped = {k for k, t in terms.items() if t["revision"]}
    return dict(rows=len(rows), events=len(cases), passed=sum(c["passed"] for c in cases.values()),
                terms=len(terms), mapped=len(mapped), mappedRows=sum(terms[k]["count"] for k in mapped),
                formal=sum(bool(formal.intersection(r["hits"])) for r in rows),
                trial=sum(any(k not in formal for k in r["hits"]) for r in rows),
                changed=sum(bool(r.get("changed")) for r in rows), domains=Counter(r["domain"] for r in rows))


def encode(report):
    return json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def record(catalog, item, action, proof=None):
    ctl = catalog.ctl
    data = Evidence(catalog, item).report
    raw = encode(data)
    digest = sha256(raw).hexdigest()
    if proof is not None and proof != digest:
        raise RequestError(409, "规则、批次或影响记录已变化，请刷新后再执行")
    key = item["id"]
    audit = ctl.audit("GOVERNANCE_RUN", key, dict(digest=digest, action=action, version=data["version"],
                                                   totals=data["totals"], sources=item["sources"]))
    rid = audit["auditId"]
    ctl.conn.execute("INSERT INTO governance_runs (tenant_id,batch_id,audit_id,report) VALUES (?,?,?,?)",
                     (ctl.tid, key, rid, zlib.compress(raw, 1)))
    return {"runId": rid}


def runs(ctl, key):
    rows = ctl.conn.execute("""SELECT a.audit_id,a.operator_name,a.created_at,a.diff_summary_json
        FROM governance_runs r JOIN audit_chain a USING(tenant_id,audit_id)
        WHERE r.tenant_id=? AND r.batch_id=? AND a.target_biz_id=r.batch_id AND a.action_code='GOVERNANCE_RUN'
        ORDER BY a.audit_id DESC""", (ctl.tid, key))
    return [dict(id=i, author=name, date=ts, **{k: v for k, v in json.loads(raw).items()
            if k in ("digest", "action", "version", "totals")}) for i, name, ts, raw in rows]


def load(ctl, key, run):
    packed, = ctl.conn.execute("SELECT report FROM governance_runs WHERE tenant_id=? AND batch_id=? AND audit_id=?",
                               (ctl.tid, key, run["id"])).fetchone()
    try:
        raw = zlib.decompress(packed)
    except (TypeError, zlib.error) as exc:
        raise RequestError(409, "执行记录不可读，请核对备份") from exc
    if sha256(raw).hexdigest() != run["digest"]:
        raise RequestError(409, "执行记录与审计摘要不一致，已停止读取")
    return json.loads(raw)


def matches(row, group, code, rules, terms):
    if code:
        if row["domain"] != rules[code]["domain"]:
            return False
        if group in ("resolved", "introduced"):
            return row.get("delta") == group
        if group == "before":
            return (code in row["hits"]) != bool(row.get("delta"))
        if group == "missed":
            return code in row["checked"] and code not in row["hits"]
        if group == "skipped":
            return code not in row["checked"]
        return code in row["checked" if group == "checked" else "hits"]
    if group == "changed":
        return row.get("changed")
    if group in ("formal", "trial"):
        return any((rules[k]["kind"] == TRIAL) == (group == "trial") for k in row["hits"])
    if group in ("mapped", "missing", "pending"):
        term = terms.get(row.get("term"))
        return term and (term["pending"] if group == "pending" else bool(term["revision"]) == (group == "mapped"))
    return True


def select(data, body, details):
    rules, terms, cases = data["rules"], data["terms"], data["cases"]
    code = option(body, "rule", {"", *rules})
    term = option(body, "term", {"", *terms})
    domain = option(body, "domain", {"", *UNIT})
    batch = option(body, "source", {"", *data["sources"]})
    groups = {"hits", "missed", "checked", "skipped"} if code else {
        "all", "changed", "formal", "trial", "mapped", "missing", "pending", "blocked"}
    if code in COMPARABLE:
        groups.update(("before", "resolved", "introduced"))
    group = option(body, "group", groups, "hits" if code else "all")
    query = required_text(body, "query", 0, 100).casefold() if "query" in body else ""
    keys = {k for k, t in terms.items() if query and query in " ".join(
        [t["code"], t["name"], t["unit"], t["target"], t["targetName"]]).casefold()}
    selected = []
    for r in data["rows"]:
        ref, key = r["ref"], r.get("term")
        if (term and key != term) or (domain and domain != r["domain"]) or (batch and batch != r["batch"]):
            continue
        if (query and key not in keys and query not in (r["id"], ref.casefold(), cases.get(ref, {}).get("alias", "").casefold())
                and query not in r.get("name", "").casefold()):
            continue
        if group == "blocked":
            if not ref or cases[ref]["passed"]:
                continue
        elif not matches(r, group, code, rules, terms):
            continue
        selected.append(r)
    page = page_of(selected, body)
    page["rows"] = [dict(r, case=cases.get(r["ref"]), mapping=terms.get(r.get("term")),
                         current=details.get(r["id"])) for r in page["rows"]]
    return page


def handle(ctl, body, write):
    key = required_text(body, "id")
    if write:
        catalog = Catalog(ctl, Index(ctl))
        item = catalog.find(key, {"ingest", "govern"})
        if set(body) != {"id", "proof"} or not ctl.actor.editor:
            raise RequestError(403, "请由治理人员核对最新范围后执行")
        return record(catalog, item, "手动执行", required_text(body, "proof", 64, 64))
    view = option(body, "view", ("summary", "terms", "rows"), "summary")
    filters = {"view", "id", "runId", "proof"}
    if view != "summary":
        filters.update(("group", "source", "domain", "query", "size", "page"))
        filters.update(("trialId", "appliedBy") if view == "terms" else ("rule", "term"))
    if set(body) - filters:
        raise RequestError(400, "不支持的批次筛选条件")
    history = runs(ctl, key)
    rid = positive_int(body, "runId", 2**63-1) if "runId" in body else None
    run = next((r for r in history if r["id"] == rid), None)
    if rid and not run:
        raise RequestError(404, "未找到本批执行记录")
    # The projection is scoped to the authorized reader and invalidated by external commits.
    cache = ctl.view
    cached = cache.get("governance")
    if not cached or cached[0] != (key, rid):
        catalog = Catalog(ctl, Index(ctl))
        if key == "project-qa" and ctl.space and not ctl.oncology:
            # The advisor covers every linked episode, independently of the batch selected above it.
            catalog.refs[key] = set(catalog.index.cases)
            item = dict(id=key, name="全项目质控建议", step="project", sources=list(catalog.index.imports),
                        signature="", inactive=False, stale=False, history=[])
        else:
            item = catalog.find(key, {"ingest", "govern"}, active=False)
        if not rid and item["inactive"]:
            if not history:
                raise RequestError(409, "批次已暂停，没有留存的执行记录。恢复后可按当前规则重算")
            run = history[0]
            rid = run["id"]
        if run:
            data, proof, details = load(ctl, key, run), run["digest"], {}
        else:
            evidence = Evidence(catalog, item)
            data, details = evidence.report, evidence.details
            proof = sha256(encode(data)).hexdigest()
        cache["governance"] = ((key, rid), item, data, proof, details)
    else:
        _, item, data, proof, details = cached
    if "proof" in body and body["proof"] != proof:
        raise RequestError(409, "批次或规则已更新，请刷新后再查看明细")
    if view == "summary":
        return {**{k: data[k] for k in ("batch","name","step","sources","study","version","edition","totals")},
                "rules": sorted(data["rules"].values(), key=lambda r: (
                    not r.get("pending"), not r["hits"], r["kind"] == TRIAL, -r["hits"], -r["checked"], r["code"])),
                "history": history, "proof": proof, "runId": rid,
                "applied": applied_groups(data["terms"].values()), "presets": data["presets"],
                "trials": [{k: v for k, v in trial.items() if k != "items"}
                    for trial in data["trials"]],
                "management": [] if run else item["history"], "stale": item["stale"], "inactive": item["inactive"]}
    if view == "rows":
        page = select(data, body, details)
    else:
        items = list(data["terms"].values())
        if "appliedBy" in body:
            basis = option(body, "appliedBy", {t["appliedBy"] for t in items if t["appliedBy"]})
            items = [t for t in items if t["appliedBy"] == basis]
        if "trialId" in body:
            value = positive_int(body, "trialId", 2**63-1)
            trial = next((t for t in data["trials"] if t["id"] == value), None)
            if not trial:
                raise RequestError(404, "未找到本批映射试跑记录")
            items = [dict(t, trialState=trial["items"][t["key"]][0], trialRows=trial["items"][t["key"]][1])
                     for t in items if t["key"] in trial["items"]]
        domain = option(body, "domain", {"", *standards.SYSTEMS})
        group = option(body, "group", ("all","pending","mapped","missing","hold","ready"), "all")
        batch = option(body, "source", {"", *data["sources"]})
        query = required_text(body, "query", 0, 100).casefold() if "query" in body else ""
        items = [t for t in items if (not domain or t["domain"] == domain) and (not batch or t["batch"] == batch)
                 and (not query or query in " ".join([t["code"],t["name"],t["unit"],t["target"],t["targetName"]]).casefold())]
        filtered = [t for t in items if group == "all" or group == "mapped" and t["revision"]
                    or group == "missing" and not t["revision"] or group == "pending" and t["pending"]
                    or group in ("hold","ready") and group.upper() == t["state"]]
        page = page_of(sorted(filtered, key=lambda t: (-t["count"], t["key"])), body)
        page.update(keys=[t["key"] for t in filtered] if len(filtered) <= 1000 else [],
                    records=sum(t["count"] for t in filtered), mapped=sum(1 for t in items if t["revision"]),
                    mappedRows=sum(t["count"] for t in items if t["revision"]), terms=len(items),
                    totalRows=sum(t["count"] for t in items), pending=sum(1 for t in items if t["pending"]))
    ctl.audit("GOVERNANCE_READ", key, {"view": view, "run": rid, "page": page["page"], "proof": proof,
                                       "count": len(page["rows"]), "group": body.get("group", ""), "rule": body.get("rule", "")})
    return page
