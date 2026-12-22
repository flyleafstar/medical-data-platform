"""科研 API 的身份验证与权限检查。只有 Java 网关向环回地址转发可信身份。"""
from __future__ import annotations

import hmac
import json
import re
import sqlite3
from http import HTTPStatus
from urllib.parse import unquote, parse_qs, urlparse

from app.crypto_utils import sm3_hex, now_str
from app.dataset_service import list_research_datasets, published_episode
from app.fusion_service import compute_tenant_multimodal_state
from app.governance import Actor, Controls, RequestError
from app.ingestion_service import MAX_UPLOAD_BYTES
from app.pilot_bridge import check_sources, import_pilot_records
from app.search_service import execute_multimodal_search
from app.seed import DEFAULT_TENANT_ID
from app import batch_service, oncology_service


def identity(headers) -> Actor:
    role = headers.get("X-Research-Role")
    uid = headers.get("X-Research-User", "").strip()
    name = unquote(headers.get("X-Research-Name", "")).strip()
    if not uid or role not in ("ADMIN", "OPERATOR", "REVIEWER", "VIEWER") or not name:
        raise RequestError(401, "缺少有效的网关身份")
    return Actor(uid, role, name)


class ResearchRoutes:
    """接入上游 HTTP 业务路由。数据库成功提交之后再写客户端响应。"""

    def _send_envelope(self, data, status=HTTPStatus.OK, message="OK"):
        if status >= 400:
            raise RequestError(status, message)
        self.result = data
        self.response = self._envelope(data, status, message)

    def _envelope(self, data, status, message):
        payload = {
            "code": int(status), "message": message, "data": data,
            "sm3TraceId": sm3_hex(f"{now_str()}|{self.path}|{status}")[:24],
        }
        return status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", None

    def _send_download(self, raw, filename, content_type):
        self.response = 200, raw, content_type, filename

    def _send_binary_inline(self, raw, content_type):
        self.response = 200, raw, content_type, None

    def _tenant_id(self):
        return self.tid

    def _read_body(self):
        return self.body

    def _read_json(self):
        value = json.loads(self.body.decode("utf-8")) if self.body else {}
        if not isinstance(value, dict):
            raise RequestError(400, "请提交 JSON 对象")
        # 旧页面可能携带演示人员姓名，服务端始终采用已登录账号。
        for field in ("operator", "reviewedBy", "operatorId", "createdBy"):
            if field in value:
                value[field] = self.actor.name
        return value

    def _workspaces(self):
        workspaces = self.service.list_workspaces()
        for w in workspaces:
            tid = w["tenantId"]
            if self.actor.role == "VIEWER":
                w.update(description="", ownerName="")
            if not check_sources(self.service.db, tid, self.sources):
                w.update(caseCount=0, datasetCount=0, sourceUnavailable=True)
            elif self.actor.role == "VIEWER":
                release = self.conn.execute("SELECT status FROM workspace_releases WHERE tenant_id=?", (tid,)).fetchone()
                if not release or release[0] != "PUBLISHED":
                    w.update(caseCount=0, datasetCount=0)
                elif not w.get("oncologyStudy"):
                    episodes = compute_tenant_multimodal_state(self.conn, tid)["episodes"]
                    ids = {ep["episodeId"] for ep in episodes if ep["crossModalQcStatus"] == "PASS"}
                    datasets = list_research_datasets(self.service.db, tid)
                    w.update(caseCount=len(ids), datasetCount=sum(
                        bool(d["episodeIds"]) and set(d["episodeIds"]) <= ids for d in datasets
                    ))
            else:
                release = self.conn.execute("SELECT status,version FROM workspace_releases WHERE tenant_id=?",
                                            (tid,)).fetchone()
                row = self.conn.execute("""SELECT count(DISTINCT p.project_id),
                       count(CASE WHEN t.assignee_id=? AND t.state IN ('ASSIGNED','WORKING','RETURNED') THEN 1 END),
                       count(CASE WHEN t.state='SUBMITTED' AND t.assignee_id<>? THEN 1 END)
                       FROM research_projects p LEFT JOIN project_tasks t
                       ON t.tenant_id=p.tenant_id AND t.project_id=p.project_id AND t.kind='govern'
                       WHERE p.tenant_id=? AND p.state='ACTIVE'""", (self.actor.id, self.actor.id, tid)).fetchone()
                downloads = self.conn.execute("SELECT sum(download_count) FROM controlled_exports WHERE tenant_id=?",
                                              (tid,)).fetchone()
                w.update(projectCount=row[0], myTaskCount=row[1], reviewCount=row[2] if self.actor.reviewer else 0,
                         downloadCount=downloads[0] or 0, releaseStatus=release[0] if release else "DRAFT",
                         releaseVersion=release[1] if release else 1)
        return workspaces

    def _viewer_data(self):
        if not self.control.published:
            return [], []
        state = compute_tenant_multimodal_state(self.conn, self.tid)
        episodes = [published_episode(ep) for ep in state["episodes"] if ep["crossModalQcStatus"] == "PASS"]
        valid_ids = {ep["episodeId"] for ep in episodes}
        datasets = [self._viewer_dataset(ds) for ds in list_research_datasets(self.service.db, self.tid)
                    if self.control.dataset_visible(ds, valid_ids)]
        return episodes, datasets

    @staticmethod
    def _viewer_dataset(ds):
        visible = {k: v for k, v in ds.items() if k not in ("projectId", "projectTitle", "retained")}
        return {**visible, "description": "", "filterCriteria": {}, "createdBy": ""}

    def _viewer_route(self, route):
        if route == "GET /bootstrap":
            # 空数组须完整覆盖上个库的前端缓存，不能仅省略字段。
            result = {key: [] for key in (
                "connections", "importBatches", "mappingTemplates", "orphanRecords", "fusionPolicies", "qcRules",
                "qcIssues", "conceptMappings", "empiRecords", "dicomDeidRecords", "vaultApprovals", "archiveRecords",
                "auditLogs",
            )}
            episodes, datasets = self._viewer_data()
            result.update(tenantId=self.tid, workspaces=self._workspaces(), episodes=episodes, datasets=datasets)
            self._send_envelope(result)
            return
        if not self.control.published:
            raise RequestError(403, "该科研库尚未发布，或已撤回")
        if route == "POST /cdr/multimodal-search":
            req = self._read_json()
            req["includeBlocked"] = False
            result = execute_multimodal_search(self.service.db, self.tid, req, published_only=True)
            self._send_envelope(result)
            return
        if route == "GET /datasets":
            self._send_envelope(self._viewer_data()[1])
            return
        m = re.fullmatch(r"GET /datasets/([^/]+)", route)
        if m:
            ds = self.control.check_dataset(unquote(m.group(1)))
            ds["samples"] = [published_episode(ep) for ep in ds["samples"]]
            self._send_envelope(self._viewer_dataset(ds))
            return
        raise RequestError(403, "查询账号只能查看已发布且通过质控的记录")

    def _route(self):
        service, tid = self.service, self.tid
        route = self.command + " " + self.endpoint
        if route == "GET /workspaces":
            self._send_envelope(self._workspaces())
            return
        ctl = self.control = Controls(service.db, self.conn, tid, self.actor)
        if not check_sources(service.db, tid, self.sources):
            raise RequestError(409, "关联的单院批次已撤回或版本变化，已停止访问该科研库。请切换其他科研库")
        if self.endpoint.split("/")[1] in ("annotations", "preannotation") or self.endpoint in (
            "/oncology/annotations", "/batches/queue", "/batches/confirm", "/projects/dispatch"
        ):
            raise RequestError(410, "此功能已停用，请刷新页面进入治理与融合工作台")
        if self.endpoint.split("/")[:3] == ["", "governance", "concepts"] and self.command != "GET":
            raise RequestError(410, "旧版写入已关闭，请在数据标准中提交映射复核")
        if route == "GET /release":
            self._send_envelope(ctl.summary())
            return
        if route in ("POST /release/publish", "POST /release/revoke"):
            self._send_envelope(ctl.review_release(route.endswith("/publish"), self._read_json()))
            return
        if route == "GET /exports":
            self._send_envelope(ctl.list_exports())
            return
        if route == "POST /exports":
            self._send_envelope(ctl.create(self._read_json()))
            return
        m = re.fullmatch(r"POST /exports/([a-f0-9]{32})/(download|review|revoke)", route)
        if m:
            result = ctl.act(m.group(1), m.group(2), self._read_json())
            if m.group(2) == "download":
                self._send_download(*result)
            else:
                self._send_envelope(result)
            return
        if re.fullmatch(r"GET /datasets/[^/]+/export", route):
            raise RequestError(403, "直接导出已关闭，请从科研数据集申请受控导出")
        if route in ("POST /ingestion/sync", "POST /vault/approvals"):
            raise RequestError(403, "旧版同步及身份复原已关闭，增量接入请使用院内只读视图")
        if self.endpoint == "/projects" or self.endpoint.startswith("/projects/"):
            from app.project_service import route_project
            delegate = (self.headers.get("X-Project-User", ""), unquote(self.headers.get("X-Project-Name", "")))
            result = route_project(ctl, route, self._read_json(), delegate)
            if route == "GET /projects":
                result.update(tenantId=tid, workspaces=self._workspaces())
            self._send_envelope(result)
            return
        if self.endpoint == "/batches" or self.endpoint.startswith("/batches/"):
            self._send_envelope(batch_service.route(ctl, route, self._read_json()))
            return
        if self.endpoint.startswith("/snapshots/"):
            from app.snapshots import handle
            self._send_envelope(handle(ctl, route, self._read_json()))
            return
        if self.endpoint.startswith("/oncology/"):
            oncology_service.route(self, route, ctl.oncology)
            return
        if ctl.oncology and route != "POST /workspaces":
            if route in ("GET /bootstrap", "GET /catalog"):
                datasets = []
                if self.actor.role != "VIEWER" or ctl.published:
                    for ds in list_research_datasets(service.db, tid):
                        # The patient list is paged separately. Avoid returning 25,000 identifiers on login.
                        if self.actor.role == "VIEWER":
                            ds = self._viewer_dataset(ds)
                        datasets.append({**ds, "episodeIds": [], "splits": {}})
                self._send_envelope({"tenantId": tid, "workspaces": self._workspaces(), "datasets": datasets,
                                     "releaseDetails": ctl.summary()})
                return
            if route == "GET /audit/verify" and self.actor.reviewer:
                self._send_envelope(service.verify_audit_chain(tid))
                return
            if route == "GET /datasets" and (self.actor.role != "VIEWER" or ctl.published):
                result = list_research_datasets(service.db, tid)
                self._send_envelope([self._viewer_dataset(d) for d in result] if self.actor.role=="VIEWER" else result)
                return
            raise RequestError(403, "请通过全病程专题库处理数据，禁止混入其他来源")
        if route in ("GET /catalog", "POST /records", "POST /records/episode"):
            from app.records import handle
            result = handle(ctl, route, self._read_json())
            if route == "GET /catalog":
                result["workspaces"] = self._workspaces()
                if self.actor.role == "VIEWER":
                    result["datasets"] = [self._viewer_dataset(ds) for ds in result["datasets"]]
            self._send_envelope(result)
            return
        if self.actor.role == "VIEWER":
            self._viewer_route(route)
            if route == "POST /cdr/multimodal-search":
                ctl.audit("SEARCH", tid, {"version": ctl.release["version"]})
            return
        if self.endpoint.split("/")[1] == "feeds":
            from app.incremental import handle
            self._send_envelope(handle(ctl, route, self._read_json()))
            return
        if self.endpoint.split("/")[1] == "identity":
            from app.identity import handle
            self._send_envelope(handle(ctl, route, self._read_json()))
            return
        if self.endpoint.startswith("/standards/"):
            from app.standards import handle
            self._send_envelope(handle(ctl, route, self._read_json()))
            return
        if route in ("GET /bootstrap", "GET /qc/catalog"):
            result = service.get_bootstrap_state(tid, quality_only=route == "GET /qc/catalog")
            result["workspaces"] = self._workspaces()
            if route == "GET /bootstrap" and not self.actor.reviewer:
                result.update(auditLogs=[], vaultApprovals=[])
            self._send_envelope(result)
            return
        if self.endpoint.startswith(("/audit/", "/vault/")) and not self.actor.reviewer:
            raise RequestError(403, "需要审核权限")
        if route == "GET /qc/preview":
            from app.quality_checks import preview
            state = compute_tenant_multimodal_state(self.conn, tid)
            self._send_envelope({"version":ctl.release["version"], "checks":preview(state["episodes"])})
            return
        if self.command == "GET":
            self._route_GET()
            return
        if route in ("POST /cdr/multimodal-search", "POST /deid/preview", "POST /ingestion/preview-headers"):
            self._route_POST()
            if route == "POST /cdr/multimodal-search":
                ctl.audit("SEARCH", tid, {"version": ctl.release["version"]})
            return
        if not self.actor.editor:
            raise RequestError(403, "需要科研库编辑权限")
        if route == "POST /bridge/import-published":
            if ctl.sample:
                raise RequestError(409, "请在非示例科研库导入单院批次")
            result = import_pilot_records(service.db, tid, self._read_json(), self.actor.name)
            if not check_sources(service.db, tid, self.sources):
                raise RequestError(409, "来源批次版本已失效")
            if not result["duplicate"]:
                ctl.changed(self.endpoint)
            self._send_envelope(result)
            return
        if self.command == "PUT" and self.endpoint.startswith("/workspaces/"):
            if unquote(self.endpoint.removeprefix("/workspaces/")) != tid:
                raise RequestError(403, "请先切换至要修改的科研库")
        if route == "POST /workspaces":
            result = service.create_workspace(self._read_json())
            self._send_envelope(result)
            return
        getattr(self, "_route_" + self.command)()
        ctl.changed(self.endpoint)

    def _dispatch(self):
        parsed = urlparse(self.path)
        self.endpoint = parsed.path.removeprefix("/api/v1")
        supplied = self.headers.get("X-Research-Token", "").encode("utf-8")
        if not hmac.compare_digest(self.gateway_secret, supplied):
            raise RequestError(401, "请通过院内工作台登录")
        if not parsed.path.startswith("/api/v1/") or parsed.params:
            raise RequestError(404, "接口不存在")
        if self.endpoint == "/health" and self.command == "GET":
            self._send_envelope({"status": "UP", "engine": "SQLite3 + Python3 + SM3"})
            return
        self.actor = identity(self.headers)
        tenant = self.headers.get("X-LingShu-Tenant")
        q_tenants = parse_qs(parsed.query).get("tenantId", [])
        if len(q_tenants) > 1 or (tenant and q_tenants and tenant != q_tenants[0]):
            raise RequestError(403, "请求的科研库与当前选择不一致")
        self.tid = tenant or (q_tenants[0] if q_tenants else DEFAULT_TENANT_ID)
        self.sources = self.headers.get("X-Pilot-Published", "")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 <= size <= MAX_UPLOAD_BYTES + 8 * 1024 * 1024:
            raise RequestError(413, "请求体超过限制")
        self.body = self.rfile.read(size)
        if len(self.body) != size:
            raise RequestError(400, "请求体传输不完整")
        with self.service.db.request_transaction(self.actor) as self.conn:
            self._route()

    def _handle(self):
        try:
            self._dispatch()
        except (RequestError, ValueError, sqlite3.IntegrityError, TypeError, KeyError) as exc:
            if isinstance(exc, RequestError):
                status, message = exc.status, str(exc)
            elif isinstance(exc, ValueError) and not isinstance(exc, (json.JSONDecodeError, UnicodeError)):
                status, message = 400, str(exc)
            else:
                status, message = 400, "请求内容无法处理，请检查文件、字段或记录编号"
            self.response = self._envelope(None, status, message)
        except Exception as exc:
            self.log_error("research request failed (%s)", type(exc).__name__)
            self.response = self._envelope(None, 500, "科研服务处理失败，未保存本次操作")
        status, raw, content_type, filename = self.response
        if status >= 400 and hasattr(self, "control"):
            with self.service.db.request_transaction(self.actor) as conn:
                self.service.db.append_audit(conn, self.tid, "RESEARCH", "REQUEST_DENIED", self.command,
                                             self.actor.name, {"status": int(status)})
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        self.send_header("Content-Type", content_type)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PUT = do_DELETE = _handle
