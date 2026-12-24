"""Project lifecycle, isolation, acceptance evidence and disclosures over actual loopback HTTP."""
import io
import unittest
import zipfile

from test_batches import ref
import test_oncology
from test_research_governance import A, B, ADMIN, OP, VIEW, EMPTY

from app.governance import Actor, Controls, RequestError
from app.project_scope import ProjectIndex
from app.project_service import Projects as ProjectService
from app.seed import DEFAULT_TENANT_ID

EDITOR = ("local-editor", "OPERATOR")


class Projects(unittest.TestCase):
    api = test_oncology.OncologyHttpTests.api
    setUp = test_oncology.OncologyHttpTests.setUp
    call = test_oncology.OncologyHttpTests.call
    load = test_oncology.OncologyHttpTests.load
    version = test_oncology.OncologyHttpTests.version

    def historical(self, tid, body):
        """Seed a pre-migration project. The public create endpoint always starts an empty space."""
        actor = Actor(*OP, "验收 op")
        with self.svc.db.request_transaction(actor) as conn:
            ctl = Controls(self.svc.db, conn, tid, actor)
            return ProjectService(ProjectIndex(ctl), body, ()).create()

    def board(self):
        return self.call(OP, "/projects")

    def project(self, key=None):
        return next(p for p in self.board()["projects"] if p["id"] == (key or self.pid))

    def command(self, path, actor=OP, status=200, **data):
        p = self.project()
        return self.call(actor, "/projects/" + path, {"token": p["token"], "projectId": p["id"], **data},
                         status=status)

    def task(self, action, key=None, actor=OP, status=200, **data):
        return self.command("task", actor, status, action=action, taskId=key or self.gov, **data)

    def source(self):
        return ref(next(a for a in self.board()["assets"] if a["step"] == "ingest"))

    def new(self, mode="quality", kinds=()):
        self.load()
        created = self.historical(self.tid, {"title": "测试派工", "goal": "示例数据", "version": self.version(),
                  "sources": [self.source()], "mode": mode, "kinds": list(kinds)})
        self.pid, self.gov = created["projectId"], created["taskId"]

    def governed(self, **kw):
        self.new(**kw)
        self.task("start")
        self.task("submit")
        self.task("approve", actor=A, comment="核对通过")
        self.assertTrue(self.project()["checked"])

    def test_no_backfill_viewer_cross_workspace_new_and_active(self):
        self.call(VIEW, "/projects", status=403)
        self.call(VIEW, "/projects/compare", {}, status=403)
        self.assertFalse(self.board()["projects"])
        initial = self.version()
        meta = {"title": "新项目", "goal": "测试", "version": initial, "mode": "quality"}
        self.call(A, "/projects/create", meta, status=403)
        self.call(OP, "/projects/create", {**meta, "ownerId": "forged"}, status=400)
        for wrong in ({"due": "2026-02-30"}, {"due": []}, {"mode": "joint", "kinds": ["text"]},
                      {"kinds": ["text"]}, {"mode": "available", "kinds": ["image", "image"]}):
            self.call(OP, "/projects/create", {**meta, **wrong}, status=400)
        self.call(OP, "/projects/create", meta, status=400)
        self.pid = self.historical(self.tid, meta)["projectId"]
        with self.assertRaises(RequestError) as dup:
            self.historical(self.tid, meta)
        self.assertEqual(dup.exception.status, 409)
        self.assertEqual(self.project()["stage"], "INTAKE")
        self.assertEqual(self.project()["tasks"], [])
        self.api(OP, "/projects/change", {"projectId": self.pid, "token": self.project()["token"]}, tid=EMPTY, status=404)
        self.command("change", EDITOR, 403, action="pause", comment="越权")
        token = self.project()["token"]
        self.command("change", action="edit", title="新项目二", goal="说明", due="2026-10-01")
        self.command("change", status=409, token=token, action="pause", comment="旧网页")
        for action, target in (("pause", "PAUSED"), ("resume", "ACTIVE"), ("archive", "ARCHIVED"), ("restore", "ACTIVE")):
            self.command("change", action=action, comment="测试调整")
            self.assertEqual(self.project()["state"], target)
        self.assertEqual(len(self.project()["history"]), 6)
        body = {"projectId": self.pid, "revision": self.project()["revision"], "page": 2, "size": 3}
        page = self.call(A, "/projects/history", body)
        self.assertEqual((page["total"], page["page"]), (6, 2))
        self.assertEqual(page["rows"][-1]["action"], "CREATE")
        self.call(VIEW, "/projects/history", body, status=403)
        self.api(A, "/projects/history", body, tid=EMPTY, status=404)
        self.call(B, "/projects/history", {**body, "revision": 1}, status=409)
        self.assertEqual(initial, self.version())
        self.load()
        b = self.board()
        preview = {"mode": "quality", "sources": [self.source()], "version": self.version()}
        result = self.call(OP, "/projects/preview", preview)
        self.assertEqual((result["passed"], result["target"]), (3,3))
        self.assertEqual(self.board(), b)
        self.command("bind", **preview)
        self.assertEqual(self.project()["stage"], "GOVERN")
        self.assertNotIn("projectCount", self.call(VIEW, "/workspaces")[0])

    def test_equal_member_counts_do_not_hide_a_change_in_governed_data(self):
        data = self.api(OP, "/projects")
        self.historical(DEFAULT_TENANT_ID, {"title": "质控结果复核", "goal": "测试", "mode": "quality",
                 "version": data["version"], "sources": [ref(data["assets"][0])]})
        before, = self.api(OP, "/projects")["projects"]
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_visits SET dept_name='更新科室'")
        after, = self.api(OP, "/projects")["projects"]
        self.assertEqual(before["inventory"], after["inventory"])
        self.assertNotEqual(before["token"], after["token"])
        self.assertNotEqual(before["tasks"][0]["signature"], after["tasks"][0]["signature"])

    def test_governance_blocks_partial_data_and_incompatible_material(self):
        first = self.api(OP, "/projects")
        data = {"title": "有待关联资料的项目", "goal": "测试", "mode": "quality",
                "version": first["version"], "sources": [ref(first["assets"][0])]}
        created = self.historical(DEFAULT_TENANT_ID, data)
        scope = self.api(OP, "/batches/scope", {"projectId": created["projectId"]})
        self.assertEqual(len(scope["refs"]), 6)
        same = self.api(OP, "/batches/scope", {"projectId": created["projectId"], "id": scope["id"]})
        self.assertEqual(scope, same)
        self.api(OP, "/batches/scope", {"projectId": created["projectId"], "id": "other"}, status=404)
        self.api(OP, "/batches/scope", {"projectId": "gone"}, status=404)
        def act(action, status=200):
            p, = self.api(OP, "/projects")["projects"]
            self.assertEqual(p["stage"], "BLOCKED")
            self.assertIn("待关联", p["errors"][0])
            self.api(OP, "/projects/task", {**created, "token": p["token"], "action": action}, status=status)
        act("start")
        act("submit", 409)
        for mode in ("joint", "available"):
            self.api(OP, "/projects/create", {**data, "mode": mode, "title": "旧模式",
                     "kinds": ["text","image"]}, status=400)

    def test_management_untrusted_target_double_claim_and_rescope(self):
        self.new()
        original = self.version()
        self.command("dispatch", status=410, kind="text", limit=1, title="已停用")
        self.task("assign", status=400, assigneeId="forged", comment="伪造")
        self.task("assign", assigneeId="", comment="加入待领取队列")
        small = self.gov
        token = self.project()["token"]
        self.task("claim", small, A, 403)
        self.task("claim", small, EDITOR)
        job, = self.project()["tasks"]
        asset = next(a for a in self.board()["assets"] if a["id"] == job["batchId"])
        self.assertEqual(asset["projectJobs"][0]["taskId"], small)
        self.assertEqual(job["assigneeId"], EDITOR[0])
        self.assertEqual(self.command("inspect", A, taskId=small, filter="target")["total"], 3)
        self.command("inspect", A, status=404, taskId=small, member="EPI_00000000")
        self.task("claim", small, status=409, token=token)
        self.task("submit", small, status=403)
        self.task("assign", small, status=400, assigneeId="forged", comment="伪造")
        self.task("assign", small, assigneeId="op", comment="重新指派")
        self.task("start", small)
        self.task("cancel", self.gov, status=400, comment="不可取消")
        spec = {"sources": [self.source()], "mode": "quality", "version": self.version(), "comment": "重新确定范围"}
        self.command("bind", status=409, **spec)
        self.gov = self.command("bind", replace=True, **spec)["taskId"]
        self.task("start")
        self.task("submit")
        self.task("approve", actor=B, comment="核对通过")
        p = self.project()
        self.assertEqual((p["stage"], p["ready"], p["eligible"]), ("FREEZE", True, 3))
        self.assertEqual(len([j for j in p["tasks"] if j["state"]=="CANCELLED"]), 1)
        closed = self.call(OP, "/projects/history", {"projectId": self.pid, "revision": p["revision"], "taskId": small})
        self.assertIn("CLAIM", {event["action"] for event in closed["rows"]})
        self.assertTrue(all(event["taskId"] == small for event in closed["rows"]))
        self.assertEqual(self.call(OP, "/projects/history", {"projectId": self.pid,
                         "revision": p["revision"]})["total"], p["revision"])
        self.assertEqual(self.version(), original)

    def test_study_project_reference_limits_timeline_and_counts(self):
        self.load()
        subset = self.call(OP, "/oncology/datasets", {
            "name": "纵向队列", "versionTag": "v1", "version": self.version(),
            "filters": {"criteria": ["repeat"]}})
        board = self.board()
        self.assertNotIn("episodes", board)
        self.assertEqual(self.call(OP, "/release"), board["releaseDetails"])
        self.assertEqual(self.tid, board["tenantId"])
        saved = next(a for a in board["assets"] if a["id"] == subset["datasetId"])
        auto = next(a for a in board["assets"] if a["step"] == "govern")
        for choice in ({"sources": [self.source()]}, {"govern": ref(auto)}):
            name = "按" + next(iter(choice)) + "立项"
            created = self.historical(self.tid, {
                "title": name, "goal": "覆盖成员限定", **choice, "reference": ref(saved),
                "mode": "quality", "version": self.version()})
            self.pid = created["projectId"]
            self.assertEqual(self.project()["total"], 1)
            result = self.call(A, "/oncology/search", {"projectId": self.pid})
            self.assertEqual(result["projectTitle"], name)
            self.assertEqual(result["stats"]["total"], 1)
            self.assertEqual(sum(s["n"] for s in result["subtypes"]), 1)
            self.assertEqual([r["ref"] for r in result["patients"]], subset["episodeIds"])
            self.assertEqual(self.command("inspect", A, taskId=created["taskId"], filter="excluded")["total"], 0)
            self.call(OP, "/oncology/search", {"projectId": self.pid, "filters": {"cohort": "OTHER"}}, status=400)
        self.assertEqual(self.call(OP, "/oncology/search", {})["stats"]["total"], 3)
        self.call(OP, "/oncology/search", {"projectId": "PRJ_foreign"}, status=404)
        self.call(A, "/release/publish", {"comment": "验收", "version": self.version()})
        self.call(VIEW, "/oncology/search", {"projectId": self.pid}, status=403)

    def test_submit_return_freeze_publish_and_review_guards(self):
        self.new()
        label = self.gov
        self.task("assign", assigneeId="",comment="待领取")
        self.task("claim", label, ADMIN)
        self.command("freeze", status=409, confirm=True)
        self.task("submit", label, ADMIN)
        self.assertEqual(self.project()["stage"], "REVIEW")
        self.task("approve", label, ADMIN, 403, comment="不能自审")
        self.task("return", label, A, 400, comment="")
        self.task("return", label, A, comment="请核对")
        self.assertEqual(self.project()["tasks"][0]["feedback"], "请核对")
        self.task("start", label, ADMIN)
        self.task("submit", label, ADMIN)
        self.task("approve", label, A, comment="抽查无误")
        p = self.project()
        self.assertTrue(p["ready"])
        self.assertEqual(p["eligible"], 3)
        batch = next(a for a in self.board()["assets"] if a["id"] == p["tasks"][0]["batchId"])
        args = {"name": "队列", "versionTag": "1.0"}
        self.call(OP, "/batches/create", {**args, "parents": [ref(batch)], "step": "dataset",
                                          "version": self.version()}, status=409)
        self.command("freeze", status=409, **args)
        ds = self.command("freeze", **args, confirm=True)["datasetId"]
        self.command("freeze", status=409, **args, confirm=True)
        self.assertEqual(self.project()["stage"], "PUBLISH")
        self.command("bind", status=409)
        visible = next(a for a in self.call(A, "/datasets") if a["datasetId"] == ds)
        self.assertTrue(visible["retained"])
        self.assertEqual(visible["projectId"], self.pid)
        self.call(A, "/release/publish", {"version": self.version(), "comment": "发布集成测试"})
        public = next(a for a in self.call(VIEW, "/datasets") if a["datasetId"] == ds)
        self.assertFalse({"projectId","projectTitle","retained"} & public.keys())
        self.assertEqual(public["filterCriteria"], {})
        export = {"datasetId": ds, "purpose": "测试复核保护", "format": "zip", "expiresInHours": 1, "maxDownloads": 2}
        eid = self.call(VIEW, "/exports", export)["id"]
        self.assertEqual(self.project()["stage"], "APPROVAL")
        for actor in (A,B):
            self.call(actor, f"/exports/{eid}/review", {"decision":"APPROVE", "comment":"复核通过"})
        raw = self.call(VIEW, f"/exports/{eid}/download", {})
        self.assertIsNone(zipfile.ZipFile(io.BytesIO(raw)).testzip())
        self.assertEqual(self.project()["stage"], "DELIVERED")
        again = self.call(VIEW,"/exports",export)["id"]
        self.call(OP,"/batches/change",{**ref(batch),"action":"archive"})
        self.assertFalse(self.project()["ready"])
        self.assertFalse(next(a for a in self.board()["assets"] if a["id"]==ds)["reviewValid"])
        self.call(VIEW, "/exports", export, status=409)
        self.call(VIEW, f"/exports/{eid}/download", {}, status=409)
        self.call(A, f"/exports/{again}/review", {"decision":"APPROVE", "comment":"旧内容"}, status=409)
        self.call(A, f"/exports/{again}/review", {"decision":"REJECT", "comment":"材料变化"})
        self.call(VIEW, f"/exports/{eid}/revoke", {"reason":"依据已变化"})
        archived = next(a for a in self.board()["assets"] if a["id"]==batch["id"])
        self.call(OP,"/batches/change",{**ref(archived),"action":"restore"})
        self.assertTrue(self.project()["ready"])
        second = self.command("freeze", confirm=True, name="队列", versionTag="2.0")["datasetId"]
        diff = self.call(A, "/projects/compare", {"before": ds,"after": second})
        self.assertEqual((diff["shared"], diff["splitChanged"], diff["added"], diff["removed"]), (3,0,0,0))
        self.api(A, "/projects/compare", {"before": ds, "after": second}, tid=EMPTY, status=404)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])
