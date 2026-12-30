"""使用临时数据库和真实环回 HTTP 验证科研工作空间及受控下载。"""
from __future__ import annotations

import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
from urllib.parse import quote
from urllib.request import Request, urlopen
import uuid
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.server import ResearchPlatformService, ReusableThreadingHTTPServer, make_request_handler
from app.seed import DEFAULT_TENANT_ID
from app.db import verify_pilot_binding

ADMIN = ("admin", "ADMIN")
OP = ("op", "OPERATOR")
A = ("reviewer-a", "REVIEWER")
B = ("reviewer-b", "REVIEWER")
VIEW = ("viewer", "VIEWER")
OTHER = ("other", "VIEWER")
EMPTY = "DOC_LUNG_COHORT"


class ResearchApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.svc = ResearchPlatformService(root / "research.sqlite3", root / "uploads")
        self.addCleanup(self.svc.db.close_reader)
        self.secret = secrets.token_urlsafe(32)
        http = ReusableThreadingHTTPServer(("127.0.0.1", 0), make_request_handler(self.svc, self.secret))
        self.base = f"http://127.0.0.1:{http.server_port}/api/v1"
        t = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        t.start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)

    def api(self, who, path, data=None, *, status=200, tid=DEFAULT_TENANT_ID, extra=None, method=None):
        headers = {"X-Research-Token": self.secret, "Content-Type": "application/json"}
        if tid:
            headers["X-LingShu-Tenant"] = tid
        if who:
            headers.update({"X-Research-Role": who[1], "X-Research-User": who[0],
                            "X-Research-Name": quote("验收 " + who[0])})
        headers.update(extra or {})
        body = json.dumps(data).encode() if data is not None else None
        req = Request(self.base + path, data=body, headers=headers, method=method)
        try:
            response = urlopen(req, timeout=8)
        except urllib.error.HTTPError as exc:
            response = exc
        with response as r:
            raw = r.read()
            if status is not None:
                self.assertEqual(r.status, status, raw[:250])
            self.assertEqual(r.headers.get("Connection"), "close")
            self.assertNotIn("Access-Control-Allow-Origin", r.headers)
            if "application/json" not in r.headers["Content-Type"]:
                return raw
            result = json.loads(raw)
            self.assertEqual(result["code"], r.status)
            return result["data"] if r.status == 200 else r.status

    def prepare(self):
        ds = self.api(OP, "/datasets", {"name": "仅测试", "versionTag": "v1", "operator": "伪造"})
        rel = self.api(A, "/release")
        self.assertTrue(rel["canPublish"])
        self.api(A, "/release/publish", {"version": rel["version"], "comment": "只发布质控通过的记录"})
        return ds

    def request(self, ds, fmt="csv"):
        return self.api(VIEW, "/exports", {"datasetId": ds["datasetId"], "purpose": "集成检查",
                                           "format": fmt, "expiresInHours": 1, "maxDownloads": 1})

    def approve(self, eid):
        for user in (A, B):
            self.api(user, f"/exports/{eid}/review", {"decision": "APPROVE", "comment": "核对完成"})

    def test_internal_only_and_context_bound(self):
        self.api(None, "/health", extra={"X-Research-Token": ""}, status=401)
        self.assertEqual(self.api(None, "/health")["status"], "UP")
        self.api(None, "/bootstrap", status=401)
        self.api(OP, "/bootstrap", tid="UNKNOWN", status=404)
        self.api(OP, "/bootstrap?tenantId=DOC_LUNG_COHORT", status=403)
        self.api(OP, "/workspaces/OTHER", {}, method="PUT", status=403)
        self.api(A, "/ingestion/upload", {}, status=403)
        self.api(OP, "/ingestion/sync", {}, status=403)
        self.api(ADMIN, "/vault/approvals", {}, status=403)
        self.api(ADMIN, "/annotations/interop/export", status=410)
        self.api(OP, "/datasets/foo/export?format=zip", status=403)
        self.api(VIEW, "/pacs/series/PACS_001/dicom", status=403)
        self.assertEqual(self.api(OP, "/bootstrap?tenantId=" + EMPTY, tid=None)["episodes"], [])

    def test_only_valid_episodes_are_visible_after_independent_release(self):
        before = self.api(VIEW, "/bootstrap")
        self.assertEqual(before["episodes"], [])
        self.assertEqual(before["auditLogs"], [])
        self.api(VIEW, "/cdr/multimodal-search", {}, status=403)
        self.api(VIEW, "/annotations/workspace", status=410)
        self.api(VIEW, "/datasets", status=403)
        self.api(ADMIN, "/datasets", {"name": "审核限制"})
        self.api(OP, "/datasets", {"name": "第二次修改"})
        rel = self.api(ADMIN, "/release")
        self.assertFalse(rel["canPublish"])
        self.assertGreater(rel["blockedRows"], 0)
        body = {"version": rel["version"], "comment": "独立审核"}
        self.api(ADMIN, "/release/publish", body, status=403)
        self.api(A, "/release/publish", {**body, "version": 1}, status=409)
        self.api(A, "/release/publish", body)
        after = self.api(VIEW, "/bootstrap")
        ids = {e["episodeId"] for e in after["episodes"]}
        self.assertEqual(len(ids), rel["validRows"])
        self.assertTrue(all("rawSyxh" not in e and "lineageTrace" not in e for e in after["episodes"]))
        self.assertEqual(after["importBatches"], [])
        search = self.api(VIEW, "/cdr/multimodal-search", {"includeBlocked": True})
        self.assertEqual(ids, {e["episodeId"] for e in search["items"]})
        self.assertTrue(all(e["crossModalQcStatus"] == "PASS" for e in search["items"]))
        self.api(VIEW, "/fusion/state", status=403)
        self.api(VIEW, "/ingestion/batches", status=403)
        self.api(VIEW, "/pacs/series/PACS_001/dicom", status=403)
        self.api(VIEW, "/datasets", {"name": "只读"}, status=403)

    def test_invalid_dataset_selection_and_other_workspace_denied(self):
        state = self.api(OP, "/bootstrap")
        bad = next(e for e in state["episodes"] if e["crossModalQcStatus"] != "PASS")
        for eid in (bad["episodeId"], "UNKNOWN"):
            self.api(OP, "/datasets", {"episodeIds": [eid]}, status=400)
        self.assertEqual(self.api(OP, "/datasets"), [])
        self.api(OP, "/datasets", {"episodeIds": [state["episodes"][0]["episodeId"]]}, tid=EMPTY, status=400)
        self.api(A, "/release/publish", {"version": 1, "comment": "空库"}, tid=EMPTY, status=403)
        self.api(OP, "/datasets/unknown/export", status=403)
        self.api(ADMIN, "/pacs/series/unknown/dicom", status=404)
        self.api(ADMIN, "/pathology/slides/unknown/image", tid=EMPTY, status=404)

    def test_approval_and_concurrent_quota(self):
        ds = self.prepare()
        self.assertEqual(ds["createdBy"], "验收 op")
        job = self.request(ds)
        eid = job["id"]
        download = f"/exports/{eid}/download"
        review = f"/exports/{eid}/review"
        body = {"decision": "APPROVE", "comment": "核对字段"}
        self.assertFalse(job["canDownload"])
        self.api(VIEW, review, body, status=403)
        self.assertEqual(self.api(A, review, body)["status"], "PENDING_SECOND")
        self.api(A, review, body, status=403)
        self.api(VIEW, download, {}, status=403)
        self.assertEqual(self.api(B, review, body)["status"], "APPROVED")
        self.api(OTHER, download, {}, status=403)
        self.api(ADMIN, download, {}, status=403)
        self.assertEqual(self.api(OTHER, "/exports"), [])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.api(VIEW, download, {}, status=None), range(2)))
        self.assertIn(403, results)
        raw = next(r for r in results if isinstance(r, bytes))
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(hashlib.sha256(raw).hexdigest(), job["fileHash"])
        self.assertEqual(self.api(VIEW, "/exports")[0]["downloadCount"], 1)
        self.assertTrue(self.api(A, "/audit/verify")["valid"])
        logs = self.api(A, "/audit/logs")
        self.assertFalse(any(x["operatorName"] == "伪造" for x in logs))
        self.assertTrue(any(x["operatorName"] == "验收 viewer" and x["actionCode"] == "EXPORT_DOWNLOAD" for x in logs))

    def test_dataset_exports_locked_to_requested_artifact(self):
        ds = self.prepare()
        for fmt in ("zip", "jsonl"):
            job = self.request(ds, fmt)
            self.approve(job["id"])
            raw = self.api(VIEW, f"/exports/{job['id']}/download", {"format": "csv"})
            self.assertEqual(job["fileHash"], hashlib.sha256(raw).hexdigest())
            if fmt == "zip":
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    self.assertEqual(json.loads(z.read("manifest.json"))["datasetId"], ds["datasetId"])
                    self.assertFalse(any(s.endswith(".dcm") for s in z.namelist()))
            else:
                self.assertEqual(json.loads(raw.splitlines()[0])["dataset_id"], ds["datasetId"])

    def test_recomputing_or_saving_unchanged_inputs_keeps_release_and_download(self):
        with self.svc.db.session() as c:
            c.execute("UPDATE fusion_policies SET updated_at='2020-01-01 00:00:00' WHERE tenant_id=?", (DEFAULT_TENANT_ID,))
        ds = self.prepare()
        job = self.request(ds)
        self.approve(job["id"])
        published = self.api(A, "/release")
        self.api(VIEW, "/fusion/execute", {}, status=403)
        policies = self.api(OP, "/bootstrap")["fusionPolicies"]
        for path, data, method in (("/fusion/execute", {}, "POST"),
                                   ("/fusion/policies", policies[0], "POST"),
                                   ("/workspaces/"+DEFAULT_TENANT_ID, {}, "PUT")):
            with self.subTest(path=path):
                self.api(OP, path, data, method=method)
                self.assertEqual(self.api(A, "/release"), published)
                self.assertEqual(self.api(VIEW, "/exports")[0]["status"], "APPROVED")
        self.assertTrue(self.api(VIEW, f"/exports/{job['id']}/download", {}))
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT updated_at FROM fusion_policies WHERE policy_id=?",
                                       (policies[0]["policyId"],)).fetchone()[0], "2020-01-01 00:00:00")
        self.assertTrue(self.svc.verify_audit_chain(DEFAULT_TENANT_ID)["valid"])

    def test_same_second_policies_keep_distinct_departments_and_windows(self):
        with patch("app.server.now_str", return_value="2026-01-01 12:00:00"):
            for dept, days in (("呼吸专科", 0), ("免疫专科", 180)):
                policies = self.api(OP, "/fusion/policies", dict(episodeType="同一病种", deptMatchHint=dept,
                                                                   lisWindowPreDays=days))
        by_dept = {p["deptMatchHint"]:p for p in policies if p["episodeType"]=="同一病种"}
        self.assertEqual(len(by_dept), 2)
        changed = dict(by_dept["呼吸专科"], lisWindowPreDays=4)
        updated = self.api(OP, "/fusion/policies", changed)
        self.assertIn(changed, updated)
        self.assertIn(by_dept["免疫专科"], updated)
        self.assertEqual(len(updated), len(policies))

    def test_changing_a_window_or_workspace_still_reopens_review(self):
        job = self.request(self.prepare())
        self.approve(job["id"])
        before = self.api(A, "/release")
        policy = self.api(OP, "/bootstrap")["fusionPolicies"][0]
        self.api(OP, "/fusion/policies", dict(policy, lisWindowPreDays=policy["lisWindowPreDays"]+1))
        after = self.api(A, "/release")
        self.assertEqual((after["version"], after["status"]), (before["version"]+1, "DRAFT"))
        self.api(VIEW, f"/exports/{job['id']}/download", {}, status=409)
        self.api(OP, "/workspaces/"+DEFAULT_TENANT_ID, {"description":"已更改的范围说明"}, method="PUT")
        self.assertEqual(self.api(A, "/release")["version"], after["version"]+1)

    def test_mutation_or_withdrawal_invalidates_approval_and_visibility(self):
        ds = self.prepare()
        job = self.request(ds, "zip")
        self.approve(job["id"])
        self.api(OP, "/datasets", {"name": "新版本"})
        self.assertFalse(self.api(VIEW, "/bootstrap")["episodes"])
        self.api(VIEW, f"/exports/{job['id']}/download", {}, status=409)
        self.api(VIEW, f"/datasets/{ds['datasetId']}", status=403)
        rel = self.api(A, "/release")
        self.api(A, "/release/publish", {"version": rel["version"], "comment": "新版本核对"})
        self.assertEqual(self.api(VIEW, "/exports")[0]["status"], "REVOKED")
        new = self.request(ds)
        self.approve(new["id"])
        self.api(A, "/release/revoke", {"version": rel["version"], "comment": "撤回"})
        self.api(VIEW, f"/exports/{new['id']}/download", {}, status=409)
        self.assertFalse(self.api(VIEW, "/bootstrap")["episodes"])

    def test_pre_upgrade_exports_retain_receipts_but_require_a_new_request(self):
        from unittest.mock import patch
        ds = self.prepare()
        with patch("app.governance.EXPORT_SCHEMA", "old"):
            approved = self.request(ds, "zip")
            self.approve(approved["id"])
            pending = self.request(ds, "jsonl")
        rows = self.api(A, "/exports")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(x["legacyFormat"] and not x["canReview"] for x in rows))
        self.assertFalse(any(x["canDownload"] for x in self.api(VIEW, "/exports")))
        self.api(VIEW, f"/exports/{approved['id']}/download", {}, status=409)
        self.api(A, f"/exports/{pending['id']}/review", {"decision": "APPROVE", "comment": "旧文件"}, status=409)
        self.api(A, f"/exports/{pending['id']}/revoke", {"reason": "旧版停用"})
        fresh = self.request(ds, "zip")
        self.approve(fresh["id"])
        self.assertTrue(self.api(VIEW, f"/exports/{fresh['id']}/download", {}))
        self.assertTrue(self.api(A, "/audit/verify")["valid"])

    def test_rejection_expiry_revocation_and_artifact_integrity(self):
        ds = self.prepare()
        revoked = self.request(ds)
        self.api(OTHER, f"/exports/{revoked['id']}/revoke", {"reason": "驳回"}, status=403)
        self.api(VIEW, f"/exports/{revoked['id']}/revoke", {"reason": "申请人取消"})
        rejected = self.request(ds)
        self.api(A, f"/exports/{rejected['id']}/review", {"decision": "REJECT", "comment": "超出用途"})
        expired = self.request(ds)
        with self.svc.db.session() as conn:
            conn.execute("UPDATE controlled_exports SET expires_at='2000-01-01' WHERE id=?", (expired["id"],))
        self.assertEqual({e["status"] for e in self.api(VIEW, "/exports")}, {"REVOKED", "REJECTED", "EXPIRED"})
        for item in (revoked, rejected, expired):
            self.api(VIEW, f"/exports/{item['id']}/download", {}, status=409)
        damaged = self.request(ds)
        self.approve(damaged["id"])
        with self.svc.db.session() as conn:
            conn.execute("UPDATE controlled_exports SET artifact=? WHERE id=?", (b"bad", damaged["id"]))
        self.api(VIEW, f"/exports/{damaged['id']}/download", {}, status=409)
        self.assertEqual(self.api(VIEW, "/exports")[0]["downloadCount"], 0)

    def test_legacy_payload_preserved_at_rest_not_in_new_api_or_any_download(self):
        ep = next(e for e in self.api(OP, "/bootstrap")["episodes"]
                  if e["crossModalQcStatus"] == "PASS" and e["emrNotes"])
        marker = "LEGACY_PRIVATE_VALUE"
        with self.svc.db.session() as db:
            db.execute("""CREATE TABLE annotation_tasks(tenant_id,episode_id,person_id,task_id,
                          doc_id,stage,final_spans_json,note,updated_at)""")
            db.execute("""INSERT INTO annotation_tasks
                (tenant_id,episode_id,person_id,task_id,doc_id,stage,final_spans_json,note,updated_at)
                VALUES(?,?,?,'LEGACY_TASK',?,'APPROVED',?,?,'2024-01-01')""",
                (DEFAULT_TENANT_ID,ep["episodeId"],ep["personId"],ep["emrNotes"][0]["noteChunkId"],
                 json.dumps([{"label":marker,"start":0,"end":1}]),marker))
        ds = self.prepare()
        for who in (OP,VIEW,ADMIN):
            for data in (self.api(who,"/bootstrap"), self.api(who,"/datasets/"+ds["datasetId"]),
                         self.api(who,"/cdr/multimodal-search",{})):
                self.assertNotIn(marker, json.dumps(data))
                for field in ("annotationSummary","extractedEntities","annotationStage","imageFeatures"):
                    self.assertNotIn(field, json.dumps(data))
        for fmt in ("csv","jsonl","zip"):
            eid = self.request(ds,fmt)["id"]
            self.approve(eid)
            raw = self.api(VIEW, f"/exports/{eid}/download", {})
            if fmt=="zip":
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    self.assertEqual(set(archive.namelist()),{"manifest.json","episodes.jsonl",
                                      "cohort_wide_table.csv","README_DATA_DICTIONARY.md"})
                    raw = b"".join(archive.read(name) for name in archive.namelist())
            for bad in (marker.encode(),b"roi_count",b"annotation",b"imageFeatures",b"extractedEntities",
                        b"storage_rel_path",b"sourceImages"):
                self.assertNotIn(bad,raw)
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT note FROM annotation_tasks").fetchall()[0][0],marker)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM annotation_tasks").fetchone()[0],1)

    def test_retired_routes_deny_writes_without_reopening_workspace(self):
        self.prepare()
        before = self.api(OP, "/release")
        for verb, route in (
            ("GET","/preannotation/engines"), ("PUT","/preannotation/engines/m"),
            ("POST","/preannotation/engines/m/probe"),("POST","/preannotation/segment-image"),
            ("POST","/annotations/tasks/x/ai-prelabel"), ("GET","/annotations/tasks/x/pages/1"),
            ("POST","/annotations/tasks/x"), ("POST","/annotations/interop/import"),
            ("POST","/annotations/rois"), ("DELETE","/annotations/rois/x"),
            ("POST","/annotations/pathology"), ("DELETE","/annotations/pathology/x"),
            ("POST","/projects/dispatch"), ("POST","/batches/confirm"),("POST","/batches/queue"),
        ):
            self.api(ADMIN,route,{} if verb!="GET" else None,method=verb,status=410)
        self.assertEqual(before,self.api(OP,"/release"))
        self.assertTrue(self.svc.verify_audit_chain(DEFAULT_TENANT_ID)["valid"])

    def test_cross_workspace_edit_never_mutates_other_release(self):
        template = self.api(OP, "/bootstrap")["mappingTemplates"][0]
        self.api(OP, "/ingestion/mapping-templates",
                 {"templateName": "冲突模板", "templateId": template["templateId"]}, tid=EMPTY, status=400)
        self.assertEqual(self.api(OP, "/bootstrap")["mappingTemplates"][0], template)
        self.assertEqual(self.api(A, "/release", tid=EMPTY)["version"], 1)

    def test_workspace_bridge_withdrawal_rejects_all_dependent_paths(self):
        batch = str(uuid.uuid4())
        headers = {"X-Pilot-Published": batch + ":1"}
        payload = {"batchId": batch, "version": 1, "domain": "VISIT",
                   "records": [{"patientKey": "PATIENT_" + "2"*32, "visitKey": "VISIT_" + "3"*32,
                                "department": "示例科室", "visitDate": "2026-01-02"}]}
        self.api(OP, "/bridge/import-published", payload, extra=headers, status=409)
        self.api(OP, "/bridge/import-published", payload, tid=EMPTY, extra=headers)
        first = self.api(A, "/release", tid=EMPTY, extra=headers)
        self.assertTrue(self.api(OP, "/bridge/import-published", payload, tid=EMPTY, extra=headers)["duplicate"])
        self.assertEqual(first["version"], self.api(A, "/release", tid=EMPTY, extra=headers)["version"])
        for path in ("/bootstrap", "/release", "/datasets", "/annotations/workspace"):
            self.api(ADMIN, path, tid=EMPTY, status=409)
        listed = self.api(ADMIN, "/workspaces", tid=EMPTY)
        self.assertTrue(next(w for w in listed if w["tenantId"] == EMPTY)["sourceUnavailable"])
        self.assertTrue(self.api(OP, "/bootstrap")["episodes"])


class ResearchBindingTests(unittest.TestCase):
    def test_initial_binding_stable_missing_or_replaced_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "research.sqlite3"
            with self.assertRaises(RuntimeError):
                verify_pilot_binding(target, "")
            self.assertFalse(target.exists())
            verify_pilot_binding(target, "a"*64)
            verify_pilot_binding(target, "a"*64)
            with self.assertRaises(RuntimeError):
                verify_pilot_binding(target, "b"*64)
            verify_pilot_binding(target, "a"*64)

    def test_legacy_database_not_adopted(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "research.sqlite3"
            ResearchPlatformService(target, Path(d) / "uploads")
            with self.assertRaises(RuntimeError):
                verify_pilot_binding(target, "c"*64)
