"""Read models for a single project. Count distinct events/patients separately from source records."""
from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from functools import cached_property

from app.batch_index import Index, fingerprint
from app.batch_service import Catalog, governance_id
from app.governance import RequestError, required_text, utc_now


def study_scope(ctl, body):
    """A study has a single immutable source. Read its cohort and optional frozen
    membership without loading the entire source catalog on every page."""
    if ctl.actor.role == "VIEWER":
        raise RequestError(403, "查询账号不能查看项目工作范围")
    pid = required_text(body, "projectId")
    row = ctl.conn.execute("""SELECT p.title,p.governance_id,p.reference_id,
            b.definition,b.archived,d.episode_ids_json FROM research_projects p
        LEFT JOIN work_batches b ON p.tenant_id=b.tenant_id AND p.governance_id=b.item_id
        LEFT JOIN research_datasets d ON p.tenant_id=d.tenant_id AND p.reference_id=d.dataset_id
        WHERE p.tenant_id=? AND p.project_id=?""", (ctl.tid, pid)).fetchone()
    if not row:
        raise RequestError(404, "当前科研库未找到该项目")
    source = ctl.oncology["batch_id"]
    definition = json.loads(row["definition"] or "{}")
    cohort = definition.get("cohort") if definition.get("custom") else next((
        k for k, in ctl.conn.execute("SELECT DISTINCT cohort FROM oncology_members WHERE tenant_id=?", (ctl.tid,))
        if governance_id(source, k) == row["governance_id"]), None)
    if not cohort or row["archived"] or (row["reference_id"] and not row["episode_ids_json"]) or ctl.conn.execute(
            "SELECT 1 FROM work_batches WHERE tenant_id=? AND item_id=? AND archived=1", (ctl.tid, source)).fetchone():
        raise RequestError(409, "项目未关联有效范围，请返回项目核对批次")
    return row["title"], cohort, row["episode_ids_json"]


def activity(row):
    return {**json.loads(row["diff_summary_json"]), "action": row["action_code"][8:],
            "by": row["operator_name"], "date": row["created_at"]}


class ProjectIndex:
    def __init__(self, ctl, *, state=None):
        self.ctl = ctl
        self.x = Index(ctl, state=state)
        self.catalog = Catalog(ctl, self.x)
        self.items = self.catalog.items
        self.review_hashes = ctl.view.setdefault("review_hashes", {})
        self.projects = {r["project_id"]: dict(r) for r in self.x.rows(
            "SELECT * FROM research_projects WHERE tenant_id=? ORDER BY updated_at DESC,rowid DESC")}
        self.tasks = defaultdict(list)
        for r in self.x.rows("SELECT * FROM project_tasks WHERE tenant_id=? AND kind='govern' ORDER BY rowid DESC"):
            self.tasks[r["project_id"]].append(dict(r))
        self.versions = {}
        self.by_project = defaultdict(list)
        for v in self.x.rows("SELECT * FROM project_versions WHERE tenant_id=? ORDER BY rowid DESC"):
            self.versions[v["dataset_id"]] = v
            self.by_project[v["project_id"]].append(v["dataset_id"])
        self.exports = defaultdict(list)
        current = ctl.current_export_ids()
        for x in self.x.rows("""SELECT id,dataset_id,version,format,status,created_at,expires_at,
                download_count,max_downloads,first_reviewer,second_reviewer
                FROM controlled_exports WHERE tenant_id=? ORDER BY created_at DESC"""):
            status = x["status"]
            if status in ("PENDING_FIRST", "PENDING_SECOND", "APPROVED") and x["expires_at"] <= utc_now().isoformat():
                status = "EXPIRED"
            self.exports[x["dataset_id"]].append({
                "legacyFormat": x["id"] not in current,
                "id": x["id"], "version": x["version"], "format": x["format"], "state": status,
                "approvals": int(bool(x["first_reviewer"])) + int(bool(x["second_reviewer"])),
                "downloads": x["download_count"], "limit": x["max_downloads"], "created": x["created_at"],
            })

    def reviewed_data(self, members):
        """Bind review to actual released values, including links that change at equal counts."""
        if self.ctl.oncology:
            return self.ctl.oncology["evidence_hash"]
        from app.dataset_service import published_episode
        # Share only per-episode hashes on an unchanged read view. Writes always recompute.
        for key in members:
            if key not in self.review_hashes:
                episode = self.x.cases[key]
                self.review_hashes[key] = fingerprint([
                    published_episode(episode),
                    [s["slideId"] for s in episode["sourceImages"]],
                    [(n["noteChunkId"], n["ocrRevision"]) for n in episode["emrNotes"]],
                ])
        return [self.review_hashes[key] for key in sorted(members)]

    @cached_property
    def messages(self):
        by_project = defaultdict(list)
        for r in self.x.rows("""SELECT action_code,operator_name,target_biz_id,created_at,diff_summary_json
              FROM audit_chain WHERE tenant_id=? AND action_code GLOB 'PROJECT_*' ORDER BY audit_id DESC"""):
            entries = by_project[r["target_biz_id"]]
            if len(entries) < 12:
                entries.append(activity(r))
        return by_project

    def board(self):
        projects = [Plan(self, p).view() for p in self.projects.values()]
        owners = {p["id"]: p for p in projects}
        assets = []
        for key, row in self.items.items():
            version = self.versions.get(key)
            extra = {}
            if version:
                parent = owners[version["project_id"]]
                extra = dict(projectId=parent["id"], frozenAt=version["version"],
                             reviewValid=version["evidence"] == parent["proof"])
            assets.append({**row, **extra, "deliveries": self.exports[key]})
        return {"projects": projects, "assets": assets, "today": dt.date.today().isoformat(),
                "releaseDetails": self.ctl.summary(computed_state=self.x.state),
                "version": self.ctl.release["version"], "release": self.ctl.release["status"],
                "cohorts": self.catalog.primary and {
                    k: v["cohortName"] for v in self.items.values() if (k := v["cohort"]) and v["step"] == "govern"
                } or {}, "defaultCohort": self.catalog.primary,
                "inventory": self.x.coverage()}


class Plan:
    """Rebuild the acceptance scope from the actual state on every read and write."""

    def __init__(self, index, project):
        self.idx, self.p = index, project
        x, c = index.x, index.catalog
        self.id = project["project_id"]
        gid = project["governance_id"]
        ref = project["reference_id"]
        self.gov = c.items.get(gid)
        self.datasets = index.by_project[self.id]
        self.errors = []
        self.valid = set()
        self.total = set(c.refs.get(gid, ()))
        if project["mode"] != "quality":
            self.errors.append("旧项目包含已停用的交付要求。请调整数据范围或从已有科研集重新立项")
        if gid:
            if not self.gov or self.gov["inactive"] or self.gov["stale"]:
                self.errors.append("治理范围已暂停或变化，请恢复上游或重新核验")
            if ref:
                ds = c.items.get(ref)
                if not ds or not c.refs[ref] <= self.total:
                    self.errors.append("参考版本含有当前范围以外的成员")
                self.total &= c.refs.get(ref, set())
            self.valid = self.total & x.valid
            if not self.valid:
                self.errors.append("当前范围没有质控通过的成员")
            if self.gov and self.gov["counts"]["orphans"]:
                self.errors.append("治理范围仍有待关联资料")
        recheck = False
        if self.gov and index.ctl.space:
            from app.intake_review import link_failures
            recheck = any(r["batch_id"] in self.gov["sources"] for r,_,_ in link_failures(index.ctl.conn,index.ctl.tid).values())
            if recheck:
                self.errors.append("检验关联依据已变化，请在异常数据复核中重新核验或确认排除")
            pending = x.rows("SELECT DISTINCT batch_id FROM asset_decisions WHERE tenant_id=? AND status='PENDING'")
            if any(r[0] in self.gov["sources"] for r in pending):
                self.errors.append("所选批次还有独立资料的就诊归属待复核")
        if self.gov and index.ctl.space and any(t["state"] not in ("APPROVED", "CANCELLED") for t in index.tasks[self.id]):
            pending = [json.loads(r[0])["batchId"] for r in x.rows(
                "SELECT proposal FROM standard_changes WHERE tenant_id=? AND status='PENDING'")]
            if any(b in self.gov["sources"] for b in pending):
                self.errors.append("本批次还有标准映射待复核，请先核对")
            if x.rows("SELECT 1 FROM quality_changes WHERE tenant_id=? AND status='PENDING'").fetchone():
                self.errors.append("本项目还有质控规则待复核，请先核对")
            waiting = x.rows("""SELECT DISTINCT h.batch_id FROM intake_holds h LEFT JOIN intake_decisions d
                ON h.tenant_id=d.tenant_id AND h.decision=d.id
                WHERE h.tenant_id=? AND (h.decision IS NULL OR d.status='PENDING')""")
            if not recheck and any(row[0] in self.gov["sources"] for row in waiting):
                self.errors.append("所选批次还有接入异常待复核，请先确认关联或排除")
        self.target = set(self.valid)
        self.scope = fingerprint([gid, c.checksums.get(gid), ref, sorted(self.target), project["mode"],
                                  index.reviewed_data(self.target)])
        self.jobs = []
        self.by_task = {}
        self.checked = False
        for task in index.tasks[self.id]:
            view = self.describe_task(task)
            self.jobs.append(view)
            self.by_task[task["task_id"]] = view
        self.active = [t for t in self.jobs if t["state"] != "CANCELLED"]
        self.ready = bool(self.checked and not self.errors and self.target
                          and all(j["state"] == "APPROVED" for j in self.active))
        self.proof = fingerprint([self.scope, sorted((t["id"], t["signature"]) for t in self.active)]) if self.ready else ""
        self.token = fingerprint([project["revision"], index.ctl.release["version"], self.scope, self.errors,
                                  [(t["id"], t["state"], t["revision"], t["signature"]) for t in self.active]])

    def describe_task(self, task):
        c = self.idx.catalog
        bid, kind = task["batch_id"], task["kind"]
        batch = c.items.get(bid)
        state = task["state"]
        risk = ""
        if not batch or batch["inactive"] or batch["stale"]:
            risk = "任务批次已暂停或失效"
        total, done = len(self.total), len(self.valid)
        proof = self.scope
        checkpoint = state in ("APPROVED", "SUBMITTED") or (state == "WORKING" and task["evidence"])
        if checkpoint and proof != task["evidence"]:
            state = "OUTDATED"
        if risk and state != "CANCELLED":
            self.errors.append(risk)
        if state != "CANCELLED":
            self.checked = state == "APPROVED" and not risk
        submit = not risk and total > 0 and done > 0
        phase = "FUSION" if state == "WORKING" and task["evidence"] else "GOVERN"
        if state in ("SUBMITTED", "APPROVED"):
            phase = "REVIEW"
        return {"phase": phase, "id": task["task_id"], "projectId": self.id, "kind": kind, "batchId": bid,
                "title": task["title"], "assigneeId": task["assignee_id"], "assignee": task["assignee_name"],
                "due": task["due"], "instructions": task["instructions"], "feedback": task["feedback"],
                "reviewedBy": task["reviewed_by"], "state": state, "revision": task["revision"],
                "total": total, "done": done, "signature": proof, "risk": risk,
                "complete": submit, "created": task["created_at"], "updated": task["updated_at"]}

    def stage(self):
        if self.p["state"] != "ACTIVE":
            return self.p["state"]
        if not self.p["governance_id"]:
            return "INTAKE"
        if self.errors:
            return "BLOCKED"
        if not self.ready:
            return next((t["phase"] for t in self.active), "GOVERN")
        if not self.datasets or self.idx.versions[self.datasets[0]]["evidence"] != self.proof:
            return "FREEZE"
        key = self.datasets[0]
        if key not in self.idx.items or self.idx.items[key]["inactive"]:
            return "ARCHIVED_VERSION"
        ctl = self.idx.ctl
        release = ctl.conn.execute("SELECT status,revision FROM dataset_releases WHERE tenant_id=? AND dataset_id=?",
                                   (ctl.tid, key)).fetchone() if ctl.space else None
        if not (release[0] == "PUBLISHED" if release else ctl.published):
            return "PUBLISH"
        version = release[1] if release else ctl.release["version"]
        exports = [x for x in self.idx.exports[key] if x["version"] == version and not x["legacyFormat"]]
        if any(x["state"] in ("PENDING_FIRST", "PENDING_SECOND") for x in exports):
            return "APPROVAL"
        if any(x["downloads"] for x in exports):
            return "DELIVERED"
        return "DOWNLOAD" if any(x["state"] == "APPROVED" for x in exports) else "REQUEST"

    def view(self):
        p, x = self.p, self.idx.x
        summary = x.coverage(self.total, self.gov["sources"] if self.gov else [])
        return {"id": self.id, "title": p["title"], "owner": p["owner_name"], "ownerId": p["owner_id"],
                "goal": p["goal"], "due": p["due"],
                "governanceId": p["governance_id"], "referenceId": p["reference_id"], "state": p["state"],
                "revision": p["revision"], "created": p["created_at"], "updated": p["updated_at"],
                "total": len(self.total), "passed": len(self.valid), "target": len(self.target),
                "eligible": len(self.target) if self.checked and not self.errors else 0,
                "inventory": summary, "tasks": self.jobs, "versions": self.datasets, "checked": self.checked,
                "errors": list(dict.fromkeys(self.errors)), "stage": self.stage(), "ready": self.ready,
                "history": self.idx.messages[self.id], "token": self.token, "proof": self.proof}
