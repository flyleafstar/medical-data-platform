"""One independent project per tenant. Existing shared libraries keep their original identifiers."""
import datetime as dt
import json
from urllib.parse import unquote

from app.governance import Controls, RequestError, required_text, utc_now
from app.project_scope import ProjectIndex
from app.project_service import Projects, allow, deadline
from app.stay_cohort import REQUIRED as STAY_FIELDS


def membership(conn, tid, actor):
    row = conn.execute("""SELECT s.*,m.duty,p.due,p.state,p.owner_id,p.title,p.revision
        FROM project_spaces s JOIN research_projects p USING (tenant_id,project_id)
        LEFT JOIN project_members m ON m.tenant_id=s.tenant_id AND m.user_id=? AND m.role=?
        WHERE s.tenant_id=?""", (actor.id, actor.role, tid)).fetchone()
    if row and not row["duty"]:
        raise RequestError(403, "当前账号不是此项目成员")
    return row


def open_project(service, actor, body):
    from app.extraction import limits
    allow(actor.editor, "需要立项权限")
    if set(body) - {"title", "goal", "due", "scope"}:
        raise RequestError(400, "请独立立项，审批后在新项目中接入数据")
    title = required_text(body, "title", 1, 80)
    goal = required_text(body, "goal", 1, 500)
    due = deadline(body)
    if due and due < dt.date.today().isoformat():
        raise ValueError("项目截止日期已过")
    scope = limits(body.get("scope"))
    with service.db.session() as conn:
        if conn.execute("""SELECT 1 FROM research_projects p JOIN project_spaces s USING(tenant_id,project_id)
            WHERE owner_id=? AND title=? COLLATE NOCASE""", (actor.id, title)).fetchone():
            raise RequestError(409, "已有同名项目，请先核对已有项目")
        tid = service.create_workspace({"name": title, "ownerName": actor.name, "description": goal})["tenantId"]
        ctl = Controls(service.db, conn, tid, actor)
        result = Projects(ProjectIndex(ctl), {"title": title, "goal": goal, "due": due,
                                               "version": ctl.release["version"]}, ()).create()
        pid = result["projectId"]
        conn.execute("INSERT INTO project_spaces(tenant_id,project_id,scope) VALUES (?,?,?)",
                     (tid, pid, json.dumps(scope, ensure_ascii=False)))
        conn.execute("INSERT INTO project_members VALUES (?,?,?,?,?)", (tid, actor.id, actor.name, actor.role, "OWNER"))
        ctl.audit("SCOPE_REQUEST", pid, scope)
        return {"tenantId": tid, "projectId": pid}


def live(s):
    return s["state"] == "ACTIVE" and s["status"] == "APPROVED" and (
        not s["due"] or s["due"] >= dt.date.today().isoformat())


def link_summary(conn, tid, batch):
    """For pre-upgrade changes, consult only link receipts and overlapping frozen projections."""
    import zlib
    from app.batch_service import governance_id
    from app.intake_review import link_failures
    from app.snapshots import digest

    changed = [r for r,_,_ in link_failures(conn,tid).values()]
    if not changed:
        return False,set()
    sources = {r["batch_id"] for r in changed}
    spec = conn.execute("SELECT definition FROM work_batches WHERE tenant_id=? AND item_id=?",(tid,batch)).fetchone()
    task = any(governance_id(src,"")==batch for src in sources) or bool(
        spec and sources.intersection(json.loads(spec[0]).get("parents",())))
    stale = [r for r in changed if r["status"]=="LINKED"]
    invalid = set()
    if stale:
        for key,filters,members in conn.execute("""SELECT dataset_id,filter_criteria_json,episode_ids_json
                FROM research_datasets JOIN dataset_releases USING(tenant_id,dataset_id)
                WHERE tenant_id=? AND status='PUBLISHED'""",(tid,)):
            criteria, ids = json.loads(filters),set(json.loads(members))
            rows = [r for r in stale if r["episode_id"] in ids and r["batch_id"] in criteria["sources"]]
            if not rows:
                continue
            selection, rule = criteria["selection"],criteria["criteria"]
            if selection["domain"]=="labs":
                saved = conn.execute("SELECT content,meta FROM dataset_snapshots WHERE tenant_id=? AND dataset_id=?",
                                     (tid,key)).fetchone()
                if not saved or digest(saved[0])!=json.loads(saved[1])["payloadHash"]:
                    invalid.add(key)
                    continue
                labs = {r["lab_id"] for r in rows}
                if any(labs.intersection(ep["_selected"]) for ep in json.loads(zlib.decompress(saved[0]))):
                    invalid.add(key)
                if selection["rows"]=="hit" and "encounter" not in rule:
                    continue
            # The admission predicate and derived variables may depend on a non-projected result.
            rules = ([rule] if rule["domain"]=="labs" else []) + selection.get("plan",{}).get("labs",[])
            for row in rows:
                lab = json.loads(row["payload"])
                if any(q.get("code",lab["local_code"])==lab["local_code"] and q.get("unit",lab["unit"])==lab["unit"] for q in rules):
                    invalid.add(key)
                    break
    return task,invalid


def directory(conn, actor):
    """Only aggregate projects with a current membership. Never fetch another project's patient list."""
    pending = {}
    for tid,key,n in conn.execute("""SELECT e.tenant_id,e.dataset_id,count(*) FROM controlled_exports e
        JOIN project_members m USING(tenant_id) WHERE m.user_id=? AND m.duty='REVIEW'
        AND e.status IN ('PENDING_FIRST','PENDING_SECOND') AND e.expires_at>?
        AND e.requested_by<>m.user_id AND COALESCE(e.first_reviewer,'')<>m.user_id GROUP BY e.tenant_id,e.dataset_id""",
        (actor.id, utc_now().isoformat())):
        pending.setdefault(tid,{})[key] = n
    rows = conn.execute("""SELECT s.tenant_id,s.project_id,s.scope,p.title,p.owner_name,p.due,p.state,
        p.revision,m.duty,s.status,t.task_id,t.state AS task_state,t.assignee_id,t.evidence,t.batch_id,
        EXISTS(SELECT 1 FROM intake_decisions d WHERE d.tenant_id=s.tenant_id AND d.status='LINKED') has_links,
        (SELECT count(*) FROM import_batches i WHERE i.tenant_id=s.tenant_id) incoming,
        (SELECT count(*) FROM standard_changes c WHERE c.tenant_id=s.tenant_id AND c.status='PENDING') mappings,
        (SELECT count(*) FROM intake_decisions d WHERE d.tenant_id=s.tenant_id AND d.status='PENDING') issues,
        (SELECT count(*) FROM asset_decisions a WHERE a.tenant_id=s.tenant_id AND a.status='PENDING') associations,
        (SELECT count(*) FROM pixel_jobs j WHERE j.tenant_id=s.tenant_id AND j.status='PENDING') pixels,
        (SELECT count(*) FROM quality_changes q WHERE q.tenant_id=s.tenant_id AND q.status='PENDING') checks,
        (SELECT count(*) FROM dataset_releases r WHERE r.tenant_id=s.tenant_id AND r.status='PUBLISHED') published,
        (SELECT count(*) FROM dataset_releases r WHERE r.tenant_id=s.tenant_id AND r.status='DRAFT') drafts
        FROM project_spaces s JOIN research_projects p USING(tenant_id,project_id)
        JOIN project_members m USING(tenant_id)
        LEFT JOIN project_tasks t ON t.tenant_id=s.tenant_id AND t.project_id=p.project_id
             AND t.kind='govern' AND t.state<>'CANCELLED'
        WHERE m.user_id=? AND m.role=? ORDER BY p.updated_at DESC,p.rowid DESC""", (actor.id, actor.role))
    result = {}
    for r in rows:
        limited = r["duty"] in ("READ", "RESEARCH")
        if limited and not live(r):
            continue
        own = r["assignee_id"] == actor.id
        review = r["duty"] == "REVIEW"
        invalid = set()
        if live(r) and r["has_links"]:
            affected,invalid = link_summary(conn,r["tenant_id"],r["batch_id"])
            if affected and r["task_state"] in ("APPROVED","SUBMITTED"):
                r = dict(r,task_state="RETURNED")
        exports = sum(n for key,n in pending.get(r["tenant_id"],{}).items() if key not in invalid)
        result[r["tenant_id"]] = {
            "projectId": r["project_id"], "projectDuty": r["duty"], "projectStatus": r["state"],
            "projectStudy": "study" in json.loads(r["scope"])["fields"],
            "authorization": r["status"], "available": live(r), "due": r["due"], "publishedCount": r["published"]-len(invalid),
            "stayScreen": live(r) and r["duty"] in ("OWNER", "RESEARCH") and r["task_state"]=="APPROVED"
                          and STAY_FIELDS.issubset(json.loads(r["scope"])["fields"].get("labs", ())),
            "draftCount": 0 if limited else r["drafts"], "batchCount": 0 if limited else r["incoming"],
            "job": r["task_id"] if not limited else None, "jobState": r["task_state"] if not limited else None,
            "jobPhase": "FUSION" if r["task_state"] == "WORKING" and r["evidence"] else "GOVERN",
            "myTaskCount": int(live(r) and (own and r["task_state"] in ("ASSIGNED", "WORKING", "RETURNED")
                                or r["task_state"] == "OPEN" and r["duty"] in ("OWNER", "GOVERN"))),
            "exportReviews": exports if live(r) else 0,
            "intakeReviews": r["issues"] if live(r) and review else 0,
            "associationReviews": r["associations"] if live(r) and review else 0,
            "pixelReviews": r["pixels"] if live(r) and review else 0,
            "qualityReviews": r["checks"] if live(r) and review else 0,
            "mappingReviews": r["mappings"] if live(r) and review else 0,
            "reviewCount": (int(r["status"] == "PENDING") + (int(r["task_state"] == "SUBMITTED")
                            + r["issues"] + r["associations"] + r["pixels"] + r["drafts"] + int(bool(r["mappings"])) + int(bool(r["checks"])) + exports if live(r) else 0)) if review else 0,
        }
    return result


def update(ctl, action, body, headers):
    s, tid, conn = ctl.space, ctl.tid, ctl.conn
    if body.get("projectId") != s["project_id"] or body.get("revision") != s["revision"]:
        raise RequestError(409, "项目或分工已更新，请刷新")
    if action == "authorize":
        allow(s["duty"] == "REVIEW" and ctl.actor.id != s["owner_id"], "请由独立审核人核对申请")
        if s["status"] != "PENDING":
            raise RequestError(409, "该申请已处理")
        decision = body.get("decision")
        if decision not in ("APPROVED", "RETURNED"):
            raise ValueError("请选择通过或退回")
        conn.execute("UPDATE project_spaces SET status=?,approved_by=? WHERE tenant_id=?",
                     (decision, ctl.actor.id, tid))
        detail = {"decision": decision, "comment": required_text(body, "comment"), "scope": json.loads(s["scope"])}
    elif action == "resubmit":
        from app.extraction import limits
        allow(s["duty"] == "OWNER" and s["status"] == "RETURNED")
        detail = {"scope": limits(body.get("scope"))}
        conn.execute("UPDATE project_spaces SET status='PENDING',scope=?,approved_by='' WHERE tenant_id=?",
                     (json.dumps(detail["scope"], ensure_ascii=False), tid))
    else:
        allow(s["duty"] == "OWNER")
        uid = required_text(body, "userId")
        duty = body.get("duty")
        if uid == s["owner_id"]:
            raise ValueError("不能修改项目负责人岗位")
        if duty == "REMOVE":
            if conn.execute("""SELECT 1 FROM project_tasks WHERE tenant_id=? AND assignee_id=?
                    AND state NOT IN ('APPROVED','CANCELLED')""", (tid, uid)).fetchone():
                raise RequestError(409, "请先转派未完成的任务")
            if not conn.execute("DELETE FROM project_members WHERE tenant_id=? AND user_id=?", (tid, uid)).rowcount:
                raise RequestError(404, "未找到成员")
            conn.execute("""UPDATE controlled_exports SET status='REVOKED',artifact=NULL WHERE tenant_id=?
                AND requested_by=? AND status IN ('APPROVED','PENDING_FIRST','PENDING_SECOND')""", (tid, uid))
        else:
            role, name = headers.get("X-Project-Role"), unquote(headers.get("X-Project-Name", ""))
            roles = {"OPERATOR": ("GOVERN","RESEARCH"), "ADMIN": ("GOVERN","REVIEW","RESEARCH"),
                     "REVIEWER": ("REVIEW",), "VIEWER": ("READ",)}
            if uid != headers.get("X-Project-User") or not name or duty not in roles.get(role, ()):
                raise ValueError("请选择启用的账号和相应岗位")
            if conn.execute("SELECT 1 FROM project_members WHERE tenant_id=? AND user_id=?", (tid, uid)).fetchone():
                raise RequestError(409, "此人已是成员，变更岗位请先移除")
            conn.execute("INSERT INTO project_members VALUES (?,?,?,?,?)", (tid, uid, name, role, duty))
        detail = {"userId": uid, "duty": duty}
    conn.execute("UPDATE research_projects SET revision=revision+1 WHERE tenant_id=?", (tid,))
    ctl.audit("PROJECT_" + action.upper(), s["project_id"], {"detail": {
        "member": "调整项目成员", "authorize": "审核项目范围", "resubmit": "重新提交申请"
    }[action], **detail})
    return {"projectId": s["project_id"]}


def guard(ctl, route, body):
    """Default deny for research-only members. No full-episode or workspace publishing in a project."""
    s = ctl.space
    duty = s["duty"]
    if body.get("projectId") and body["projectId"] != s["project_id"]:
        raise RequestError(403, "当前项目与请求范围不一致")
    if duty in ("RESEARCH", "READ") and not live(s):
        raise RequestError(403, "项目未获批、已暂停或到期")
    if route in ("GET /projects","GET /release","GET /exports","POST /projects/member",
                 "POST /projects/authorize","POST /projects/resubmit","POST /projects/change","POST /projects/history"):
        if route in ("POST /projects/change","POST /projects/history"):
            allow(duty not in ("READ", "RESEARCH"))
        if route == "POST /projects/change":
            allow(duty == "OWNER")
            if body.get("action") == "edit":
                raise RequestError(409, "已提交的项目范围不可直接改写")
        return
    if not live(s):
        raise RequestError(403, "项目未获批、已暂停或到期，不能使用数据")
    if route in ("POST /dashboard", "GET /datasets", "POST /projects/content", "POST /exports") or route.startswith("POST /exports/"):
        return
    if route in ("POST /projects/cohort", "POST /projects/preview-cohort",
                 "POST /projects/participants", "POST /projects/preview-extract", "POST /projects/freeze"):
        allow(duty in ("OWNER", "RESEARCH"), "请由项目负责人或研究人员操作")
        return
    if route in ("POST /release/publish", "POST /release/revoke"):
        allow(duty == "REVIEW", "请由项目审核人员操作")
        return
    allow(duty in ("OWNER", "GOVERN", "REVIEW"), "当前岗位只能使用本项目的科研取数和交付功能")
    if route in ("POST /datasets", "POST /snapshots/freeze",
                 "POST /oncology/datasets", "POST /workspaces") or route.startswith(
                     ("PUT /workspaces/", "DELETE /datasets/", "GET /datasets/")):
        raise RequestError(403, "请在本项目内使用入组名单、取数清单和数据集版本")
    if route == "POST /qc/rules":
        raise RequestError(403, "项目规则请到治理工作台试跑后交由其他审核人复核")
    if route == "POST /batches/create" and body.get("step") != "govern":
        raise RequestError(403, "请先保存入组名单，再按清单冻结")
    if route in ("POST /records", "POST /records/episode") and body.get("datasetId"):
        raise RequestError(403, "请从科研数据集查看所选字段")
    if route in ("POST /projects/bind", "POST /projects/preview"):
        allow(duty == "OWNER")
        if body.get("reference"):
            raise RequestError(400, "请选择本项目接入批次，不使用外部科研集")
    if route == "POST /projects/task" and body.get("assigneeId"):
        if not ctl.conn.execute("""SELECT 1 FROM project_members WHERE tenant_id=? AND user_id=?
            AND duty IN ('OWNER','GOVERN')""",(ctl.tid,body["assigneeId"])).fetchone():
            raise RequestError(403, "只能分派给本项目内的治理人员")


def board(ctl, *, versions_only=False):
    from app.version_release import datasets
    from app.extraction import SCHEMA, population
    s, conn, tid = ctl.space, ctl.conn, ctl.tid
    duty = s["duty"]
    scope = json.loads(s["scope"])
    if versions_only or duty == "READ":
        data = {"projects":[], "assets":[], "releaseDetails":ctl.summary(), "version":ctl.release["version"]}
    else:
        data = ProjectIndex(ctl).board()
    project = next(iter(data["projects"]), None)
    cohorts = []
    if project and live(s) and duty in ("OWNER","RESEARCH","REVIEW"):
        for c in conn.execute("""SELECT cohort_id,name,criteria,evidence,created_at,created_by,members
            FROM project_cohorts WHERE tenant_id=? ORDER BY rowid DESC""",(tid,)):
            stats = json.loads(c[2])
            if "unlinked" not in stats and ctl.unlinked_events:
                stats.update(population(ctl, json.loads(c[6]), stats["patients"]))
            cohorts.append({"id":c[0],"name":c[1],**stats,"valid":project["ready"] and c[3]==project["proof"],
                            "createdAt":c[4],"by":c[5]})
    if not live(s):
        data["assets"] = []
        data.pop("inventory", None)
        if project:
            data["projects"] = [{k:project[k] for k in ("id","title","goal","token","state","due","revision","history")}]
    if project and duty == "RESEARCH":
        data = {"projects":[{k:project[k] for k in ("id","title","goal","token","ready","state","due","revision")}],
                "assets":[],"releaseDetails":ctl.summary(),"version":ctl.release["version"]}
    members = []
    if not versions_only and duty in ("OWNER","REVIEW"):
        members = [dict(r) for r in conn.execute("""SELECT user_id AS id, display_name AS name,role,duty
            FROM project_members WHERE tenant_id=? ORDER BY rowid""",(tid,))]
    versions = datasets(ctl) if live(s) else []
    if versions_only and versions and duty in ("OWNER","RESEARCH","REVIEW"):
        names = dict(conn.execute("SELECT cohort_id,name FROM project_cohorts WHERE tenant_id=?", (tid,)))
        for v in versions:
            v["cohortName"] = names.get(v["cohortId"])
    data["space"] = {"id":s["project_id"], "title":s["title"], "duty":duty, "state":s["state"],
                     "authorization":s["status"], "available":live(s), "revision":s["revision"],
                     "scope":scope if duty != "READ" else None, "members":members, "cohorts":cohorts,
                     "versions":versions, "schema":SCHEMA}
    return data
