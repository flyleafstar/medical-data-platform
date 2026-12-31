"""Project checks, scoped trials and independent decisions."""
from collections import Counter, defaultdict
import json

from app import mapping_model as model, quality_drafts
from app.batch_index import fingerprint
from app.governance import RequestError, positive_int, required_text, utc_now
from app.quality_checks import (ADVISORY, BUILTIN, CHECKS, EDITION, GENERAL, IDENTIFIER, blocking_events,
                                coverage, definition, enriched, evaluate, source_item, supported, templates)
from app.standards import term_key

GUIDE = {
    "STD-DIAG": "回查主诊断原码和名称，在数据标准中核对 ICD 版本。",
    "STD-LAB": "从高频项目开始核对标本、单位和方法，证据不足的保留待复核。",
    "LAB-UNIT": "只把证实需要单位的空值列为缺失。无量纲项目无需补填，其余交检验科核对。",
    "LAB-UCUM": "向检验科确认原单位和大小写。本地对照未覆盖的单位也可能有效。",
    "LAB-VALUE": "区分来源脱敏、空结果和未上报，先核对来源，保留缺失状态。",
    "LAB-RANGE": "仅比较上下限齐全的记录。缺少任意一端时证据不足，请核对来源。",
    "STD-PACS": "联系影像科核实协议字典，设备类型不足以推断检查协议。",
    "PACS-TYPE": "核对原始设备类型与本地 DICOM 对照，保留未收录值。",
    "EMR-TEXT": "核对原始文书是否为扫描件，检查正文抽取和脱敏结果。",
}
AIMS = {"ALL": set(CHECKS), "STANDARD": {"STD-DIAG", "STD-LAB", "STD-PACS", "PACS-TYPE", "LAB-UCUM"},
        "SOURCE": {"LAB-UNIT", "LAB-RANGE", "LAB-VALUE", "EMR-TEXT"}}
REASONS = {"hits": "涉及的记录最多", "events": "涉及的事件最多", "people": "涉及的患者最多",
           "rate": "在对应资料中命中比例最高"}
TERM_FIELDS = {"LIS": ("localCode", "localItemName", "unitStd"),
               "HIS": ("primaryIcd10Code", "primaryIcd10Name"),
               "PACS": ("modalityCode", None)}


def histories(ctl):
    result = defaultdict(list)
    for r in ctl.conn.execute("SELECT * FROM quality_changes WHERE tenant_id=? ORDER BY id DESC", (ctl.tid,)):
        result[r["rule_code"]].append({
            **json.loads(r["proposal"]), "id": r["id"], "status": r["status"], "submitted": r["submitted"],
            "author": r["author_name"], "mine": r["author"] == ctl.actor.id, "reviewer": r["reviewer_name"],
            "reviewed": r["reviewed"], "reason": r["reason"],
        })
    return result


def hit_details(tid, domain, matches, fields=None):
    samples, batches, groups = [], Counter(), Counter()
    show_sample = fields is None or "episodeId" in fields
    for ep, rows in matches:
        groups.update(t for r in rows if (t := source_item(domain, r)))
        if show_sample:
            batches.update(r["batchId"] for r in rows)
            samples.append(dict(episodeId=ep["episodeId"], recordId=rows[0][IDENTIFIER[domain]], hits=len(rows)))
    samples.sort(key=lambda s: -s["hits"])
    terms = []
    for source, n in groups.most_common():
        _, batch, local, name, unit = source
        if key := term_key(tid, *source):
            if fields is None:
                name = name or local
            else:
                code_field, name_field = TERM_FIELDS[domain][:2]
                local = local if code_field in fields else ""
                name = name if name_field in fields else ""
                unit = unit if "unitStd" in fields else ""
                if not (local or name):
                    continue
            if not show_sample:
                batches[batch] += n
            terms.append(dict(key=key, name=name, batchId=batch, local=local, unit=unit, hits=n))
    return dict(samples=samples[:3], batches=batches, top=terms[:5]), terms, groups


def measure(tid, code, episodes, published, *, matches=None):
    domain = definition(code)[0]
    ids, people = [], set()
    if matches is None:
        matches = []
    counts = coverage()
    for ep in episodes:
        n, rows = evaluate(code, ep, counts)
        if not rows:
            continue
        if not ep.get("separate"):
            people.add(ep["personId"])
        matches.append((ep, rows))
        ids.append((ep["episodeId"], ep["personId"], n, [r[IDENTIFIER[domain]] for r in rows]))
    stats = dict(records=counts["checked"], hits=counts["hits"], people=len(people), events=len(ids))
    details, terms, groups = hit_details(tid, domain, matches)
    affected = {ep["episodeId"] for ep, _ in matches}
    overlap = [dict(label=label, events=len(affected & members)) for label, members in published
               if not affected.isdisjoint(members)]
    measured = dict(stats=stats, coverage=counts, **details, overlap=overlap)
    return measured, fingerprint([ids, sorted(groups.items())]), terms


def visible_hits(tid, code, domain, matches, scope):
    from app.qc_origin import DOMAIN
    from app.stage_fields import DOMAINS, _day, visit_in_scope
    from app.stay_cohort import in_window

    kind = DOMAIN[domain]
    fields = scope.get("fields", {}).get(kind, ())
    if not quality_drafts.domain_allowed(code, scope.get("fields", {})):
        return dict(samples=[], batches={}, top=[]), []
    limited = scope["department"] or scope["start"] or scope["end"]
    if not limited and "episodeId" in fields and all(k in fields for k in TERM_FIELDS.get(domain, ())):
        return None

    def allowed():
        for ep, rows in matches:
            if not visit_in_scope(ep, scope):
                continue
            if kind not in ("visits", "slides") and (scope["start"] or scope["end"]):
                day = DOMAINS[kind][1]
                rows = [r for r in rows if in_window(_day(r.get(day)), scope)]
            if rows:
                yield ep, rows

    return hit_details(tid, domain, allowed(), fields)[:2]


def sources(rules, history):
    """Only a current, independently approved scoped warning can seed a new trial."""
    result = []
    for code, rows in history.items():
        rule = rules.get(code)
        if ("@" not in code or not supported(code) or not rule or not rule["enabled"]
                or rule["severity"] != "WARNING" or rows[0]["status"] == "PENDING"):
            continue
        current = next((r for r in rows if r["status"] == "APPROVED"), None)
        if current and current["edition"] == EDITION and current["enabled"] and not current.get("origin"):
            result.append(dict(code=code, id=current["id"], revision=rows[0]["id"]))
    return result


def visible_blockers(ctl, state, selected=None):
    from app.project_access import clinical_view
    from app.qc_origin import DOMAIN
    from app.reports import scope_for

    scope = scope_for(ctl)
    fields = scope.get("fields", {})
    issues = [i for i in state["qcIssues"]
              if (selected is None or (i["episodeId"], i["episodeId"] if i.get("detached") else i["recordKey"]) in selected)
              and all(DOMAIN.get(m) in fields for m in i["modalitiesInvolved"].split("+"))]
    if issues and (scope["department"] or scope["start"] or scope["end"]):
        # 与工单目录共用就诊和子记录的授权窗口。无窗口时不重复展开临床明细。
        refs = {i["episodeId"] for i in issues}
        episodes = (e for e in state["episodes"] if e["episodeId"] in refs)
        issues = clinical_view(ctl, dict(state, episodes=episodes, qcIssues=issues))["qcIssues"]
    return blocking_events(issues)


def scan(ctl, single=None, *, expand=False):
    from app.reports import scope_for

    scope = scope_for(ctl)
    state = ctl.clinical_state()
    blocked = visible_blockers(ctl, state)
    episodes = enriched(ctl, state)
    rules = {r["rule_code"]: r for r in ctl.conn.execute("SELECT * FROM qc_rules WHERE tenant_id=?", (ctl.tid,))}
    if single in BUILTIN:
        if single not in rules:
            raise RequestError(404, "本项目未配置此内置规则")
    history = histories(ctl)
    reusable = sources(rules, history)
    releases = list(ctl.conn.execute("""SELECT r.dataset_id,r.revision,d.name,d.version_tag,d.episode_ids_json
        FROM dataset_releases r JOIN research_datasets d USING(tenant_id,dataset_id)
        WHERE r.tenant_id=? AND r.status='PUBLISHED' ORDER BY r.dataset_id""", (ctl.tid,)))
    published = [(r["name"] + " · " + r["version_tag"], set(json.loads(r["episode_ids_json"]))) for r in releases]
    versions = [(r["dataset_id"], r["revision"]) for r in releases]
    items = []
    occupied = {k for k, r in rules.items() if r["enabled"]} | {k for k, h in history.items() if h[0]["status"]=="PENDING"}
    scoped = sorted(k for k in rules.keys() | history.keys() if "@" in k and supported(k))
    hidden = quality_drafts.hidden_rules(ctl, [*scoped, single or ""], episodes)
    if single in hidden:
        raise RequestError(409, "请重新核对本项目当前可用的检验原码")
    scoped = [k for k in scoped if k not in hidden]
    reusable = [r for r in reusable if r["code"] not in hidden]
    for code in [single] if single else [*templates(True), *scoped]:
        base, _, local_code = code.partition("@")
        general = GENERAL.get(code)
        domain, name = definition(code)
        rule = rules.get(code)
        enabled = bool(rule and rule["enabled"])
        severity = rule["severity"] if rule else None
        past = history[code]
        pending = past.pop(0) if past and past[0]["status"] == "PENDING" else None
        # 词条明细在内部复算完整证明，校验后只返回当前有权查看的词条。
        if not expand and not quality_drafts.domain_allowed(code, scope.get("fields", {})):
            # 只返回公开定义和本人撤回所需的编号，不能复用原统计、历史或证明。
            own = {k: pending[k] for k in ("id", "mine", "status")} if pending and pending["mine"] else None
            items.append(dict(code=code, name=name, domain=domain, enabled=enabled, severity=severity,
                              **(dict(general=True, category=general.category) if general else {}),
                              restricted=True, restrictionReason=quality_drafts.RESTRICTED,
                              guide=quality_drafts.RESTRICTED, pending=own, history=[], proof="",
                              stats=dict(records=0, hits=0, people=0, events=0), coverage=coverage(),
                              overlap=[], aims=[], top=[], samples=[], batches={}, termCount=0, local="",
                              conflict=False, advisory=bool(general) or base in ADVISORY,
                              stale=False, blockingEvents=0, quarantined=0))
            continue
        overlap = base in occupied if local_code else any(k.startswith(code+"@") for k in occupied)
        matches = []
        measured, digest, terms = measure(ctl.tid, code, episodes, published, matches=matches)
        quarantine = sum(i["ruleCode"] == code and i["status"] == "QUARANTINED" for i in state["qcIssues"])
        # Bind to affected identities as well as counts. Independent rule reviews can coexist.
        basis = [EDITION, ctl.tid, code, enabled, severity, measured, digest, versions,
                 quarantine, past[0]["id"] if past else 0]
        if general or code in BUILTIN:
            basis.extend([general or BUILTIN[code], ctl.release["version"]])
        proof = fingerprint(basis)
        # 全项目证据先固化。展示明细在原始命中行上筛选后再排行，不修改临床缓存。
        if matches and (projection := visible_hits(ctl.tid, code, domain, matches, scope)):
            details, terms = projection
            measured = dict(measured, **details)
        stale = bool(pending and (proof != pending["proof"] or
                     pending.get("origin") and pending["origin"] not in reusable))
        for change in past + ([pending] if pending else []):
            if change.get("origin") and change["origin"].get("code") not in scoped:
                change.pop("origin")
        aims = [k for k, group in AIMS.items() if code in group and measured["stats"]["hits"]
                and not enabled and not pending and not overlap and severity in (None, "WARNING")]
        guide = general.condition + general.action if general else BUILTIN[code][2] if code in BUILTIN else GUIDE[base]
        items.append(dict(code=code, name=name, domain=domain, guide=guide, aims=aims, **measured,
                          **(dict(general=True, category=general.category) if general else {}),
                          termCount=len(terms), local=local_code, conflict=overlap and not enabled,
                          advisory=bool(local_code or general) or base in ADVISORY, enabled=enabled, severity=severity,
                          proof=proof, quarantined=quarantine, blockingEvents=len(blocked.get(code, ())),
                          pending=pending, stale=stale, history=past))
        if expand:
            items[-1]["terms"] = terms
    items.sort(key=lambda i: (not i["pending"], i["enabled"], -i["stats"]["hits"]))
    return dict(items=items, reusable=reusable, events=len(episodes), unlinked=len(state["orphanRecords"]), edition=EDITION,
                version=ctl.release["version"], published=len(releases), model=local_model(ctl.tid))


def local_model(tid):
    local = model.status(tid)
    return local["model"] if local["mode"] == "local" else ""


def propose(ctl, body):
    if not ctl.actor.editor:
        raise RequestError(403, "请由项目负责人或治理人员送审")
    code = required_text(body, "code")
    if not (supported(code) or code in BUILTIN) or set(body) - {"code", "proof", "basis", "severity", "adviceId", "trialId"}:
        raise RequestError(400, "只支持预设检查、级别与核对依据")
    if ("adviceId" in body and ("trialId" in body or code not in CHECKS)) or ("trialId" in body and code.partition("@")[0] not in CHECKS):
        raise RequestError(400, "请选择本次试跑或推荐其中一种依据")
    trial = scan(ctl, None if "adviceId" in body else code)
    item = next(i for i in trial["items"] if i["code"] == code)
    if item.get("restricted"):
        raise RequestError(403, quality_drafts.RESTRICTED)
    if item["pending"] or item["proof"] != body.get("proof"):
        raise RequestError(409, "已有待审变更或试跑结果已变化，请刷新")
    if item["conflict"]:
        raise RequestError(409, "全项目规则与原码规则范围重叠，请先核对已启用或待复核的规则")
    if item["local"] and not item["enabled"]:
        quality_drafts.local_code(ctl, code.partition("@")[0], item["local"])
        if not quality_drafts.has_local_inputs(item) or not item["history"] and "trialId" not in body:
            raise RequestError(409, "请先试跑该原码的关联记录")
    if item["quarantined"]:
        raise RequestError(409, "请先独立复核本规则下的隔离工单")
    severity = body.get("severity", "WARNING")
    if severity not in ((item["severity"],) if item["severity"] else ("WARNING", "BLOCKER")):
        raise RequestError(400, "请选择提示或阻断，已有规则保留原级别")
    if severity == "BLOCKER" and item["advisory"] and not item["enabled"]:
        raise RequestError(400, "通用规则、原码规则和本地对照未收录项只能提示")
    proposal = dict(proof=item["proof"], stats=item["stats"], coverage=item["coverage"], overlap=item["overlap"],
                    enabled=not item["enabled"], severity=severity,
                    basis=required_text(body, "basis", 4, 300), edition=EDITION, version=trial["version"])
    if "trialId" in body:
        proposal.update(trialId=body["trialId"], **quality_drafts.checked(ctl, body, item, trial["reusable"]))
    if "adviceId" in body:
        advice = checked_advice(ctl, body, item, trial)
        proposal.update(adviceId=body["adviceId"], model=advice["model"], rationale=advice["rationale"])
    user = ctl.actor
    key = ctl.conn.execute("""INSERT INTO quality_changes
        (tenant_id,rule_code,status,proposal,author,author_name,submitted) VALUES (?,?,'PENDING',?,?,?,?)""",
        (ctl.tid, code, json.dumps(proposal, ensure_ascii=False), user.id, user.name, utc_now().isoformat())).lastrowid
    ctl.audit("QUALITY_PENDING", code, {"id": key, **proposal})
    return {"id": key}


def review(ctl, body, service):
    key = positive_int(body, "id", 2**63-1)
    decision = body.get("decision")
    if decision not in ("APPROVED", "REJECTED", "WITHDRAWN"):
        raise RequestError(400, "请选择通过、退回或撤回")
    reason = required_text(body, "reason", 2, 300)
    row = ctl.conn.execute("SELECT * FROM quality_changes WHERE tenant_id=? AND id=? AND status='PENDING'",
                           (ctl.tid, key)).fetchone()
    if not row:
        raise RequestError(409, "待审规则已变化，请刷新")
    user, code = ctl.actor, row["rule_code"]
    if decision != "WITHDRAWN" and (supported(code) or code in BUILTIN):
        quality_drafts.require_domain(ctl, code)
    if quality_drafts.hidden_rules(ctl, [code]):
        raise RequestError(409, "待审规则已变化，请刷新")
    mine = user.id == row["author"]
    if not (mine if decision == "WITHDRAWN" else user.reviewer and not mine):
        raise RequestError(403, "本人可撤回，审批须由另一名项目审核人完成")
    proposal = json.loads(row["proposal"])
    if decision == "APPROVED":
        item = scan(ctl, code)["items"][0] if supported(code) or code in BUILTIN else None
        if not item or item["stale"] or item["conflict"] or item["proof"] != proposal["proof"]:
            raise RequestError(409, "规则、范围或影响已变化，请退回后重新试跑")
        payload = dict(ruleCode=code, enabled=proposal["enabled"], severity=proposal["severity"])
        if not item["severity"]:
            payload["expectedVersion"] = ctl.release["version"]
        service.save_qc_rule(ctl.tid, payload)
        ctl.conn.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)", (ctl.tid, row["author"]))
        ctl.changed("/qc/review")
    ctl.conn.execute("""UPDATE quality_changes SET status=?,reviewer=?,reviewer_name=?,reviewed=?,reason=?
        WHERE tenant_id=? AND id=?""", (decision, user.id, user.name, utc_now().isoformat(), reason, ctl.tid, key))
    ctl.audit("QUALITY_" + decision, code, {"id": key, "reason": reason, "proof": proposal["proof"]})
    return {"id": key, "status": decision}


def prepare(ctl, body):
    if not ctl.actor.editor:
        raise RequestError(403, "请由项目负责人或治理人员生成建议")
    aim = required_text(body, "aim")
    if aim not in AIMS or set(body) != {"aim"}:
        raise RequestError(400, "请选择预设治理目标")
    items = [i for i in scan(ctl)["items"] if aim in i["aims"]]
    if not items:
        raise RequestError(409, "当前目标没有可建议的提示规则")
    facts = [dict(rule=i["code"], issue=i["name"], **i["stats"]) for i in items]
    for row in facts:
        row["rate"] = row["hits"] / row["records"]
    maximum = {k: max(r[k] for r in facts) for k in REASONS}
    for row in facts:
        row["reasons"] = [k for k in REASONS if row[k] == maximum[k]]
        del row["rate"]
    facts = [row for row in facts if row["reasons"]]
    prompt = ("你是数据治理质控员。按治理目标优先选出一项值得先处理的检查。优先修复会影响后续标准化的上游缺失，"
              "再考虑影响面。只返回一个 JSON 对象，rule 取所选检查的 rule 原值，reason 从该检查的 reasons 数组中选一项。"
              '不确定时返回 {"rule":"HOLD","reason":""}。不输出解释或代码。/no_think')
    context = {"aim": aim, "actor": ctl.actor.id, "proofs": {i["code"]: i["proof"] for i in items},
               "allowed": {r["rule"]: r["reasons"] for r in facts}}
    return model.job(ctl.tid, "quality", prompt, {"goal": aim, "checks": facts}, context, False)


def finish(ctl, task, answer):
    value = answer.get("value", {})
    code, key = value.get("rule"), value.get("reason")
    valid = set(value) == {"rule", "reason"} and key in task["context"]["allowed"].get(code, ())
    reply = {"model": task["model"], "aim": task["context"]["aim"]}
    if valid:
        proofs = task["context"]["proofs"]
        reply.update(code=code, rationale=REASONS[key], proof=proofs[code], comparison=fingerprint(proofs))
    else:
        reply["message"] = answer.get("error") or "模型未给出可核验建议，请按试跑结果人工选择"
    audit = ctl.audit("QUALITY_ASSIST", code if valid else ctl.tid, reply)
    return {**reply, "id": audit["auditId"]}


def current(advice, report):
    proofs = {i["code"]: i["proof"] for i in report["items"] if advice.get("aim") in i["aims"]}
    return (advice.get("model") == report["model"] and advice.get("code") in proofs
            and advice.get("comparison") == fingerprint(proofs))


def checked_advice(ctl, body, item, report):
    key = positive_int(body, "adviceId", 2**63-1)
    row = ctl.conn.execute("""SELECT diff_summary_json FROM audit_chain WHERE tenant_id=? AND target_biz_id=?
        AND audit_id=? AND action_code='QUALITY_ASSIST'""", (ctl.tid, item["code"], key)).fetchone()
    data = json.loads(row[0]) if row else {}
    if (data.get("actorId") != ctl.actor.id or not current(data, report)
            or body.get("severity", "WARNING") != "WARNING"):
        raise RequestError(409, "只能引用本人核验过且仍适用的提示建议")
    return data


def require_project(ctl):
    if not ctl.space:
        raise RequestError(403, "请从已授权项目进入质控建议")


def handle(ctl, route, body, service):
    if route == "POST /qc/review" and "issueId" in body:
        from app.quality_review import review_issue
        return review_issue(ctl, body, service)
    require_project(ctl)
    if route == "POST /qc/builtin":
        code = required_text(body, "code")
        if set(body) != {"code"} or code not in BUILTIN:
            raise RequestError(400, "请选择内置规则")
        return scan(ctl, code)
    if route == "GET /qc/scan":
        # Reuse the reader's authorized projection only. Proposals and reviews always rescan.
        view = ctl.view
        key = ("qc_scan", ctl.space["scope"])
        if key not in view:
            view[key] = scan(ctl)
        report = dict(view[key], model=local_model(ctl.tid))
        row = ctl.conn.execute("""SELECT audit_id,diff_summary_json FROM audit_chain WHERE tenant_id=?
            AND action_code='QUALITY_ASSIST' AND json_extract(diff_summary_json,'$.actorId')=?
            ORDER BY audit_id DESC LIMIT 1""", (ctl.tid, ctl.actor.id)).fetchone()
        if row:
            advice = json.loads(row[1])
            if current(advice, report):
                report["recent"] = {"id": row[0], **{k: advice[k] for k in ("model","code","proof","rationale")}}
        return report
    if route == "POST /qc/trial":
        return quality_drafts.trial(ctl, body, scan, show_restricted=True)
    if route == "POST /qc/terms":
        code = required_text(body, "code")
        if not (supported(code) or code in BUILTIN) or set(body) != {"code", "proof"}:
            raise RequestError(400, "请选择试跑过的检查")
        item = scan(ctl, code, expand=True)["items"][0]
        if item["proof"] != body["proof"]:
            raise RequestError(409, "命中范围已变化，请刷新后重新试跑")
        return item["terms"]
    if route == "POST /qc/propose":
        return propose(ctl, body)
    return review(ctl, body, service)
