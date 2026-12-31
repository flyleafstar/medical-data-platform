"""Original files -> reversible preview -> project quarantine -> independently approved links."""
import base64
import io
import json

import openpyxl
import pydicom

from test_project_spaces import ProjectCase, A, B, FIELDS, VIEW, ref
from test_public_formats import dicom

ADMIT = "subject_id,hadm_id,admittime,dischtime\n"
STAY = "101,201,2160-03-04 04:00:00,2160-03-05 12:00:00\n"
LABS = "labevent_id,subject_id,hadm_id,itemid,value,valuenum,charttime,valueuom\n"
HIT = "1,101,,400,43,43,2160-03-04 04:00:00,mmol/L\n"
PATH = "/ingestion/prepare"
LINK_FIELDS = dict(labs=FIELDS+["alignmentSource"],visits=["episodeId","personId"])


def request(files, **data):
    def file(name, raw):
        if isinstance(raw,str):
            return dict(name=name,content=raw,encoding="utf-8")
        return dict(name=name,content=base64.b64encode(raw).decode())
    return dict(files=[file(*item) for item in files.items()],packageName="原表",mode="preview",**data)


def image(modality="CR", **kwargs):
    ds = pydicom.dcmread(io.BytesIO(dicom()))
    ds.PatientID,ds.PatientSex,ds.Modality = "SAMPLE","F",modality
    ds.BodyPartExamined,ds.StudyDescription = "CHEST","Chest Study"
    for key,val in kwargs.items():
        setattr(ds,key,val)
    out = io.BytesIO()
    ds.save_as(out,enforce_file_format=True)
    return out.getvalue()


class Intake(ProjectCase):
    def setUp(self):
        super().setUp()
        self.start(scope={"fields":dict(LINK_FIELDS,images=["episodeId"])})
        self.grant()

    def add(self, files, **kwargs):
        body = request(files,**kwargs)
        preview = self.call(PATH,body)
        return self.call(PATH,dict(body,mode="commit",proof=preview["proof"]))

    def propose(self, item, action="LINK", **kw):
        preview = self.call("/intake/inspect",item)
        body = dict(item,proof=preview["proof"],action=action,reason="逐项检查来源证据",**kw)
        return self.call("/intake/propose",body)["id"]

    def decision(self, key, status=200, decision="APPROVE"):
        data = {"decisionId":key}
        view = self.call("/intake/inspect",data,A)
        return self.call("/intake/review",dict(data,proof=view["proof"],comment="已检查明细",decision=decision),A,status)

    def counts(self):
        with self.svc.db.session() as c:
            return tuple(c.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=?", (self.tid,)).fetchone()[0]
                         for table in ("raw_visits","raw_labs","intake_holds","import_batches"))

    def test_preview_rollback_tamper_and_idempotence(self):
        body = request({"admissions.csv":ADMIT+STAY})
        self.call(PATH,body,A,403)
        self.call(PATH,dict(body,projectId="other"),status=403)
        self.call(PATH,dict(body,headerRow=21),status=400)
        pre = self.call(PATH,body)
        self.assertEqual((0,0,0,0),self.counts())
        commit = dict(body,mode="commit",proof=pre["proof"])
        self.call(PATH,dict(commit,packageName="篡改批次名"),status=409)
        self.assertFalse(list((self.svc.db.uploads_root/self.tid).rglob("*")))
        self.call(PATH,commit)
        self.call(PATH,commit,status=409)
        self.assertEqual((1,0,0,1),self.counts())
        self.call("/intake/issues",actor=VIEW,status=403)

    def test_review_and_subset(self):
        labs = LABS+HIT+HIT.replace("1,101","2,101").replace("04 04","05 12")
        b = self.add({"admissions.csv":ADMIT+STAY,"labevents.csv":labs})
        item = dict(batchId=b["batchId"],kind="UNIQUE")
        pre = self.call("/intake/inspect",dict(item,size=1))
        self.assertEqual(2,pre["total"])
        self.assertEqual(0,pre["rows"][0]["minutesFromAdmission"])
        self.assertNotIn("MIMIC_",json.dumps(pre))
        self.assertNotIn("2160-",json.dumps(pre))
        key = self.propose(item,selected=[pre["rows"][0]["ref"]])
        self.assertEqual((1,0,2,1),self.counts())
        body = dict(decisionId=key,proof=pre["proof"],decision="APPROVE",comment="不能代审")
        self.call("/intake/review",body,status=403)
        self.call("/intake/review",body,A,409)
        self.assertEqual("LINKED",self.decision(key)["status"])
        self.decision(key,409)
        self.assertEqual((1,1,2,1),self.counts())
        ep, = self.call("/fusion/execute",{})
        self.assertEqual("REVIEWED_WINDOW",ep["lisDetails"][0]["alignmentSource"])
        self.assertEqual("REVIEWED_WINDOW",ep["alignmentMethod"])
        self.assertIsNone(ep["alignmentConfidence"])
        other = self.propose(item,"EXCLUDE")
        self.assertEqual("RETURNED",self.decision(other,decision="RETURN")["status"])
        self.decision(self.propose(item,"EXCLUDE"))
        history = self.call("/intake/issues")
        self.assertFalse(history["groups"])
        self.assertEqual(["EXCLUDED","RETURNED","LINKED"],[r["status"] for r in history["history"]])
        self.assertEqual((1,1,2,1),self.counts())
        self.call(PATH,request({"labevents.csv":labs}),status=400)
        self.assertEqual((1,1,2,1),self.counts())

    def test_new_stay_invalidates_candidate(self):
        b = self.add({"admissions.csv":ADMIT+STAY,"labevents.csv":LABS+HIT})
        key = self.propose(dict(batchId=b["batchId"],kind="UNIQUE"))
        self.add({"admissions.csv":ADMIT+STAY.replace("201,","202,")})
        self.assertTrue(self.call("/intake/inspect",dict(decisionId=key),B)["stale"])
        self.decision(key,409)
        self.decision(key,decision="RETURN")
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual("MULTIPLE",group["kind"])
        view = self.call("/intake/inspect",group)
        self.assertFalse(view["canLink"])
        self.call("/intake/propose",dict(group,action="LINK",proof=view["proof"],reason="不可擅自关联"),status=400)
        self.assertEqual((2,0,1,2),self.counts())

    def test_missing_conflict_precision_and_dates(self):
        rows = HIT.replace("101,,","101,207,")+HIT.replace("1,101,,","2,105,201,")+HIT.replace(
            "1,101","3,101").replace("04 04","04 03")+HIT.replace("1,101","4,101").replace(
            " 04:00:00","")+HIT.replace("1,101","5,101").replace("2160-","x-")
        b = self.add({"admissions.csv":ADMIT+STAY,"labevents.csv":LABS+rows})
        groups = self.call("/intake/issues")["groups"]
        self.assertEqual({"CONFLICT","OUTSIDE","DATE","MISSING","PRECISION"},{g["kind"] for g in groups})
        self.add({"admissions.csv":ADMIT+STAY.replace("201,","207,")})
        key = self.propose(dict(batchId=b["batchId"],kind="EXACT"))
        self.assertEqual("LINKED",self.decision(key)["status"])
        self.assertEqual((2,1,5,2),self.counts())
        labs = [lb for ep in self.call("/fusion/execute",{}) for lb in ep["lisDetails"]]
        self.assertEqual(["REVIEWED_VISIT"],[r["alignmentSource"] for r in labs])

    def test_ar_original_second_row_and_missing_study(self):
        from app.study_intake import AR,FINDINGS
        book = openpyxl.Workbook()
        people = book.active
        people.append(["说明"])
        people.append(AR)
        people.append(["SAMPLE",40,"F"])
        notes = book.create_sheet("Imaging Studies")
        notes.append(["说明"])
        notes.append(FINDINGS)
        notes.append(["SAMPLE",-2,"Chest Study","CR","合成所见"])
        def excel():
            fp = io.BytesIO()
            book.save(fp)
            return fp.getvalue()
        data = {"clinical.xlsx":excel(),"scan.dcm":image()}
        self.call(PATH,request({"clinical.xlsx":excel()},profile="ar"),status=400)
        self.call(PATH,request(dict(data,**{"scan.dcm":image(PatientSex="M")}),profile="ar"),status=400)
        notes.append(["SAMPLE",0,"Chest Study","DX","其他所见"])
        self.call(PATH,request({"clinical.xlsx":excel(),"scan.dcm":image()},profile="ar"),status=400)
        result = self.add(data,profile="ar")
        self.assertEqual(2,result["headerRow"])
        self.assertEqual(1,result["counts"]["emrDocs"])
        self.assertEqual(1,result["counts"]["pacsSeries"])
        self.assertEqual("STUDY_TIMELINE",self.call("/fusion/execute",{})[0]["alignmentMethod"])
        self.assertEqual((1,0,0,1),self.counts())

    def test_ny_wide_summaries_never_become_specimen_results(self):
        headers = "to_patient_id,visit_start_datetime,visit_concept_name,gender_concept_name,4000-1_X,4000-1_X.1\n"
        row = "SAMPLE,01/01/2025,Inpatient Visit,Female,9,9\n"
        def source(sheet, scan=image()):
            return {"clinical.csv":headers+sheet,"x.dcm":scan}
        for invalid in [source(row+row),source(row.replace("2025","2024")),source(row,image("CT")),
                        source(row,image(StudyDate="",ContentDate="20250101")),source(row.replace("Female","Foo"))]:
            self.call(PATH,request(invalid,profile="ny"),status=400)
        hint = self.call(PATH,request({"test.dcm":image()})|{"mode":"group"})
        self.assertNotIn("SAMPLE",json.dumps(hint))
        self.assertEqual(2,self.add(source(row),profile="ny")["held"])
        self.assertEqual((1,0,2,1),self.counts())
        self.assertEqual("SAME_DAY_STUDY",self.call("/fusion/execute",{})[0]["alignmentMethod"])
        groups = self.call("/intake/issues")["groups"]
        self.assertEqual({"DUPLICATE","SUMMARY"},{g["kind"] for g in groups})
        view = self.call("/intake/inspect",groups[0])
        self.assertEqual(9,view["rows"][0]["value"])
        self.assertTrue(view["rows"][0]["episodeId"])
        self.assertFalse(view["canLink"])

    def test_custom_header(self):
        table = "内部使用\nsyxh,id_card,admit_date,discharge_date,dept_name\nV111,P111,2025-01-01,2025-01-01,呼吸科\n"
        self.assertEqual(1,self.add({"his.csv":table},headerRow=2)["counts"]["visits"])

    def test_folder_upload_and_governance_use_the_same_queue(self):
        batch = self.call("/ingestion/upload",request({"admissions.csv":ADMIT+STAY,"labevents.csv":LABS+HIT}))
        self.assertEqual(1,batch["held"])
        b = self.board()
        self.act("bind",sources=[ref(a) for a in b["assets"] if a["step"]=="ingest"],version=b["version"])
        project = self.board()["projects"][0]
        self.assertIn("接入异常"," ".join(project["errors"]))
        key = self.propose(dict(batchId=batch["batchId"],kind="UNIQUE"),"EXCLUDE")
        self.assertIn("接入异常"," ".join(self.board()["projects"][0]["errors"]))
        self.decision(key)
        self.assertNotIn("接入异常"," ".join(self.board()["projects"][0]["errors"]))
