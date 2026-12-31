"""按真实路由核对分组、回查、留存对比和越权访问。"""
from app.quality_details import breakdown, compare
from test_project_spaces import ProjectCase, A, SCIENTIST, VIEW
from test_quality_coverage import GROUPS, QC_SCOPE, upload_history


class Details(ProjectCase):
    def setUp(self):
        super().setUp()
        self.start(scope=QC_SCOPE)
        self.grant()
        self.batch = upload_history(self)["batchId"]
        self.scope = dict(id=self.batch, proof=self.read()["proof"])

    def read(self, actor=None, status=200, **args):
        return self.call("/batches/evidence", {"id": self.batch, **args}, actor, status)

    def test_every_drill_matches_the_rule(self):
        for rule in self.read()["rules"]:
            for group in GROUPS:
                f = dict(self.scope, view="rows", rule=rule["code"], group=group)
                for by in ("items", "patients", "records"):
                    result = self.read(by=by, **f)
                    totals = result["breakdown"]
                    self.assertEqual(totals["records"], rule[group])
                    expected = {k: v["count"] for k, v in rule["reasons"].items() if v["group"] == group}
                    self.assertEqual(totals["reasons"], expected)
                    if by != "records":
                        self.assertEqual(sum(b["count"] for b in result["rows"]), rule[group])
                    self.assertEqual(result["total"], totals[by])
        f = dict(self.scope, view="rows", rule="LAB-UCUM", group="inapplicable")
        item, = self.read(by="items", **f)["rows"]
        self.assertEqual(item["count"], 2)
        self.assertEqual(item["reasons"], {"empty": 1, "withheld": 1})
        person, = self.read(by="patients", item=item["key"], **f)["rows"]
        self.assertEqual((person["events"], person["count"]), (1, 2))
        record, = self.read(by="records", item=item["key"], patient=person["key"], reason="empty", **f)["rows"]
        self.assertEqual(record["reasons"]["LAB-UCUM"], "empty")
        self.assertEqual(self.read(patient="other", **f)["total"], 0)
        self.read(by="items", **{**f, "proof": "x"}, status=409)
        self.read(by="items", view="rows", **self.scope, status=409)
        self.read(by="all", **f, status=400)
        self.read(priorGroup="hits", **f, status=409)

    def test_origin_requires_current_scope(self):
        self.member(SCIENTIST, "RESEARCH")
        row = self.read(view="rows", rule="LAB-VALUE", **self.scope)["rows"][0]
        f = dict(self.scope, view="origin", row=row["id"])
        for user in (VIEW, SCIENTIST):
            self.read(actor=user, status=403, **f)
            self.read(actor=user, status=403, view="rows", rule="LAB-VALUE", by="patients", **self.scope)
        for change in ({"row": "f" * 24}, {"proof": ""}):
            self.read(status=409, **{**f, **change})
        for actor in (A, self.owner):
            proof = self.read(actor=actor, **f)
            self.assertTrue(proof["fields"])
            self.assertNotIn("MIMIC_P_", str(proof))
        snapshot = self.call("/batches/execute", self.scope)["runId"]
        self.read(runId=snapshot, status=409, **f)

    def test_compare_only_identical_records_and_same_batch(self):
        run = self.call("/batches/execute", self.scope)["runId"]
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET range_high=12 WHERE range_low=7 AND tenant_id=?", (self.tid,))
        latest = self.read()
        filters = dict(view="rows", rule="LAB-RANGE", group="missed", compareId=run, proof=latest["proof"])
        now = self.read(priorGroup="hits", by="records", **filters)
        self.assertEqual(now["comparison"]["matrix"]["hits"], {"missed":1})
        one, = now["rows"]
        self.assertEqual(one["priorGroup"], "hits")
        self.assertEqual(one["reasons"]["LAB-RANGE"], "rangeOrdered")
        later = self.call("/batches/execute", dict(id=self.batch, proof=latest["proof"]))["runId"]
        self.assertEqual(self.read(runId=later, **filters)["comparison"], now["comparison"])
        self.assertTrue(all(r["current"] is None for r in self.read(runId=later, **filters)["rows"]))
        self.read(runId=run, status=409, **{**filters, "proof": self.scope["proof"]})
        self.read(id="project-qa", status=409, **{**filters, "proof": self.read(id="project-qa")["proof"]})
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET lab_id='other' WHERE tenant_id=? AND range_low=7", (self.tid,))
        filters["proof"] = self.read()["proof"]
        self.assertIn("note", self.read(**filters)["comparison"])
        self.read(priorGroup="hits", status=409, **filters)
        history = self.read(runId=run, view="rows", rule="LAB-RANGE", by="items", **self.scope)
        self.assertEqual(history["breakdown"]["records"], 1)
        self.assertNotIn("valueAsNumber", str(history))

    def test_separate_evidence_does_not_merge_patients(self):
        cases = {k: dict(alias="person") for k in "abcd"}
        cases["c"]["separate"] = "独立资料"
        cases["d"]["separate"] = "归属待核"
        rows = [dict(id=i, ref=k, domain="EMR", reasons={"X":"notePresent"}) for i,k in enumerate("aabcd")]
        report = dict(cases=cases, terms={})
        people, info = breakdown(report, "X", {"by":"patients"}, rows)
        self.assertEqual((info["patients"], info["events"], info["independent"], info["separate"]), (1,2,2,2))
        self.assertEqual([p["count"] for p in people], [3,1,1])
        old = dict(edition="QC-2", rules={"X":dict(inputs=5)})
        current = dict(edition="QC-3", rules={"X":dict(inputs=5)})
        self.assertIn("note", compare(old,current,"X")[0])
