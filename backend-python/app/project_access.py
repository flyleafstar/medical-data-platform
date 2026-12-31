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
    """只汇总当前成员的项目。核对范围只取就诊锚点与待办依据，不做逐项目融合。"""
    from app.batch_index import fingerprint
    from app.crypto_utils import patient_offset, shift_date_str
    from app.identity import assignments, episode_id, person
    from app.stay_cohort import in_window

    def clinical(row, scope, review):
        tid, fields = row["tenant_id"], scope["fields"]
        dept = scope.get("department")
        dated = scope.get("start") or scope.get("end")
        corrections = review and row["issues"] and "labs" in fields
        pixels = review and row["pixels"] and {"episodeId","modalityCode","instanceSliceCount"} <= set(fields.get("images", ()))
        # 单科就诊目录不需要展开每条检验或构造患者主索引。
        if dept and not dated and "visits" in fields and not (corrections or pixels):
            n, = conn.execute("""SELECT count(*) FROM raw_visits v LEFT JOIN work_batches b
                ON b.tenant_id=v.tenant_id AND b.item_id=v.batch_id WHERE v.tenant_id=? AND v.dept_name=?
                AND v.channel!='ASSET' AND NOT coalesce(b.archived,0)""", (tid,dept)).fetchone()
            return n,0,0
        identity = "v.id,v.id_card,v.admit_date," if dated or corrections else ""
        visits = conn.execute(f"""SELECT {identity}v.syxh,v.channel,v.dept_name,b.archived
            FROM raw_visits v LEFT JOIN work_batches b ON b.tenant_id=v.tenant_id AND b.item_id=v.batch_id
            WHERE v.tenant_id=?""", (tid,))
        groups, unresolved = assignments(conn,tid,visits.fetchall()) if identity else ({None:visits},set())
        anchors, cases = {}, set()
        for digest, group in groups.items():
            offset = patient_offset(digest) if dated else 0
            for v in group:
                if (dept and v["dept_name"]!=dept) or (dated and not in_window(shift_date_str(v["admit_date"],offset),scope)):
                    continue
                key = v["syxh"]
                anchors[key] = offset, digest
                if "visits" in fields and v["channel"]!="ASSET" and not v["archived"]:
                    cases.add(key)

        def visible(key, day):
            return key in anchors and (not dated or in_window(shift_date_str(day,anchors[key][0]),scope))

        if len(cases)<len(anchors):
            for domain,table,column,mod,ident in (("labs","raw_labs","exam_date","LIS","lab_id"),
                    ("notes","raw_emr_docs","doc_date","EMR","doc_id"),("images","raw_pacs_series","study_date","PACS","pacs_id")):
                if domain not in fields:
                    continue
                date = "r."+column if dated else "NULL"
                for key, day in conn.execute(f"""SELECT DISTINCT r.syxh,{date} FROM {table} r
                        JOIN raw_visits v ON v.tenant_id=r.tenant_id AND v.syxh=r.syxh AND v.id_card=r.pat_id_card
                        LEFT JOIN work_batches b ON b.tenant_id=r.tenant_id AND b.item_id=r.batch_id
                        WHERE r.tenant_id=? AND NOT coalesce(b.archived,0) AND NOT EXISTS(
                        SELECT 1 FROM fusion_links f WHERE f.tenant_id=r.tenant_id AND f.modality=?
                        AND f.record_id=r.{ident} AND f.action='UNLINK')""",(tid,mod)):
                    if visible(key,day):
                        cases.add(key)
            if "slides" in fields:
                slides = {r[0] for r in conn.execute("""SELECT DISTINCT s.episode_id FROM pathology_slides s
                    LEFT JOIN work_batches b ON b.tenant_id=s.tenant_id AND b.item_id=s.batch_id
                    WHERE s.tenant_id=? AND NOT coalesce(b.archived,0)""",(tid,))}
                cases.update(k for k in anchors if episode_id(tid,k) in slides)
        issues = pixels_count = 0
        if corrections:
            hits = {}
            for ident,n,key,day,field,owner in conn.execute("""SELECT d.id,d.count,l.syxh,l.exam_date,
                    json_extract(c.detail,'$.change.field'),json_extract(c.detail,'$.change.owner')
                    FROM intake_decisions d JOIN intake_lab_corrections c ON c.tenant_id=d.tenant_id AND c.decision_id=d.id
                    JOIN raw_labs l ON l.tenant_id=d.tenant_id AND l.batch_id=d.batch_id AND l.lab_id=json_extract(c.detail,'$.change.lab')
                    JOIN raw_visits v ON v.tenant_id=l.tenant_id AND v.syxh=l.syxh AND v.id_card=l.pat_id_card
                    LEFT JOIN work_batches b ON b.tenant_id=d.tenant_id AND b.item_id=d.batch_id
                    WHERE d.tenant_id=? AND d.status='PENDING' AND d.kind='LAB_CORRECTION'
                    AND json_valid(c.detail) AND NOT coalesce(b.archived,0) AND NOT EXISTS(
                    SELECT 1 FROM fusion_links f WHERE f.tenant_id=l.tenant_id AND f.modality='LIS'
                    AND f.record_id=l.lab_id AND f.action='UNLINK')""",(tid,)):
                if field in fields["labs"] and visible(key,day):
                    ref = episode_id(tid,key)
                    if ref not in unresolved and owner==fingerprint([tid,ref,person(anchors[key][1])]):
                        hits[ident,n] = hits.get((ident,n),0)+1
            issues = sum(count==n for (_,n),count in hits.items())
        if pixels:
            pixels_count = sum(visible(key,day) for key,day in conn.execute("""SELECT p.syxh,p.study_date
                FROM pixel_jobs j JOIN raw_pacs_series p USING(tenant_id,pacs_id)
                JOIN raw_visits v ON v.tenant_id=p.tenant_id AND v.syxh=p.syxh AND v.id_card=p.pat_id_card
                LEFT JOIN work_batches b ON b.tenant_id=p.tenant_id AND b.item_id=p.batch_id
                WHERE j.tenant_id=? AND j.status='PENDING' AND p.storage_rel_path!='' AND NOT coalesce(b.archived,0)
                AND NOT EXISTS(SELECT 1 FROM fusion_links f WHERE f.tenant_id=p.tenant_id AND f.modality='PACS'
                    AND f.record_id=p.pacs_id AND f.action='UNLINK')""",(tid,)))
        return len(cases),issues,pixels_count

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
        scope = json.loads(r["scope"])
        extra = {}
        if live(r) and not limited and any(scope.get(k) for k in ("department","start","end")):
            count,issues,pixels = clinical(r,scope,review)
            r = dict(r,issues=issues,associations=0,pixels=pixels)
            extra["caseCount"] = count
        invalid = set()
        if live(r) and r["has_links"]:
            affected,invalid = link_summary(conn,r["tenant_id"],r["batch_id"])
            if affected and r["task_state"] in ("APPROVED","SUBMITTED"):
                r = dict(r,task_state="RETURNED")
        exports = sum(n for key,n in pending.get(r["tenant_id"],{}).items() if key not in invalid)
        result[r["tenant_id"]] = {
            "projectId": r["project_id"], "projectDuty": r["duty"], "projectStatus": r["state"],
            **extra, "projectStudy": "study" in scope["fields"],
            "authorization": r["status"], "available": live(r), "due": r["due"], "publishedCount": r["published"]-len(invalid),
            "stayScreen": live(r) and r["duty"] in ("OWNER", "RESEARCH") and r["task_state"]=="APPROVED"
                          and STAY_FIELDS.issubset(scope["fields"].get("labs", ())),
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
    if route.startswith("POST /empi/"):
        raise RequestError(403, "项目患者归属请在主索引纠错中提交并独立复核")
    if route.startswith("POST /archive/"):
        raise RequestError(403, "项目归档请按科研数据集版本办理")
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


def require_media(ctl, domain, key):
    """文件链接也要按当前项目授权核对实际就诊及检查日期。"""
    if not ctl.space:
        return
    from app.extraction import DETAIL
    from app.lab_pages import overview
    from app.reports import scope_for
    from app.stage_fields import project, visit_in_scope
    scope = scope_for(ctl)
    allowed = scope["fields"].get(domain, ())
    required = {"images":{"episodeId","modalityCode","instanceSliceCount"},
                "slides":{"episodeId","widthPx","heightPx"}, "notes":{"deidCleanText"}}
    if not required[domain].issubset(allowed):
        raise RequestError(403, "项目未获准查看此类文件")
    field, ident = DETAIL[domain]
    cache = ctl.view
    token = ("media",domain,ctl.space["scope"])
    if token not in cache:
        pages = overview(ctl)
        state = pages.state if pages else ctl.clinical_state()
        visible = (ep for ep in state["episodes"] if visit_in_scope(ep, scope))
        rows = project(ctl, visible, dict(scope, fields={domain:allowed}), "govern")
        cache[token] = {r[ident] for ep in rows for r in ep[field]}
    if key not in cache[token]:
        raise RequestError(404, "当前范围未找到此文件")


def clinical_view(ctl, state, *, deferred=False):
    """只裁剪项目的响应。治理、归属和发布仍使用完整校验结果。"""
    if not ctl.space:
        return state
    from app.extraction import DETAIL
    from app.lab_conditions import project_episode
    from app.reports import scope_for
    from app.stage_fields import project, visit_in_scope
    scope = scope_for(ctl)
    fields = scope["fields"]
    original = {e["episodeId"]:e for e in state["episodes"] if visit_in_scope(e,scope)}
    episodes = project(ctl, original.values(), scope, "govern", deferred=deferred)
    records = {}
    for ep in episodes:
        key = ep["episodeId"]
        for name in ("alignmentMethod","alignmentConfidence"):
            ep[name] = original[key][name]
        records[key] = {r[col] for attr,col in DETAIL.values() for r in ep[attr]}
        records[key].add(key)
    from app.qc_origin import DOMAIN
    issues, aliases = [], {}
    values = {"valueAsNumber","unitStd"} <= set(fields.get("labs", ()))
    for issue in state["qcIssues"]:
        key = issue["episodeId"]
        if key not in records or any(DOMAIN.get(m) not in fields for m in issue["modalitiesInvolved"].split("+")):
            continue
        row = dict(issue)
        if issue["recordKey"] == original[key]["rawSyxh"]:
            row.update(issueId=issue["issueId"].replace("QC_"+issue["recordKey"]+"_", "QC_"+key+"_", 1),
                       recordKey=key, issueDetail="请核对就诊来源和质控依据", rawConflictSnapshot="")
        elif issue["recordKey"] not in records[key]:
            continue
        if not values and row["ruleCode"] in ("DQD-PLAUS-029","LOINC-UNIT-008"):
            row.update(issueDetail="当前授权不含完整检验值和单位", rawConflictSnapshot="")
        aliases[row["issueId"]] = issue["issueId"]
        issues.append(row)
    people = {e["personId"] for e in episodes}
    index = {r["personId"]:dict(personId=r["personId"],reviewStatus=r["reviewStatus"],
                                hisPatCnt=0,lisSampleCnt=0,pacsStudyCnt=0)
             for r in state["empiRecords"] if r["personId"] in people}
    for ep in episodes:
        person = index[ep["personId"]]
        person["hisPatCnt"] += int(ep["_hasVisit"])
        person["lisSampleCnt"] += ep["lisMetricCount"]
        person["pacsStudyCnt"] += len(ep["pacsSeriesList"])
    images = {"DEID_"+r["imageOccurrenceId"] for e in episodes for r in e["pacsSeriesList"]}
    dicom = [dict(r, studyInstanceUid="") for r in state["dicomDeidRecords"] if r["recordId"] in images]
    return dict(state, episodes=[project_episode(e,scope) for e in episodes], qcIssues=issues,
                _issueKeys=aliases, empiRecords=list(index.values()), orphanRecords=[], dicomDeidRecords=dicom, archiveRecords=[])


def quality_view(ctl, state, *, deferred=False):
    """对外工单和可操作编号须对应获批的检验原码。完整质控计数仍用原投影。"""
    view = clinical_view(ctl, state, deferred=deferred)
    refs = {i["episodeId"] for i in view["qcIssues"] if "@" in i["ruleCode"]} if ctl.space else set()
    if not refs:
        return view
    by_visit = {ep["episodeId"]: {lab["measurementId"]:lab.get("localCode") for lab in ep["lisDetails"]}
                for ep in view["episodes"] if ep["episodeId"] in refs}
    issues, aliases = [], {}
    for issue in view["qcIssues"]:
        ref, key = issue["episodeId"], issue["recordKey"]
        local = issue["ruleCode"].partition("@")[2]
        if local:
            labs = by_visit[ref]
            if not (labs.get(key) == local or key == ref and local in labs.values()):
                continue
        issues.append(issue)
        aliases[issue["issueId"]] = view["_issueKeys"][issue["issueId"]]
    return dict(view, qcIssues=issues, _issueKeys=aliases)


def active_sources(index, sources):
    return {key for key in sources if key in index.items and index.items[key]["step"] == "ingest"
            and not index.items[key]["inactive"]}


def scoped_events(index, selected, refs, scope, *, fused=False):
    """只按任务来源和获批资料类型取数。内部行还须经字段投影才能返回明细。"""
    from app.extraction import DETAIL
    from app.stage_events import events

    hidden = {group:() for domain,(group,_) in DETAIL.items() if domain not in scope["fields"]}
    cases = index.x.cases
    rows = cases.values() if refs is None else (cases[k] for k in refs if k in cases)
    state = {"episodes":(dict(ep,**hidden) for ep in rows)}
    spec = scope if fused else dict(scope,variables=())
    return events(index.ctl,selected,refs,spec,state=state,fused=fused)


def inventory_view(index, selected, refs, scope, *, ready=False):
    """任务清单和项目统计共用。保留原质控、治理签名和原始成员。"""
    from copy import copy
    from app.extraction import DETAIL

    view = copy(index.x)
    fields = scope["fields"]
    view.cases = {}
    visible = set()
    flagged = {q["recordKey"] for q in view.state["qcIssues"]}
    for ep in scoped_events(index,selected,refs,scope):
        visit = ep["_hasVisit"] and "visits" in fields
        if not visit and not any(ep[group] for group,_ in DETAIL.values()):
            continue
        view.cases[ep["episodeId"]] = ep
        if visit:
            visible.update((ep["episodeId"],ep["rawSyxh"]))
        if flagged:
            for group,ident in DETAIL.values():
                visible.update(r[ident] for r in ep[group] if r[ident] in flagged)
    if ready and refs is not None and scope.get("variables"):
        # 常规资料足以计数时不展开病程。只为尚未计入的通过成员核验相关批次的原件。
        missing = (view.valid & refs) - view.cases.keys()
        if missing:
            batches = {b for key in missing for b in view.sources[key] if b in selected}
            for ep in scoped_events(index,batches,missing,scope,fused=True):
                if ep.get("course",{}).get("events"):
                    view.cases[ep["episodeId"]] = ep
    issues = [q for q in view.state["qcIssues"] if q["episodeId"] in view.cases and q["recordKey"] in visible]
    view.state = {"qcIssues":issues}
    view.flagged = {q["episodeId"] for q in issues if q["status"] in ("OPEN","QUARANTINED")}
    return view


def board(ctl, *, versions_only=False):
    from app.version_release import datasets
    from app.extraction import SCHEMA, limits, population
    s, conn, tid = ctl.space, ctl.conn, ctl.tid
    duty = s["duty"]
    scope = json.loads(s["scope"])
    if versions_only or duty == "READ":
        data = {"projects":[], "assets":[], "releaseDetails":ctl.summary(), "version":ctl.release["version"]}
    else:
        index = ProjectIndex(ctl)
        data = index.board()
    project = next(iter(data["projects"]), None)
    if project and live(s) and duty!="RESEARCH" and not ctl.oncology and "study" not in scope["fields"]:
        spec = limits(scope)
        fields = spec["fields"]

        # 全项目汇总也只补入已经复核的独立病程，不重复读取时刻原件。
        approved = {}

        def inventory(sources, refs=None):
            selected = active_sources(index,sources)
            view = inventory_view(index,selected,refs,spec,ready=project["ready"])
            if refs is None:
                for key,ep in approved.items():
                    view.cases.setdefault(key,ep)
            elif project["ready"] and spec.get("variables"):
                approved.update((k,ep) for k,ep in view.cases.items() if ep.get("course"))
            counts = view.coverage(sources=sources)
            if spec["department"] or spec["start"] or spec["end"]:
                counts["unlinked"] = 0
            else:
                domains = {"LIS":"labs","EMR":"notes","PACS":"images"}
                counts["unlinked"] = sum(o["batchId"] in selected and domains.get(o["modality"]) in fields
                                         for o in index.x.state["orphanRecords"])
            return counts

        gid = project["governanceId"]
        same = False
        if gid in index.items:
            refs = index.catalog.refs[gid]
            if project["referenceId"]:
                refs = refs.intersection(index.catalog.refs.get(project["referenceId"],()))
            sources = index.items[gid]["sources"]
            project["inventory"] = inventory(sources,refs)
            same = set(sources)==index.x.imports.keys() and refs==index.x.cases.keys()
        data["inventory"] = project["inventory"].copy() if same else inventory(index.x.imports)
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
