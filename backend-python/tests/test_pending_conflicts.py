"""检验先到时，当前归属和留存版本必须分开核验。"""
from datetime import datetime, timedelta
import json
import secrets
from unittest.mock import patch

from test_project_spaces import A, ProjectCase, ref


def key():
    return secrets.token_hex(10)


class PendingConflicts(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        with self.svc.db.session() as db:
            for table in ("raw_labs","raw_visits","intake_holds","stage_versions"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
        self.start(key(),scope={"fields":{"visits":["episodeId","personId"],
            "labs":["personId","episodeId","localCode","measureTimeShifted","unitStd","valueAsNumber","valueAsConcept"]}})
        self.grant()
        self.time = datetime(2042,1,2)+timedelta(seconds=secrets.randbelow(30_000_000))
        self.visit,self.patient,self.other = key(),key(),key()
        self.code = "Z"+secrets.token_hex(3)
        self.value = 5000+secrets.randbelow(4900)

    def upload(self,name,content):
        body = dict(packageName=key(),profile="general",mode="preview",
                    files=[dict(name=name,encoding="utf-8",content=content)])
        path = "/ingestion/prepare"
        pre = self.call(path,body)
        return self.call(path,dict(body,mode="commit",proof=pre["proof"]))["batchId"]

    def lab(self, *, window=False):
        visit = "" if window else self.visit
        self.batch = self.upload("lis.csv",
            "source_record_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit\n"
            f"{key()},{visit},{self.patient},{self.time},{self.code},合成检测,{self.value},mg/dL\n")
        self.stage = dict(stage="intake",stageBatch=self.batch)
        self.assertEqual(self.group()["kind"],"MISSING")

    def his(self,person):
        return self.upload("his.csv","syxh,id_card,visit_type,admit_date,discharge_date,dept_name\n"
            f"{self.visit},{person},INPATIENT,{self.time-timedelta(hours=2)},{self.time+timedelta(hours=4)},CARD\n")

    def group(self):
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual((group["batchId"],group["count"]),(self.batch,1))
        return group

    def table(self,view="held",**scope):
        return self.call("/dashboard",dict(scope,view=view))["table"]

    def detail(self,kind):
        return self.call("/intake/inspect",dict(batchId=self.batch,kind=kind))

    def propose(self,kind,action):
        return self.call("/intake/propose",dict(batchId=self.batch,kind=kind,action=action,
            reason="核对来源对应关系",proof=self.detail(kind)["proof"]))["id"]

    def decide(self,ident,action="APPROVE",status=200):
        proof = self.call("/intake/inspect",dict(decisionId=ident),A)["proof"]
        return self.call("/intake/review",dict(decisionId=ident,decision=action,comment="已核对",proof=proof),A,status)

    def archive(self,batch,action="archive"):
        item = next(r for r in self.board()["assets"] if r["id"]==batch)
        self.call("/batches/change",dict(ref(item),action=action))

    def assert_hidden(self,table):
        row, = table["rows"]
        self.assertEqual(row["cells"][2:5],[None]*3)
        self.assertEqual(row["cells"][6],"患者与就诊归属冲突")
        self.assertIn("已隐藏",row["cells"][7])
        self.assertNotIn(self.code,json.dumps(table))

    def test_late_mismatch_only_returns_locator_and_cannot_link(self):
        self.lab()
        before, = self.detail("MISSING")["rows"]
        self.assertEqual(before["value"],self.value)
        self.his(self.other)
        group = self.group()
        self.assertEqual((group["kind"],group["label"]),("CONFLICT","患者与就诊归属冲突"))
        result = self.detail("CONFLICT")
        self.assertFalse(result["canLink"] or result["canPatientOnly"])
        for action in ("LINK","PATIENT_ONLY"):
            self.call("/intake/propose",dict(group,action=action,proof=result["proof"],reason="不允许关联"),status=400)
        self.assertEqual(result["rows"],[{k:before[k] for k in ("table","line","ref")}])
        self.assertEqual(self.table("labs")["total"],0)

    def test_live_batch_stage_search_and_immutable_versions(self):
        self.lab()
        first = self.call("/dashboard",dict(self.stage,view="held"))
        old, = first["dataScope"]["versions"]
        self.assertEqual(first["table"]["rows"][0]["cells"][2:5],[self.code,self.value,"mg/dL"])
        self.his(self.other)
        for scope in ({},self.stage,dict(batchId=self.batch)):
            with self.subTest(scope=tuple(scope)):
                self.assert_hidden(self.table(**scope))
                self.assertEqual(self.table(query=self.code,**scope)["total"],0)
        self.assertEqual(self.table(**self.stage,stageVersion=old["id"]),first["table"])
        self.assertEqual(self.decide(self.propose("CONFLICT","EXCLUDE"))["status"],"EXCLUDED")
        excluded = self.call("/dashboard",dict(self.stage,view="excluded"))
        latest, original = excluded["dataScope"]["versions"]
        self.assertEqual(original,old)
        self.assert_hidden(self.table("excluded",**self.stage,stageVersion=latest["id"]))
        self.assertEqual(self.table(**self.stage,stageVersion=old["id"]),first["table"])

    def test_pending_application_refreshes_on_new_visit_and_archive(self):
        self.lab()
        ticket = self.propose("MISSING","EXCLUDE")
        his = self.his(self.other)
        stale = self.call("/intake/inspect",dict(decisionId=ticket),A)
        self.assertTrue(stale["stale"])
        self.decide(ticket,status=409)
        self.assertEqual(set(stale["rows"][0]),{"table","ref","line"})
        self.decide(ticket,"RETURN")
        self.archive(his)
        self.assertEqual(self.group()["kind"],"MISSING")
        self.assertFalse(self.detail("MISSING")["canLink"])
        self.archive(his,"restore")
        self.assertEqual(self.group()["kind"],"CONFLICT")
        self.assert_hidden(self.table(**self.stage))

    def test_same_owner_still_needs_review(self):
        self.lab()
        his = self.his(self.patient)
        exact = self.detail("EXACT")
        self.assertTrue(exact["canLink"])
        self.assertEqual(exact["rows"][0]["value"],self.value)
        self.assertEqual(self.table("labs")["total"],0)
        self.assertEqual(self.table(**self.stage)["rows"][0]["cells"][6],self.group()["label"])
        ticket = self.propose("EXACT","LINK")
        self.archive(his)
        self.decide(ticket,status=409)
        self.decide(ticket,"RETURN")
        self.archive(his,"restore")
        self.assertEqual(self.decide(self.propose("EXACT","LINK"))["status"],"LINKED")
        self.assertEqual(self.table("labs",**self.stage)["total"],0)
        self.assertEqual(sum(e["lisMetricCount"] for e in self.call("/fusion/execute",{})),1)

    def test_archiving_conflicting_lab_cannot_reveal_it_as_missing(self):
        self.lab()
        self.his(self.other)
        self.assertEqual(self.group()["kind"],"CONFLICT")
        self.archive(self.batch)
        group = self.group()
        self.assertEqual(group["label"],"来源批次已归档")
        page = self.detail(group["kind"])
        self.assertTrue(page["paused"])
        self.assertEqual(set(page["rows"][0]),{"ref","line","table"})
        row, = self.table(batchId=self.batch)["rows"]
        self.assertEqual(row["cells"][2:5],[None]*3)
        self.assertEqual(row["cells"][6],group["label"])
        self.archive(self.batch,"restore")
        self.assert_hidden(self.table(batchId=self.batch))

    def test_window_candidate_never_automatically_links(self):
        self.lab(window=True)
        self.his(self.patient)
        self.assertEqual(self.group()["kind"],"UNIQUE")
        self.assertTrue(self.detail("UNIQUE")["canLink"])
        self.assertEqual(self.table("labs")["total"],0)
        self.assertEqual(self.table(**self.stage)["rows"][0]["cells"][6],self.group()["label"])

    def test_owner_correction_requires_new_approval_and_leaves_original_intact(self):
        self.lab()
        self.his(self.patient)
        ticket = self.propose("EXACT","LINK")
        # 仅在本例空库模拟源端更正，不改接入隔离行及原始凭据。
        with self.svc.db.session() as db:
            old = db.execute("SELECT origin,payload FROM intake_holds WHERE tenant_id=?",(self.tid,)).fetchone()
            self.assertEqual(old["origin"],"VISIT")
            db.execute("UPDATE raw_visits SET id_card=? WHERE tenant_id=?",(self.other,self.tid))
        self.decide(ticket,status=409)
        self.decide(ticket,"RETURN")
        self.assert_hidden(self.table(batchId=self.batch))
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM raw_labs").fetchone()[0],0)
            db.execute("UPDATE raw_visits SET id_card=? WHERE tenant_id=?",(self.patient,self.tid))
        self.assertTrue(self.detail("EXACT")["canLink"])
        self.assertEqual(self.decide(self.propose("EXACT","LINK"))["status"],"LINKED")
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT origin,payload FROM intake_holds WHERE tenant_id=?",(self.tid,)).fetchone(),old)

    def mimic_rows(self):
        ids = secrets.SystemRandom().sample(range(1000000,9000000),10)
        first,second,a,b,c,d = ids[:6]
        self.rids = ids[6:]
        self.codes = secrets.SystemRandom().sample(range(50000,90000),4)
        text = "labevent_id,subject_id,hadm_id,itemid,value,valuenum,charttime,valueuom\n"
        for i,(visit,value,unit) in enumerate(((a,self.value,"mg/dL"),(b,0,"mmol/L"),("",-3,"g"),(c,7,"g"))):
            text += f"{self.rids[i]},{first},{visit},{self.codes[i]},{value},{value},{self.time},{unit}\n"
        self.batch = self.upload("labevents.csv",text)
        self.stage = dict(stage="intake",stageBatch=self.batch)
        self.assertEqual(self.report()["total"],4)
        self.assertEqual(self.report(True)["total"],4)
        self.upload("admissions.csv","subject_id,hadm_id,admittime,dischtime\n"+"".join(
            f"{p},{v},{self.time+timedelta(days=n)},{self.time+timedelta(days=n+1)}\n"
            for p,v,n in ((second,a,0),(first,b,0),(first,d,5))))

    def report(self,staged=False,status=200,**options):
        page = self.call("/dashboard",dict(self.stage,view="held"))
        where = dict(self.stage,scopeDigest=page["dataScope"]["digest"]) if staged else dict(batchId=self.batch)
        return self.call("/records/reports",dict(where,version=page["version"],domain="unlinked",**options),status=status)

    def test_unlinked_conflict_omitted_before_query_and_paging_without_losing_receipts(self):
        self.mimic_rows()
        manifest = "record_key\n"+"\n".join(map(str,self.rids))
        receipt = self.call("/intake/manifest",dict(action="preview",kind="MIMIC_LIS",
            manifest=manifest,through="2043-01-01",sources=[self.batch]))
        self.assertEqual((receipt["status"],receipt["counts"]["held"]),("MATCHED",4))
        for staged in (False,True):
            with self.subTest(staged=staged):
                reports = [self.report(staged,page=p,size=2) for p in (1,2)]
                self.assertEqual([r["total"] for r in reports],[3,3])
                rows = [row for report in reports for row in report["rows"]]
                self.assertEqual([row["line"] for row in rows],[3,4,5])
                self.assertEqual([row["value"] for row in rows],[0,-3,7])
                for term in (str(self.codes[0]),str(float(self.value)),"mg/dL"):
                    self.assertEqual(self.report(staged,query=term)["total"],0)
                self.assertEqual(self.report(staged,query=str(self.codes[1]))["total"],1)

    def test_unlinked_keeps_checking_evidence_for_hidden_rows(self):
        self.mimic_rows()
        args = self.tid,"MIMIC_IV:"+str(self.rids[0])
        with self.svc.db.session() as db:
            payload, = db.execute("SELECT payload FROM intake_holds WHERE tenant_id=? AND record_id=?",args).fetchone()
        for column,wrong in (("source_row",999),("patient",key()),("observed",str(self.time-timedelta(hours=2))),
                             ("payload",json.dumps(dict(json.loads(payload),syxh=key()))),
                             ("payload",json.dumps(dict(json.loads(payload),pat_id_card=key())))):
            with self.subTest(field=column):
                with self.svc.db.session() as db:
                    sql = f"UPDATE intake_holds SET {column}=? WHERE tenant_id=? AND record_id=?"
                    before, = db.execute(f"SELECT {column} FROM intake_holds WHERE tenant_id=? AND record_id=?",args).fetchone()
                    db.execute(sql,(wrong,*args))
                try:
                    self.report(status=409)
                    self.report(True,status=409)
                finally:
                    with self.svc.db.session() as db:
                        db.execute(sql,(before,*args))
        self.assertEqual(self.report()["total"],3)

    def test_unlinked_window_identity_split_and_undo(self):
        self.mimic_rows()
        def change(**body):
            token = self.call("/identity/preview",body)["token"]
            ident = self.call("/identity/submit",dict(body,token=token,reason="合成归属更正"))["id"]
            self.call("/identity/review",dict(id=ident,decision="APPROVED",comment="核对归属",acknowledged=True),A)
            return ident
        prior, = self.detail("UNIQUE")["rows"]
        self.assertEqual(prior["value"],-3)
        ident = change(action="SPLIT",source=prior["personId"],episodeIds=[prior["episodeId"]])
        self.assertEqual(self.detail("CONFLICT")["total"],4)
        for staged in (False,True):
            self.assertEqual(self.report(staged)["rows"],[])
        change(action="UNDO",changeId=ident)
        self.assertEqual([r["value"] for r in self.report(True)["rows"]],[0,-3,7])
        self.assertEqual(self.detail("CONFLICT")["total"],1)
