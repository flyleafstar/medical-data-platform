"""Independent source manifests, missing data and retained reconciliation history."""
import hashlib
import json
import secrets
from datetime import date, timedelta
from unittest.mock import patch

import test_intake_review as intake
from app.crypto_utils import compute_patient_empi, shift_date_str
from test_associations import CT
from test_lab_replay import HEADER, FIRST, SECOND, VISIT
from test_project_spaces import ProjectCase, A, B, VIEW, ref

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


class ScopedCollection(ProjectCase):
    add = intake.Intake.add
    check = Collection.check

    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        self.fields = dict(visits=["personId"], labs=["valueAsNumber"], images=["modalityCode"])
        self.start("合成对账" + secrets.token_hex(5), scope=dict(fields=self.fields))
        self.grant()
        self.visit, self.person = secrets.token_hex(8), secrets.token_hex(8)
        self.day = date(2025,1,1) + timedelta(days=secrets.randbelow(330))
        self.his = f"syxh,id_card,dept_name,admit_date\n{self.visit},{self.person},CARD,{self.day}\n"

    def scope(self, **changes):
        with self.svc.db.session() as c:
            c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                      (json.dumps(dict(fields=self.fields, **changes)),self.tid))

    def test_current_grant_applies_before_filter_paging_and_historical_backfill(self):
        good, held, other, missing, visit, person = (secrets.token_hex(7) for _ in range(6))
        his = self.his + f"{visit},{person},OTHER,{self.day}\n"
        lis = (f"source_record_id,syxh,pat_id_card,exam_date,local_code,val,unit\n"
               f"{held},{self.visit},{self.person},{self.day},K,,mmol/L\n\n"
               f"{other},{visit},{person},{self.day},K,3.2,mmol/L\n"
               f"{good},{self.visit},{self.person},{self.day},K,4.2,mmol/L\n")
        batch = self.add({"his.csv":his,"lis.csv":lis})["batchId"]
        body = dict(self.check([batch],f"{missing}\n{held}\n\n{good}\n{other}"),filter="all")
        before = self.call(PATH,body)
        self.assertCountEqual([r[:4] for r in before["rows"]],[["held",3,0,2],["matched",6,0,4],
                             ["matched",5,0,5],["missing",2,None,None]])
        by_line = {r[1]:r for r in before["rows"]}
        key = self.call(PATH,dict(body,action="save",proof=before["proof"]))["id"]
        retry = dict(action="preview",id=key,sources=[batch])
        proof = self.call(PATH,retry)["proof"]
        self.scope(department="CARD")
        history = self.call(PATH,{})
        self.assertTrue(history["restricted"])
        self.assertFalse(history["canBackfill"])
        self.assertEqual(history["rows"][0]["counts"],before["counts"])
        detail = dict(action="detail",id=key,filter="all")
        for page in (self.call(PATH,body), self.call(PATH,dict(detail,size=1,page=2),A)):
            self.assertTrue(page["restricted"])
            self.assertEqual((page["status"],page["counts"]),(before["status"],before["counts"]))
            self.assertEqual((page["total"],page["rows"]),(1,[by_line[5]]))
            for i in (2,3,6):
                self.assertNotIn(by_line[i][4],json.dumps(page))
        for choice in ("held","missing","issues"):
            self.assertEqual(self.call(PATH,dict(detail,filter=choice))["rows"],[])
        self.call(PATH,retry,status=403)
        self.call(PATH,dict(retry,action="save",proof=proof),status=403)
        self.call(PATH,dict(detail,action="download"),status=400)
        self.scope(department="OTHER")
        self.assertEqual(self.call(PATH,detail,A)["rows"],[by_line[6]])
        self.scope()
        self.assertEqual(self.call(PATH,detail)["rows"],before["rows"])

    def test_shifted_visit_and_event_dates_and_file_level_totals(self):
        v,p,d = self.visit,self.person,self.day
        a,b = secrets.token_hex(8),secrets.token_hex(8)
        uid = "1.2." + str(1+secrets.randbelow(10**9))
        later = d + timedelta(days=1)
        lis = (f"source_record_id,syxh,pat_id_card,exam_date,local_code,val,unit\n"
               f"{a},{v},{p},{d},K,0,mmol/L\n{b},{v},{p},{later},K,3.7,mmol/L\n")
        pacs = (f"syxh,pat_id_card,study_date,study_uid,series_uid,modality,slice_count\n"
                f"{v},{p},{d},{uid},{uid}.1,CT,10\n{v},{p},{later},{uid}.9,{uid}.2,CT,20\n")
        batch = self.add({"his.csv":self.his,"lis.csv":lis,"pacs.csv":pacs})["batchId"]
        shifted = shift_date_str(str(d),compute_patient_empi(p,self.tid)[2])
        self.assertNotEqual(shifted,str(d))
        self.scope(start=shifted,end=shifted)
        for kind,keys in (("HIS",v),("LIS",a+"\n"+b),("PACS",uid+".1\n"+uid+".2")):
            with self.subTest(kind=kind):
                result = self.call(PATH,dict(self.check([batch],keys,kind),filter="all"))
                self.assertEqual(result["status"],"MATCHED")
                self.assertEqual(result["counts"]["found"],len(keys.splitlines()))
                self.assertEqual([r[:4] for r in result["rows"]],[["matched",2,0,2 if kind=="LIS" else None]])
        file = self.call(PATH,dict(self.check([batch],hashlib.sha256(lis.encode()).hexdigest(),"FILE"),filter="all"))
        self.assertEqual((file["counts"]["received"],file["counts"]["found"],file["rows"]),(3,1,[]))
        self.scope(start=str(d))
        self.assertEqual(self.call(PATH,dict(self.check([batch],a),filter="all"))["rows"],[])

    def test_mimic_does_not_expose_unassigned_original_lines(self):
        p,v,a,b = secrets.SystemRandom().sample(range(100000,999999),4)
        admit = intake.ADMIT + f"{p},{v},{self.day} 04:00:00,{self.day} 20:00:00\n"
        labs = (intake.LABS + f"{a},{p},,400,5,5,{self.day} 07:00:00,mmol/L\n\n"
                f"{b},{p},{v},400,6,6,{self.day} 09:00:00,mmol/L\n")
        batch = self.add({"admissions.csv":admit,"labevents.csv":labs})["batchId"]
        self.scope(end="2200-01-01")
        data = dict(self.check([batch],f"{a}\n{b}","MIMIC_LIS"),filter="all")
        report = self.call(PATH,data)
        self.assertEqual((report["counts"]["held"],report["counts"]["found"]),(1,2))
        self.assertEqual([r[:4] for r in report["rows"]],[["matched",3,0,4]])
        self.assertEqual(self.call(PATH,dict(self.check([batch],str(v),"MIMIC_HIS"),filter="all"))["total"],1)

    def test_same_line_across_batches_needs_current_original_evidence(self):
        v,p,a,b = (secrets.token_hex(8) for _ in range(4))
        self.add({"his.csv":self.his + f"{v},{p},OTHER,{self.day}\n"})
        head = "source_record_id,syxh,pat_id_card,exam_date,local_code,val,unit\n"
        one = self.add({"lis.csv":head + f"{a},{v},{p},{self.day},K,1.1,mmol/L\n"})["batchId"]
        two = self.add({"lis.csv":head + f"{b},{self.visit},{self.person},{self.day},K,2.2,mmol/L\n"})["batchId"]
        self.scope(department="CARD")
        body = dict(self.check([one,two],a),filter="all")
        report = self.call(PATH,body)
        self.assertEqual(report["counts"]["received"],2)
        self.assertEqual([r[:4] for r in report["rows"]],[["extra",None,report["sources"].index(two),2]])
        key = self.call(PATH,dict(body,action="save",proof=report["proof"]))["id"]
        detail = dict(action="detail",id=key,filter="all")
        self.assertEqual(self.call(PATH,detail)["rows"],report["rows"])
        asset = next(x for x in self.board()["assets"] if x["id"]==two)
        self.call("/batches/change",dict(ref(asset),action="archive"))
        current = self.call(PATH,detail)
        self.assertEqual(current["counts"],report["counts"])
        self.assertEqual(current["rows"],[])
