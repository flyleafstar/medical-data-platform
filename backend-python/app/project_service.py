"""Project commands. All checks and audit entries share the caller's tenant transaction."""
from __future__ import annotations

import datetime as dt
import json
import uuid

from app.batch_service import conflict, option, page_of
from app.crypto_utils import now_str
from app.governance import RequestError, positive_int, required_text
from app.project_scope import Plan, ProjectIndex, activity


def allow(ok, message="请由项目负责人或管理员操作"):
    if not ok:
        raise RequestError(403, message)


def deadline(body, end=""):
    value = body.get("due", end)
    if value == "":
        return ""
    try:
        if dt.date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("请提供正确的截止日期") from None
    if end and value > end:
        raise ValueError("任务截止日期不能晚于项目截止日期")
    return value


def criteria(body):
    # Old clients must not silently create a broader cohort.
    if body.get("mode", "quality") != "quality" or body.get("kinds", []) != []:
        raise ValueError("项目仅支持治理复核后按质控结果入组，请重新核对范围")
    return "quality", "[]"


def compare(ctl, body):
    def dataset(key):
        row = ctl.conn.execute("""SELECT episode_ids_json,splits_json FROM research_datasets
            WHERE tenant_id=? AND dataset_id=?""", (ctl.tid, required_text(body, key))).fetchone()
        if not row:
            raise RequestError(404, "当前库未找到该版本")
        return set(json.loads(row[0])), json.loads(row[1])

    before, a = dataset("before")
    after, b = dataset("after")
    common = before & after
    return {"before": len(before), "after": len(after), "shared": len(common),
            "added": len(after - before), "removed": len(before - after),
            "splitChanged": sum(a.get(i) != b.get(i) for i in common)}


def history(ctl, body):
    """Read a consistent page from the existing audit chain, including closed tasks."""
    pid = required_text(body, "projectId")
    row = ctl.conn.execute("SELECT revision FROM research_projects WHERE tenant_id=? AND project_id=?",
                           (ctl.tid, pid)).fetchone()
    if not row:
        raise RequestError(404, "当前科研库没有对应的项目")
    if row[0] != positive_int(body, "revision", 2**63 - 1):
        conflict("项目有新记录，请刷新后重新查看")
    args = [ctl.tid, pid]
    where = " WHERE tenant_id=? AND target_biz_id=? AND action_code GLOB 'PROJECT_*'"
    if "taskId" in body:
        where += " AND json_extract(diff_summary_json,'$.taskId')=?"
        args.append(required_text(body, "taskId"))
    total = ctl.conn.execute("SELECT count(*) FROM audit_chain" + where, args).fetchone()[0]
    size = positive_int(body, "size", 100) if "size" in body else 12
    page = positive_int(body, "page", 100000) if "page" in body else 1
    page = min(page, max(1, (total + size - 1) // size))
    rows = ctl.conn.execute("""SELECT action_code,operator_name,created_at,diff_summary_json FROM audit_chain"""
                            + where + " ORDER BY audit_id DESC LIMIT ? OFFSET ?", (*args, size, (page-1)*size))
    return {"total": total, "size": size, "page": page, "rows": [activity(r) for r in rows]}


def check_delivery(ctl, key):
    """Only deliver a frozen version if its governance evidence still matches."""
    link = ctl.conn.execute("""SELECT project_id,evidence FROM project_versions
          WHERE tenant_id=? AND dataset_id=?""", (ctl.tid, key)).fetchone()
    if link:
        idx = ProjectIndex(ctl)
        plan = Plan(idx, idx.projects[link["project_id"]])
        if not plan.ready or plan.proof != link["evidence"]:
            conflict("已复核的资料或范围发生变化，请回项目重新核对并冻结新版本")


class Projects:
    def __init__(self, index, body, delegate):
        self.idx, self.ctl, self.b = index, index.ctl, body
        self.actor, self.tid, self.conn = self.ctl.actor, self.ctl.tid, self.ctl.conn
        self.delegate = delegate
        self.me = (self.actor.id, self.actor.name)
        self.now = now_str()

    def person(self, field, default, pool=False):
        user = self.b.get(field, default[0])
        if pool and user == "":
            return "", ""
        if user == self.actor.id:
            return self.me
        if user and user == self.delegate[0] and self.delegate[1]:
            return self.delegate
        if field not in self.b and default[0]:
            return default
        raise RequestError(400, "请选择已启用的项目成员")

    def metadata(self, pid, previous):
        title = required_text(self.b, "title", 1, 80)
        if any(k != pid and p["title"].casefold() == title.casefold() for k, p in self.idx.projects.items()):
            conflict("当前库已有同名项目，归档项目可直接恢复")
        person = self.person("ownerId", previous)
        return title, required_text(self.b, "goal", 1, 500), *person, deadline(self.b)

    def record(self, action, detail, **info):
        self.ctl.audit("PROJECT_" + action, self.pid, {"detail": detail, **info})
        if action != "CREATE":
            self.conn.execute("""UPDATE research_projects SET revision=revision+1,updated_at=?
                WHERE tenant_id=? AND project_id=?""", (self.now, self.tid, self.pid))
        return {"projectId": self.pid, **{k: v for k, v in info.items() if k in ("taskId", "datasetId")}}

    def add_task(self, kind, bid, title, person, due, instructions):
        task = "JOB_" + uuid.uuid4().hex
        self.conn.execute("""INSERT INTO project_tasks (tenant_id,task_id,project_id,kind,batch_id,
           title,assignee_id,assignee_name,due,instructions,state,revision,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?)""",
                          (self.tid, task, self.pid, kind, bid, title, *person, due, instructions,
                           "ASSIGNED" if person[0] else "OPEN", self.now, self.now))
        return task

    def input(self, key, step):
        pointer = self.b.get(key)
        if not pointer:
            return ""
        if not isinstance(pointer, dict):
            raise ValueError("请选择有效的项目范围")
        catalog = self.idx.catalog
        item = catalog.find(pointer.get("id"), {step})
        catalog.guard(item, pointer)
        return item["id"]

    def batch_name(self, label, step, kind=""):
        names = {row["name"].casefold() for row in self.idx.items.values()
                 if row["step"] == step and row["kind"] == kind}
        n = 1
        while (name := f"{label} · 第 {n} 批").casefold() in names:
            n += 1
        return name

    def scope(self, title, owner, preview=False):
        cat = self.idx.catalog
        if self.ctl.release["version"] != positive_int(self.b, "version", 2**63-1):
            conflict("科研库已更新，请核对接入范围")
        sources = self.b.get("sources", [])
        gid = self.input("govern", "govern")
        ref = self.input("reference", "dataset")
        if sources:
            if gid or not isinstance(sources, list) or not 1 <= len(sources) <= 100:
                raise ValueError("请选择接入批次或一个已有治理批次")
            args = {"name": self.batch_name(title + " · 治理", "govern"), "owner": owner, "step": "govern",
                    "parents": sources, "version": self.b["version"], "cohort": self.b.get("cohort", cat.primary)}
            gid = cat.create(args, preview=preview)["id"]
        if ref and (not gid or not cat.refs[ref] <= cat.refs[gid]):
            conflict("参考数据集包含范围外的成员，请调整接入批次或队列")
        return gid, ref

    def preview(self):
        mode, kinds = criteria(self.b)
        gid, ref = self.scope("范围预览", self.actor.name, preview=True)
        if not gid:
            raise ValueError("请选择上游批次")
        plan = Plan(self.idx, dict(project_id="", governance_id=gid, reference_id=ref, mode=mode,
                                   kinds_json=kinds, revision=0))
        return {"total": len(plan.total), "passed": len(plan.valid), "target": len(plan.target),
                "errors": plan.errors, "inventory": self.idx.x.coverage(plan.total, plan.gov["sources"])}

    def govern(self, gid, person, due):
        return self.add_task("govern", gid, "核验接入与治理范围", person, due,
                             "核对来源、脱敏、质控与融合结果，说明排除项。只有质控通过的成员进入交付范围。")

    def create(self):
        self.pid = "PRJ_" + uuid.uuid4().hex
        title, goal, user, owner, due = self.metadata(self.pid, self.me)
        mode, kinds = criteria(self.b)
        gid, ref = self.scope(title, owner)
        self.conn.execute("""INSERT INTO research_projects (tenant_id,project_id,title,goal,owner_id,
                owner_name,due,mode,kinds_json,governance_id,reference_id,state,revision,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,'ACTIVE',1,?,?)""",
                          (self.tid, self.pid, title, goal, user, owner, due, mode, kinds, gid, ref, self.now, self.now))
        task = self.govern(gid, (user, owner), due) if gid else ""
        return self.record("CREATE", f"创建项目《{title}》，负责人 {owner}" + ("，已派发治理任务" if task else ""),
                           taskId=task, batchId=gid, reference=ref, mode=mode, kinds=json.loads(kinds),
                           ownerId=user, goal=goal, due=due)

    def load(self):
        self.pid = required_text(self.b, "projectId")
        self.p = self.idx.projects.get(self.pid)
        if not self.p:
            raise RequestError(404, "当前科研库没有对应的项目")
        self.manager = self.actor.role == "ADMIN" or (self.actor.editor and self.p["owner_id"] == self.actor.id)
        self.plan = Plan(self.idx, self.p)
        if self.b.get("token") != self.plan.token:
            conflict("项目、任务或材料已更新，请刷新后重新核对")

    def change(self):
        action = option(self.b, "action", ("edit", "pause", "resume", "archive", "restore"))
        state = self.p["state"]
        if action == "edit":
            if state == "ARCHIVED":
                conflict("请先恢复项目")
            title, goal, user, owner, due = self.metadata(self.pid, (self.p["owner_id"], self.p["owner_name"]))
            if due and any(t["due"] > due for t in self.plan.active if t["state"] != "APPROVED"):
                conflict("有未完成任务晚于该日期，请先调整任务截止日期")
            self.conn.execute("""UPDATE research_projects SET title=?,goal=?,owner_id=?,owner_name=?,due=?
                WHERE tenant_id=? AND project_id=?""", (title, goal, user, owner, due, self.tid, self.pid))
            return self.record("EDIT", f"更新项目《{title}》，负责人 {owner}", goal=goal, ownerId=user, due=due)
        states = {"pause": (("ACTIVE",), "PAUSED", "暂停项目"), "resume": (("PAUSED",), "ACTIVE", "继续项目"),
                  "archive": (("ACTIVE","PAUSED"), "ARCHIVED", "归档项目"), "restore": (("ARCHIVED",), "ACTIVE", "恢复项目")}
        previous, target, detail = states[action]
        if state not in previous:
            conflict("当前项目状态不允许此操作")
        if self.ctl.space and target != "ACTIVE":
            self.ctl._revoke_exports()
        self.conn.execute("UPDATE research_projects SET state=? WHERE tenant_id=? AND project_id=?",
                          (target, self.tid, self.pid))
        return self.record(action.upper(), detail, comment=required_text(self.b, "comment", 1, 300))

    def bind(self):
        p = self.p
        if self.plan.datasets and not self.ctl.space:
            conflict("已冻结过交付版本，请新建项目变更范围")
        mode, kinds = criteria(self.b)
        gid, ref = self.scope(p["title"], p["owner_name"])
        if not gid:
            raise ValueError("请选择接入或治理批次")
        reason = ""
        if p["governance_id"]:
            reason = required_text(self.b, "comment", 2, 300)
            if self.b.get("replace") is not True:
                conflict("更换范围将关闭当前任务并保留历史，请确认")
            if self.ctl.space and self.conn.execute("""SELECT 1 FROM asset_decisions
                    WHERE tenant_id=? AND status='PENDING' LIMIT 1""",(self.tid,)).fetchone():
                conflict("有独立资料归属待复核，请先完成复核或退回，再更换治理范围")
            self.conn.execute("""UPDATE project_tasks SET state='CANCELLED',updated_at=?,revision=revision+1
                WHERE tenant_id=? AND project_id=? AND state<>'CANCELLED'""", (self.now, self.tid, self.pid))
        self.conn.execute("""UPDATE research_projects SET governance_id=?,reference_id=?,mode=?,kinds_json=?
                          WHERE tenant_id=? AND project_id=?""", (gid, ref, mode, kinds, self.tid, self.pid))
        task = self.govern(gid, (p["owner_id"], p["owner_name"]), p["due"])
        if self.ctl.space and not self.ctl.oncology:
            # Freeze only aggregate checks and membership digests from this transaction.
            from app.quality_effects import snapshot
            baseline = snapshot(self.ctl, state=self.idx.x.state)
            self.ctl.audit("QUALITY_BASELINE", gid, dict(baseline, automatic=True))
        return self.record("BIND", ("更换" if reason else "关联") + "范围，派发治理任务给 " + p["owner_name"],
                           batchId=gid, reference=ref, mode=mode, kinds=json.loads(kinds), taskId=task,
                           previous=p["governance_id"], comment=reason)

    def inspect(self):
        task = self.plan.by_task.get(required_text(self.b, "taskId"))
        if not task:
            raise RequestError(404, "项目中未找到此任务")
        query = required_text(self.b, "query", 0, 120).casefold() if "query" in self.b else ""
        mode = option(self.b, "filter", ("", "flagged", "target", "excluded"))
        x = self.idx.x
        if task["state"] == "CANCELLED":
            conflict("该范围已关闭，请从原批次查看历史")
        ref = required_text(self.b, "member") if "member" in self.b else None
        if ref is not None and (self.ctl.oncology or ref not in self.plan.total or ref not in x.cases):
            raise RequestError(404, "当前任务未找到该事件")
        if self.ctl.space and not self.ctl.oncology:
            from app.project_access import active_sources, inventory_view, scoped_events
            from app.reports import scope_for
            gov = self.plan.gov
            if not gov or task["batchId"] != gov["id"] or gov["inactive"]:
                conflict("当前任务范围已变化，请刷新后核对")
            scope = scope_for(self.ctl)
            allow(scope, "当前项目没有可查看范围")
            selected = active_sources(self.idx,gov["sources"])
            if ref is not None:
                from app.lab_conditions import project_episode
                from app.records import clean_detail
                from app.stage_fields import project
                fused = self.plan.ready and ref in self.plan.target
                rows = scoped_events(self.idx,selected & x.sources[ref],{ref},scope,fused=fused)
                details = project(self.ctl,rows,scope,"fusion" if fused else "govern")
                if not details:
                    raise RequestError(404, "当前任务未找到该事件")
                for name in ("alignmentMethod","alignmentConfidence"):
                    details[0][name] = rows[0][name]
                return clean_detail(project_episode(details[0],scope))
            x = inventory_view(self.idx,selected,self.plan.total,scope,ready=self.plan.ready)
        if ref is not None:
            return x.cases[ref]
        rows = ({"ref": key, "pass": key in self.plan.valid, "inScope": key in self.plan.target,
                 "flagged": key in x.flagged} for key in sorted(self.plan.total) if key in x.cases)

        def matches(row):
            if mode == "flagged" and not row["flagged"]:
                return False
            if mode in ("target", "excluded") and row["inScope"] != (mode == "target"):
                return False
            return query in row["ref"].casefold()
        return page_of([row for row in rows if matches(row)], self.b)

    def task(self):
        key = required_text(self.b, "taskId")
        task = self.plan.by_task.get(key)
        if not task:
            raise RequestError(404, "项目中未找到此任务")
        action = option(self.b, "action", ("claim", "start", "govern", "submit", "approve", "return", "assign"))
        state = task["state"]
        permitted = {"claim": ("OPEN",), "start": ("ASSIGNED", "RETURNED", "OUTDATED"),
                     "govern": ("WORKING",), "submit": ("WORKING",), "approve": ("SUBMITTED",), "return": ("SUBMITTED",),
                     "assign": ("OPEN", "ASSIGNED", "WORKING", "RETURNED", "OUTDATED")}
        if state not in permitted[action]:
            conflict("任务状态已变化或不允许此操作")
        values = {"updated_at": self.now}
        comment = required_text(self.b, "comment", 1 if action in ("assign","return","approve") else 0, 500
                                ) if "comment" in self.b or action in ("assign","return","approve") else ""
        if action in ("approve", "return"):
            allow(self.actor.reviewer and self.actor.id != task["assigneeId"], "请由提交人以外的审核员复核")
            values.update(reviewed_by=self.actor.id, feedback=comment)
            if action == "approve":
                values.update(state="APPROVED")
                verb = "复核通过"
            else:
                values.update(state="RETURNED")
                verb = "退回"
        elif action == "assign":
            allow(self.manager)
            assignee, name = self.person("assigneeId", ("", ""), pool=True)
            due = deadline(self.b, self.p["due"])
            values.update(assignee_id=assignee, assignee_name=name, due=due,
                          state="ASSIGNED" if assignee else "OPEN",
                          evidence="", submitted_by="", reviewed_by="")
            verb = "调整分工给 " + (name or "待领取队列")
        elif action == "claim":
            allow(self.actor.editor, "仅编辑人员可领取")
            values.update(state="WORKING", assignee_id=self.actor.id, assignee_name=self.actor.name)
            verb = "领取"
        else:
            allow(self.actor.editor and self.actor.id == task["assigneeId"], "请由当前任务执行人操作")
            if action == "start":
                values.update(state="WORKING", evidence="", submitted_by="", reviewed_by="")
                verb = "开始" if state == "ASSIGNED" else "重新处理"
            elif action == "govern":
                if self.plan.errors:
                    conflict(self.plan.errors[0])
                if not self.ctl.space or task["phase"] != "GOVERN" or task["risk"]:
                    conflict("请核对治理任务和批次")
                # Keep the pre-fusion fingerprint for the same task until joint submission.
                values.update(evidence=task["signature"])
                verb = "完成治理，进入融合"
            else:
                if self.ctl.space and task["phase"] != "FUSION":
                    conflict("请完成治理，再到融合工作台提交统一复核")
                values.update(state="SUBMITTED", submitted_by=self.actor.id, evidence=task["signature"])
                verb = "提交"
        if action in ("submit", "approve"):
            if self.plan.errors:
                conflict(self.plan.errors[0])
            if not task["complete"]:
                conflict("请先处理治理阻塞项，确保范围内有通过质控的成员")
        if action == "govern" or action == "approve" and not self.p["reference_id"]:
            from app.batch_evidence import record
            record(self.idx.catalog, self.plan.gov, verb)
        assignments = ",".join(f"{field}=?" for field in values)
        self.conn.execute(f"""UPDATE project_tasks SET {assignments},revision=revision+1
            WHERE tenant_id=? AND project_id=? AND task_id=?""", (*values.values(), self.tid, self.pid, key))
        if action in ("govern","approve"):
            from app.stage_views import capture
            capture(self.ctl,"fusion" if action=="approve" else "govern",task["batchId"],self.plan)
        return self.record(action.upper(), f"{verb} · {task['title']}", taskId=key, batchId=task["batchId"],
                           previous=state, comment=comment, due=values.get("due", task["due"]),
                           assigneeId=values.get("assignee_id", task["assigneeId"]),
                           evidence=task["signature"] if action in ("govern","approve","submit") else "")

    def freeze(self):
        plan, cat = self.plan, self.idx.catalog
        if not plan.ready:
            conflict("请先完成全部任务的独立复核")
        if self.b.get("confirm") is not True:
            conflict("冻结将使科研库回到草稿并撤销原有导出授权，请确认")
        item = cat.freeze(plan.gov, self.b, selection=plan.target, project_id=self.pid)
        item["owner"] = self.p["owner_name"]
        cat.save(item, {"custom": True, "parents": [plan.gov["id"]]}, "CREATE", "项目冻结 · " + self.p["title"])
        self.conn.execute("INSERT INTO project_versions VALUES(?,?,?,?,?,?)",
                          (self.tid, item["id"], self.pid, plan.proof, self.ctl.release["version"], self.now))
        return self.record("FREEZE", f"冻结 {item['name']} · {item['version']}，{len(plan.target)} 名成员",
                           datasetId=item["id"], evidence=plan.proof, version=self.ctl.release["version"])


def route_project(ctl, route, body, delegate):
    allow(ctl.actor.role != "VIEWER", "查询账号仅可查看已发布的科研数据")
    if route == "POST /projects/compare":
        return compare(ctl, body)
    if route == "POST /projects/history":
        return history(ctl, body)
    idx = ProjectIndex(ctl)
    if route == "GET /projects":
        return idx.board()
    actions = ("preview", "bind", "change", "task", "freeze", "inspect")
    if route not in {"POST /projects/" + k for k in actions}:
        raise RequestError(404, "项目操作不存在")
    service = Projects(idx, body, delegate)
    name = route.split("/")[-1]
    if name not in ("task", "inspect"):
        allow(ctl.actor.editor, "请由科研编辑人员操作")
    if name != "preview":
        service.load()
        if name == "inspect":
            return service.inspect()
        if name != "task":
            allow(service.manager)
        if name != "change" and service.p["state"] != "ACTIVE":
            conflict("项目已暂停或归档，请先恢复")
    return getattr(service, name)()
