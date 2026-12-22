"""Full HTTP boundaries for batch ownership, scoped task material, and frozen datasets."""
import unittest

import test_research_governance as gov
from test_research_governance import A, OP, VIEW, EMPTY


def ref(row):
    return {k: row[k] for k in ("id", "revision", "signature")}


class Batches(unittest.TestCase):
    api = gov.ResearchApiTests.api
    setUp = gov.ResearchApiTests.setUp
    prepare = gov.ResearchApiTests.prepare
    request = gov.ResearchApiTests.request
    approve = gov.ResearchApiTests.approve

    def all_rows(self):
        return self.api(OP, "/batches")["items"]

    def find(self, key):
        return next(r for r in self.all_rows() if r["id"] == key)

    def new(self, parent, step, **opts):
        result = self.api(OP, "/batches/create", {"version": self.api(OP, "/release")["version"],
                          "step": step, "name": "验收" + step, "parents": [ref(parent)], **opts})
        return self.find(result["id"])

    def test_only_real_pipeline_stages_and_no_progress_writes(self):
        before = self.api(OP, "/release")
        self.assertEqual({a["step"] for a in self.all_rows()}, {"ingest","govern"})
        self.assertNotIn("annotationSummary", self.api(OP, "/bootstrap"))
        self.api(OP, "/batches/queue", {"kind": "image"}, status=410)
        self.api(OP, "/batches/confirm", {"kind":"pathology"}, status=410)
        self.api(OP, "/batches/create", {"step":"annotate","kind":"text"}, status=400)
        self.assertEqual(before, self.api(OP, "/release"))
        with self.svc.db.session() as db:
            for table in ("work_confirmations","annotation_tasks","image_roi_annotations",
                          "oncology_annotations","pathology_annotations","preannotation_engines"):
                self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone(), table)

    def test_counts_do_not_confuse_source_files_and_members(self):
        b = self.api(OP,"/projects")
        inv = b["inventory"]
        eps = self.api(OP, "/bootstrap")["episodes"]
        self.assertEqual(inv["members"], len(eps))
        self.assertEqual(inv["passed"]+inv["blocked"],len(eps))
        self.assertEqual(inv["unlinked"], 2)
        for name,field in (("documents","emrNotes"),("series","pacsSeriesList"),("labs","lisDetails"),
                           ("slides","sourceImages")):
            self.assertEqual(inv[name], sum(len(e[field]) for e in eps))

    def test_no_stale_client_fallback(self):
        for path in ("/annotations/workspace","/preannotation/engines","/annotations/interop/export"):
            self.api(OP,path,status=410)
        self.api(OP,"/cdr/multimodal-search",{"annotatedOnly":True},status=400)
        self.api(OP,"/datasets",{"filterCriteria":{"annotatedOnly":True}},status=400)

    def test_access_tenant_and_optimistic_lock(self):
        src = self.all_rows()[0]
        before = self.api(OP, "/release")
        self.api(VIEW, "/batches", status=403)
        self.api(VIEW, "/batches/queue", {}, status=410)
        self.api(A, "/batches")
        edit = {**ref(src), "action": "edit", "name": "批次甲", "note": "明确范围", "owner": "验收组"}
        self.api(A, "/batches/change", edit, status=403)
        self.api(OP, "/batches/change", edit, tid=EMPTY, status=404)
        self.api(OP, "/batches/change", edit)
        self.api(OP, "/batches/change", edit, status=409)
        self.api(OP, "/batches/create", {"version": before["version"], "step": "govern",
                                         "name": "过期", "parents": [ref(src)]}, status=409)
        row = self.find(src["id"])
        self.assertEqual((row["name"], row["owner"], row["note"]), ("批次甲", "验收组", "明确范围"))
        self.assertEqual(row["history"][0]["operator"], "验收 op")
        self.api(OP, "/batches/change", {**ref(row), "action": "archive"})
        self.assertTrue(all(r["inactive"] for r in self.all_rows()))
        self.api(OP, "/batches/queue", {"kind": "image"}, status=410)
        self.api(OP, "/batches/change", {**ref(self.find(src["id"])), "action": "restore"})
        self.assertFalse(any(r["inactive"] for r in self.all_rows()))
        self.assertEqual(self.api(OP, "/release")["version"], before["version"])
        self.assertTrue(self.svc.verify_audit_chain(gov.DEFAULT_TENANT_ID)["valid"])

    def test_scoped_lifecycle_and_freeze(self):
        self.api(OP, "/bootstrap")
        src = self.all_rows()[0]
        gov_batch = self.new(src, "govern")
        self.assertEqual(gov_batch["counts"]["passed"], 4)
        self.assertEqual(gov_batch["counts"]["blocked"], 2)
        self.assertEqual(gov_batch["check"]["counts"]["orphans"], 2)
        self.api(OP, "/batches/change", {**ref(gov_batch), "action": "check"})
        gov_batch = self.find(gov_batch["id"])
        members = self.api(OP, "/batches/detail", {"id": gov_batch["id"], "filter": "blocked"})
        self.assertEqual(members["total"], 2)
        previous = self.api(OP,"/release")["version"]
        passed = self.api(OP, "/batches/detail", {"id": gov_batch["id"], "filter": "passed"})
        dataset = self.new(gov_batch, "dataset",versionTag="v1")
        self.assertEqual(dataset["counts"]["cases"],4)
        self.assertEqual(dataset["parents"],[gov_batch["id"]])
        detail = self.api(OP,"/datasets/"+dataset["id"])
        self.assertEqual(set(detail["episodeIds"]),{r["ref"] for r in passed["rows"]})
        self.assertEqual(detail["stats"]["crossSplitPatientOverlap"],0)
        self.assertEqual(self.api(OP, "/release")["version"],previous+1)

    def test_archive_skips_future_exports_preserves_history_and_release(self):
        ds = self.prepare()
        export = self.request(ds)
        row = self.find(ds["datasetId"])
        self.api(OP, "/batches/change", {**ref(row), "action": "archive"})
        self.assertEqual(self.api(VIEW, "/release")["status"], "PUBLISHED")
        self.assertTrue(self.api(OP, "/datasets")[0]["archived"])
        self.api(OP, "/datasets", {"name": ds["name"], "versionTag": ds["versionTag"]}, status=409)
        self.assertEqual(self.api(VIEW, "/release")["status"], "PUBLISHED")
        self.api(VIEW, "/exports", {"datasetId": ds["datasetId"], "purpose": "归档后限制",
                                    "format": "csv", "expiresInHours": 1, "maxDownloads": 1}, status=409)
        self.approve(export["id"])
        self.assertTrue(self.api(VIEW, f'/exports/{export["id"]}/download', {}))
        self.api(OP, "/batches/change", {**ref(self.find(row["id"])), "action": "restore"})
        self.assertTrue(self.request(ds)["id"])
