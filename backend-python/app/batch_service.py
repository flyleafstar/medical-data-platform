"""Batch lifecycle. Metadata and work progress never replace source records or publication review."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import uuid

from app.batch_index import Index, KINDS, fingerprint
from app.crypto_utils import now_str
from app.dataset_service import save_selected_dataset
from app.governance import RequestError, positive_int, required_text
from app.oncology_schema import COHORTS, STUDIES


def conflict(text="批次已更新，请刷新后再操作"):
    raise RequestError(409, text)


def option(body, key, allowed, default=""):
    value = body.get(key, default)
    if not isinstance(value, str) or value not in allowed:
        raise ValueError("无效的批次选项 " + key)
    return value


def page_of(items, body, focus=None):
    size = positive_int(body, "size", 100) if "size" in body else 30
    pages = max(1, (len(items)+size-1)//size)
    page = positive_int(body, "page", max(100000,pages)) if "page" in body else 1
    if focus is not None and focus in items:
        page = items.index(focus) // size + 1
    page = min(page, pages)
    return {"page": page, "size": size, "total": len(items), "rows": items[(page-1)*size:page*size]}


def governance_id(source, cohort):
    return "G_" + fingerprint([source, cohort])[:20]


class Catalog:
    def __init__(self, ctl, index):
        self.ctl, self.index = ctl, index
        self.stored = {r["item_id"]: r for r in index.rows(
            "SELECT * FROM work_batches WHERE tenant_id=? ORDER BY created_at DESC,rowid DESC")}
        self.items, self.refs, self.units, self.defs = {}, {}, {}, {}
        self.eligible, self.checksums = {}, {}
        self.logs = defaultdict(list)
        self.jobs = defaultdict(list)
        for task in index.rows("""SELECT t.batch_id, t.project_id, t.task_id, p.title, t.assignee_name
                FROM project_tasks t JOIN research_projects p
                  ON p.tenant_id=t.tenant_id AND p.project_id=t.project_id
                WHERE t.tenant_id=? AND t.kind='govern' AND t.state<>'CANCELLED' ORDER BY t.rowid DESC"""):
            self.jobs[task[0]].append({"projectId": task[1], "taskId": task[2],
                                       "project": task[3], "assignee": task[4]})
        self.study = ctl.oncology["study"] if ctl.oncology else ""
        self.primary = STUDIES[self.study]["cohort"] if self.study else ""
        for r in index.rows("""SELECT target_biz_id,action_code,operator_name,created_at,diff_summary_json
                    FROM audit_chain WHERE tenant_id=? AND action_code GLOB 'BATCH_*' ORDER BY audit_id DESC"""):
            if len(self.logs[r[0]]) < 10:
                detail = json.loads(r[4])
                self.logs[r[0]].append({"action": r[1], "operator": r[2], "date": r[3], "detail": detail.get("detail", "")})
        # Derive defaults from actual records. Never insert synthetic imports or approvals on a read.
        linked = dict(index.rows("""SELECT h.batch_id,count(*) FROM intake_holds h
            JOIN intake_decisions d ON h.tenant_id=d.tenant_id AND h.decision=d.id
            WHERE h.tenant_id=? AND d.status='LINKED' GROUP BY h.batch_id"""))
        for key, r in index.imports.items():
            raw = {"files": r["file_count"], "records": r["parsed_record_cnt"], **index.metrics[key]}
            raw["records"] += linked.get(key,0)
            self.add(key, "ingest", r["package_name"], [], [key], r["created_by"], r["created_at"],
                     extra=raw, label=r["source_dept"] + " · " + r["source_type"], origin=r["parse_status"])
            cohorts = [self.primary] + sorted(set(index.cohorts) - {self.primary})
            for cohort in cohorts:
                suffix = (" · " + COHORTS[cohort]) if cohort else ""
                gid = governance_id(key, cohort)
                self.add(gid, "govern", r["package_name"] + suffix, [key], [key], r["created_by"],
                               r["created_at"], cohort=cohort, automatic=True)
        for key, r in self.stored.items():
            if r["step"] != "govern" or key in self.items:
                continue
            spec = json.loads(r["definition"])
            if spec.get("custom"):
                self.add(key, "govern", r["name"], spec["parents"], spec["parents"], r["owner"], r["created_at"],
                         cohort=spec["cohort"])
        for row in index.rows("""SELECT dataset_id, name, version_tag, created_by, created_at,
                episode_ids_json, stats_json,filter_criteria_json,sm3_fingerprint FROM research_datasets
                WHERE tenant_id=? ORDER BY created_at DESC,rowid DESC"""):
            refs = set(json.loads(row["episode_ids_json"]))
            key = row["dataset_id"]
            cohort = json.loads(row["filter_criteria_json"]).get("cohort", "") if self.study else ""
            stats = json.loads(row["stats_json"])
            sources = sorted({s for ref in refs for s in index.sources[ref] if s in index.imports})
            spec = json.loads(self.stored[key]["definition"]) if key in self.stored else {}
            parents = [p for p in spec.get("parents", []) if p in self.items] or [g["id"] for g in self.items.values() if g["step"] == "govern"
                                               and g["automatic"] and g["sources"][0] in sources and g["cohort"] == cohort]
            self.add(key, "dataset", row["name"], parents, sources, row["created_by"], row["created_at"],
                     cohort=cohort, refs=refs, label=row["name"], version=row["version_tag"],
                     frozenContent=bool(stats.get("snapshot")), digest=row["sm3_fingerprint"], extra={k: stats[k] for k in
                        ("trainEpisodes", "valEpisodes", "testEpisodes", "patientCount") if k in stats})

    def add(self, key, step, name, parents, sources, owner, created, *, kind="", cohort="", automatic=False,
            refs=None, extra=None, **attrs):
        x = self.index
        stored = self.stored.get(key)
        spec = json.loads(stored["definition"]) if stored else {}
        if refs is None:
            refs, units = x.scope(sources, cohort)
        else:
            units = []
        counts = Counter(extra or {})
        if step in ("ingest", "govern"):
            counts["orphans"] = sum(len(x.orphans[s]) for s in sources)
        if step == "govern":
            for s in sources:
                counts.update({k: v for k, v in x.metrics[s].items() if k not in KINDS and not cohort})
            counts.update(x.units[u]["kind"] for u in units)
            if cohort:
                counts["aliases"] = len(refs)
        counts["cases"] = len(refs)
        counts["passed"] = len(refs & x.valid)
        counts["blocked"] = len(refs - x.valid)
        counts["flagged"] = len(refs & x.flagged)
        counts["units"] = len(units)
        if step == "govern":
            self.eligible[key] = refs & x.valid
            counts["eligible"] = len(self.eligible[key])
        archived = bool(stored and stored["archived"])
        paused = step != "dataset" and any(p not in self.items or self.items[p]["inactive"] for p in parents)
        scope = fingerprint([sorted(refs), sorted(units), sorted(refs & x.valid), sorted(refs & x.flagged),
                             sorted(k for s in sources for k in x.orphans[s]),
                             {k: v for k, v in counts.items() if k != "eligible"}])
        self.checksums[key] = scope
        signature = scope
        check = spec.get("check")
        stale = bool(step == "govern" and check and scope != check["signature"])
        if step == "dataset":
            status = "FROZEN" if not counts["blocked"] else "BLOCKED"
        elif step == "ingest":
            status = "INGESTED" if attrs.get("origin") in ("STAGED", "PARSED", "SUCCESS", "MAPPED") else "REVIEW"
        else:
            status = "BLOCKED" if counts["blocked"] or counts["orphans"] else "REVIEW" if counts["flagged"] else "READY"
        item = {
            "id": key, "step": step, "parents": parents, "sources": sources, "kind": kind, "cohort": cohort,
            "cohortName": COHORTS.get(cohort, ""), "created": stored["created_at"] if stored else created,
            "automatic": automatic,
            "revision": stored["revision"] if stored else 0, "updated": stored["updated_at"] if stored else created,
            "name": stored["name"] if stored else name, "owner": stored["owner"] if stored else owner,
            "note": stored["note"] if stored else "", "counts": dict(counts), "children": [],
            "archived": archived, "inactive": paused or archived, "stale": stale,
            "status": "ARCHIVED" if archived else "PAUSED" if paused else "STALE" if stale else status,
            "signature": signature, "history": self.logs[key], "check": check, **attrs,
        }
        if self.jobs.get(key):
            item["projectJobs"] = self.jobs[key]
        self.items[key] = item
        self.refs[key], self.units[key], self.defs[key] = refs, units, spec
        for p in parents:
            if p in self.items:
                self.items[p]["children"].append(key)
        return item

    def find(self, key, steps, *, active=True):
        if not isinstance(key, str) or key not in self.items or self.items[key]["step"] not in steps:
            raise RequestError(404, "当前科研库没有对应的批次或数据集")
        row = self.items[key]
        if active and (row["inactive"] or row["stale"]):
            conflict("本批次或上游已归档或范围已变化，请恢复、重新核验或重新建批")
        return row

    def save(self, item, spec, action, detail=""):
        key = item["id"]
        updated = now_str()
        self.ctl.conn.execute("""INSERT INTO work_batches VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(tenant_id,item_id) DO UPDATE SET name=excluded.name, owner=excluded.owner,
            note=excluded.note, archived=excluded.archived, revision=excluded.revision,
            definition=excluded.definition, updated_at=excluded.updated_at""",
            (self.ctl.tid, key, item["step"], item["name"], item["owner"], item["note"], int(item["archived"]),
             item["revision"]+1, json.dumps(spec, ensure_ascii=False), item["created"], updated))
        self.ctl.audit("BATCH_" + action, key, {"step": item["step"], "revision": item["revision"]+1,
                       "detail": detail, "parents": item["parents"], "scope": item["signature"],
                       "name": item["name"], "owner": item["owner"], "note": item["note"]})
        return {"id": key, "step": item["step"]}

    def check(self, row):
        counts = row["counts"]
        if row["step"] != "govern" or row["inactive"]:
            conflict("仅可核验活动中的治理批次")
        return {"date": now_str(), "operator": self.ctl.actor.name, "signature": self.checksums[row["id"]],
                "version": self.ctl.release["version"], "counts": counts}

    def change(self, body):
        action = option(body, "action", ("edit", "archive", "restore", "check"))
        row = self.find(body.get("id"), {"ingest", "govern", "dataset"}, active=False)
        self.guard(row, body)
        spec = self.defs[row["id"]]
        if action == "edit":
            self.metadata(row, body)
            detail = row["name"] + " · " + row["owner"]
        elif action == "check":
            from app.batch_evidence import record
            spec["check"] = self.check(row)
            record(self, row, "批次核验")
            c = row["counts"]
            detail = f'通过 {c["passed"]}，阻断 {c["blocked"]}，待融合 {c["orphans"]}'
        else:
            if row["archived"] == (action == "archive"):
                conflict()
            row["archived"] = action == "archive"
            detail = "保留来源和历史版本" if row["archived"] else "恢复目录项"
        result = self.save(row, spec, action.upper(), detail)
        if self.ctl.space and action in ("archive","restore"):
            from app.version_release import recheck
            recheck(self.ctl)
        return result

    def guard(self, row, body):
        if (type(body.get("revision")) is not int or row["revision"] != body["revision"]
                or row["signature"] != body.get("signature")):
            conflict()

    def metadata(self, row, body):
        name = required_text(body, "name", 1, 120)
        if name != row["name"] and any(other["step"] == row["step"] and other["kind"] == row["kind"]
                and other["id"] != row["id"] and other["name"].casefold() == name.casefold()
                and (row["step"] != "dataset" or row.get("version") == other.get("version"))
                for other in self.items.values()):
            conflict("存在同名批次或相同版本，请使用其他名称")
        row["name"] = name
        row["owner"] = required_text(body, "owner", 0, 60) if "owner" in body else self.ctl.actor.name
        row["note"] = required_text(body, "note", 0, 500) if "note" in body else ""

    def create(self, body, *, preview=False):
        step = option(body, "step", ("govern", "dataset"))
        parents = body.get("parents")
        if not isinstance(parents, list) or not 1 <= len(parents) <= (100 if step == "govern" else 1):
            raise ValueError("请选择有效的上游批次")
        steps = {"govern": {"ingest"}, "dataset": {"govern"}}[step]
        selected = []
        for source in parents:
            if not isinstance(source, dict):
                raise ValueError("缺少上游批次版本")
            row = self.find(source.get("id"), steps)
            self.guard(row, source)
            selected.append(row["id"])
        if len(set(selected)) != len(selected):
            raise ValueError("请勿重复选择来源")
        parent = self.items[selected[0]]
        if (type(body.get("version")) is not int or self.ctl.release["version"] != body["version"]):
            conflict("科研库已更新，请刷新后核对批次范围")
        key = "WB_" + uuid.uuid4().hex
        spec = {"custom": True, "parents": selected}
        if step == "govern":
            if any(self.items[s]["origin"] == "PENDING_MAPPING" for s in selected):
                conflict("存在尚未完成映射的来源")
            cohort = option(body, "cohort", self.index.cohorts, self.primary) if self.study else ""
            spec["cohort"] = cohort
            item = self.add(key, step, "", selected, selected, self.ctl.actor.name, now_str(), cohort=cohort)
            if not item["counts"]["cases"] and not item["counts"]["orphans"]:
                raise ValueError("所选来源暂无可治理的数据")
            spec["check"] = self.check(item)
        else:
            if parent.get("projectJobs"):
                conflict("该批次已进入项目，请从项目管理完成任务复核和冻结")
            item = self.freeze(parent, body)
        if preview:
            return item
        self.metadata(item, body)
        return self.save(item, spec, "CREATE", item["name"])

    def freeze(self, parent, body, *, selection=None, project_id=""):
        ctl, x = self.ctl, self.index
        name, tag = required_text(body, "name", 1, 80), required_text(body, "versionTag", 1, 32)
        key = parent["id"]
        refs = self.eligible[key]
        if selection is not None:
            if not selection <= refs:
                conflict("项目成员已移出质控通过范围")
            refs = selection
        if not refs:
            raise ValueError("批次范围内没有质控通过的记录")
        filters = {"fromBatch": key, "batchStep": parent["step"], "kind": parent["kind"]}
        if project_id:
            filters["projectId"] = project_id
        fixed, members = None, []
        if self.study:
            filters["cohort"] = parent["cohort"]
            fixed = {}
            for ref in sorted(refs):
                row = x.cases[ref]
                fixed[ref] = row["partition"]
                members.append({"episodeId": ref, "personId": ref, "sourceLabels": row["labels"],
                                "series": x.series.get(ref, 0)})
        else:
            members = [x.cases[r] for r in sorted(refs)]
        result = save_selected_dataset(ctl.db, ctl.conn, ctl.tid, name, tag, "按批次冻结的质控通过队列",
                                       filters, ctl.actor.name, members, fixed_splits=fixed)
        ctl.changed("/batches/dataset")
        return self.add(result["datasetId"], "dataset", name, [key], parent["sources"], ctl.actor.name, now_str(),
                        refs=refs, version=tag, cohort=parent["cohort"])

    def visible(self, row, refs):
        """仅裁剪临床项目的读取结果，保留目录中的治理成员、签名和原始批次账。"""
        if not self.ctl.space or self.ctl.oncology:
            return None
        from app.project_access import clinical_view
        from app.quality_checks import DETAILS, IDENTIFIER
        x = self.index
        view = clinical_view(self.ctl, x.state)
        batches = {b for b in row["sources"] if b in self.items and not self.items[b]["inactive"]}
        sources, issues = {}, []
        people, images = set(), set()
        by_ref = defaultdict(list)
        for issue in view["qcIssues"]:
            if issue.get("termKey"):
                by_ref[issue["episodeId"]].append(issue)
        for ep in view["episodes"]:
            ref = ep["episodeId"]
            if ref not in refs:
                continue
            # 同一次就诊的其他批次可能仅有窗外检验，不能沿用整次就诊的来源集合。
            own = ep["_hasVisit"] and ep["batchId"] in batches
            seen = {ep["batchId"]} if own else set()
            records = {("HIS",ref)} if own else set()
            for domain,group in (*DETAILS.items(), ("PATH","sourceImages")):
                for item in ep[group]:
                    key = item[IDENTIFIER[domain]]
                    batch = x.slide_sources.get(key) if domain=="PATH" else item["batchId"]
                    if batch in batches:
                        seen.add(batch)
                        if ref in by_ref:
                            records.add((domain,key))
                        if domain=="PACS":
                            images.add("DEID_"+key)
            if not seen:
                continue
            sources[ref] = seen
            if ep["personId"] and not ep["_independent"] and not ep.get("identityPending"):
                people.add(ep["personId"])
            issues.extend(i for i in by_ref.get(ref, ()) if (i["modalitiesInvolved"],i["recordKey"]) in records)
        return dict(sources=sources, issues=issues, persons=sorted(people),
                    dicom=[d["recordId"] for d in view["dicomDeidRecords"] if d["recordId"] in images],
                    orphans=[o["recordId"] for o in view["orphanRecords"] if o["batchId"] in batches])

    def detail(self, body):
        row = self.find(body.get("id"), {"ingest", "govern", "dataset"}, active=False)
        key, x = row["id"], self.index
        scope = option(body, "filter", ("", "blocked", "flagged", "passed"))
        refs = self.refs[key]
        sources = x.sources
        if visible := self.visible(row,refs):
            sources = visible["sources"]
            refs = set(sources)
        # 可见就诊仍按整次治理结论筛选，隐藏部分明细不能消除已有阻断或提示。
        if scope == "blocked":
            refs = refs - x.valid
        elif scope == "flagged":
            refs = refs & x.flagged
        elif scope == "passed":
            refs = refs & x.valid
        query = required_text(body, "query", 0, 120).casefold() if "query" in body else ""
        page = page_of(sorted(r for r in refs if query in r.casefold()), body)
        page["rows"] = [{"ref": r, "pass": r in x.valid, "flagged": r in x.flagged,
                         "sources": sorted(sources[r])} for r in page["rows"]]
        return page


def route(ctl, route, body):
    if ctl.actor.role == "VIEWER":
        raise RequestError(403, "查询者只能查看已发布的科研数据集")
    readonly = {"GET /batches", "POST /batches/detail", "POST /batches/scope", "POST /batches/evidence"}
    if route not in readonly and not ctl.actor.editor:
        raise RequestError(403, "需要科研编辑权限")
    if route in ("POST /batches/evidence", "POST /batches/execute"):
        from app.batch_evidence import handle
        return handle(ctl, body, route.endswith("/execute"))
    idx = Index(ctl)
    catalog = Catalog(ctl, idx)
    if route == "GET /batches":
        return {"items": list(catalog.items.values()), "version": ctl.release["version"],
                "cohorts": {k: COHORTS[k] for k in idx.cohorts}, "defaultCohort": catalog.primary}
    if route == "POST /batches/scope" and not ctl.oncology:
        key = body.get("id")
        project = None
        if body.get("projectId"):
            project = ctl.conn.execute("""SELECT reference_id,governance_id FROM research_projects
                WHERE tenant_id=? AND project_id=?""",
                (ctl.tid, required_text(body, "projectId"))).fetchone()
            if not project or not project["governance_id"] or (key and key != project["governance_id"]):
                raise RequestError(404, "项目未关联治理批次或批次不在当前范围中")
            key = project["governance_id"]
        row = catalog.find(key, {"govern"})
        refs = catalog.refs[row["id"]]
        if project and project["reference_id"]:
            refs = refs & catalog.refs.get(project["reference_id"], set())
        visible = catalog.visible(row,refs)
        issues = visible["issues"] if visible else idx.state["qcIssues"]
        if "termKey" in body:
            term = required_text(body, "termKey")
            issue = next((i for i in issues if i.get("termKey") == term
                          and i["episodeId"] in refs and ("ruleCode" not in body or i["ruleCode"] == body["ruleCode"])), None)
            if not issue:
                raise RequestError(404, "当前批次未找到对应的质控工单，请返回核对")
            return {"id": key, "termKey": term, "ruleCode": issue["ruleCode"]}
        if visible:
            sources = {b for group in visible["sources"].values() for b in group}
            return dict(id=key,name=row["name"],refs=sorted(visible["sources"]),persons=visible["persons"],
                        dicom=visible["dicom"],orphans=visible["orphans"],sources=[b for b in row["sources"] if b in sources])
        images = {s["imageOccurrenceId"] for ref in refs for s in idx.cases[ref]["pacsSeriesList"]}
        return {"id": row["id"], "name": row["name"], "refs": sorted(refs),
                "persons": sorted({idx.cases[r]["personId"] for r in refs}),
                "dicom": ["DEID_" + i for i, s in idx.rows(
                    "SELECT pacs_id,batch_id FROM raw_pacs_series WHERE tenant_id=?")
                    if s in row["sources"] and (not body.get("projectId") or i in images)],
                "orphans": [o for s in row["sources"] for o in idx.orphans[s]], "sources": row["sources"]}
    methods = {"POST /batches/detail": catalog.detail, "POST /batches/change": catalog.change,
               "POST /batches/create": catalog.create}
    if route not in methods:
        raise RequestError(404, "批次操作不存在")
    return methods[route](body)
