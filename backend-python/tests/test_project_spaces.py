"""Project and version boundaries exercised through real HTTP with an in-memory staff directory."""
import io
import csv
import json
import unittest
import zipfile

import test_research_governance as gov
from test_research_governance import A, B, OP, VIEW, ADMIN
from test_batches import ref
import test_incremental
from app.incremental import EXTENDED
import test_oncology
from test_incremental import VISIT, LAB

FIELDS = ["personId","episodeId","measureTimeShifted","localCode","valueAsNumber","unitStd"]
SCOPE = {"fields":{"labs":FIELDS}}
CRITERIA = {"domain":"labs","code":"S1","unit":"mg/dL","minimum":0}
PICK = {"domain":"labs","fields":["localCode","valueAsNumber"],"rows":"hit","period":"event","start":"","end":""}
OTHER = ("second","OPERATOR")
SCIENTIST = ("doctor","OPERATOR")


class ProjectCase(unittest.TestCase):
    api = gov.ResearchApiTests.api
    setUp = gov.ResearchApiTests.setUp
    csv = test_incremental.IncrementTests.csv

    def start(self, name="甲", user=OP, scope=SCOPE):
        self.owner = user
        data = self.api(user, "/projects", {"title":name,"goal":"检验科研","scope":scope})
        self.tid,self.pid = data["tenantId"],data["projectId"]

    def call(self, path, body=None, actor=None, status=200, **kw):
        return self.api(actor or self.owner,path,body,tid=self.tid,status=status,**kw)

    def board(self):
        return self.call("/projects")

    def update(self, action, actor=None, status=200, extra=None, **data):
        b = self.board()["space"]
        return self.call("/projects/"+action,{"projectId":b["id"],"revision":b["revision"],**data},actor,status,extra=extra)

    def member(self, user, duty, status=200):
        extra = {"X-Project-User":user[0],"X-Project-Name":"test","X-Project-Role":user[1]}
        self.update("member",userId=user[0],duty=duty,extra=extra,status=status)

    def grant(self):
        for who in (A,B):
            self.member(who,"REVIEW")
        self.member(VIEW,"READ")
        self.update("authorize",A,decision="APPROVED",comment="确认项目范围")

    def apply(self, *rows):
        return self.apply_feed(self.csv(*rows))

    def apply_glucose(self, *rows):
        def extend(row):
            specimen, method = ("血浆", "己糖激酶法") if ",LIS," in row else ("", "")
            return f"{row.replace('合成检验', '葡萄糖')},2026-04-05T12:00:00+08:00,{specimen},{method},,,,,"
        return self.apply_feed({"source":"CSV", "csv":"\n".join([",".join(EXTENDED), *map(extend, rows)])})

    def submit_glucose(self, term, clear=False):
        entry = dict(key=term["key"], revision=term["revision"], basis="核对血浆葡萄糖检测条件")
        if clear:
            entry["action"] = "CLEAR"
        else:
            self.assertEqual(term["candidate"]["stdCode"], "2345-7")
            entry.update(term["candidate"])
        self.call("/standards/submit", {"entries":[entry]})

    def apply_feed(self, body):
        pre = self.call("/feeds/preview",body)
        self.assertEqual("PREVIEW",pre["status"],pre)
        return self.call("/feeds/run",{**body,"token":pre["token"]})

    def act(self, path, actor=None, status=200, **body):
        p = self.board()["projects"][0]
        return self.call("/projects/"+path,{"projectId":p["id"],"token":p["token"],**body},actor,status)

    def govern(self, **options):
        b = self.board()
        self.act("bind",sources=[ref(a) for a in b["assets"] if a["step"]=="ingest"],version=b["version"],**options)
        p = self.board()["projects"][0]
        tid = p["tasks"][0]["id"]
        self.act("task",taskId=tid,action="start")
        self.act("task",taskId=tid,action="submit",status=409)
        self.act("task",taskId=tid,action="govern")
        self.assertEqual(self.board()["projects"][0]["tasks"][0]["phase"], "FUSION")
        self.act("task",taskId=tid,action="submit")
        self.act("task",A,taskId=tid,action="approve",comment="统一复核通过")

    def prepare(self, scope=SCOPE):
        self.start(scope=scope)
        self.grant()
        self.apply(VISIT,LAB,LAB.replace("2,LIS","3,LIS").replace("L1","L2").replace("S1","S2"))
        self.govern()
        return self.act("cohort",name="入组名单",criteria=CRITERIA)["id"]

    def freeze(self, cohort, tag="v1", selection=PICK, actor=None):
        spec = {"cohortId":cohort,"selection":selection}
        preview = self.act("preview-extract",actor,**spec)
        ds = self.act("freeze",actor,**spec,preview=preview["proof"],name="检验研究",versionTag=tag,confirm=True)
        self.assertEqual(ds["total"],preview["total"])
        return ds["datasetId"]

    def publish(self, key, revision=1, who=A, status=200):
        return self.call("/release/publish", {"datasetId":key,"revision":revision,"comment":"按字段发布"},who,status)

    def request(self, key, fmt="jsonl", status=200, revision=2):
        return self.call("/exports", {"datasetId":key,"revision":revision,"purpose":"科研核验","format":fmt,
                                     "expiresInHours":2,"maxDownloads":3}, VIEW,status)

    def approve(self, key, fmt="jsonl"):
        eid = self.request(key,fmt)["id"]
        for actor in (A,B):
            self.call("/exports/"+eid+"/review",{"decision":"APPROVE","comment":"核对版本"},actor)
        return "/exports/"+eid+"/download"


class Spaces(ProjectCase):
    def test_unlinked_files_do_not_count_as_patients(self):
        self.start(scope={"fields":{"notes":["noteDomain"]}})
        self.grant()
        self.call("/ingestion/upload", {"files":[dict(name="note.txt",content="独立文书",encoding="utf-8")]})
        self.govern()
        rule = {"domain":"notes"}
        preview = self.act("preview-cohort",criteria=rule)
        saved = self.act("cohort",name="独立资料",criteria=rule)
        spec = {**PICK,"domain":"notes","fields":["noteDomain"]}
        rows = self.act("preview-extract",cohortId=saved["id"],selection=spec)
        self.freeze(saved["id"],selection=spec)
        space = self.board()["space"]
        for obj in (preview,saved,rows,space["cohorts"][0],space["versions"][0]):
            self.assertEqual((obj["patients"],obj["events"],obj["unlinked"]),(0,1,1))

    def test_series_replay_is_rejected_only_in_its_own_project(self):
        header = "patient_id,study_date,study_uid,series_uid,modality\n"
        row = "P01,2025-01-01,1.2.3,1.2.3.4,CT\n"
        def upload(text, status=200):
            return self.call("/ingestion/upload", {"files":[dict(name="pacs.csv",content=text,encoding="utf-8")]},
                             status=status)
        for title in ("甲影像", "乙影像"):
            self.start(title, scope={"fields":{"images":["modalityCode"]}})
            self.grant()
            upload(header + row * 2, 400)
            self.assertEqual(upload(header + row)["ingestedCounts"]["pacsSeries"], 1)
            version = self.board()["version"]
            upload(header + row, 400)
            self.assertEqual(self.board()["version"], version)

    def test_correction_between_governance_and_submission_requires_new_checkpoint(self):
        self.start()
        self.grant()
        self.apply(VISIT,LAB)
        b = self.board()
        task = self.act("bind",sources=[ref(a) for a in b["assets"] if a["step"]=="ingest"],
                        version=b["version"])["taskId"]
        for step in ("start","govern"):
            self.act("task",taskId=task,action=step)
        self.apply(LAB.replace("2,LIS","3,LIS").replace(",0,mg",",1,mg"))
        self.assertEqual(self.board()["projects"][0]["tasks"][0]["state"], "RETURNED")
        self.act("task",taskId=task,action="submit",status=409)
        self.act("task",taskId=task,action="start")
        self.act("task",taskId=task,action="submit",status=409)

    def test_projected_study_fields_and_event_counts(self):
        from app.extraction import SCHEMA
        test_oncology.OncologyHttpTests.prepare_study(self)
        self.start(scope={"fields":{"study":SCHEMA["study"]}})
        self.grant()
        self.call("/oncology/import", {"study":"msk"})
        self.govern(cohort="NSCLC")
        group = self.act("cohort", name="专题名单", criteria={"domain":"study","query":"LIVING"})
        self.assertEqual(group["patients"],3)
        fields = ["stage","followups","event_count","has_drug"]
        key = self.freeze(group["id"], selection={**PICK,"domain":"study","fields":fields})
        self.publish(key)
        rows = self.call("/projects/content", {"datasetId":key}, VIEW)["rows"]
        self.assertCountEqual(rows,[dict(stage="II",followups=i,event_count=2,has_drug=1) for i in range(3)])

    def test_isolate_spaces_even_with_identical_hospital_keys(self):
        cohort = self.prepare()
        ds = self.freeze(cohort)
        self.publish(ds)
        download = self.approve(ds)
        first = self.tid
        for user in (OTHER,ADMIN):
            self.assertNotIn(first,{x["tenantId"] for x in self.api(user,"/workspaces")})
            for url in ("/bootstrap","/release","/projects","/batches","/datasets","/exports","/catalog"):
                self.call(url,actor=user,status=403)
            self.call("/records",{},user,403)
        self.start("乙", OTHER)
        self.assertFalse(self.board()["assets"])
        self.call("/feeds/preview",self.csv(VISIT),status=403)
        self.grant()
        self.apply(VISIT,LAB)
        self.govern()
        self.assertFalse(self.call("/datasets"))
        self.act("preview-extract",status=409,cohortId=cohort,selection=PICK)
        self.call("/projects/content",{"datasetId":ds},VIEW,404)
        self.call(download,{},VIEW,404)
        self.publish(ds,status=404)
        self.assertNotIn(first,{x["tenantId"] for x in self.board()["workspaces"]})
        self.tid,self.owner = first,OP
        self.assertEqual(json.loads(self.call(download,{},VIEW)),{"localCode":"S1","valueAsNumber":0})
        self.member(VIEW,"REMOVE")
        self.call(download,{},VIEW,403)
        self.member(VIEW,"READ")
        self.call(download,{},VIEW,409)

    def test_grant_bounds_preview_required_and_no_fallback_to_full_events(self):
        key = self.prepare()
        self.member(SCIENTIST,"RESEARCH")
        self.assertFalse(self.call("/projects",actor=SCIENTIST)["assets"])
        for actor in (VIEW,SCIENTIST):
            self.call("/bootstrap",actor=actor,status=403)
            self.call("/records",{},actor,403)
            self.call("/batches",actor=actor,status=403)
        self.call("/datasets",{"name":"旧方式"},status=403)
        self.call("/batches/create",{"step":"dataset"},status=403)
        for invalid in ({},{"fields":[]},{"fields":["patientGender"]},{"domain":"visits"},
                        {"period":"window"},{"period":""},{"rows":""},{"fields":["localCode","localCode"]}):
            self.act("preview-extract",status=400,cohortId=key,selection={**PICK,**invalid} if invalid else {})
        self.act("freeze",status=409,cohortId=key,selection=PICK,confirm=True)
        ds = self.freeze(key,actor=SCIENTIST)
        self.call("/projects/content",{"datasetId":ds},VIEW,404)
        self.assertEqual(self.call("/datasets",actor=VIEW),[])
        self.publish(ds,who=OP,status=403)
        self.publish(ds)
        self.publish(ds,status=409)
        self.request(ds,status=409,revision=1)
        result = self.call("/projects/content",{"datasetId":ds},VIEW)
        self.assertEqual(result["rows"],[{"localCode":"S1","valueAsNumber":0}])
        pkg = self.call(self.approve(ds,"zip"),{},VIEW)
        with zipfile.ZipFile(io.BytesIO(pkg)) as archive:
            self.assertEqual(json.loads(archive.read("records.jsonl")), result["rows"][0])
            table = csv.reader(io.StringIO(archive.read("records.csv").decode("utf-8-sig")))
            self.assertEqual(next(table),PICK["fields"])
            self.assertEqual(len(list(table)),1)

    def test_independent_release_and_tombstone(self):
        key = self.prepare()
        one = self.freeze(key)
        self.publish(one)
        download = self.approve(one)
        two = self.freeze(key,"v2",{**PICK,"rows":"all"})
        self.assertEqual(len(self.call("/datasets",actor=VIEW)),1)
        self.publish(two)
        self.assertEqual(len(self.call("/datasets",actor=VIEW)),2)
        path = self.approve(two)
        self.call("/release/revoke",{"datasetId":two,"revision":2,"comment":"停止第二版"},A)
        self.call(path,{},VIEW,409)
        self.call(download,{},VIEW)
        self.publish(two,3)
        self.call(path,{},VIEW,409)
        self.apply("4,LIS,DELETE,L2,,,,,,,,")
        self.assertEqual([d["datasetId"] for d in self.call("/datasets",actor=VIEW)],[one])
        self.call(download,{},VIEW)
        self.apply("5,LIS,DELETE,L1,,,,,,,,")
        self.assertEqual(self.call("/datasets",actor=VIEW),[])
        self.call(download,{},VIEW,409)

    def test_approval_rejection_pausing_role_narrowing_and_stale_changes(self):
        self.start(user=ADMIN)
        self.member(A,"REVIEW")
        self.update("authorize",ADMIN,403,decision="APPROVED",comment="不得自审")
        self.update("authorize",A,decision="RETURNED",comment="范围不清")
        denied=self.board()["space"]
        self.assertEqual(denied["authorization"],"RETURNED")
        self.update("resubmit",scope=SCOPE)
        self.call("/projects/member",{"projectId":self.pid,"revision":denied["revision"],
            "userId":"fake","duty":"READ"},status=409)
        self.member(B,"REVIEW")
        self.member(VIEW,"READ")
        self.member(SCIENTIST,"RESEARCH")
        self.update("authorize",A,decision="APPROVED",comment="仅检验")
        self.assertEqual(self.board()["space"]["duty"],"OWNER")
        self.assertIn(self.tid,{x["tenantId"] for x in self.board()["workspaces"]})
        self.apply(VISIT,LAB)
        self.govern()
        self.call("/projects/cohort",{"projectId":"other","token":"x"},SCIENTIST,403)
        key=self.act("cohort",SCIENTIST,name="名单",criteria=CRITERIA)["id"]
        ds=self.freeze(key,actor=SCIENTIST)
        self.publish(ds,who=ADMIN,status=403)
        self.publish(ds)
        url=self.approve(ds)
        self.act("change",action="pause",comment="暂停取数")
        self.call(url,{},VIEW,403)
        self.call("/projects",actor=SCIENTIST,status=403)
        self.assertEqual([],self.board()["assets"])
        self.assertEqual([],self.board()["space"]["versions"])
        self.act("change",action="resume",comment="继续")
        self.call(url,{},VIEW,409)
        self.assertEqual(ds,self.call("/datasets",actor=VIEW)[0]["datasetId"])
        self.act("change",action="archive",comment="项目完成")
        self.assertNotIn(self.tid,{w["tenantId"] for w in self.api(VIEW,"/projects/home")["workspaces"]})
        self.act("change",action="restore",comment="恢复原项目")
        self.assertEqual(ds,self.call("/datasets",actor=VIEW)[0]["datasetId"])

    def test_alias_requires_new_space_and_research_never_selects_outside_scope(self):
        data={"title":"研究","goal":"项目内","scope":SCOPE}
        self.api(OP,"/projects/create",{**data,"sources":[{"id":"existing"}]},status=400)
        info=self.api(OP,"/projects/create",data)
        self.pid,self.tid,self.owner=info["projectId"],info["tenantId"],OP
        self.assertEqual(self.board()["assets"],[])
        self.grant()
        self.member(SCIENTIST,"RESEARCH")
        self.apply(VISIT,LAB)
        self.act("cohort",SCIENTIST,409,name="测试",criteria=CRITERIA)
        self.govern()
        self.act("preview-cohort",SCIENTIST,400,criteria={**CRITERIA,"domain":"notes"})
        hit=self.act("preview-cohort",SCIENTIST,criteria=CRITERIA)
        self.assertEqual((hit["patients"],hit["events"],hit["hits"]),(1,1,1))
        self.assertFalse(self.board()["space"]["cohorts"])
        key=self.act("cohort",SCIENTIST,name="名单",criteria=CRITERIA)["id"]
        lst=self.act("participants",SCIENTIST,cohortId=key)
        self.assertEqual(set(lst["rows"][0]),{"personId","episodeId"})
        self.act("participants",VIEW,403,cohortId=key)
        preview=self.act("preview-extract",SCIENTIST,cohortId=key,selection=PICK)
        self.act("freeze",SCIENTIST,409,cohortId=key,selection={**PICK,"fields":["localCode"]},
                 preview=preview["proof"],confirm=True,name="版本",versionTag="v1")
        self.assertFalse(self.call("/datasets"))
        self.act("preview-extract",SCIENTIST,400,cohortId=key,
                 selection={**PICK,"period":"window","start":"1900-01-01","end":"1900-01-02"})

    def test_revoked_postings_and_snapshot_integrity(self):
        key=self.prepare()
        self.member(SCIENTIST,"RESEARCH")
        ds=self.freeze(key)
        self.publish(ds)
        grant=self.approve(ds)
        self.member(SCIENTIST,"REMOVE")
        self.call("/projects/content",{"datasetId":ds},SCIENTIST,403)
        self.assertNotIn(self.tid, {r["tenantId"] for r in self.api(SCIENTIST,"/workspaces")})
        with self.svc.db.session() as conn:
            conn.execute("UPDATE dataset_snapshots SET content=? WHERE tenant_id=? AND dataset_id=?",
                         (b"damaged",self.tid,ds))
        self.call("/projects/content",{"datasetId":ds},VIEW,409)
        self.call(grant,{},VIEW,409)
        self.assertEqual(0,self.call("/exports",actor=VIEW)[0]["downloadCount"])
