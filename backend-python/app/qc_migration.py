"""仅在升级时追溯旧版的阻断依据。保留工单键，不迁移推测的归属或临床内容。"""
from collections import defaultdict
from functools import lru_cache

from app import quality_checks as qc
from app.identity import assignments, episode_id, link_guard
from app.intake_gate import is_missing
from app.visit_window import bounds, policy_for, position


def preserve_blockers(conn):
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='qc_prior_holds'").fetchone():
        return
    conn.execute("""CREATE TABLE qc_prior_holds (
        tenant_id TEXT NOT NULL, episode_id TEXT NOT NULL, issue_id TEXT NOT NULL, rule_code TEXT NOT NULL,
        severity TEXT NOT NULL, record_key TEXT NOT NULL, detached INTEGER NOT NULL,
        PRIMARY KEY(tenant_id,episode_id,issue_id))""")
    for tid, in conn.execute("SELECT DISTINCT tenant_id FROM raw_visits"):
        conn.executemany("INSERT OR IGNORE INTO qc_prior_holds VALUES (?,?,?,?,?,?,?)", prior_issues(conn, tid))


def prior_issues(conn, tid):
    from app.fusion_service import lab_record, _same_visit, _manual_guard
    from app.lab_revisions import history, project
    from app.standards import approved

    def rows(sql):
        return conn.execute(sql, (tid,))

    # 原单位规则按旧口径留待复核，新版逐行回执、增量记录不再套用旧阈值。
    legacy = {tuple(row) for row in rows("""
        SELECT l.lab_id,r.rule_code FROM raw_labs l
        JOIN qc_rules r ON r.tenant_id=l.tenant_id
        WHERE l.tenant_id=? AND r.enabled=1 AND r.severity IN ('BLOCKER','CRITICAL') AND l.val IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM intake_lab_rows s WHERE s.tenant_id=l.tenant_id AND s.lab_id=l.lab_id)
        AND NOT EXISTS (SELECT 1 FROM feed_runs f WHERE f.tenant_id=l.tenant_id AND f.run_id=l.batch_id
                        AND json_extract(f.summary,'$.mode') IS NOT NULL)
        AND ((r.rule_code='DQD-PLAUS-029' AND l.local_code='JY_HBA1C' AND trim(l.unit)<>'%'
          AND l.val NOT BETWEEN 2.5 AND 25)
         OR (r.rule_code='LAB-UNIT' AND r.rule_name='数值型检验缺少单位' AND trim(l.unit) IN ('','-')))""")}

    rules = defaultdict(list)
    for r in rows("SELECT * FROM qc_rules WHERE tenant_id=? AND enabled=1"):
        code = r["rule_code"]
        if code in qc.BUILTIN or r["engine_expr_type"] == "LOCAL" and qc.supported(code):
            rules[qc.definition(code)[0]].append(r)
    saved = dict(rows("SELECT issue_id,status FROM qc_issue_resolutions WHERE tenant_id=?"))
    links = {(r["modality"], r["record_id"]): r for r in rows("SELECT * FROM fusion_links WHERE tenant_id=?")}
    visits = {r["syxh"]: r for r in rows("SELECT * FROM raw_visits WHERE tenant_id=?")}
    groups, unresolved = assignments(conn, tid, list(visits.values()))
    permitted = link_guard(tid, groups)
    current = _manual_guard(tid, groups, unresolved)
    ids = {episode_id(tid, key): v for key, v in visits.items()}
    owners, windows = defaultdict(set), defaultdict(list)
    ordinary = not rows("SELECT 1 FROM project_spaces WHERE tenant_id=?").fetchone()
    if ordinary:
        policies = list(rows("SELECT * FROM fusion_policies WHERE tenant_id=? ORDER BY policy_id"))
        for person, group in groups.items():
            for v in group:
                card = v["id_card"]
                owners[card].add(person)
                if v["admit_date"] and v["channel"] not in ("ASSET","MIMIC_IV") and not is_missing(card):
                    windows[card].append((v, policy_for(v["dept_name"], policies)))

    @lru_cache(maxsize=4096)
    def former_visit(domain, card, day):
        if len(owners[card]) != 1 or not day:
            return
        match = None
        for v, policy in windows[card]:
            window = bounds(v, policy, domain)
            if domain == "LIS" and not window[1] and day >= window[0]:
                return
            if position(day, window):
                if match:
                    return
                match = v
        return match

    mappings, corrections = approved(conn, tid), history(conn, tid)
    for domain, table, pk, date in (("LIS","raw_labs","lab_id","exam_date"),
                                    ("PACS","raw_pacs_series","pacs_id","study_date"),
                                    ("EMR","raw_emr_docs","doc_id","doc_date")):
        if not rules[domain]:
            continue
        for r in rows(f"SELECT * FROM {table} WHERE tenant_id=?"):
            key, tag = r[pk], r["syxh"]
            visit = visits.get(tag)
            attached = False
            link = links.get((domain, key))
            if link:
                target = link["episode_id"]
                if link["action"] != "LINK" or not permitted(r, target):
                    continue
                attached = current(r, target)
                visit = ids[target]
            elif not tag:
                visit = former_visit(domain, r["pat_id_card"], r[date])
            elif visit:
                attached = _same_visit(r, visit)
            if not visit or attached and (domain != "LIS" or not legacy):
                continue
            ep = episode_id(tid, visit["syxh"])
            if domain == "LIS":
                record = lab_record(project(r, corrections), 0, "", mappings, {})
            elif domain == "PACS":
                mapping = mappings.get(("PACS_PROTOCOL", r["batch_id"], r["modality"], r["raw_series_desc"], ""), {})
                record = dict(lateralityStd=r["laterality"], modalityCode=r["modality"],
                              stdProtocolCode=mapping.get("stdCode") or r["std_protocol_code"])
            else:
                record = dict(deidCleanText=r["raw_text"])
            for rule in rules[domain]:
                code, grade = rule["rule_code"], rule["severity"]
                prior_unit = domain == "LIS" and (key, code) in legacy
                if attached and not prior_unit:
                    continue
                issue = {"CROSS-LATERALITY-001": f"QC_{visit['syxh']}_LATERALITY",
                         "DQD-PLAUS-029": f"QC_{key}_EXTREME",
                         "LOINC-UNIT-008": f"QC_{key}_UNIT"}.get(code, f"QC_{ep}_{code}")
                status = saved.get(issue, "OPEN")
                if status != "QUARANTINED":
                    if status != "OPEN" or grade not in ("BLOCKER","CRITICAL") or code in qc.GENERAL:
                        continue
                    group, _ = qc.classify(code, record, {"side":visit["diag_laterality"]})
                    if group != "hits" and not prior_unit:
                        continue
                # 旧工单可追溯到内部键。项目已脱离的记录不再作为可见的检验或影像。
                record_key = visit["syxh"] if code == "CROSS-LATERALITY-001" else key
                yield tid, ep, issue, code, grade, record_key if attached or ordinary else ep, int(not attached)
