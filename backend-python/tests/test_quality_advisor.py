"""Real project request transactions. Model responses are isolated in this suite."""
import json
from unittest.mock import patch

import test_project_spaces as spaces
from app import mapping_model as model
from test_incremental import LAB, VISIT
from test_research_governance import A, B, VIEW

CONFIG = dict(mode="local", model="test", base="http://127.0.0.1:1", key="test-only")


class Advisor(spaces.ProjectCase):
    def project(self):
        self.start()
        self.grant()
        self.apply(VISIT, LAB, LAB.replace("2,LIS", "3,LIS").replace("L1,", "L2,").replace("mg/dL", "test-unit"))

    def check(self, code="STD-LAB", actor=None):
        return next(i for i in self.call("/qc/scan", actor=actor)["items"] if i["code"] == code)

    def proposal(self, code="STD-LAB", **options):
        return {"code":code, "proof":self.check(code)["proof"], "basis":"请检验科按原始单位确认", **options}

    def review(self, key, decision="APPROVED", actor=A, status=200):
        return self.call("/qc/review", dict(id=key, decision=decision, reason="已核验影响清单"),actor,status)

    def test_trial_real_issues_disable_and_audit(self):
        self.project()
        stats = self.check()["stats"]
        self.assertEqual(stats, dict(records=2, hits=2, people=1, events=1))
        self.assertEqual(self.check("LAB-UCUM")["stats"]["hits"], 1)
        self.assertEqual(self.check("LAB-UNIT")["stats"]["hits"], 0)
        self.call("/qc/propose", self.proposal("LAB-UCUM", severity="BLOCKER"), status=400)
        proposal = self.proposal()
        key = self.call("/qc/propose", proposal)["id"]
        self.call("/qc/propose", proposal, status=409)
        self.call("/qc/rules", {"ruleCode":"STD-LAB","enabled":True}, status=403)
        self.review(key, actor=self.owner, status=403)
        self.assertFalse(self.check()["enabled"])
        self.assertTrue(self.check(actor=B)["pending"])
        self.review(key)
        self.review(key, actor=B, status=409)
        issue = [r for r in self.call("/qc/catalog")["qcIssues"] if r["ruleCode"] == "STD-LAB"]
        self.assertEqual(len(issue), 1)
        self.assertEqual(issue[0]["rawConflictSnapshot"], "命中 2 / 2 条")
        self.assertEqual(issue[0]["severity"], "WARNING")
        self.assertTrue(self.check()["enabled"])
        self.call("/qc/rules", {"ruleCode":"STD-LAB","enabled":False}, status=403)
        self.review(self.call("/qc/propose", self.proposal())["id"])
        self.assertFalse(self.check()["enabled"])
        self.assertEqual([r["enabled"] for r in self.check()["history"]], [False,True])
        self.call("/qc/propose", proposal, status=409)
        self.assertFalse([r for r in self.call("/qc/catalog")["qcIssues"] if r["ruleCode"] == "STD-LAB"])
        self.call("/audit/verify", actor=A)

    def test_role_separation_stale_rejection_and_withdrawal(self):
        self.project()
        self.call("/qc/scan", actor=VIEW, status=403)
        self.call("/qc/propose", self.proposal(), actor=A, status=403)
        self.call("/qc/propose", self.proposal(sql="invalid"), status=400)
        before = self.proposal()
        key = self.call("/qc/propose", before)["id"]
        self.apply(LAB.replace("2,LIS","4,LIS").replace("L1,","L3,"))
        self.assertTrue(self.check()["stale"])
        self.review(key, status=409)
        self.review(key, "REJECTED")
        self.call("/qc/propose", before, status=409)
        key = self.call("/qc/propose", self.proposal())["id"]
        self.review(key, "WITHDRAWN", status=403)
        self.review(key, "WITHDRAWN", actor=self.owner)
        self.assertFalse(self.check()["pending"])
        self.assertEqual([h["status"] for h in self.check()["history"]], ["WITHDRAWN","REJECTED"])

    def test_warning_reopens_governance_but_preserves_published_rows(self):
        cohort = self.prepare()
        dataset = self.freeze(cohort)
        self.publish(dataset)
        download = self.approve(dataset)
        key = self.call("/qc/propose", self.proposal())["id"]
        self.assertTrue(self.board()["projects"][0]["ready"])
        self.review(key)
        self.assertEqual(self.board()["projects"][0]["tasks"][0]["state"], "RETURNED")
        self.call(download, {}, VIEW)
        self.assertEqual(self.call("/datasets",actor=VIEW)[0]["datasetId"], dataset)

    def test_review_count_and_other_project_even_with_identical_labs(self):
        self.project()
        b = self.board()
        self.act("bind",sources=[spaces.ref(a) for a in b["assets"] if a["step"]=="ingest"],version=b["version"])
        task = self.board()["projects"][0]["tasks"][0]["id"]
        self.act("task",taskId=task,action="start")
        request = self.proposal()
        key = self.call("/qc/propose", request)["id"]
        self.act("task",taskId=task,action="govern",status=409)
        self.assertIn("质控规则", str(self.board()["projects"][0]["errors"]))
        spaces_list = self.call("/projects/home",actor=A)["workspaces"]
        self.assertEqual(next(s for s in spaces_list if s["tenantId"] == self.tid)["qualityReviews"], 1)
        self.start("另一项目")
        self.grant()
        self.apply(VISIT,LAB)
        self.review(key, status=409)
        self.call("/qc/propose",request,status=409)
        self.assertFalse(self.check()["history"])

    @patch.object(model, "config", return_value=CONFIG)
    def test_local_aggregates_no_patient_or_script_and_no_external_quality(self, config):
        self.project()
        def recommend(job):
            self.assertEqual(job["kind"], "quality")
            raw = json.dumps(job["messages"], ensure_ascii=False)
            for word in ("test-unit", "合成检验", self.tid, "V1", "L2", "科室一", "episodeId", "valueAsNumber"):
                self.assertNotIn(word, raw)
            return {"value":{"rule":"STD-LAB","reason":"hits"}}
        with patch.object(model,"predict",side_effect=recommend):
            advice = self.call("/qc/assist", {"aim":"ALL"})
        self.assertEqual(advice["code"], "STD-LAB")
        self.call("/qc/propose", self.proposal("LAB-UCUM",adviceId=advice["id"]),status=409)
        self.call("/qc/propose", self.proposal(severity="BLOCKER",adviceId=advice["id"]),status=409)
        self.call("/qc/propose", self.proposal(adviceId=advice["id"]))
        self.assertEqual(self.check()["pending"]["model"], "test")
        for obj in ({"rule":"OTHER","reason":"hits"}, {"rule":"HOLD","reason":""},
                    {"rule":"LAB-UCUM","reason":"hits","suggestion":"custom"}):
            with patch.object(model,"predict",return_value={"value":obj}):
                self.assertNotIn("code", self.call("/qc/assist", {"aim":"ALL"}))
        config.return_value = {**CONFIG,"mode":"external"}
        with patch.object(model, "predict") as predict:
            self.call("/qc/assist", {"aim":"STANDARD"}, status=403)
            predict.assert_not_called()

    def test_blocking_requires_independent_review_and_rechecks_only_overlapping_versions(self):
        key = self.freeze(self.prepare())
        self.publish(key)
        download = self.approve(key)
        item = self.check()
        self.assertEqual(item["overlap"],[dict(label="检验研究 · v1",events=1)])
        self.assertTrue(item["top"])
        entries = self.call("/standards/catalog")["items"]
        self.assertTrue(all(any(t["key"]==top["key"] for t in entries) for top in item["top"]))
        request = self.call("/qc/propose", self.proposal(severity="BLOCKER"))["id"]
        self.assertEqual(self.call("/datasets",actor=VIEW)[0]["status"],"PUBLISHED")
        self.review(request)
        self.assertEqual(self.call("/datasets")[0]["status"],"SUSPENDED")
        self.call(download,{},VIEW,status=409)
        self.review(self.call("/qc/propose", self.proposal(severity="BLOCKER"))["id"])
        self.assertEqual(self.call("/datasets")[0]["status"],"SUSPENDED")
        self.assertTrue(self.call("/audit/verify",actor=B)["valid"])

    def test_full_inventories_use_only_matched_terms_and_recheck_project_and_proof(self):
        self.project()
        self.apply(*(LAB.replace("2,LIS", f"{n},LIS").replace("L1,", f"L{n},").replace("S1,", f"S{n},")
                     for n in range(4, 10)))
        item = self.check()
        body = dict(code=item["code"], proof=item["proof"])
        self.assertNotIn("terms", item)
        self.assertEqual((len(item["top"]), item["termCount"]), (5, 8))
        terms = self.call("/qc/terms", body, A)
        self.assertEqual(terms[:5], item["top"])
        self.assertEqual(sum(t["hits"] for t in terms), item["stats"]["hits"])
        self.assertEqual(len({t["key"] for t in terms}), 8)
        self.assertTrue(all(set(t)=={"key","local","name","unit","hits","batchId"} for t in terms))
        units = self.check("LAB-UCUM")
        self.assertEqual(self.call("/qc/terms", dict(code=units["code"], proof=units["proof"])), units["top"])
        self.call("/qc/terms", body, VIEW, 403)
        self.call("/qc/terms", {**body,"code":"UNKNOWN"}, status=400)
        self.call("/qc/terms", {**body,"extra":True}, status=400)
        self.call("/qc/terms", {**body,"code":"STD-DIAG"}, status=409)
        self.apply(LAB.replace("2,LIS","10,LIS").replace("L1,","L10,"))
        self.call("/qc/terms", body, status=409)
        self.start("另一项目")
        self.grant()
        self.call("/qc/terms", body, status=409)

    def test_changed_units_at_equal_counts_invalidate_a_trial(self):
        self.project()
        old = self.proposal("LAB-UCUM")
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET unit=? WHERE tenant_id=? AND unit=?",("new-u",self.tid,"test-unit"))
        self.assertEqual(self.check("LAB-UCUM")["stats"]["hits"],1)
        self.call("/qc/propose",old,status=409)

    def test_archived_workspaces_still_have_seven_checks(self):
        self.api(spaces.OP,"/qc/scan",status=403)
        self.assertEqual(len(self.api(spaces.OP,"/qc/preview")["checks"]),7)
        self.api(spaces.OP,"/qc/rules",{"ruleCode":"LAB-UCUM","enabled":True,"severity":"WARNING"},status=403)

    def test_disjoint_version_and_download_grant_survive_a_blocker(self):
        self.start()
        self.grant()
        visit = VISIT.replace("1,HIS","3,HIS").replace("V1","V2").replace("P1","P2")
        lab = LAB.replace("2,LIS","4,LIS").replace("L1","L2").replace("V1","V2").replace("P1","P2").replace("S1","S2")
        self.apply(VISIT, LAB, visit, lab)
        term = next(t for t in self.call("/standards/catalog")["items"] if t["localCode"]=="S2")
        self.call("/standards/submit", dict(entries=[dict(key=term["key"], revision=0, stdCode="2345-7",
            stdName="合成检验",version="模拟",basis="合成映射测试")]))
        term = next(t for t in self.call("/standards/catalog")["items"] if t["localCode"]=="S2")
        self.call("/standards/review",dict(entries=[dict(key=term["key"],revision=term["revision"])],
                  decision="APPROVED",reason="独立核实合成词条"),A)
        self.govern()
        versions, downloads = [], []
        for code in ("S1","S2"):
            cid = self.act("cohort",name=code,criteria=dict(spaces.CRITERIA,code=code))["id"]
            ds = self.freeze(cid,tag=code)
            self.publish(ds, who=A, status=403)
            self.publish(ds, who=B)
            versions.append(ds)
            downloads.append(self.approve(ds))
        self.assertEqual(self.check()["overlap"],[dict(label="检验研究 · S1",events=1)])
        self.review(self.call("/qc/propose",self.proposal(severity="BLOCKER"))["id"])
        self.assertEqual([ds["datasetId"] for ds in self.call("/datasets",actor=VIEW)],[versions[1]])
        self.call(downloads[0],{},VIEW,status=409)
        self.assertIn(b"S2",self.call(downloads[1],{},VIEW))

    @patch.object(model, "config", return_value=CONFIG)
    def test_inference_releases_transaction_and_rechecks_each_count(self, config):
        self.project()
        def transfer(_):
            self.apply(LAB.replace("2,LIS","4,LIS").replace("L1,","L3,"))
            return {"value":{"rule":"STD-LAB","reason":"hits"}}
        with patch.object(model,"predict",side_effect=transfer):
            self.call("/qc/assist",{"aim":"ALL"},status=409)
        self.assertNotIn("recent",self.call("/qc/scan"))
        self.assertEqual(self.check()["stats"]["hits"],3)

    @patch.object(model, "config", return_value=CONFIG)
    def test_proof_covers_the_comparison_even_when_selected_check_is_unchanged(self, config):
        self.project()
        with patch.object(model,"predict",return_value={"value":{"rule":"STD-LAB","reason":"hits"}}):
            reply = self.call("/qc/assist",{"aim":"STANDARD"})
        self.assertEqual(self.call("/qc/scan")["recent"]["id"],reply["id"])
        self.assertNotIn("recent",self.call("/qc/scan",actor=A))
        request = self.proposal(adviceId=reply["id"])
        self.call("/qc/propose",self.proposal("LAB-UCUM"))
        self.assertEqual(request["proof"],self.check()["proof"])
        self.assertNotIn("recent",self.call("/qc/scan"))
        self.call("/qc/propose",request,status=409)
