"""Fresh synthetic transfer events. No pre-existing patients or sample workspaces."""
import base64
import csv
import io
import json
import secrets
import unittest
import zipfile
from datetime import datetime, timedelta
from unittest.mock import patch

from app import incremental, lab_timing, variable_sources
from test_project_spaces import ProjectCase, VIEW

ITEMS = [
    ("cr", "肌酐", "mg/dL", "血清", "酶法"), ("glu", "葡萄糖", "mg/dL", "血浆", "己糖激酶法"),
    ("k", "钾", "mmol/L", "血清", "电极法"), ("tnt", "心肌肌钙蛋白T", "ng/mL", "血清", "化学发光法"),
    ("ckmb", "肌酸激酶同工酶MB", "ng/mL", "血清", "化学发光法"),
    ("ntp", "N末端B型利钠肽原", "pg/mL", "血浆", "化学发光法"),
    ("na", "钠", "mmol/L", "血清", "电极法"), ("hb", "血红蛋白", "g/dL", "全血", "比色法"),
]
PLAN = dict(firstHours=24, beforeHours=24, afterHours=24, days=30, diagnosis=True, treatment="RXA",
            outcome="event:FU30", labs=[dict(key=k, code=f"CAR{i:02d}", unit=u, metrics=["first"] +
            (["baseline","after","delta","pct"] if k in ("cr","k") else []))
            for i,(k,_,u,_,_) in enumerate(ITEMS,1)])


def fresh():
    return secrets.token_hex(12)


def package():
    his = ["syxh,id_card,visit_type,入院时间,出院时间,dept_name,local_diag_code".split(",")]
    lis = ["syxh,pat_id_card,检验时间,local_code,local_name,val,unit,source_record_id,specimen_type,method".split(",")]
    events = ["visit_id,patient_id,kind,code,event_time,value".split(",")]
    patient = fresh()
    for i in range(4):
        visit, person = fresh(), patient if i<2 else fresh()
        start = datetime(2037,5,1,12,36,23)+timedelta(days=i*43)
        def stamp(s):
            return (start+timedelta(seconds=s)).isoformat(" ")
        def lab(n, s, value):
            _,name,unit,specimen,method = ITEMS[n-1]
            lis.append([visit,person,stamp(s),f"CAR{n:02d}",name,value,unit,fresh(),specimen,method])
        dx = f"I4{i}.9"
        his.append([visit, person, "INPATIENT",stamp(0),stamp(150),"CARD",dx])
        events.append([visit,person,"diagnosis",dx,stamp(150),"ICD10"])
        if i==0:
            for s,code in ((50,"CARD"), (0,"CARD"), (10,"OTHER")):
                events.append([visit,person,"service",code,stamp(s),"START"])
            events.append([visit,person,"treatment","RXA",stamp(41),"GIVEN"])
            events.append([visit,person,"followup","FU30",stamp(150+30*86400),"0"])
            for n in range(1,9):
                lab(n,10,n+10)
                lab(n,150 if n==7 else 50,n+30)
            lab(8,10,98)
            for n in (1,3):
                for s,v in ((-1,7), (9,0 if n==1 else 4), (41,20), (42,n+20), (151,6)):
                    lab(n,s,v)
        elif i in (1,2):
            if i==1:
                events.append([visit,person,"service","CARD",stamp(0),"START"])
            events.append([visit,person,"service","OTHER",stamp(1),"START"])
            lab(1,1,17)
            lab(3,151,7)
        else:
            events.append([visit,person,"service","CARD",stamp(0),"START"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf,"w") as archive:
        for name,rows in (("his",his),("lis",lis),("research_events",events)):
            f = io.StringIO(newline="")
            csv.writer(f).writerows(rows)
            archive.writestr(name+".csv",f.getvalue().encode())
    return buf.getvalue(), patient


class EmptyCourseCase(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed") as disabled:
            super().setUp()
            disabled.assert_called_once()
        with self.svc.db.session() as conn:
            for table in ("workspaces","raw_visits","raw_labs","import_batches"):
                self.assertEqual(conn.execute("SELECT count(*) FROM "+table).fetchone()[0],0)


class CourseFiles(EmptyCourseCase):
    def prepare_course(self, grant=True):
        scope = dict(department="CARD", variables=["treatment","diagnosis","followup"]+(["service"] if grant else []),
                     fields={"visits":["personId","episodeId"], "labs":["personId","episodeId","measureTimeShifted",
                             "localCode","unitStd","valueAsNumber","specimen","method","loincCode"]})
        self.start("转科取数"+fresh(),scope=scope)
        self.grant()
        raw,self.original = package()
        result = self.call("/ingestion/upload",dict(files=[dict(name="course.zip",content=base64.b64encode(raw).decode())]))
        self.assertEqual(result["held"],0)
        self.govern()
        self.cohort = self.act("cohort",name="全部住院",criteria={"domain":"visits"})["id"]
        return self.act("preview-cohort",view="variable-options")

    def table(self, status=200, **options):
        self.selection = dict(domain="analysis",plan=dict(PLAN,**options))
        return self.act("preview-extract",cohortId=self.cohort,selection=self.selection,status=status)

    def trace(self, table, i, field):
        row = next(r for r in table["rows"] if r["dx_code"]==f"I4{i}.9")
        result = self.act("preview-extract",cohortId=self.cohort,selection=self.selection,
                          field=field,episodeId=row["episodeId"],proof=table["proof"])
        self.assertNotIn(self.original,json.dumps(result))
        return result

    def test_service_changes_only_labs_and_survives_freeze(self):
        options = self.prepare_course()
        self.assertCountEqual(options["service"],[dict(code="CARD",count=3),dict(code="OTHER",count=3)])
        whole = self.table()
        column = whole["dictionary"]["cr_first"]
        self.assertEqual((column["specimen"],column["method"],column["sourceUnit"]),("血清","酶法","mg/dL"))
        self.assertNotIn("loinc",column)
        self.assertEqual(column["mappingStatus"],"UNMAPPED")
        self.assertNotIn("LOINC-UNMAPPED",json.dumps(whole["dictionary"]))
        self.assertEqual((whole["people"],whole["total"],len(whole["fields"])),(3,4,23))
        source = self.trace(whole,0,"glu_first")["sources"][0]
        self.assertEqual((source["service"], source["serviceStatus"],source["seconds"]),("OTHER","matched",10))
        self.assertEqual(source["serviceSource"]["seconds"],10)
        self.assertEqual(source["serviceSource"]["table"],"events")
        unknown = self.trace(whole,2,"cr_first")["sources"][0]
        self.assertEqual(unknown["serviceStatus"],"unknown")
        self.assertNotIn("serviceSource",unknown)
        self.assertEqual(self.trace(whole,0,"hb_first")["candidateCount"],2)
        self.assertEqual(self.table(service="")["rows"],whole["rows"])
        other = self.table(service="OTHER")
        card = self.table(service="CARD")
        for result in (other,card):
            self.assertEqual(result["fields"],whole["fields"])
            for name in ("personId","episodeId","tx_hours","dx_system","dx_code","followup","followup_days"):
                self.assertEqual([r[name] for r in result["rows"]],[r[name] for r in whole["rows"]])
        def first(table):
            return next(r for r in table["rows"] if r["dx_code"]=="I40.9")
        a,b,c = map(first,(whole,card,other))
        self.assertEqual([b[k+"_first"] for k,*_ in ITEMS],[0,32,4,34,35,36,37,38])
        self.assertEqual([a["cr_baseline"],a["cr_after"],a["k_delta"],a["followup"],a["followup_days"]],[11,21,10,0,30])
        self.assertEqual([b["cr_baseline"],b["cr_after"],b["cr_pct"],b["k_delta"],b["k_pct"]],[0,31,None,29,725])
        self.assertEqual([c["cr_first"],c["cr_after"],c["hb_first"]],[11,21,None])
        self.assertEqual(self.trace(card,0,"na_first")["sources"][0]["seconds"],150)
        for i in (1,2,3):
            detail = self.trace(card,i,"cr_first")
            self.assertIsNone(detail["value"])
            self.assertIn("采样科室",detail["reason"])
        self.assertEqual(self.trace(card,1,"k_first")["alternatives"][0]["serviceStatus"],"outside")
        key = self.freeze(self.cohort, selection=self.selection)
        self.publish(key)
        query = dict(datasetId=key,episodeId=b["episodeId"],field="glu_first")
        self.call("/projects/content",query,VIEW,403)
        frozen = self.call("/projects/content",query)["sources"][0]
        self.assertEqual((frozen["service"],frozen["serviceSource"]["seconds"]),("CARD",50))
        self.table(status=409,service="UNLISTED")
        self.table(status=400,service=["CARD"])

    def test_timed_stay_with_separate_course_source(self):
        # Feed real HIS/LIS through separate v4 batches and supply only the new EVENT stream at the clock boundary.
        scope = dict(variables=["service"],fields={"visits":["episodeId"],"labs":[
            "personId","episodeId","measureTimeShifted","valueAsNumber","unitStd","localCode"]})
        self.start("分批采样"+fresh(),scope=scope)
        self.grant()
        visit, patient = fresh(), fresh()
        day = "2039-08-18"
        def upload(n,domain,key,**values):
            stream = io.StringIO(newline="")
            writer = csv.DictWriter(stream,fieldnames=incremental.TIMED)
            writer.writeheader()
            writer.writerow(dict(change_no=n,domain=domain,operation="UPSERT",record_key=key,visit_key=visit,
                patient_key=patient,event_date=day,updated_at=day+"T23:13:02+08:00",**values))
            body = dict(source="CSV",csv=stream.getvalue())
            preview = self.call("/feeds/preview",body)
            self.call("/feeds/run",dict(body,token=preview["token"]))
        upload(1,"HIS",visit,department="CARD",visit_type="INPATIENT",
               admitted_at=day+" 11:10:05",discharged_at=day+" 12:10:05")
        upload(2,"LIS",fresh(),item_name="肌酐",item_code="CAR01",unit="mg/dL",result_value="0",
               result_kind="NUMBER",sampled_at=day+" 11:10:10",specimen="血清",method="酶法")
        self.govern()
        self.cohort = self.act("cohort",name="分批住院",criteria=dict(domain="visits"))["id"]
        self.original = patient
        options = dict(treatment="",diagnosis=False,outcome="",labs=[
            dict(key="cr",code="CAR01",unit="mg/dL",metrics=["first"])])
        original = lab_timing.originals
        changes = [(31,"CARD","11:10:05"),(39,"OTHER","11:10:10")]
        def augmented(ctl,sources,extra=(),**kwargs):
            for batch,table,meta,data in original(ctl,sources,extra,**kwargs):
                if table=="增量" and "events" in extra:
                    rows = json.loads(data)
                    sample = next((r for r in rows if r["domain"]=="LIS"),None)
                    if sample:
                        for seq,code,at in changes:
                            rows.append(dict(domain="EVENT",item_code="",seq=seq,visit_key=sample["visit_key"],
                                patient_key=sample["patient_key"],event_kind="service",event_code=code,
                                event_value="START",event_time=day+" "+at))
                        data = json.dumps(rows).encode()
                yield batch,table,meta,data
        def read(service=""):
            page = self.table(service=service,**options)
            return self.act("preview-extract",cohortId=self.cohort,selection=self.selection,
                            field="cr_first",episodeId=page["rows"][0]["episodeId"],proof=page["proof"])
        self.assertEqual(read()["sources"][0]["serviceStatus"],"unknown")
        with patch.object(lab_timing,"originals",augmented):
            detail = read("OTHER")
            self.assertEqual(detail["value"],0)
            source = detail["sources"][0]["serviceSource"]
            self.assertEqual((source["table"],source["line"],source["seconds"]),("增量",39,5))
            self.assertNotEqual(source["batch"],detail["anchor"]["batch"])
            self.assertIsNone(read("CARD")["value"])
            changes.append((43,"CARD","11:10:10"))
            conflict = read()["sources"][0]
            self.assertEqual(conflict["serviceStatus"],"conflict")
            self.assertNotIn("serviceSource",conflict)
            self.assertIsNone(read("OTHER")["value"])

    def test_legacy_scope_never_returns_service(self):
        options = self.prepare_course(grant=False)
        self.assertNotIn("service",options)
        whole = self.table()
        self.assertNotIn("service",json.dumps(self.trace(whole,0,"glu_first")))
        self.assertNotIn("service",json.dumps(self.trace(whole,0,"hb_first")))
        self.table(status=403,service="CARD")
        self.selection = dict(domain="analysis",plan=PLAN)
        key = self.freeze(self.cohort,selection=self.selection)
        self.publish(key)
        result = self.call(self.approve(key,"zip"),{},VIEW)
        with zipfile.ZipFile(io.BytesIO(result)) as archive:
            for name in archive.namelist():
                self.assertNotIn(b"service",archive.read(name))


class CourseEvents(unittest.TestCase):
    def test_cross_batch_sequence_keys_time_and_grants(self):
        visit, patient, anchor, detail = (fresh() for _ in range(4))
        start = datetime(2038,6,3,12,0,1)
        def event(seq, kind, code, value, s, **changes):
            row = dict(domain="EVENT",operation="UPSERT",visit_key=visit,patient_key=patient,seq=seq,
                       event_kind=kind,event_code=code,event_value=value,
                       event_time=(start+timedelta(seconds=s)).isoformat(" "))
            return {**row,**changes}
        data = [dict(domain="HIS"),dict(domain="LIS"),
                event(61,"service","CARD","START",0),
                event(64,"service","OTHER","START",17),
                event(68,"treatment","RXA","GIVEN",20),
                event(71,"diagnosis","I49.9","ICD10",30),
                event(78,"followup","FU30","0",86430),
                event(79,"service","OTHER","START",9,visit_key=fresh()),
                event(81,"service","OTHER","START",3,patient_key=fresh()),
                event(83,"service","OTHER","START",-1),
                event(85,"treatment","RXA","GIVEN",31),
                event(87,"diagnosis","I49.9","ICD10",29),
                event(89,"service","CARD","START",5,operation="DELETE")]
        files = [(detail,"增量",{"relativePath":fresh()},json.dumps(data).encode())]
        def read(grants, end=""):
            return variable_sources.events(files, grants, {visit:dict(batchId=anchor,anchorEventDate="2038-03-01")},
                {visit:(patient,start,30)},dict(start="",end=end))[visit]
        events = read(variable_sources.GRANTS)
        self.assertEqual([r["line"] for r in events],[61,64,68,71,78])
        self.assertEqual([r["seconds"] for r in events],[0,17,20,30,86430])
        self.assertTrue(all(r["table"]=="增量" and r["batch"]==detail for r in events))
        self.assertEqual([r["line"] for r in read(["service","followup"],"2038-03-01")],[61,64])
        self.assertEqual([r["line"] for r in read(["treatment"])],[68])
        self.assertNotIn(visit,json.dumps(events))
        self.assertNotIn(patient,json.dumps(events))


class RoundingV2(EmptyCourseCase):

    def prepare_rounding(self):
        scope = dict(variables=["treatment","followup","service"],fields={"visits":["episodeId"],
            "labs":["personId","episodeId","measureTimeShifted","valueAsNumber","unitStd","localCode"]})
        self.start("舍入验证"+fresh(),scope=scope)
        self.grant()
        his = ["syxh,id_card,visit_type,入院时间,出院时间,dept_name".split(",")]
        lis = ["syxh,pat_id_card,检验时间,local_code,local_name,val,unit,source_record_id".split(",")]
        events = ["visit_id,patient_id,kind,code,event_time,value".split(",")]
        for second in (1,2,3):
            visit, patient = fresh(),fresh()
            start = datetime(2041,7,5,8,17,19)
            def at(seconds):
                return (start+timedelta(seconds=seconds)).isoformat(" ")
            his.append([visit,patient,"INPATIENT",at(0),at(60),"CARD"])
            events.append([visit,patient,"treatment","RXA",at(second),"GIVEN"])
            events.append([visit,patient,"followup","FU30",at(60+79+second),"0"])
            for code,name,after,unit in (("CAR01","肌酐",513,"mg/dL"),("CAR03","钾",511,"mmol/L")):
                for when,value in ((0,512),(4,after)):
                    lis.append([visit,patient,at(when),code,name,value,unit,fresh()])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w") as z:
            for name,rows in (("his",his),("lis",lis),("research_events",events)):
                stream = io.StringIO(newline="")
                csv.writer(stream).writerows(rows)
                z.writestr(name+".csv",stream.getvalue().encode())
        self.call("/ingestion/upload",dict(files=[dict(name="ratio.zip",content=base64.b64encode(buf.getvalue()).decode())]))
        self.govern()
        self.cohort = self.act("cohort",name="秒级边界",criteria=dict(domain="visits"))["id"]
        self.selection = dict(domain="analysis",plan=dict(PLAN,diagnosis=False,labs=[PLAN["labs"][i] for i in (0,2)]))

    def preview(self, selection=None, status=200):
        return self.act("preview-extract",cohortId=self.cohort,selection=selection or self.selection,status=status)

    def test_signed_midpoints_and_seconds(self):
        self.prepare_rounding()
        table = self.preview()
        rows = sorted(table["rows"],key=lambda r:r["tx_hours"])
        for field,expected in (("cr_pct",0.195313),("k_pct",-0.195313)):
            with self.subTest(field=field):
                self.assertEqual([r[field] for r in rows],[expected]*3)
        self.assertEqual([r["tx_hours"] for r in rows],[0.000278,0.000556,0.000833])
        self.assertEqual([r["followup_days"] for r in rows],[0.000926,0.000938,0.000949])
        for name in ("cr_pct","k_pct","tx_hours","followup_days"):
            rule = table["dictionary"][name]["rule"]
            self.assertIn("6 位",rule)
            self.assertIn("ROUND_HALF_UP",rule)
        self.preview(dict(self.selection,schemaVersion=1),400)
        self.preview(dict(self.selection,plan=dict(self.selection["plan"],schemaVersion=1)),400)

    def test_missing_service_does_not_delete_stays(self):
        self.prepare_rounding()
        table = self.preview(dict(self.selection,plan=dict(self.selection["plan"],service="CARD")))
        self.assertEqual(table["total"],3)
        for f in ("cr_first","k_baseline","k_after","cr_delta","k_pct"):
            self.assertEqual(table["missing"][f],3)
        self.assertEqual(table["missing"]["followup"],0)
        detail = self.act("preview-extract",cohortId=self.cohort,
                          selection=dict(self.selection,plan=dict(self.selection["plan"],service="CARD")),
                          proof=table["proof"],field="cr_first",episodeId=table["rows"][0]["episodeId"])
        self.assertIn("科室",detail["reason"])
        self.assertIn("依据",detail["reason"])
        self.assertEqual(detail["alternatives"][0]["serviceStatus"],"unknown")
        key = self.freeze(self.cohort,selection=dict(self.selection,plan=dict(self.selection["plan"],service="CARD")))
        self.publish(key)
        with zipfile.ZipFile(io.BytesIO(self.call(self.approve(key,"zip"),{},VIEW))) as archive:
            reasons = json.loads(archive.read("dictionary.json"))["reasons"]
            self.assertEqual(reasons["service_unknown"],detail["reason"])
            for line in archive.read("lineage.jsonl").splitlines():
                cells = json.loads(line)["cells"]
                for field,cell in cells.items():
                    if field.startswith(("cr_","k_")):
                        self.assertEqual(cell["reason"],"service_unknown")

    def test_historical_and_current_releases(self):
        from functools import partial
        from app import research_table
        self.prepare_rounding()
        versions = []
        for version in (1,2):
            with patch.object(research_table,"project",partial(research_table.project,schema_version=version)):
                previous = self.preview()
                historical = self.freeze(self.cohort,tag="previous"+str(version),selection=self.selection)
                versions.append((historical,version,previous))
        current = self.preview()
        new = self.freeze(self.cohort,tag="current",selection=self.selection)
        for key,version,table in versions+[(new,3,current)]:
            published = self.publish(key)
            self.assertEqual(published["selection"]["schemaVersion"],version)
            self.assertEqual(published["selection"]["dictionary"],table["dictionary"])
            saved = self.call("/projects/content",dict(datasetId=key))
            self.assertEqual(saved["rows"],table["rows"])
            row = next(r for r in saved["rows"] if r["tx_hours"]==0.000556)
            expected = (0.195312,-0.195312,0.000937) if version==1 else (0.195313,-0.195313,0.000938)
            self.assertEqual((row["cr_pct"],row["k_pct"],row["followup_days"]),expected)
            trace = self.call("/projects/content",dict(datasetId=key,episodeId=row["episodeId"],field="cr_pct"))
            self.assertEqual(len(trace["sources"]),3)
            with zipfile.ZipFile(io.BytesIO(self.call(self.approve(key,"zip"),{},VIEW))) as archive:
                dictionary = json.loads(archive.read("dictionary.json"))
                self.assertEqual(dictionary["version"],version)
                self.assertEqual(dictionary["fields"],table["dictionary"])
                self.assertEqual([json.loads(line) for line in archive.read("records.jsonl").splitlines()],table["rows"])
                evidence = {r["episodeId"]:r["cells"] for r in map(json.loads,archive.read("lineage.jsonl").splitlines())}
                self.assertEqual(evidence[row["episodeId"]]["cr_pct"]["traceId"],trace["traceId"])


class RatioLimits(unittest.TestCase):
    def test_extreme_and_near_midpoints(self):
        from app.research_table import lab_cells
        for before,after,expected,reason in (
            (0,2,None,"zero"),(1e-308,1e308,None,"overflow"),(1,1e100,1e102,""),
            (-1e308,1e308,-200,""),(1,1.000000004999,0,""),(1,1.000000005001,0.000001,""),
            (1,0.999999995,-0.000001,""),(1,1.000000005,0.000001,"")):
            with self.subTest(before=before,after=after):
                cells = {}
                def add(field,value,issue,*args,**kwargs):
                    cells[field] = value,issue
                lab_cells(PLAN,PLAN["labs"][0],[dict(seconds=0,value=before),dict(seconds=2,value=after)],
                          (dict(seconds=1),"",[]),add)
                self.assertEqual(cells["cr_pct"],(expected,reason))
                if before==-1e308:
                    self.assertEqual(cells["cr_delta"],(None,"overflow"))
