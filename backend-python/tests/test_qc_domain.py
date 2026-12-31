"""整类未获批不暴露统计或审批依据，部分字段获批仍采用完整项目证明。"""
import unittest

from app.extraction import SCHEMA
from app.quality_checks import coverage
import test_qc_projection as fresh
from test_research_governance import A, OP, VIEW


class DomainScope(unittest.TestCase):
    def setUp(self):
        self.p = p = fresh.Projection()
        p.setUp()
        self.addCleanup(p.doCleanups)
        self.call = p.call
        self.govern = (fresh.key(), "OPERATOR")
        p.begin()
        p.member(self.govern,"GOVERN")
        self.local = fresh.key()
        p.visit("IN",0,[(0,"JY_HBA1C",fresh.key()),(1,self.local,fresh.key())])
        p.ingest()

    def restrict(self):
        self.p.change(fields={"visits":SCHEMA["visits"]})

    def proposal(self, code):
        return dict(code=code,proof=self.p.item(code)["proof"],basis=fresh.key())

    def test_three_roles_and_restricted_history(self):
        p = self.p
        issued = self.proposal("STD-LAB")
        pid = self.call("/qc/propose",dict(issued,severity="BLOCKER"))["id"]
        self.call("/qc/review",dict(id=pid,decision="APPROVED",reason="独立核对合成结果"),A)
        approved = p.item()
        self.assertEqual(approved["blockingEvents"],1)
        self.assertEqual(approved["history"][0]["proof"],issued["proof"])
        baseline = self.call("/qc/effects",{})["proof"]
        key = self.call("/qc/baseline",dict(proof=baseline))["id"]
        self.restrict()
        for user in (OP,self.govern,A):
            scan = self.call("/qc/scan",actor=user)
            builtin, = self.call("/qc/builtin",dict(code="DQD-PLAUS-029"),user)["items"]
            self.assertNotIn(issued["basis"],str(scan))
            for item in [*scan["items"],builtin]:
                if item["domain"]=="HIS":
                    self.assertFalse(item.get("restricted"))
                    continue
                self.assertTrue(item["restricted"])
                self.assertIn("未授权",item["restrictionReason"])
                self.assertEqual(item["stats"],dict(records=0,hits=0,people=0,events=0))
                self.assertEqual(item["coverage"],coverage())
                for k in ("history","pending","proof","samples","overlap","top","batches","termCount",
                          "aims","blockingEvents","quarantined"):
                    self.assertFalse(item[k],k)
            data = self.call("/qc/preview",actor=user)
            self.assertEqual({r["targetDomain"] for r in data["checks"]+data["builtins"]},{"HIS"})
            diff = self.call("/qc/effects",dict(baselineId=key),user)
            self.assertEqual({r["domain"] for r in diff["rows"]},{"HIS"})
            self.assertEqual(diff["priorTotals"]["blocked"],1)
            self.assertEqual(diff["totals"]["blocked"],1)
            self.assertTrue(diff["activityRestricted"] and diff["copiesRestricted"])
            self.assertFalse(any(diff["activity"].values()))
        self.call("/qc/scan",actor=VIEW,status=403)
        self.assertEqual(self.call("/qc/effects",{})["proof"],baseline)
        p.change(fields={"labs":SCHEMA["labs"]})
        self.assertEqual(p.item(),approved)

    def test_pending_withdrawal_is_personal_and_old_proof_is_not_authority(self):
        first = self.proposal("LAB-UNIT")
        pid = self.call("/qc/propose",first)["id"]
        pending = self.p.item("LAB-UNIT",A)["pending"]
        second = self.proposal("LAB-VALUE")
        self.restrict()
        mine = self.p.item("LAB-UNIT")["pending"]
        self.assertEqual(mine,dict(id=pid,mine=True,status="PENDING"))
        for user in (A,self.govern):
            self.assertIsNone(self.p.item("LAB-UNIT",user)["pending"])
        for request in (second,dict(second,adviceId=1,proof="")):
            self.call("/qc/propose",request,status=403)
        for action in ("APPROVED","REJECTED"):
            self.call("/qc/review",dict(id=pid,decision=action,reason="整类未授权"),A,403)
        withdraw = dict(id=pid,decision="WITHDRAWN",reason="本人撤回")
        self.call("/qc/review",withdraw,self.govern,403)
        self.p.change(fields={"labs":["valueAsConcept"]})
        self.assertEqual(self.p.item("LAB-UNIT",A)["pending"],pending)
        self.restrict()
        self.call("/qc/review",withdraw)
        self.p.change(fields={"labs":SCHEMA["labs"]})
        item = self.p.item("LAB-UNIT")
        self.assertFalse(item["enabled"])
        self.assertEqual(item["history"][0]["status"],"WITHDRAWN")

    def test_trial_is_not_a_batch_or_submission_credential_when_restricted(self):
        p = self.p
        trial = self.call("/qc/trial",dict(base="STD-LAB"))
        q = dict(code="STD-LAB",trialId=trial["trialId"])
        full = self.call("/qc/trial",q)
        self.restrict()
        self.assertEqual(self.call("/qc/trial",q),{"item":p.item()})
        self.assertEqual(p.terms(full["item"]),[])
        p.terms(dict(full["item"],proof=""),status=409)
        p.terms(dict(full["item"],code="LAB-UNIT"),status=409)
        self.call("/qc/trial",dict(base="STD-LAB"),status=403)
        self.call("/qc/draft",dict(instruction="检验缺少 LOINC 编码"),status=403)
        self.call("/qc/propose",dict(q,proof=trial["proof"],basis="核验原记录"),status=403)
        self.call("/batches/evidence",dict(id="project-qa",trialCode=q["code"],
                  qualityTrialId=q["trialId"]),status=403)
        p.change(fields={"labs":["valueAsConcept"]})
        partial = self.call("/qc/trial",q)["item"]
        self.assertFalse(partial["samples"] or partial["batches"] or partial["top"])
        for key in ("stats","coverage","overlap","proof"):
            self.assertEqual(partial[key],full["item"][key])
        p.change(fields={"labs":SCHEMA["labs"]})
        self.assertEqual(self.call("/qc/trial",q),full)

    def test_cross_domain_builtin_needs_both_types(self):
        from test_intake_review import request
        code = "CROSS-LATERALITY-001"
        visit, person = fresh.key(), fresh.key()
        day = self.p.day
        his = f"syxh,id_card,admit_date,discharge_date,diag_laterality\n{visit},{person},{day},{day},LEFT\n"
        pacs = f"syxh,pat_id_card,study_date,modality,laterality\n{visit},{person},{day},CT,RIGHT\n"
        self.p.change(fields={d:SCHEMA[d] for d in ("images","visits")})
        before = self.call("/qc/effects",{})["totals"]["blocked"]
        self.call("/ingestion/upload",request({"his.csv":his,"pacs.csv":pacs}))
        for domains in (("images",),("visits",),("images","visits")):
            self.p.change(fields={d:SCHEMA[d] for d in domains})
            row, = self.call("/qc/builtin",dict(code=code))["items"]
            preview = self.call("/qc/preview")["builtins"]
            self.assertEqual(bool(row.get("restricted")),len(domains)==1)
            self.assertEqual(bool(row["proof"]),len(domains)==2)
            self.assertEqual(code in {i["ruleCode"] for i in preview},len(domains)==2)
            for path in ("/qc/catalog","/bootstrap"):
                data = self.call(path)
                self.assertEqual(any(i["ruleCode"]==code for i in data["qcIssues"]),len(domains)==2)
            self.assertEqual(self.call("/qc/effects",{})["totals"]["blocked"],before+1)

    def test_restored_role_can_review_same_proposal(self):
        first = self.proposal("STD-LAB")
        pid = self.call("/qc/propose",first)["id"]
        review = dict(id=pid,decision="APPROVED",reason="已复核全项目证明")
        self.restrict()
        self.call("/qc/review",review,A,403)
        self.p.change(fields={"labs":["valueAsConcept"]})
        self.call("/qc/review",review,OP,403)
        self.call("/qc/review",review,A)
        self.assertEqual(self.p.item()["history"][0]["proof"],first["proof"])
