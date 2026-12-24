"""Loopback project acceptance on public fixtures. Does not connect to the running pilot."""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import shutil
import tempfile
import sys

from oncology_check import pc
import public_workflow as workflow

OUT = pc.ROOT / "output/project-workflow"
REASON = "公开数据流程验收，仅核对软件流转与原件及融合结果，不作临床判断"


def pointer(item):
    return {k: item[k] for k in ("id", "signature", "revision")}


def old_project(audit, dataset, title, due=""):
    """Restore a pre-upgrade fixture offline. New project APIs never attach a historic data source."""
    sys.path.insert(0, str(pc.ROOT / "backend-python"))
    from app.db import ResearchDatabase
    from app.governance import Actor, Controls
    from app.project_scope import ProjectIndex
    from app.project_service import Projects
    app = audit.server
    root = app.folder / "data"
    assert app.folder.name.startswith("project-") and root.resolve() != pc.ROOT/".data"
    user = next(u for u in audit.query("GET", "/projects/people") if u["name"] == "验收 operator")
    actor = Actor(user["id"], "OPERATOR", user["name"])
    app.stop()
    try:
        db = ResearchDatabase(root/"research/research.sqlite3", root/"research/uploads")
        with db.request_transaction(actor) as conn:
            idx = ProjectIndex(Controls(db, conn, audit.tid, actor))
            ref = idx.items[dataset]
            sources = [pointer(idx.items[s]) for s in ref["sources"]]
            args = dict(sources=sources, reference=pointer(ref), version=idx.ctl.release["version"],
                        title=title, due=due, goal=REASON, cohort=ref["cohort"])
            return Projects(idx, args, ()).create()
    finally:
        app.start(root)
        audit.login()


class ProjectRun:
    def __init__(self, audit, name):
        self.audit = audit
        self.q = audit.query
        self.title = name
        self.pid = ""
        self.refresh()

    def refresh(self):
        self.board = self.q("GET", "/projects")
        self.assets = self.board["assets"]
        if self.pid:
            self.project = next(p for p in self.board["projects"] if p["id"] == self.pid)
        return self

    def post(self, endpoint, *, actor=None, expected=200, **values):
        if self.pid:
            values.update(projectId=self.pid, token=self.project["token"])
        target = values.get("assigneeId") or values.get("ownerId")
        result = self.q("POST", "/projects/" + endpoint, values, client=actor,
                        headers={"X-Project-Target": target} if target else {}, expected=expected)
        return result

    def begin(self, ref, total, *, exercise_return=False):
        a = self.audit
        source = next(row for row in self.assets if row["id"] == ref["datasetId"])
        batch = [pointer(row) for row in self.assets if row["step"] == "ingest" and row["id"] in source["sources"]]
        args = dict(sources=batch, reference=pointer(source), version=self.board["version"],
                    mode="quality",
                    cohort=source["cohort"])
        preview = self.post("preview", **args)
        assert preview["target"] == total and preview["passed"] == total and not preview["errors"], preview
        self.post("create", expected=403, actor=a.viewer, **args)
        self.post("create", expected=400, title=self.title, goal=REASON, **args)
        created = old_project(a, source["id"], self.title)
        self.pid, gov = created["projectId"], created["taskId"]
        self.refresh()
        assert self.project["stage"] == "GOVERN"
        if exercise_return:
            assert self.post("inspect", taskId=gov, actor=a.review_a, filter="target")["total"] == total
            self.post("dispatch", kind="image", expected=410)
        self.post("task", taskId=gov, action="start")
        if exercise_return:
            self.post("task", taskId=gov, action="start", expected=409)
        self.refresh().post("task", taskId=gov, action="submit", comment=REASON)
        if exercise_return:
            self.refresh().post("task", taskId=gov, action="return", comment="检查入组核对清单", actor=a.review_a)
            assert self.refresh().project["tasks"][0]["state"] == "RETURNED"
            self.post("task", taskId=gov, action="start")
            self.refresh().post("task", taskId=gov, action="submit", comment=REASON)
        self.refresh().post("task", taskId=gov, action="approve", actor=a.review_a, comment=REASON)
        assert self.refresh().project["checked"]
        assert self.board["version"] == args["version"], "派工和核验不应改变发布版本"
        a.ok(self.title + " 治理范围与独立复核", passed=total, inventory=preview["inventory"], sources=len(batch))
        return preview

    def freeze(self, reference, tag="验收-v1"):
        p = self.project
        assert p["stage"] == "FREEZE" and p["ready"] and p["eligible"] == len(reference["episodeIds"])
        before = self.board["version"]
        new = self.post("freeze", name=self.title, versionTag=tag, confirm=True)["datasetId"]
        assert self.refresh().board["version"] == before + 1 and self.project["stage"] == "PUBLISH"
        diff = self.post("compare", before=reference["datasetId"], after=new)
        assert diff["shared"] == p["eligible"] and not diff["added"] and not diff["removed"], diff
        current = next(d for d in self.q("GET", "/datasets") if d["datasetId"] == new)
        assert current["filterCriteria"]["projectId"] == self.pid and current["splits"] == reference["splits"], diff
        self.audit.ok(self.title + " 冻结及成员比对", **diff)
        return current

    def completed(self, ds, downloads=3):
        assert self.refresh().project["stage"] == "DELIVERED"
        export = next(item for item in self.assets if item["id"] == ds["datasetId"])
        assert export["reviewValid"] and len(export["deliveries"]) == downloads
        assert all(d["downloads"] == 1 and d["approvals"] == 2 for d in export["deliveries"])
        assert self.q("GET", "/audit/verify", client=self.audit.review_b)["valid"]
        return {"members": len(ds["episodeIds"]), "tasks": len(self.project["tasks"]), "exports": downloads,
                "inventory": self.project["inventory"],
                "split": dict(Counter(ds["splits"].values())), "stage": self.project["stage"], "audit": True}


def clinical(a, kind, original, episodes, folder):
    mixed = kind == "media"
    plan = ProjectRun(a, "多模态原件项目" if mixed else "住院与检验项目")
    preview = plan.begin(original, 30 if mixed else 275, exercise_return=mixed)
    counts = preview["inventory"]
    assert counts["members"] == counts["passed"] and counts["blocked"] == 0
    if mixed:
        assert (counts["documents"], counts["series"], counts["slides"], counts["standalone"]) == (6, 13, 22, 30)
    else:
        assert counts["linked"] == 252 and counts["labs"] == 79307
    dataset = plan.freeze(original)
    workflow.publish_and_search(a, kind, episodes)
    workflow.export_all(a, dataset, kind, folder)
    stats = workflow.verify(a, dataset, kind, folder, episodes)
    return {**plan.completed(dataset), "verification": stats}


def main():
    os.umask(0o077)
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = pc.prepare(True)
    with tempfile.TemporaryDirectory(prefix="project-public-") as tmp:
        folder=Path(tmp)
        server = pc.smoke.Server(shutil.which("java"), pc.JAR, folder)
        results = {}
        try:
            server.start(folder/"data")
            audit = pc.Audit(server)
            mimic, media = workflow.import_public(audit, folder, manifest)
            for tid, kind in ((media, "media"), (mimic, "mimic")):
                audit.tid = tid
                original, policies = workflow.check_state(audit, kind)
                episodes = workflow.fuse(audit, policies)
                if kind == "media":
                    episodes = workflow.verify_sources(audit, original)
                results[kind] = clinical(audit, kind, original, episodes, folder)
            server.stop()
            server.start(folder/"data")
            audit.login()
            for tid, kind in ((media, "media"), (mimic, "mimic")):
                audit.tid = tid
                board = audit.query("GET","/projects")
                assert board["projects"][0]["stage"] == "DELIVERED"
                assert audit.query("GET","/audit/verify",client=audit.review_b)["valid"]
        finally:
            server.stop()
    (OUT / "public-projects.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("公开数据项目全流程与重启验证通过")


if __name__ == "__main__":
    main()
