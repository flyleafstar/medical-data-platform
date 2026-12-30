"""Reconstruct the former original-only mode in a disposable project."""
import hashlib
import json
from unittest.mock import patch

from app import mimic_loinc, visit_evidence
import test_intake_review as intake
from test_project_spaces import ProjectCase, A, OTHER

PATH = "/intake/backlog"
ADMISSIONS = intake.ADMIT+intake.STAY
LABS = (intake.LABS+intake.HIT+
        intake.HIT.replace("1,101,,","2,101,201,")+
        intake.HIT.replace("1,101","3,101").replace("03-04","03-01")+
        intake.HIT.replace("1,101","4,101").replace("43,43",","))


class Backlog(ProjectCase):
    add = intake.Intake.add
    counts = intake.Intake.counts

    def setUp(self):
        super().setUp()
        self.start()
        self.grant()
        self.batch = self.add({"admissions.csv":ADMISSIONS,"labevents.csv":LABS})["batchId"]
        with self.svc.db.session() as c:
            for table in ("intake_holds","visit_times"):
                c.execute(f"DELETE FROM {table} WHERE tenant_id=?", (self.tid,))
            c.execute("""UPDATE import_batches SET manifest_json=replace(manifest_json,'进入异常复核','仅保留在原件中')
                         WHERE tenant_id=?""",(self.tid,))
        self.request = dict(action="preview",batchId=self.batch)

    def test_verify_preview_register_exactly_once(self):
        self.member(OTHER,"GOVERN")
        self.call(PATH,self.request,A,403)
        self.call(PATH,self.request,status=409)
        with patch.dict(mimic_loinc.ORIGINALS,{"labevents.csv.gz":hashlib.sha256(LABS.encode()).hexdigest()}), \
             patch.dict(visit_evidence.DEMO,{"admissions":hashlib.sha256(ADMISSIONS.encode()).hexdigest()}):
            preview = self.call(PATH,self.request)
            self.assertEqual((preview["count"],preview["anchors"],preview["eligible"]),(3,1,1))
            self.assertNotIn("MIMIC_P_",json.dumps(preview))
            self.assertEqual(self.counts(),(1,1,0,1))
            request = dict(self.request,action="register",proof=preview["proof"])
            self.call(PATH,request,OTHER,409)
            self.call(PATH,dict(request,proof="stale"),status=409)
            self.call(PATH,request)
            self.call(PATH,request,status=409)
        self.assertEqual(self.counts(),(1,1,3,1))
        issues = self.call("/intake/issues")
        self.assertFalse(issues["backlog"])
        self.assertCountEqual([r["kind"] for r in issues["groups"]],["UNIQUE","OUTSIDE","RESULT"])
        r = self.call("/intake/manifest",dict(action="preview",kind="MIMIC_LIS",through="2160-03-06",
                  sources=[self.batch],manifest="record_key\n1\n2\n3\n4\n"))
        self.assertEqual((r["counts"]["matched"],r["counts"]["held"],r["counts"]["found"]),(1,3,4))

    def test_untrusted_admission_clock_is_never_invented(self):
        with patch.dict(mimic_loinc.ORIGINALS,{"labevents.csv.gz":hashlib.sha256(LABS.encode()).hexdigest()}):
            preview = self.call(PATH,self.request)
            self.assertEqual(preview["anchors"],0)
            self.assertIn("缺少精确入出院或采样时刻",preview["groups"])
            with self.svc.db.session() as c:
                c.execute("UPDATE raw_labs SET lab_id='changed' WHERE tenant_id=?", (self.tid,))
            self.call(PATH,self.request,status=409)
        self.assertEqual(self.counts(),(1,1,0,1))
