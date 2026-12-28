"""Research table through the same access, freeze, review, release and export API as other projections."""
import io
import json
import zipfile

from app.identity import episode_id
from test_intake_review import ADMIT, LABS, STAY, request
from test_project_spaces import A, FIELDS, SCIENTIST, VIEW, ProjectCase

SCOPE = {"fields":{"labs":FIELDS},"variables":["diagnosis","treatment","followup"]}
LAB = dict(key="glu",code="50931",unit="mg/dL",metrics=["first","baseline","after","delta","pct"])
PLAN = dict(labs=[LAB], treatment="MED",firstHours=24,beforeHours=3,afterHours=4,diagnosis=True,outcome="readmission",days=30)
VISITS = ADMIT + STAY + "101,202,2160-04-04 12:00:00,2160-04-05 12:00:00\n102,203,2160-03-06 12:00:00,2160-03-07 12:00:00\n"
RX = """subject_id,hadm_id,emar_id,charttime,medication,event_txt
101,201,m1,2160-03-04 02:59:59,MED,Administered
101,201,m2,2160-03-04 06:00:00,MED,Not Given
101,201,m3,2160-03-04 09:00:00,MED,Administered
101,201,m4,2160-03-04 18:00:00,MED,Administered
101,202,m5,2160-04-04 15:00:00,MED,Administered
"""
DX = """subject_id,hadm_id,seq_num,icd_code,icd_version
101,201,2,X4,10
101,201,1,0123,9
101,202,1,E111,10
"""
VALUES = LABS + """1,101,201,50931,999,999,2160-03-04 03:59:59,mg/dL
2,101,201,50931,80,80,2160-03-04 04:00:00,mg/dL
3,101,201,50931,120,120,2160-03-04 06:00:00,mg/dL
4,101,201,50931,333,333,2160-03-04 09:00:00,mg/dL
5,101,201,50931,20,20,2160-03-04 10:00:00,mmol/L
6,101,201,50931,90,90,2160-03-04 13:00:00,mg/dL
7,101,201,50912,2,2,2160-03-04 06:00:00,mg/dL
8,101,202,50931,0,0,2160-04-04 14:00:00,mg/dL
9,101,202,50931,5,5,2160-04-04 16:00:00,mg/dL
10,102,203,50931,88,88,2160-03-06 13:00:00,mg/dL
"""
FILES = {"admissions.csv":VISITS, "labevents.csv":VALUES, "diagnoses_icd.csv":DX, "emar.csv":RX}


class ResearchTable(ProjectCase):
    def setup_table(self, scope=SCOPE, files=FILES, threshold=None):
        self.start(scope=scope)
        self.member(SCIENTIST,"RESEARCH")
        self.grant()
        self.call("/ingestion/upload",request(files))
        self.govern()
        criteria = dict(domain="labs",code="50931",unit="mg/dL")
        if threshold is not None:
            criteria["minimum"] = threshold
        self.list_id = self.act("cohort",SCIENTIST,criteria=criteria,name="研究名单")["id"]
        self.ep = episode_id(self.tid,"MIMIC_H_201")

    def preview(self, plan=PLAN, status=200, **args):
        return self.act("preview-extract",SCIENTIST,status,cohortId=self.list_id,selection={"domain":"analysis","plan":plan},**args)

    def save(self, preview, status=200, plan=PLAN):
        return self.act("freeze",SCIENTIST,status,cohortId=self.list_id,selection={"domain":"analysis","plan":plan},
                        name="变量",versionTag="v1",confirm=True,preview=preview["proof"])

    def test_values_sources_readmission_and_boundary(self):
        self.setup_table()
        options = self.act("preview-cohort",SCIENTIST,view="variable-options")
        self.assertEqual(options["treatment"],[{"code":"MED","count":2}])
        v = self.preview()
        self.assertEqual((v["total"],v["patients"],v["complete"]), (3,2,1))
        rows = {r["episodeId"]:r for r in v["rows"]}
        r = rows[self.ep]
        self.assertEqual([r[k] for k in v["fields"][2:]], [5,80,120,90,-30,-25,"ICD9","0123",1,30])
        self.assertEqual(v["missing"]["followup"],2)
        self.assertEqual((v["people"],self.preview(filled="glu_delta")["people"]),(2,1))
        self.assertEqual(self.preview(missing="followup")["total"],2)
        self.assertEqual(self.preview(search=self.ep)["total"],1)
        zero = rows[episode_id(self.tid,"MIMIC_H_202")]
        self.assertEqual(zero["glu_delta"],5)
        self.assertIsNone(zero["glu_pct"])
        self.assertEqual(self.preview(proof=v["proof"],field="glu_pct",episodeId=zero["episodeId"])["reason"],"基线为零，无法计算变化率")
        for f in v["fields"]:
            d = self.preview(proof=v["proof"],field=f,episodeId=self.ep)
            self.assertEqual(d["value"],r[f])
            self.assertTrue(d["sources"])
            for secret in ("MIMIC_H_", "2160-03-", "patient_id", "rawSyxh", "emar_id", "relativePath"):
                self.assertNotIn(secret,json.dumps(d))
        trace = self.preview(proof=v["proof"],field="glu_delta",episodeId=self.ep)
        self.assertEqual([(e["table"],e["line"]) for e in trace["sources"]],[("labevents",4),("emar",4),("labevents",7)])
        short = self.preview(dict(PLAN,beforeHours=2,afterHours=3,days=29),search=self.ep)
        self.assertTrue(all(short["rows"][0][k] is None for k in ("glu_baseline","glu_after","glu_delta","followup")))
        plus = self.preview(dict(PLAN,labs=[LAB,dict(LAB,key="cr",code="50912",metrics=["first"])]))
        self.assertEqual(next(r["cr_first"] for r in plus["rows"] if r["episodeId"]==self.ep),2)

    def test_snapshot_double_review_and_corrected_source(self):
        self.setup_table(threshold=100)
        v = self.preview()
        self.assertEqual(v["total"],1)
        self.assertEqual(v["rows"][0]["followup"],1)
        self.save(self.preview(dict(PLAN,days=29)),409)
        key = self.save(v)["datasetId"]
        target = dict(datasetId=key,episodeId=self.ep,field="glu_delta")
        self.call("/projects/content",target,VIEW,404)
        d = self.call("/projects/content",target,A)
        self.assertEqual(d["value"],-30)
        self.publish(key)
        self.call("/projects/content",target,VIEW,403)
        self.call("/projects/content",dict(target,field="localCode"),SCIENTIST,404)
        self.call("/projects/content",dict(target,episodeId="absent"),SCIENTIST,404)
        path = self.approve(key,"zip")
        data = self.call(path,{},VIEW)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(json.loads(z.read("records.jsonl")),v["rows"][0])
            self.assertEqual(json.loads(z.read("dictionary.json"))["fields"],v["dictionary"])
            self.assertEqual(json.loads(z.read("lineage.jsonl"))["cells"]["glu_delta"]["traceId"],d["traceId"])
            self.assertNotIn(b'rawSyxh',z.read("lineage.jsonl"))
            self.assertIn(b',-30',z.read("records.csv"))
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET val=95 WHERE tenant_id=? AND source_record_id='MIMIC_IV:6'",(self.tid,))
        self.call("/projects/content",target,SCIENTIST,409)
        self.call(path,{},VIEW,409)

    def test_permission_and_invalid_definitions(self):
        self.setup_table(scope={"fields":{"labs":FIELDS}})
        opts = self.act("preview-cohort",SCIENTIST,view="variable-options")
        self.assertNotIn("treatment",opts)
        self.preview(status=403)
        p = dict(PLAN,labs=[dict(LAB,metrics=["first"])],diagnosis=False,outcome="",treatment="")
        self.assertEqual(self.preview(p)["fields"],["personId","episodeId","glu_first"])
        for patch in (dict(labs=[]),dict(labs=[LAB]),dict(days=True),dict(firstHours=0),dict(code="x"),
                      dict(labs=[dict(LAB,key="=x")]),dict(labs=[dict(LAB,metrics=["first","first"])])):
            self.preview(dict(p,**patch),400)
        self.preview(p,409,field="glu_first",episodeId=self.ep)
        self.act("preview-cohort",VIEW,403,view="variable-options")

    def test_ties_and_unknown_times_are_not_zero(self):
        files = {**FILES, "labevents.csv":VALUES+"11,101,201,50931,76,76,2160-03-04 06:00:00,mg/dL\n12,101,202,50931,5,5,2160-04-04,mg/dL\n"}
        self.setup_table(files=files)
        p = self.preview()
        a = self.preview(proof=p["proof"],episodeId=self.ep,field="glu_baseline")
        self.assertIn("并列",a["reason"])
        self.assertIsNone(a["value"])
        self.assertEqual(p["missing"]["glu_delta"],3)
        self.assertEqual(p["missing"]["glu_first"],1)
        self.assertEqual(p["missing"]["tx_hours"],1)

    def test_explicit_followup_zero_in_hospital_csv(self):
        his = "syxh,id_card,visit_type,入院时间,出院时间,dept_name\nV1,P1,住院,2025-03-04 03:00:00,2025-03-05 02:59:00,内科\n"
        lis = "syxh,pat_id_card,检验时间,local_code,local_name,val,unit\nV1,P1,2025-03-04 03:30:00,50931,测试,123,mg/dL\nV1,P1,2025-03-04 05:30:00,50931,测试,131,mg/dL\n"
        events = """visit_id,patient_id,kind,code,event_time,value
V1,P1,treatment,MED,2025-03-04 04:30:00,GIVEN
V1,P1,diagnosis,E110,2025-03-05 02:59:00,ICD10
V1,P1,followup,FLAG,2025-03-07 03:00:00,1
V1,P1,followup,FLAG,2025-03-09 02:59:00,0
"""
        self.setup_table(files={"his.csv":his,"lis.csv":lis,"research_events.csv":events})
        plan = dict(PLAN,outcome="event:FLAG")
        p = self.preview(plan)
        self.assertEqual([p["rows"][0][k] for k in ("glu_first","glu_delta","dx_code","followup","followup_days")],[123,8,"E110",0,4])
        self.assertEqual(p["complete"],1)
        frozen = self.save(p,plan=plan)["datasetId"]
        source = self.call("/projects/content",dict(datasetId=frozen,episodeId=p["rows"][0]["episodeId"],field="followup"),A)
        self.assertEqual((source["sources"][0]["line"],source["value"]),(5,0))
        self.publish(frozen)
        self.assertEqual(json.loads(self.call(self.approve(frozen),{},VIEW))["followup"],0)


    def test_tied_sources_and_completeness_filters(self):
        self.setup_table(files={**FILES,"emar.csv":RX+"101,201,m6,2160-03-04 09:00:00,MED,Administered\n"})
        tx = self.act("preview-cohort",SCIENTIST,view="variable-options")["treatment"][0]
        self.assertEqual((tx["count"],tx["ambiguous"]), (2,1))
        v = self.preview()
        for field in ("tx_hours","glu_delta"):
            source = self.preview(proof=v["proof"],field=field,episodeId=self.ep)
            self.assertIsNone(source["value"])
            self.assertEqual([r["line"] for r in source["alternatives"]], [4,7])
        self.assertEqual(self.preview(filled="*")["total"],0)
        self.assertEqual(self.preview(filled="glu_delta")["total"],1)
        self.preview(filled="bad",status=400)
        self.preview(filled="glu_first",missing="glu_delta",status=400)

    def test_stay_screen_same_list_after_version_and_csv(self):
        self.setup_table()
        rule = dict(domain="labs",code="50931",unit="mg/dL",minimum=70,
                    encounter=dict(window="hours",pick="first",fromHour=0,toHour=24))
        screen = self.act("preview-cohort",SCIENTIST,criteria=rule)
        cohort = self.act("cohort",SCIENTIST,criteria=rule,preview=screen["preview"],name="首次入组")
        self.list_id = cohort["id"]
        v = self.preview()
        self.assertEqual(v["count"],2)
        self.assertEqual(self.preview(filled="*")["total"],1)
        self.preview(proof=v["proof"],plan=dict(PLAN,days=7),field="followup",episodeId=self.ep,status=409)
        key = self.save(v)["datasetId"]
        self.publish(key)
        data = self.call(self.approve(key,"csv"),{},VIEW).decode("utf-8-sig")
        self.assertIn(",0123,",data)
        self.assertIn(",-30.0,",data)
        self.assertNotIn("null",data)

    def test_snapshot_detects_membership_or_source_drift(self):
        self.setup_table()
        v = self.preview()
        with self.svc.db.session() as conn:
            conn.execute("UPDATE project_cohorts SET members=? WHERE tenant_id=? AND cohort_id=?",
                         (json.dumps([self.ep]),self.tid,self.list_id))
        self.save(v,409)

    def test_event_validation_rejects_foreign_patient_and_planned_order(self):
        from app.variable_sources import validate_events
        visit = dict(syxh="V",visit_type="INPATIENT",id_card="P",admitted="2025-01-01 00:00:00",discharged="2025-01-02 00:00:00")
        record = dict(patient_id="P",visit_id="V",kind="treatment",event_time=visit["admitted"],code="ABC",value="GIVEN")
        validate_events([record],[visit])
        for patch in (dict(patient_id="Q"),dict(visit_id="Z"),dict(value="ORDERED"),dict(event_time="2025-01-01"),
                      dict(kind="followup",value="1"),dict(kind="diagnosis",value="ICD9"),dict(code="=X")):
            with self.assertRaises(ValueError):
                validate_events([{**record,**patch}],[visit])

    def test_missing_time_keeps_source_location_and_zero_not_null(self):
        self.setup_table(files={**FILES, "labevents.csv":VALUES.replace("2160-03-04 04:00:00","2160-03-04")})
        v = self.preview()
        src = self.preview(proof=v["proof"],field="glu_first",episodeId=self.ep)
        self.assertEqual(src["alternatives"][0]["line"],3)
        self.assertIsNone(src["value"])
        key = self.save(v)["datasetId"]
        self.publish(key)
        data = self.call(self.approve(key,"zip"),{},VIEW)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            import csv
            rows = list(csv.DictReader(io.StringIO(z.read("records.csv").decode("utf-8-sig"))))
            row = next(r for r in rows if r["episodeId"]==episode_id(self.tid,"MIMIC_H_202"))
            self.assertEqual(float(row["glu_baseline"]),0)
            self.assertEqual(row["glu_pct"],"")
            values = [json.loads(r) for r in z.read("records.jsonl").splitlines()]
            self.assertTrue(any(r["glu_baseline"]==0 and r["glu_pct"] is None for r in values))
