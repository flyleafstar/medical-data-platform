"""Independent source manifests, missing data and retained reconciliation history."""
import hashlib
import json

import test_intake_review as intake
from test_associations import CT
from test_lab_replay import HEADER, FIRST, SECOND, VISIT
from test_project_spaces import ProjectCase, A, B, VIEW

PATH = "/intake/manifest"


class Collection(ProjectCase):
    add = intake.Intake.add

    def setUp(self):
        super().setUp()
        self.start(scope={"fields":{"labs":["personId","localCode","valueAsNumber"],
            "visits":["personId"],"images":["modalityCode"]}})
        self.grant()

    def check(self, batches, keys, kind="LIS"):
        return dict(action="preview",kind=kind,manifest="record_key\n"+keys,through="2026-01-31",sources=batches)

    def test_backfill_receipt_immutable_and_tenant_scoped(self):
        one = self.add({"his.csv":VISIT,"lis.csv":HEADER+FIRST})["batchId"]
        data = self.check([one],"SAMPLE-A\nSAMPLE-B\n")
        result = self.call(PATH,data)
        self.assertEqual([result["counts"][k] for k in ("expected","received","found","missing")],[2,1,1,1])
        self.assertEqual(result["rows"][0][:2],["missing",3])
        self.assertNotIn("SAMPLE-",json.dumps(result))
        save = dict(data,action="save",proof=result["proof"])
        self.call(PATH,dict(save,through="2026-02-20"),status=409)
        self.call(PATH,save,A,403)
        key = self.call(PATH,save)["id"]
        self.assertTrue(self.call(PATH,save)["unchanged"])
        other = self.add({"later.csv":HEADER+SECOND})["batchId"]
        self.call(PATH,dict(action="preview",id=key,sources=[other]),status=409)
        body = dict(action="preview",id=key,sources=[one,other])
        now = self.call(PATH,body)
        self.assertEqual((now["status"],now["total"]),("MATCHED",0))
        self.call(PATH,dict(body,proof=now["proof"],action="save"))
        self.assertEqual(self.call(PATH,{"action":"detail","id":key},B)["counts"]["missing"],1)
        self.assertEqual(self.call(PATH,{},B)["total"],2)
        self.call(PATH,body,status=409)
        self.call(PATH,{},VIEW,403)
        self.start(name="另一项目")
        self.grant()
        self.call(PATH,data,status=409)
        self.call(PATH,{"action":"detail","id":key},A,404)
        self.assertEqual(self.call(PATH,{})["total"],0)

    def test_no_duplicate_keys_or_wrong_source_and_unknown_is_not_complete(self):
        raw = "source_system,"+HEADER+"lab01,"+FIRST+"lab01,"+SECOND.replace("SAMPLE-B","").replace("96","76")
        batch = self.add({"his.csv":VISIT,"lis.csv":raw})["batchId"]
        data = self.check([batch],"SAMPLE-A")
        self.call(PATH,dict(data,manifest="record_key\n1\n1\n"),status=400)
        self.call(PATH,dict(data,manifest="patient_id,record_key\na,b"),status=400)
        report = self.call(PATH,data)
        self.assertEqual(report["status"],"UNVERIFIED")
        self.assertEqual(report["counts"]["extra"],1)
        verified = self.call(PATH,dict(data,manifest="source_system,record_key\nlab01,SAMPLE-A"))
        self.assertEqual(verified["counts"]["found"],1)
        self.assertEqual(verified["counts"]["unknown"],1)
        self.assertEqual(self.call(PATH,self.check([batch],"V1","HIS"))["status"],"MATCHED")

    def test_pacs_uid_and_file_contents(self):
        batch = self.add({"pacs.csv":CT})["batchId"]
        self.assertEqual(self.call(PATH,self.check([batch],"1.22.1","PACS"))["status"],"MATCHED")
        key = hashlib.sha256(CT.encode()).hexdigest()
        self.assertEqual(self.call(PATH,self.check([batch],key,"FILE"))["status"],"MATCHED")
        self.assertEqual(self.call(PATH,self.check([batch],"0"*64,"FILE"))["status"],"DIFFERENCES")
        raw = CT.replace("1.22.1","")
        other = self.add({"pacs2.csv":raw})["batchId"]
        self.assertEqual(self.call(PATH,self.check([other],"1.22.1","PACS"))["status"],"UNVERIFIED")

    def test_isolated_mimic_records_are_receipts_not_missing(self):
        batch = self.add({"admissions.csv":intake.ADMIT+intake.STAY,"labevents.csv":intake.LABS+intake.HIT})["batchId"]
        result = self.call(PATH,self.check([batch],"1","MIMIC_LIS"))
        self.assertEqual((result["status"],result["counts"]["held"]),("MATCHED",1))
        self.assertEqual(self.call(PATH,self.check([batch],"201","MIMIC_HIS"))["status"],"MATCHED")

    def test_invalid_date_blank_key_and_wrong_scope(self):
        batch = self.add({"his.csv":VISIT,"lis.csv":HEADER+FIRST})["batchId"]
        data = self.check([batch],"SAMPLE-A")
        self.call(PATH,dict(data,through="2026-02-30"),status=400)
        self.call(PATH,dict(data,manifest="record_key\nNULL\n"),status=400)
        report = self.call(PATH,dict(data,manifest="\ufeffrecord_key\r\nSAMPLE-A\r\n"))
        self.assertEqual(report["status"],"MATCHED")
        self.start("仅影像",scope={"fields":{"images":["personId","episodeId"]}})
        self.grant()
        batch = self.add({"his.csv":VISIT,"lis.csv":HEADER+FIRST})["batchId"]
        self.assertNotIn("LIS",self.call(PATH,{})["kinds"])
        self.call(PATH,self.check([batch],"SAMPLE-A"),status=403)

    def test_unavailable_original_not_counted_as_received(self):
        batch = self.add({"pacs.csv":CT})["batchId"]
        data = self.check([batch],hashlib.sha256(CT.encode()).hexdigest(),"FILE")
        before = self.call(PATH,data)
        root = self.svc.db.uploads_root/self.tid/batch
        path, = [f for f in root.rglob("*") if f.is_file()]
        path.rename(root.parent/"unavailable")
        self.call(PATH,dict(data,action="save",proof=before["proof"]),status=409)
        now = self.call(PATH,data)
        self.assertEqual(now["status"],"UNVERIFIED")
        self.assertEqual([now["counts"][k] for k in ("missing","lost","received")],[1,1,0])
