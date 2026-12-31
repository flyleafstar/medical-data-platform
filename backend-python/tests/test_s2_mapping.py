"""Purely synthetic LIS terms. Every case starts with an empty project and fresh identifiers."""
import base64
import csv
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from app import incremental, mapping_library, server, standards

PANEL = (
    ("肌酐", "mg/dL", "血清", "酶法", "2160-0"),
    ("葡萄糖", "mg/dL", "血浆", "己糖激酶法", "2345-7"),
    ("钾", "mmol/L", "血清", "电极法", "2823-3"),
    ("钠", "mmol/L", "血清", "电极法", "2951-2"),
    ("血红蛋白", "g/dL", "全血", "比色法", "718-7"),
    ("心肌肌钙蛋白T", "ng/mL", "血清", "化学发光法", None),
    ("肌酸激酶同工酶MB", "ng/mL", "血清", "化学发光法", None),
    ("N末端B型利钠肽原", "pg/mL", "血浆", "化学发光法", None),
)


def key():
    return "Q" + secrets.token_hex(10)


def csv_text(rows):
    output = io.StringIO()
    csv.writer(output).writerows(rows)
    return output.getvalue()


class MappingS2(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, PILOT_FEED_DIR=str(self.root), PILOT_MAPPING_CONFIG="")
        env.start()
        self.addCleanup(env.stop)
        with patch("app.server.ensure_default_workspaces_and_seed") as disabled:
            self.svc = server.ResearchPlatformService(self.root/"empty.sqlite3", self.root/"uploads")
            disabled.assert_called_once()
        self.addCleanup(self.svc.db.close_reader)
        with self.svc.db.session() as conn:
            for table in ("workspaces", "raw_visits", "raw_labs", "import_batches", "standard_changes"):
                self.assertEqual(conn.execute("SELECT count(*) FROM "+table).fetchone()[0], 0)
        self.token = secrets.token_urlsafe(32)
        self.http = server.ReusableThreadingHTTPServer(("127.0.0.1", 0), server.make_request_handler(self.svc, self.token))
        self.addCleanup(self.http.server_close)
        threading.Thread(target=self.http.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(self.http.shutdown)
        self.owner, self.reviewer = (key(), "OPERATOR"), (key(), "REVIEWER")
        self.project()

    def api(self, endpoint, body=None, actor=None, status=200, extra=None):
        uid, role = actor or self.owner
        headers = {"X-Research-User":uid, "X-Research-Name":uid, "X-Research-Role":role,
                   "Content-Type":"application/json", "X-Research-Token":self.token, **(extra or {})}
        if self.tid:
            headers["X-LingShu-Tenant"] = self.tid
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=10)
        try:
            conn.request("GET" if body is None else "POST", "/api/v1"+endpoint,
                         None if body is None else json.dumps(body), headers)
            response = conn.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, status, (endpoint, data.get("message")))
            return data["data"]
        finally:
            conn.close()

    def project(self, omit=()):
        self.tid = None
        scope = {"fields":{"visits":["episodeId"], "labs":["episodeId","localCode","localItemName","unitStd",
                                                            "specimen","method","loincCode","valueAsNumber","measureTimeShifted"]}}
        scope["fields"]["labs"] = [f for f in scope["fields"]["labs"] if f not in omit]
        self.tid = self.api("/projects",dict(title=key(),goal="合成检验核验",scope=scope))["tenantId"]
        def state():
            s = self.api("/projects")["space"]
            return dict(projectId=s["id"],revision=s["revision"])
        uid, role = self.reviewer
        self.api("/projects/member",dict(**state(),userId=uid,duty="REVIEW"),
                 extra={"X-Project-User":uid,"X-Project-Name":uid,"X-Project-Role":role})
        self.api("/projects/authorize",dict(**state(),decision="APPROVED",comment="独立合成复核"),self.reviewer)
        self.assertFalse(self.terms())

    def load(self, labs, via="zip"):
        visit, person = key(), key()
        day = "2038-04-18"
        admission, sample, discharge = (day+" "+s for s in ("05:00:00","06:00:00","23:00:00"))
        if via=="zip":
            his = [["visit_id","patient_id","visit_type","department","admit_date","discharge_date"],
                   [visit,person,"INPATIENT","CARD",admission,discharge]]
            lis = [["source_record_id","source_system","syxh","patient_id","exam_date","item_code","item_name",
                    "value_as_number","unit","specimen_type","method","loinc_code"]]
            src = key()
            for i,(code,name,unit,spec,method,*native) in enumerate(labs):
                lis.append([key(),src,visit,person,sample,code,name,i,unit,spec,method,native[0] if native else ""])
            stream = io.BytesIO()
            with zipfile.ZipFile(stream,"w") as z:
                z.writestr("his.csv",csv_text(his))
                z.writestr("lis.csv",csv_text(lis))
            args = dict(packageName=key(),profile="general",gateMode="reject",
                        files=[dict(name="new.zip",content=base64.b64encode(stream.getvalue()).decode())])
            check = self.api("/ingestion/prepare",dict(args,mode="preview"))
            self.assertEqual(check["held"],0)
            result = self.api("/ingestion/prepare",dict(args,mode="commit",proof=check["proof"]))
            self.assertEqual(result["records"],len(labs)+1)
        else:
            version = 5 if 5 in incremental.CONTRACTS else 4
            columns = incremental.CONTRACTS[version]
            common = dict(visit_key=visit,patient_key=person,operation="UPSERT",event_date=day,
                          updated_at=day+"T23:40:00+08:00")
            data = [dict(common,domain="HIS",record_key=visit,visit_type="INPATIENT",department="CARD",
                         admitted_at=admission,discharged_at=discharge)]
            for i,(code,name,unit,spec,method) in enumerate(labs):
                data.append(dict(common,domain="LIS",record_key=key(),item_code=code,item_name=name,unit=unit,
                                 result_kind="NUMBER",result_value=str(i),sampled_at=sample,specimen=spec,method=method))
            rows = [[n]+[r.get(c,"") for c in columns[1:]] for n,r in enumerate(data,1)]
            if via=="csv":
                args = dict(source="CSV",csv=csv_text([columns,*rows]))
            else:
                folder = self.root/self.tid
                folder.mkdir()
                dbpath = folder/"new.sqlite3"
                db = sqlite3.connect(dbpath)
                try:
                    self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0],0)
                    db.execute("CREATE TABLE hospital_changes (change_no INTEGER,"+",".join(columns[1:])+")")
                    db.executemany("INSERT INTO hospital_changes VALUES ("+",".join("?"*len(columns))+")",rows)
                    db.commit()
                finally:
                    db.close()
                args = dict(source=key())
                (folder/(args["source"]+".json")).write_text(json.dumps(dict(engine="sqlite",database=str(dbpath),contract=version)))
            preview = self.api("/feeds/preview",args)
            self.assertEqual(preview["status"],"PREVIEW",preview.get("error"))
            self.assertEqual(self.api("/feeds/run",dict(args,token=preview["token"]))["added"],len(rows))

    def terms(self, actor=None):
        return [t for t in self.api("/standards/catalog",actor=actor)["items"] if t["domain"]=="MEASUREMENT_LIS"]

    def trial(self, terms):
        body = dict(keys=[t["key"] for t in terms],rule=dict(action="MAP",concept="",unit="",specimen="",editionId=""))
        result = self.api("/standards/trial",body)
        return result,dict(plan=dict(body,proof=result["proof"]))

    def review(self, terms, decision="APPROVED", actor=None, status=200):
        body = dict(decision=decision,reason="独立核验合成条件",
                    entries=[dict(key=t["key"],revision=t["revision"]) for t in terms])
        return self.api("/standards/review",body,actor or self.reviewer,status)

    def test_display_conditions_follow_grants_without_merging_trends(self):
        def act(endpoint, actor=None, **fields):
            board = self.api("/projects")
            project, = board["projects"]
            if endpoint=="bind":
                fields.update(version=board["version"],sources=[
                    {k:a[k] for k in ("id","revision","signature")} for a in board["assets"] if a["step"]=="ingest"])
            return self.api("/projects/"+endpoint,dict(projectId=project["id"],token=project["token"],**fields),actor)

        for restricted in (True,False):
            self.project(("loincCode","specimen","method") if restricted else ())
            sample = (key(),*PANEL[0][:4])
            self.load([sample,sample])
            _,plan = self.trial(self.terms())
            self.api("/standards/submit",plan)
            self.review(self.terms(self.reviewer))
            intake = self.api("/dashboard",dict(view="labs"))
            self.assertEqual(intake["dataScope"]["stage"],"intake")
            self.assertEqual(intake["table"]["total"],2)
            self.assertNotIn("2160-0",json.dumps(intake))
            self.assertFalse(self.api("/dashboard",dict(view="changed"))["table"]["rows"])
            self.assertFalse(self.api("/dashboard",dict(stage="govern"))["dataScope"]["available"])
            task = act("bind")["taskId"]
            for action in ("start","govern","submit"):
                act("task",taskId=task,action=action)
            self.assertEqual(self.api("/dashboard",{})["dataScope"]["stage"],"govern")
            self.assertFalse(self.api("/dashboard",dict(stage="fusion"))["dataScope"]["available"])
            act("task",self.reviewer,taskId=task,action="approve",comment="独立核对映射结果")
            episode = self.api("/catalog")["episodes"][0]["episodeId"]
            for actor in (self.owner,self.reviewer):
                body = dict(episodeId=episode)
                journey = self.api("/records/journey",body,actor)
                self.assertEqual(len(journey["choices"]),1)
                self.assertEqual(journey["choices"][0]["count"],2)
                result = self.api("/records",dict(view="labs"),actor)
                for data in (journey, result, self.api("/records/episode",body,actor),
                             self.api("/records/episode",dict(body,evidence=True),actor)):
                    for value in ("2160-0","血清","酶法"):
                        self.assertEqual(value in json.dumps(data,ensure_ascii=False),not restricted,value)
                rows = self.api("/records",dict(view="labs",query="2160-0"),actor)
                self.assertEqual(rows["total"],0 if restricted else 2)
                search = self.api("/cdr/multimodal-search",dict(query="肌酐"),actor)
                self.assertEqual(len(search["items"]),1)
                self.assertNotIn("rawSyxh",search["items"][0])
                self.assertEqual("2160-0" in json.dumps(search),not restricted)
                for stage in ("govern","fusion"):
                    for view in ("labs","changed"):
                        result = self.api("/dashboard",dict(stage=stage,view=view),actor)
                        self.assertEqual(result["table"]["total"],0 if restricted and view=="changed" else 2)
                        self.assertEqual("2160-0" in json.dumps(result),not restricted)
                        if restricted:
                            self.assertFalse(result["counts"].keys() & {"mapped","unmapped","before","changed"})
                        else:
                            self.assertEqual(result["table"]["rows"][0]["cells"][-2:],["未映射","2160-0"])
                self.assertNotIn("2160-0",json.dumps(self.api("/dashboard",dict(stage="intake",view="labs"),actor)))
                batch = intake["dataScope"]["batches"][0]["id"]
                legacy = self.api("/dashboard",dict(batchId=batch,view="changed"),actor)
                self.assertNotIn("dataScope",legacy)
                self.assertEqual(legacy["table"]["total"],0 if restricted else 2)
                self.assertEqual("2160-0" in json.dumps(legacy),not restricted)

    def test_three_inputs_trial_approval_and_clear(self):
        for via in ("zip","csv","sqlite"):
            if via!="zip":
                self.project()
            self.load([(key(),*r[:4]) for r in PANEL],via)
            terms = self.terms()
            self.assertEqual(len(terms),len(PANEL))
            by_name = {t["rawName"]:t for t in terms}
            for label,unit,spec,method,code in PANEL:
                t = by_name[label]
                self.assertEqual((t["sourceSpecimen"],t["sourceMethod"]),(spec,method))
                self.assertFalse(t.get("active"))
                if code:
                    c = t["candidate"]
                    self.assertEqual((c["stdCode"],c["version"],c["standardUnit"]),(code,"2.83",unit))
                    self.assertEqual((c["method"],c["sourceMethod"],c["methodMatch"]),("",method,"GENERAL"))
                    self.assertEqual(c["termsSha256"],mapping_library.mimic_loinc.TERMS)
                    self.assertIn(method,c["basis"])
                else:
                    self.assertNotIn("candidate",t)
                    self.assertTrue(t["caution"])
            trial,plan = self.trial(terms)
            self.assertEqual(trial["totals"],{"READY":5,"HOLD":3})
            self.assertEqual(self.api("/standards/submit",plan),dict(terms=5,rows=5))
            pending = [t for t in self.terms(self.reviewer) if t.get("pending")]
            self.assertEqual(len(pending),5)
            self.assertTrue(all(t["canReview"] and not t.get("active") for t in pending))
            self.review(pending,actor=self.owner,status=403)
            self.review([terms[0]],status=409)
            self.review(pending)
            active = [t for t in self.terms() if t.get("active")]
            self.assertEqual({t["active"]["stdCode"] for t in active},{r[4] for r in PANEL if r[4]})
            with self.svc.db.session() as conn:
                self.assertEqual(len(standards.approved(conn,self.tid)),5)
                self.assertEqual(conn.execute("SELECT count(*) FROM standard_changes WHERE tenant_id=? AND author<>reviewer",
                                              (self.tid,)).fetchone()[0],5)
            clear = dict(entries=[dict(key=t["key"],revision=t["revision"],action="CLEAR",basis="复核后撤销") for t in active])
            self.assertEqual(self.api("/standards/preview",clear)["rows"],5)
            self.api("/standards/submit",clear)
            self.review([t for t in self.terms(self.reviewer) if t.get("pending")])
            self.assertFalse(any(t.get("active") for t in self.terms()))
            with self.svc.db.session() as conn:
                self.assertFalse(standards.approved(conn,self.tid))

    def test_mixed_group_across_terms_and_forged_submission(self):
        code, second, third = key(),key(),key()
        self.load([(code,"肌酐","mg/dL","血清","酶法"),(code,"葡萄糖","mmol/L","血浆","己糖激酶法"),
                   (second,"钾","mmol/L","血清","电极法"),(second,"钾","mmol/L","血清",""),
                   (third,"血红蛋白","g/dL","全血","比色法"),(third,"血红蛋白","g/dL","全血","比色法","718-7")])
        terms = self.terms()
        self.assertEqual(len(terms),4)
        for t in terms:
            self.assertTrue(t["mixed"])
            self.assertIn("拆分",t["warning"])
            self.assertFalse(t.get("candidate"))
            if t["localCode"]==code:
                self.assertEqual(set(t["splitBy"]),{"名称","单位","标本","方法"})
            forged = dict(key=t["key"],revision=t["revision"],basis="错误尝试混合",stdCode="2160-0",stdName="肌酐",version="2.83")
            for stage in ("preview","submit"):
                self.api("/standards/"+stage,dict(entries=[forged]),status=409)
        trial,plan = self.trial(terms)
        self.assertEqual(trial["totals"],{"HOLD":6})
        self.api("/standards/submit",plan,status=409)
        self.assertFalse(any(t.get("pending") for t in self.terms()))

    def test_missing_unsupported_and_private_conditions(self):
        hidden = key()
        bad = [("肌酐","mg/dL","","酶法"),("葡萄糖","mg/dL","血浆",""),("肌酐","mg/dL","血清","电极法"),
               ("血红蛋白","mg/dL","全血","比色法"),("钾","mmol/L","尿液","电极法"),
               ("钠","mmol/L",hidden,"电极法"),("肌酐","mg/dL","血清",hidden),
               ("血清葡萄糖","mg/dL","血浆","己糖激酶法"),("待定名称","mg/dL","血浆","己糖激酶法")]
        for via in ("zip","csv"):
            if via!="zip":
                self.project()
            self.load([(key(),*r) for r in bad],via)
            terms = self.terms()
            self.assertNotIn(hidden,json.dumps(terms,ensure_ascii=False))
            self.assertTrue(all(t.get("caution") and not t.get("candidate") for t in terms))
            trial,plan = self.trial(terms)
            self.assertEqual(trial["totals"],dict(HOLD=len(bad)))
            self.api("/standards/submit",plan,status=409)
            for t in terms:
                manual = dict(key=t["key"],revision=t["revision"],basis="手填无证据",stdCode="2160-0",stdName="肌酐",version="2.83")
                self.api("/standards/submit",dict(entries=[manual]),status=409)

    def test_same_code_two_valid_conditions_block_all_in_both_routes(self):
        for channel in ("zip","csv"):
            if channel!="zip":
                self.project()
            code = key()
            self.load([(code,"葡萄糖","mg/dL","血浆","己糖激酶法"),
                       (code,"葡萄糖","mg/dL","血清","葡萄糖氧化酶法")],channel)
            t, = self.terms()
            self.assertEqual((t["count"],t["conditionCount"]),(2,2))
            self.assertEqual(t["splitBy"],["标本","方法"])
            self.assertNotIn("candidate",t)
            self.assertEqual(self.trial([t])[0]["totals"],dict(HOLD=2))

    def test_changed_source_invalidates_trial_and_suspends_old_approval(self):
        self.load([(key(),"HGB","g/dL","whole blood","比色法")])
        t, = self.terms()
        self.assertEqual(t["candidate"]["stdCode"],"718-7")
        _, old = self.trial([t])
        def replace_source():
            with self.svc.db.session() as conn:
                conn.execute("UPDATE intake_lab_rows SET context=json_set(context,'$.source_system',?) WHERE tenant_id=?",
                             (key(),self.tid))
        replace_source()
        self.api("/standards/submit",old,status=409)
        _, plan = self.trial(self.terms())
        self.api("/standards/submit",plan)
        self.review(self.terms(self.reviewer))
        replace_source()
        t, = self.terms()
        self.assertTrue(t["suspended"])
        with self.svc.db.session() as conn:
            self.assertFalse(standards.approved(conn,self.tid))
        self.assertEqual(self.trial([t])[0]["totals"],dict(HOLD=1))
        self.api("/standards/submit",dict(entries=[dict(key=t["key"],revision=t["revision"],action="CLEAR",basis="来源变更")]))
        self.review(self.terms(self.reviewer))
        self.assertFalse(self.terms()[0].get("active"))

    def test_missing_dictionary_and_wrong_project(self):
        self.load([(key(),*PANEL[2][:4])],"csv")
        t, = self.terms()
        entry = dict(t["candidate"],key=t["key"],revision=t["revision"])
        with patch.object(mapping_library.mimic_loinc,"TERMS","0"*64):
            held, = self.terms()
            self.assertIn("校验失败",held["caution"])
            self.assertNotIn("candidate",held)
            self.api("/standards/submit",dict(entries=[entry]),status=409)
        self.project()
        self.api("/standards/submit",dict(entries=[entry]),status=409)
        self.assertFalse(self.terms())

    def test_direct_preview_reject_permissions_and_stale_conditions(self):
        self.load([(key(),*PANEL[0][:4])])
        t, = self.terms()
        entry = dict(t["candidate"],key=t["key"],revision=t["revision"])
        body = dict(entries=[entry])
        self.api("/standards/preview",body,self.reviewer,403)
        self.api("/standards/submit",body,self.reviewer,403)
        self.api("/standards/catalog",actor=(key(),"OPERATOR"),status=403)
        for changes in [dict(version="wrong"),dict(sha256="x"),dict(termsSha256="x"),
                        dict(stdCode="2345-7"),dict(standardUnit="g/dL"),dict(sourceMethod="比色法")]:
            self.api("/standards/preview",dict(entries=[dict(entry,**changes)]),status=409)
        self.assertEqual(self.api("/standards/preview",body),dict(terms=1,rows=1))
        self.api("/standards/submit",body)
        pending = self.terms(self.reviewer)
        with self.svc.db.session() as conn:
            conn.execute("""UPDATE intake_lab_rows SET context=json_set(context,'$.specimen_type','血浆') WHERE tenant_id=?""",(self.tid,))
        self.review(pending,status=409)
        self.review(pending,"REJECTED")
        t, = self.terms()
        self.assertFalse(t.get("active") or t.get("pending"))
        self.assertEqual(t["history"][-1]["status"],"REJECTED")
        self.assertEqual(self.trial([t])[0]["ready"],0)


if __name__=="__main__":
    unittest.main()
