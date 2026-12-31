"""Batch-scoped rule evidence. Historical receipts never read today's records or patient text."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import zlib

from app import mapping_rules, quality_advisor, quality_checks as qc, quality_details, reconciliation, standards
from app.batch_index import Index
from app.batch_service import Catalog, option, page_of
from app.governance import RequestError, positive_int, required_text
from app.intake_review import REASONS
from app.oncology_service import ISSUES

COMPARABLE = {"STD-LAB": "loincCode", "STD-PACS": "stdProtocolCode", "STD-DIAG": "primaryIcd10Code"}
REQUIRED = {
    "IDENTITY-SPLIT": ("HIS", "患者归属核实", "同一来源患者键出现多个归属，需由主索引纠错确认。"),
    "EMR-OCR-REVIEW": ("EMR", "扫描文书复核", "扫描件存在尚未核对的识别页或未读页，核验原页后重新计算。"),
}
TRIAL = "试跑"
ACTIVE = "正式"
UNIT = {"HIS": "就诊", "LIS": "检验", "PROC": "手术", "EMR": "文书", "PACS": "影像",
        "PATH": "病理与图像", "STUDY": "专题患者", "HOLD": "接入异常", "PATIENT_LAB": "仅关联患者", "UNLINKED": "待关联"}


def rule(code, domain, name, condition, kind, severity="", **extra):
    return dict(code=code, domain=domain, name=name, condition=condition, kind=kind, severity=severity,
                events=0, **qc.coverage(), **extra)


def rules_for(ctl, trial=""):
    config = {r["rule_code"]: r for r in ctl.conn.execute(
        "SELECT * FROM qc_rules WHERE tenant_id=? ORDER BY rule_code", (ctl.tid,))}
    history = quality_advisor.histories(ctl)
    extra = sorted(k for k in config.keys() | history.keys() | {trial} if "@" in k and qc.supported(k))
    for code in (*qc.BUILTIN, *qc.templates(ctl.space), *extra):
        local = code.partition("@")[2]
        domain, name = qc.definition(code)
        cfg = config.get(code)
        builtin = code in qc.BUILTIN
        enabled = bool(cfg and cfg["enabled"] and (builtin or cfg["engine_expr_type"] == "LOCAL"))
        general = qc.GENERAL.get(code)
        past = history.get(code, [])
        decisions = [{k: change.get(k) for k in ("id", "status", "enabled", "basis", "reason", "author",
                                                 "reviewer", "submitted", "reviewed", "edition")} for change in past]
        yield rule(code, domain, name, qc.condition(code), ACTIVE if enabled else TRIAL,
                   cfg["severity"] if cfg else "", builtin=builtin, configured=bool(cfg),
                   **(dict(general=True, category=general.category) if general else {}),
                   local=local, pending=bool(past and past[0]["status"] == "PENDING"),
                   history=decisions, updated=cfg["updated_at"] if cfg else "")
    for code, spec in REQUIRED.items():
        yield rule(code, *spec, "强制", "BLOCKER" if code == "IDENTITY-SPLIT" else "WARNING")


def source_info(ctl, ids):
    result = {}
    for row in ctl.conn.execute("SELECT * FROM import_batches WHERE tenant_id=?", (ctl.tid,)):
        if row["batch_id"] not in ids:
            continue
        manifest = [f for f in json.loads(row["manifest_json"] or "[]") if isinstance(f, dict)]
        files = [{k: f[k] for k in ("detail", "rowCount", "modality", "mappingStatus", "fieldMapping",
                                    "templateId", "unmappedColumns") if k in f}
                 for f in manifest]
        result[row["batch_id"]] = dict(name=row["package_name"], created=row["created_at"],
                                       operator=row["created_by"], count=row["parsed_record_cnt"],
                                       template=row["template_name"], files=files)
        if manifest and "gate" in manifest[0]:
            result[row["batch_id"]]["gate"] = manifest[0]["gate"]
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
                displayName=t.get("displayName",""), edition=active.get("editionId",""), assessment=t.get("assessment"),
                candidate=(t.get("candidate") or {}).get("stdCode", ""), method=t.get("sourceMethod"),
                specimen=t.get("sourceSpecimen") or active.get("specimen"), ucum=t.get("ucum"),
                unitAssessment=t.get("unitAssessment"))


def row_id(tid, domain, batch, key):
    return sha256(f"{tid}|{domain}|{batch}|{key}".encode()).hexdigest()[:24]


class Evidence:
    def __init__(self, catalog, item):
        self.ctl = ctl = catalog.ctl
        self.sources = set(item["sources"])
        self.refs = catalog.refs[item["id"]]
        self.rows, self.terms, self.rules, self.cases = [], {}, {}, {}
        self.seen = defaultdict(set)
        self.details = {}
        self.issues = defaultdict(dict)
        self.lookup = {}
        self.study = catalog.study
        if self.study:
            self.oncology(catalog, item["cohort"])
        else:
            self.clinical(catalog.index, item.get("trialCode", ""))
        for check in self.rules.values():
            check["events"] = check["eventsByGroup"]["hits"]
        self.versions(catalog)
        self.report = dict(presets=mapping_rules.presets(ctl) if ctl.space and not self.study else [],
                           trials=list(mapping_history(ctl, self.sources)) if not self.study else [],
                           batch=item["id"], name=item["name"], step=item["step"], sources=source_info(ctl, self.sources),
                           study=self.study, version=ctl.release["version"], edition=quality_advisor.EDITION,
                           signature=item["signature"], rules=self.rules, terms=self.terms, cases=self.cases,
                           rows=self.rows, totals=totals(self.rows, self.cases, self.rules, self.terms))
        if not self.study:
            self.report["balance"] = reconciliation.account(ctl, item, self.report)

    def versions(self, catalog):
        for item in catalog.items.values():
            if item["step"] != "dataset":
                continue
            for ref in self.refs & catalog.refs[item["id"]]:
                self.cases[ref].setdefault("datasets", []).append(
                    dict(id=item["id"], name=item["name"], version=item.get("version", "")))

    def add(self, domain, batch, ref, key, term=None, **attrs):
        # Source visit identifiers, DICOM UIDs, document text and lab values stay outside the receipt.
        rid = row_id(self.ctl.tid, domain, batch, key)
        row = dict(id=rid, domain=domain, batch=batch, ref=ref, checked=[], hits=[], **attrs)
        if term:
            row["term"] = term["key"]
            self.terms[term["key"]]["count"] += 1
            if term.get("active"):
                row["changed"] = True
        self.rows.append(row)
        return row

    def evaluate(self, row, code, group, reason, issue=None):
        qc.count(self.rules[code], group, reason, self.seen[code])
        row.setdefault("reasons", {})[code] = reason
        if group in ("hits", "missed"):
            row["checked"].append(code)
        if group == "hits":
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
            self.seen.clear()
            case = catalog.index.cases[ref]
            group = cohort or next((k for k in groups if ref in catalog.index.cohorts[k]), "")
            self.cases[ref] = dict(passed=ref in catalog.index.valid, alias=ref, link="专题来源关联", cohort=group)
            row = self.add("STUDY", self.ctl.oncology["batch_id"], ref, ref, name=ref,
                           before="专题来源患者", after=f'{case["event_count"]} 条病程 · {catalog.index.series.get(ref, 0)} 个序列')
            found = case["issues"].split(",")
            for code in applicable:
                self.evaluate(row, code, *qc.outcome(code in found, "flagged", "unflagged"))

    def clinical(self, index, trial):
        state = index.state
        self.rules = {r["code"]: r for r in rules_for(self.ctl, trial)}
        by_domain = defaultdict(list)
        for check in self.rules.values():
            by_domain[check["domain"]].append(check)
        by_domain.setdefault("PATH", [])
        pending = {(q["episodeId"], q["recordKey"]) for q in state["qcIssues"]}
        selected = set()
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
        diagnoses = qc.source_diagnoses(self.ctl, self.sources)
        for code in COMPARABLE:
            self.rules[code].update(beforeHits=0, resolved=0, introduced=0)
        for ref in sorted(self.refs):
            self.seen.clear()
            ep = index.cases[ref]
            self.cases[ref] = dict(alias=ep["personId"], passed=ref in index.valid, link=ep["alignmentMethod"])
            if separate := qc.separate(self.ctl, ep):
                self.cases[ref]["separate"] = separate
            context = state["qcContext"][ref]
            for domain, checks in by_domain.items():
                for r in qc.records(domain, ep, context):
                    batch = r["batchId"]
                    if batch not in self.sources:
                        continue
                    key = r[qc.IDENTIFIER[domain]]
                    if (ref, key) in pending:
                        selected.add((ref, key))
                    if domain == "HIS":
                        selected.add((ref, ep["rawSyxh"]))
                        selected.add((ref, ref))
                    term = self.lookup.get(qc.source_item(domain, r))
                    row = self.add(domain, batch, ref, key, term)
                    if domain == "PATH":
                        row.update(name="切片" if r["tiled"] else "图像", before="原件受保护",
                                   after="已关联" if key in index.slide_sources else "缺少可读文件")
                    if domain=="LIS" and ref in self.ctl.unlinked_events:
                        row["allocation"] = "standalone"
                    if domain == "HIS" and ref in diagnoses:
                        row["sourceIcd"] = diagnoses[ref]
                        r = dict(r, sourceIcd=diagnoses[ref])
                    self.describe(row, r)
                    self.details.setdefault(row["id"], {})["recordId"] = key
                    for check in checks:
                        code = check["code"]
                        if code == "EMR-OCR-REVIEW" and r["noteDomain"] != "EMR_PDF_OCR":
                            group, reason = "inapplicable", "notScan"
                        elif code in REQUIRED:
                            hit = key in self.issues[ref, code] if domain == "EMR" else ep.get("identityPending")
                            group, reason = (qc.outcome(hit, "ocrWaiting", "ocrDone") if domain == "EMR"
                                             else qc.outcome(hit, "identityPending", "identityClear"))
                        else:
                            group, reason = qc.classify(code, r, context)
                        if code in COMPARABLE:
                            source = context["sourceDiagnosis"] if domain == "HIS" else original[domain].get(key, "")
                            if source:
                                row["sourceCode"] = source
                            previous = qc.classify(code, {COMPARABLE[code]: source})[0] == "hits"
                            check["beforeHits"] += int(previous)
                            if previous != (group == "hits"):
                                row["delta"] = "resolved" if previous else "introduced"
                                check[row["delta"]] += 1
                        issue = None
                        if group == "hits" and check["kind"] != TRIAL:
                            records = self.issues.get((ref, code), {})
                            issue = records.get(key) or records.get("")
                        self.evaluate(row, code, group, reason, issue)
            proc = self.lookup.get(("PROCEDURE", ep["batchId"], ep["localProcCode"], ep["localProcName"], ""))
            if proc:
                self.add("PROC", ep["batchId"], ref, ref, proc)
        blocked = quality_advisor.visible_blockers(self.ctl, state, selected)
        for code, check in self.rules.items():
            check["blockingEvents"] = len(blocked.get(code, ()))
        self.exceptions(index)
        self.terms = {k: t for k, t in self.terms.items() if t["count"]}

    def describe(self, row, r):
        domain = row["domain"]
        if domain == "LIS":
            self.details[row["id"]] = dict(value=r["valueAsNumber"], date=r["measureTimeShifted"],
                                           alignment=r["alignmentSource"])
        elif domain == "HIS" and "term" not in row:
            row.update(name="就诊", before="首位诊断" if row.get("sourceIcd") else "未核实诊断原码",
                       after=r["primaryIcd10Code"] or "缺 ICD-10 目标码")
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
        labs = {r["recordId"] for r in index.state["orphanRecords"] if r["modality"]=="LIS"}
        for batch in sorted(self.sources):
            for key in index.orphans[batch]:
                self.add("UNLINKED", batch, "", key, name="待关联检验" if key in labs else "待关联资料",
                         before="已接入", after="尚未关联就诊", allocation="orphan" if key in labs else "")
        from app.intake_review import link_issues, record_ref
        stale = link_issues(self.ctl)
        for key, batch, line, status, kind, decision, lab, origin in index.rows("""
                SELECT h.record_id,h.batch_id,h.source_row,d.status,d.kind,d.id,json_extract(h.payload,'$.lab_id'),h.origin
                FROM intake_holds h LEFT JOIN intake_decisions d ON h.tenant_id=d.tenant_id AND h.decision=d.id
                WHERE h.tenant_id=? ORDER BY h.batch_id,h.source_row"""):
            if batch in self.sources and (status != "LINKED" or key in stale):
                state = {"EXCLUDED": "已排除", "PENDING": "待复核", "LINKED":"关联依据已变化",
                         "PATIENT_ONLY":"仅关联患者" if key not in stale else "患者归属或就诊依据已变化"}.get(status, "待处置")
                group = {"EXCLUDED":"excluded","PENDING":"review"}.get(status, "open")
                if status=="PATIENT_ONLY" and key not in stale:
                    group = "patientOnly"
                domain = "PATIENT_LAB" if group=="patientOnly" else "HOLD"
                entry = self.add(domain, batch, "", key, name=f"来源第 {line} 行", allocation=group if lab else "",
                                 before=REASONS.get(stale.get(key) or kind or origin, "接入异常"),
                                 after=f"{state} · 复核单 #{decision}" if decision else state)
                if domain=="PATIENT_LAB":
                    entry["id"] = record_ref(dict(tenant_id=self.ctl.tid,batch_id=batch,record_id=key))


def totals(rows, cases, rules, terms):
    by_kind = defaultdict(set)
    for code, check in rules.items():
        by_kind[check["kind"]].add(code)
    formal = by_kind[ACTIVE] | by_kind["专题"]
    mapped = {k for k, t in terms.items() if t["revision"]}
    return dict(rows=len(rows), events=len(cases), passed=sum(c["passed"] for c in cases.values()),
                terms=len(terms), mapped=len(mapped), mappedRows=sum(terms[k]["count"] for k in mapped),
                formal=sum(bool(formal.intersection(r["hits"])) for r in rows),
                trial=sum(bool(by_kind[TRIAL].intersection(r["hits"])) for r in rows),
                required=sum(bool(by_kind["强制"].intersection(r["hits"])) for r in rows),
                allHits=sum(bool(r["hits"]) for r in rows),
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
    audit = ctl.audit("GOVERNANCE_RUN", key, dict(digest=digest, action=action, version=data["version"], edition=data["edition"],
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
            if k in ("digest", "action", "version", "totals", "edition")}) for i, name, ts, raw in rows]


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
    if not code and group in ("withLabs","withoutLabs"):
        return row.get("hasLabs") == (group=="withLabs")
    if not code and group in ("standalone","patientOnly","linked","orphan","excluded","open","review"):
        return row.get("allocation", "linked" if row["domain"]=="LIS" else "") == group
    if code:
        if row["domain"] != rules[code]["domain"]:
            return False
        if group in ("resolved", "introduced"):
            return row.get("delta") == group
        if group == "before":
            return (code in row["hits"]) != bool(row.get("delta"))
        if group == "missed":
            return code in row["checked"] and code not in row["hits"]
        if group in ("inapplicable", "insufficient"):
            reason = row.get("reasons", {}).get(code)
            return bool(reason and rules[code]["reasons"][reason]["group"] == group)
        if group == "skipped":
            return code not in row["checked"]
        return code in row["checked" if group == "checked" else "hits"]
    if group == "changed":
        return row.get("changed")
    if group == "allHits":
        return bool(row["hits"])
    if group in ("formal", "trial", "required"):
        # QC-1 receipts counted mandatory checks in their formal total.
        return any(("trial" if rules[k]["kind"] == TRIAL else
                    "required" if rules[k]["kind"] == "强制" and "reasons" in rules[k] else "formal") == group
                   for k in row["hits"])
    if group in ("mapped", "missing", "pending"):
        term = terms.get(row.get("term"))
        return term and (term["pending"] if group == "pending" else bool(term["revision"]) == (group == "mapped"))
    return True


def select(data, body, details, comparison=None, prior=None):
    rules, terms, cases = data["rules"], data["terms"], data["cases"]
    code = option(body, "rule", {"", *rules})
    term = option(body, "term", {"", *terms})
    domain = option(body, "domain", {"", *UNIT})
    batch = option(body, "source", {"", *data["sources"]})
    groups = {"hits", "missed", "checked", "skipped"} if code else {
        "all", "changed", "formal", "trial", "mapped", "missing", "pending", "blocked"}
    if code and "reasons" in rules[code]:
        groups.update(("inapplicable", "insufficient"))
    if not code and "required" in data["totals"]:
        groups.update(("required", "allHits"))
    if not code and "balance" in data:
        groups.update(("standalone","patientOnly","linked","orphan","excluded","open","review","withLabs","withoutLabs"))
    if code in COMPARABLE:
        groups.update(("before", "resolved", "introduced"))
    group = option(body, "group", groups, "hits" if code else "all")
    drill = body.keys() & {"by", "item", "patient", "compareId", "priorGroup"}
    if drill and (not code or data["edition"] != qc.EDITION or not body.get("proof")):
        raise RequestError(409, "请从当前规则或有逐条依据的执行记录查看分布")
    prior_group = option(body, "priorGroup", ("", *quality_details.GROUPS))
    if prior_group and not prior:
        raise RequestError(409, "没有同口径、同记录的执行结果，请重新选择对比范围")
    reasons = rules[code].get("reasons", {}) if code else {}
    reason = option(body, "reason", {"", *(k for k, v in reasons.items() if v["group"] == group)})
    query = required_text(body, "query", 0, 100).casefold() if "query" in body else ""
    keys = {k for k, t in terms.items() if query and query in " ".join(
        [t["code"], t["name"], t.get("displayName",""), t["unit"], t["target"], t["targetName"]]).casefold()}
    selected = []
    for r in data["rows"]:
        ref, key = r["ref"], r.get("term")
        if prior_group and prior.get(r["id"]) != prior_group:
            continue
        if reason and r.get("reasons", {}).get(code) != reason:
            continue
        if (term and key != term) or (domain and domain != r["domain"]) or (batch and batch != r["batch"]):
            continue
        if (query and key not in keys and query not in (r["id"], ref.casefold(), cases.get(ref, {}).get("alias", "").casefold())
                and query not in r.get("name", "").casefold()
                and query not in " ".join(r.get("sourceIcd", ())).casefold()):
            continue
        if group == "blocked":
            if not ref or cases[ref]["passed"]:
                continue
        elif not matches(r, group, code, rules, terms):
            continue
        selected.append(r)
    if drill:
        selected, info = quality_details.breakdown(data, code, body, selected)
    page = page_of(selected, body)
    if drill:
        page.update(breakdown=info, comparison=comparison)
        if body.get("by") in ("patients", "items"):
            return page
    page["rows"] = [dict(r, case=cases.get(r["ref"]), mapping=terms.get(r.get("term")),
                         current=details.get(r["id"])) for r in page["rows"]]
    if prior:
        for row in page["rows"]:
            row["priorGroup"] = prior[row["id"]]
    return page


def without_local(term):
    if term.get("domain") != "MEASUREMENT_LIS" or not term.get("code"):
        return term
    code = term["code"]
    shown = dict(term, code="")
    if code in (term.get("name") or ""):
        shown["name"] = ""
    if code in (term.get("displayName") or ""):
        shown["displayName"] = ""
    check = term.get("unitAssessment")
    if check:
        label, sep, reason = (check.get("basis") or "").partition(" · ")
        if sep and label in (code, "MIMIC-IV "+code):
            shown["unitAssessment"] = dict(check, basis=reason)
    return shown


def visible_rules(data, fields, source=""):
    """保留执行凭据原件。未授权类型只留公开定义，原码规则还须匹配本批可见词条。"""
    from app.qc_origin import DOMAIN
    labs = fields.get("labs", ())
    terms = data["terms"]
    local = "localCode" in labs
    if not local:
        terms = {key:without_local(t) for key,t in terms.items()}
        data = dict(data, terms=terms)
    scoped = {k for k in data["rules"] if "@" in k}
    limited = {k for k,v in data["rules"].items() if DOMAIN.get(v["domain"]) not in fields
               or k == "CROSS-LATERALITY-001" and "visits" not in fields}
    if not scoped and not limited:
        return data
    codes = {term["code"] for r in data["rows"] if r["domain"] == "LIS" and (not source or r["batch"] == source)
             and (term := terms.get(r.get("term"))) and term.get("domain") == "MEASUREMENT_LIS"
             and term.get("batch") == r["batch"]} if local and scoped else set()
    hidden = {k for k in scoped if k.partition("@")[2] not in codes}
    if not hidden and not limited:
        return data
    rules = {k:v for k,v in data["rules"].items() if k not in hidden}
    for k in limited - hidden:
        v = rules[k]
        rules[k] = rule(k, v["domain"], v["name"], v.get("condition",""), v["kind"], v.get("severity",""),
                        restricted=True, blockingEvents=0)
    # 未授权域的记录已在外层移除，仍可见的影像行可能引用跨域规则。
    if "CROSS-LATERALITY-001" in limited:
        hidden.add("CROSS-LATERALITY-001")
    if not hidden:
        return dict(data, rules=rules, restricted=True)
    rows = []
    for r in data["rows"]:
        if r["domain"] in ("LIS","PACS"):
            r = dict(r, checked=[k for k in r["checked"] if k not in hidden],
                     hits=[k for k in r["hits"] if k not in hidden])
            for key in ("reasons", "issues"):
                if key in r:
                    r[key] = {k:v for k,v in r[key].items() if k not in hidden}
        rows.append(r)
    return dict(data, rows=rows, rules=rules, restricted=True)


def visible_receipt(ctl, index, data, details):
    """执行凭据、整批数量和阻断不变，历史与当前明细均须满足本次授权。"""
    if not ctl.space or ctl.oncology:
        return data
    from app.qc_origin import DOMAIN, scope_for
    from app.stage_fields import _day, visit_in_scope
    from app.stay_cohort import in_window
    scope = scope_for(ctl)
    fields = scope["fields"]
    labs = fields.get("labs", ())
    hide = [name for name,key in (("value","valueAsNumber"),("date","measureTimeShifted"),
                                  ("alignment","alignmentSource")) if key not in labs]
    for detail in details.values():
        for name in hide:
            detail.pop(name,None)
    limited = any(scope[k] for k in ("department","start","end"))
    domains = dict(DOMAIN, PROC="visits", HOLD="labs", PATIENT_LAB="labs")
    rows = [r for r in data["rows"] if r["domain"]=="UNLINKED" or domains.get(r["domain"]) in fields]
    if not limited and len(rows)==len(data["rows"]):
        return visible_rules(data, fields)
    if limited:
        allowed = set()
        for ref, old in data["cases"].items():
            ep = index.cases.get(ref)
            if not ep or old.get("alias") != ep["personId"] or not visit_in_scope(ep,scope):
                continue
            if "HIS" in ep["modalitiesBitmap"]:
                for domain in ("HIS","PROC"):
                    allowed.add((ref,row_id(ctl.tid,domain,ep["batchId"],ref)))
            for domain,date in (("LIS","measureTimeShifted"),("PACS","studyDateShifted"),
                                ("EMR","docDateShifted"),("PATH",None)):
                if domains[domain] not in fields:
                    continue
                for row in qc.records(domain,ep,index.state["qcContext"][ref]):
                    if not date or in_window(_day(row.get(date)),scope):
                        allowed.add((ref,row_id(ctl.tid,domain,row["batchId"],row[qc.IDENTIFIER[domain]])))
        rows = [r for r in rows if (r["ref"],r["id"]) in allowed]
    counts = Counter(r.get("term") for r in rows)
    terms = {k:dict(t,count=counts[k]) for k,t in data["terms"].items() if counts[k]}
    return visible_rules(dict(data, rows=rows, terms=terms, restricted=True), fields)


def handle(ctl, body, write):
    key = required_text(body, "id")
    if write:
        catalog = Catalog(ctl, Index(ctl))
        item = catalog.find(key, {"ingest", "govern"})
        if set(body) != {"id", "proof"} or not ctl.actor.editor:
            raise RequestError(403, "请由治理人员核对最新范围后执行")
        return record(catalog, item, "手动执行", required_text(body, "proof", 64, 64))
    view = option(body, "view", ("summary", "terms", "rows", "usage", "origin"), "summary")
    filters = {"view", "id", "runId", "proof"}
    if view in ("usage", "origin"):
        filters.add("row")
    elif view != "summary":
        filters.update(("group", "source", "domain", "query", "size", "page"))
        filters.update(("trialId", "appliedBy") if view == "terms" else
                       ("rule", "term", "reason", "by", "item", "patient", "compareId", "priorGroup"))
    trial = None
    if key == "project-qa" and ctl.space and "trialCode" in body:
        filters.update(("trialCode", "qualityTrialId"))
        trial = (required_text(body, "trialCode"), positive_int(body, "qualityTrialId", 2**63-1))
    if set(body) - filters:
        raise RequestError(400, "不支持的批次筛选条件")
    history = runs(ctl, key)
    rid = positive_int(body, "runId", 2**63-1) if "runId" in body else None
    run = next((r for r in history if r["id"] == rid), None)
    if rid and not run:
        raise RequestError(404, "未找到本批执行记录")
    # The projection is scoped to the authorized reader and invalidated by external commits.
    cache = ctl.view
    slot = ("governance_run" if rid else "governance", ctl.space["scope"] if ctl.space else "")
    cached = cache.get(slot)
    if not cached or cached[0] != (key, rid, trial):
        catalog = Catalog(ctl, Index(ctl))
        if key == "project-qa" and ctl.space and not ctl.oncology:
            # The advisor covers every linked episode, independently of the batch selected above it.
            catalog.refs[key] = set(catalog.index.cases)
            item = dict(id=key, name="全项目质控建议", step="project", sources=list(catalog.index.imports),
                        signature="", inactive=False, stale=False, history=[])
            if trial:
                from app.quality_drafts import trial as verify_trial
                verify_trial(ctl, dict(code=trial[0], trialId=trial[1]), quality_advisor.scan)
                item["trialCode"] = trial[0]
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
        data = visible_receipt(ctl, catalog.index, data, details)
        cache[slot] = ((key, rid, trial), item, data, proof, details)
    else:
        _, item, data, proof, details = cached
    if "proof" in body and body["proof"] != proof:
        raise RequestError(409, "批次或规则已更新，请刷新后再查看明细")
    if view in ("usage", "origin"):
        ident = required_text(body,"row",24,24)
        row = next((r for r in data["rows"] if r["id"]==ident), None)
        if rid or not row or body.get("proof")!=proof:
            raise RequestError(409,"请从当前批次的记录追溯核验来源与取数版本")
        if view == "origin":
            from app.qc_origin import original
            source = original(ctl, row, details.get(ident))
            ctl.audit("GOVERNANCE_READ", key, dict(view=view, row=ident, proof=proof, status=source["status"]))
            return source
        used = reconciliation.uses(ctl, row, data["cases"].get(row["ref"]), details.get(ident,{}))
        ctl.audit("GOVERNANCE_READ",key,dict(view=view,row=ident,count=len(used)))
        return {"versions":used}
    if view == "summary":
        can_read = False
        if not rid and any(v.get("original") for v in (data.get("balance") or {}).get("labs",{}).values()):
            from app.unlinked_labs import permitted
            try:
                can_read = bool(permitted(ctl))
            except RequestError:
                pass
        return {"canReadOriginal":can_read, "restricted":data.get("restricted",False),
                **{k: data[k] for k in ("batch","name","step","sources","study","version","edition","totals")},
                "balance":data.get("balance"),
                "deliveries":reconciliation.deliveries(ctl,key) if not rid and data["step"]=="govern" and not data["study"] else [],
                "rules": sorted(data["rules"].values(), key=lambda r: (
                    not r.get("pending"), not r["hits"], r["kind"] == TRIAL, -r["hits"], -r["checked"], r["code"])),
                "history": history, "proof": proof, "runId": rid,
                "applied": applied_groups(data["terms"].values()), "presets": data["presets"],
                "trials": [{k: v for k, v in trial.items() if k != "items"}
                    for trial in data["trials"]],
                "management": [] if run else item["history"], "stale": item["stale"], "inactive": item["inactive"]}
    if view == "rows":
        source = option(body, "source", {"", *data["sources"]})
        if source and ctl.space and not ctl.oncology:
            data = visible_rules(data, json.loads(ctl.space["scope"])["fields"], source)
        comparison, prior = None, None
        if "compareId" in body:
            num = positive_int(body, "compareId", 2**63-1)
            old = next((r for r in history if r["id"] == num and (not rid or num < rid)), None)
            if not old or body.get("proof") != proof:
                raise RequestError(409, "请选择本批次更早的执行记录")
            code = option(body, "rule", data["rules"])
            if not code or data["edition"] != qc.EDITION:
                raise RequestError(409, "请从有逐条依据的规则选择对比")
            pair = (slot, key, rid, trial, proof, num, old["digest"], code, source)
            saved = cache.get("qc_comparison")
            if not saved or saved[0] != pair:
                # Keep only one outcome per record, never an extra copy of the old receipt.
                earlier = load(ctl, key, old)
                if ctl.space and not ctl.oncology:
                    earlier = visible_receipt(ctl, Index(ctl), earlier, {})
                    if source:
                        earlier = visible_rules(earlier, json.loads(ctl.space["scope"])["fields"], source)
                saved = cache["qc_comparison"] = (pair, *quality_details.compare(earlier, data, code))
            _, comparison, prior = saved
        page = select(data, body, details, comparison, prior)
        reconciliation.filter_versions(ctl, page["rows"])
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
        group = option(body, "group", ("all","pending","mapped","missing","hold","ready","waiting","assessed","assessedMissing"), "all")
        batch = option(body, "source", {"", *data["sources"]})
        query = required_text(body, "query", 0, 100).casefold() if "query" in body else ""
        items = [t for t in items if (not domain or t["domain"] == domain) and (not batch or t["batch"] == batch)
                 and (not query or query in " ".join([t["code"],t["name"],t.get("displayName",""),t["unit"],t["target"],t["targetName"]]).casefold())]
        filtered = [t for t in items if group == "all" or group == "mapped" and t["revision"]
                    or group == "missing" and not t["revision"] or group == "pending" and t["pending"]
                    or group == "waiting" and t["pending"] and not t["revision"]
                    or group == "assessed" and t.get("assessment")
                    or group == "assessedMissing" and t.get("assessment") and not t["revision"]
                    or group in ("hold","ready") and group.upper() == t["state"]]
        page = page_of(sorted(filtered, key=lambda t: (-t["count"], t["key"])), body)
        page.update(keys=[t["key"] for t in filtered] if len(filtered) <= 1000 else [],
                    records=sum(t["count"] for t in filtered), mapped=sum(1 for t in items if t["revision"]),
                    mappedRows=sum(t["count"] for t in items if t["revision"]), terms=len(items),
                    totalRows=sum(t["count"] for t in items), pending=sum(1 for t in items if t["pending"]))
    ctl.audit("GOVERNANCE_READ", key, {"view": view, "run": rid, "page": page["page"], "proof": proof,
                                       "count": len(page["rows"]), "group": body.get("group", ""),
                                       "rule": body.get("rule", ""), "reason": body.get("reason", ""),
                                       "by": body.get("by"), "compareId": body.get("compareId")})
    return page
