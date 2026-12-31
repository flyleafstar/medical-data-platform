"""临时项目经回环 HTTP 独立复核，检查原件、临床投影、冻结内容和旧授权。"""
from concurrent.futures import ThreadPoolExecutor
import json

from app.governance import Actor, Controls
from app.lab_reports import provenance
from app.lab_timing import originals, offsets
import test_intake_review as intake
from test_intake_review import PATH, request
from test_lab_replay import FIRST, SECOND, THIRD, VISIT, HEADER
from test_project_spaces import ProjectCase, A, B, PICK, SCIENTIST, VIEW, SCOPE
import test_qc_origin as origin
from test_qc_origin import pairs
import test_reviewed_links as links


class Applied(ProjectCase):
    add = intake.Intake.add
    counts = intake.Intake.counts
    stored = links.ReviewedLinks.stored
    archive = links.ReviewedLinks.archive
    detail = origin.Origin.detail

    def setUp(self):
        super().setUp()
        self.start()
        self.grant()
        self.visit = self.add({"his.csv":VISIT})["batchId"]
        self.second = SECOND.replace("L1","L2")
        self.source = HEADER + FIRST + self.second
        self.batch = self.add({"source.csv":self.source})["batchId"]

    def submit(self, rows, header=HEADER):
        data = request({"private-patient.csv":header + rows})
        preview = self.call(PATH,dict(data,mode="correctionPreview"))
        ident, = self.call(PATH,dict(data, mode="correctionPropose",proof=preview["proof"]))["ids"]
        return ident, preview

    def inspect(self, ident, who=A):
        return self.call("/intake/inspect",dict(decisionId=ident),who)

    def action(self, ident, who=A):
        page = self.inspect(ident,who)
        return dict(decisionId=ident, decision="APPLIED", proof=page["proof"],
                    comment=page["opinions"]["APPLIED"][0], confirmed=True)

    def test_paused_original_or_stay_does_not_reserve_a_correction_or_reuse_old_inspection(self):
        row = FIRST.replace("96","43")
        data = request({"change.csv":HEADER+row})
        for batch in (self.visit,self.batch):
            before = self.call(PATH,dict(data,mode="correctionPreview"))
            submit = dict(data,mode="correctionPropose",proof=before["proof"])
            self.archive(batch)
            self.call(PATH,dict(data,mode="correctionPreview"),status=409)
            self.call(PATH,submit,status=409)
            self.archive(batch,"restore")
            self.call(PATH,submit,status=409)
            self.assertEqual(self.call("/intake/issues")["corrections"],[])
        ident, preview = self.submit(row)
        self.assertEqual(preview["tickets"],1)
        for batch in (self.visit,self.batch):
            old = self.action(ident)
            self.archive(batch)
            self.assertFalse(self.inspect(ident)["ready"])
            self.archive(batch,"restore")
            self.call("/intake/review",old,A,409)
        self.assertEqual(self.call("/intake/review",self.action(ident),A)["status"],"APPLIED")

    def labs(self):
        actor = Actor(*self.owner, "核对")
        with self.svc.db.request_transaction(actor,browse=True) as c:
            return Controls(self.svc.db,c,self.tid,actor).clinical_state()["episodes"][0]["lisDetails"]

    def test_authorized_revisions_keep_originals_reports_clocks_and_all_values(self):
        path = self.svc.db.uploads_root/self.tid/self.batch/"source.csv"
        data = path.read_bytes()
        before = self.labs()[0]
        version = self.board()["version"]
        first, preview = self.submit(THIRD + FIRST.replace("96","97"))
        self.assertEqual(preview["changes"],[dict(revision=1,before="96",after="97")])
        self.assertEqual(before,self.labs()[0])
        self.assertFalse(self.inspect(first,self.owner)["opinions"])
        approve = self.action(first)
        self.call("/intake/review",approve,status=403)
        self.call("/intake/review",approve,B,409)
        self.call("/intake/review",dict(approve,confirmed=False),A,400)
        self.call("/intake/review",dict(approve,after="99999"),A)
        self.call("/intake/review",approve,A,409)
        self.assertEqual(self.labs()[0],dict(before,valueAsNumber=97,valueAsConcept="97"))
        second, preview = self.submit(FIRST.replace("96","0"))
        self.assertEqual(preview["changes"],[dict(revision=2,before="97",after="0")])
        self.call("/intake/review",self.action(second,B),B)
        self.assertEqual(self.labs()[0],dict(before,valueAsNumber=0,valueAsConcept="0"))
        self.assertEqual(self.inspect(first)["changes"],[dict(revision=1,before="96",after="97")])
        self.assertEqual(self.board()["version"],version+2)
        for text, older in ((self.source,1), (HEADER+FIRST.replace("96","97"),1), (HEADER+FIRST.replace("96","0"),0)):
            result = self.add({"replay.csv":text})
            self.assertIsNone(result["batchId"])
            self.assertEqual(result["labReplay"].get("historical",0),older)
        self.assertEqual(self.counts(), (1,2,0,2))
        self.assertEqual(self.labs()[0]["valueAsNumber"],0)
        self.assertEqual(path.read_bytes(),data)
        self.assertEqual(self.svc.db.upload_store.read(path).decode(),self.source)
        self.assertEqual(list((self.svc.db.uploads_root/self.tid/self.batch).iterdir()),[path])
        rid = before["measurementId"]
        actor = Actor(*self.owner, "核对")
        with self.svc.db.request_transaction(actor,browse=True) as c:
            ctl = Controls(self.svc.db,c,self.tid,actor)
            self.assertEqual(tuple(c.execute("SELECT val,val_text FROM raw_labs WHERE tenant_id=? AND lab_id=?",
                                             (self.tid,rid)).fetchone()),(96.0,"96"))
            self.assertEqual(provenance(ctl)[rid]["clock"],"09:00:00")
            files = list(originals(ctl,{self.visit,self.batch}))
            self.assertEqual(offsets(ctl,files,{"L1"})[rid][1],3600)
        evidence = self.detail(self.batch,"LIS")
        self.assertEqual(evidence["status"],"verified",evidence)
        self.assertEqual(pairs(evidence)["数值结果"],("96","0"))
        self.assertEqual(pairs(evidence)[f"第 1 次更正 · 单号 #{first}"],("96","97"))
        self.assertEqual(pairs(evidence)[f"第 2 次更正 · 单号 #{second}"],("97","0"))
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_corrected_projection_reopens_governance_and_revokes_only_affected_versions(self):
        self.govern()
        def version(code):
            cohort = self.act("cohort",name=code,criteria=dict(domain="labs",code=code))["id"]
            key = self.freeze(cohort,code,dict(PICK,fields=["localCode","valueAsNumber","unitStd"]))
            self.publish(key,who=B)
            return key
        bad, good = version("L1"), version("L2")
        denied, permitted = self.approve(bad), self.approve(good)
        frozen = self.stored(bad)
        old = self.call("/projects/content",dict(datasetId=bad),VIEW)
        ident, _ = self.submit(FIRST.replace("96","72"))
        self.assertEqual(self.call("/projects/content",dict(datasetId=bad),VIEW),old)
        self.call("/intake/review",self.action(ident),A)
        project = self.board()["projects"][0]
        self.assertFalse(project["ready"])
        self.assertEqual(project["tasks"][0]["state"],"RETURNED")
        self.assertEqual(self.stored(bad),frozen)
        self.assertEqual({r["datasetId"]:r["status"] for r in self.call("/datasets",actor=B)},
                         {bad:"SUSPENDED",good:"PUBLISHED"})
        self.call("/projects/content",dict(datasetId=bad),VIEW,404)
        self.call(denied,{},VIEW,409)
        self.assertEqual(json.loads(self.call(permitted,{},VIEW))["localCode"],"L2")
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_changed_owner_or_tampered_source_cannot_apply_and_no_partial_writes(self):
        ident, _ = self.submit((FIRST+self.second).replace("96","7"))
        action = self.action(ident)
        path = self.svc.db.uploads_root/self.tid/self.batch/"source.csv"
        data = path.read_bytes()
        path.write_bytes(data[:-1]+bytes([data[-1]^1]))
        self.call("/intake/review",action,A,409)
        path.write_bytes(data)
        with self.svc.db.session() as c:
            c.execute("UPDATE raw_labs SET pat_id_card='wrong' WHERE tenant_id=? AND local_code='L2'",(self.tid,))
        self.assertNotIn("APPLIED",self.inspect(ident)["opinions"])
        self.call("/intake/review",action,A,409)
        # 归属不符的 L2 不得继续出现在就诊中，两条原值都不能改写。
        self.assertEqual([(x["localCode"],x["valueAsNumber"]) for x in self.labs()],[("L1",96)])
        with self.svc.db.session() as c:
            stored = c.execute("SELECT local_code,val FROM raw_labs WHERE tenant_id=? ORDER BY local_code",(self.tid,))
            self.assertEqual(list(map(tuple,stored)),[("L1",96),("L2",96)])
            self.assertEqual(c.execute("SELECT count(*) FROM intake_lab_revisions").fetchone()[0],0)

    def test_competing_actions_and_earlier_receipts_cannot_replace_a_new_revision(self):
        ident, _ = self.submit(FIRST.replace("96","102"))
        other, _ = self.submit(FIRST.replace("96","103"))
        stale = self.action(other)
        actions = [(self.action(ident,who),who) for who in (A,B)]
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda x:self.call("/intake/review",*x,status=None),actions))
        self.assertEqual(sum(r == 409 for r in replies),1,replies)
        self.call("/intake/review",stale,A,409)
        self.assertFalse(self.inspect(other)["ready"])
        self.assertEqual(self.labs()[0]["valueAsNumber"],102)
        self.assertEqual(self.call("/intake/issues")["corrections"][0]["status"],"PENDING")

    def test_sensitive_or_invalid_content_identity_aliases_and_conflicting_package(self):
        for value in ("13123456789","张三","___","1e999","1e-999","阳性","96.0"):
            ident, p = self.submit(FIRST.replace("96",value))
            self.assertEqual(p["changes"],[None])
            self.assertNotIn("APPLIED",self.inspect(ident)["opinions"])
        for source, target in (("P1","private-pat"),("V1","private-visit"),("L1","private-code"),
                               ("09:","10:"),("mg/dL","g/L"),("酶法","private-method")):
            ident, p = self.submit(FIRST.replace(source,target).replace("96","98"))
            page = self.inspect(ident)
            self.assertNotIn("APPLIED",page["opinions"])
            self.assertNotIn("private",json.dumps([page,p]))
        q = request({"new.csv":HEADER+FIRST+FIRST.replace("96","98")})
        self.call(PATH,dict(q,mode="correctionPreview"),status=409)
        with self.svc.db.session() as c:
            rows = list(c.execute("SELECT detail FROM intake_lab_corrections WHERE tenant_id=?",(self.tid,)))
            text = json.dumps([json.loads(r[0]) for r in rows],ensure_ascii=False)
            for word in ("13123456789","张三","private","酶法","1e999","P1","2025-01","SAMPLE-A"):
                self.assertNotIn(word,text)

    def test_scope_restrictions_hide_original_and_candidate_values(self):
        self.member(SCIENTIST,"RESEARCH")
        ident,_ = self.submit(FIRST.replace("96","17.25"))
        action = self.action(ident)
        for who in (VIEW,SCIENTIST):
            self.call("/intake/inspect",dict(decisionId=ident),who,403)
            self.call("/intake/review",action,who,403)
        for scope in (dict(fields=dict(labs=["localCode"])),dict(SCOPE,department="其他"),dict(SCOPE,start="2999-01-01")):
            with self.svc.db.session() as c:
                c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(scope),self.tid))
            page = self.inspect(ident)
            self.assertEqual(page["changes"],[None])
            self.assertNotIn("APPLIED",page["opinions"])
            self.assertNotIn("17.25",json.dumps(page))
            self.call("/intake/review",action,A,409)
        self.start("乙")
        self.grant()
        self.call("/intake/review",action,A,404)

    def test_ranges_and_explicitly_allowed_qualitative_values(self):
        self.start("乙",scope={"fields":{"labs":["valueAsNumber","valueAsConcept","abnormalFlag"]}})
        self.grant()
        header = HEADER.replace("method","method,range_low,range_high")
        data = FIRST.replace("酶法","酶法,70,100") + SECOND.replace("96","阴性").replace("酶法","酶法,,")
        self.add({"his.csv":VISIT, "results.csv":header+data})
        ident, _ = self.submit(data.replace("96","120").replace("阴性","阳性"),header)
        self.call("/intake/review",self.action(ident),A)
        a,b = self.labs()
        self.assertEqual((a["valueAsNumber"],a["abnormalFlag"]),(120,"HIGH"))
        self.assertEqual((b["valueAsNumber"],b["valueAsConcept"]),(None,"阳性"))

    def test_split_ineligible_changes_and_require_every_page_before_apply(self):
        unsafe = self.second.replace("P1","P3")
        body = request({"file.csv":HEADER+FIRST.replace("96","15")+unsafe})
        trial = self.call(PATH,dict(body,mode="correctionPreview"))
        self.assertEqual((trial["batches"],trial["tickets"]),(1,2))
        yes,no = self.call(PATH,dict(body,mode="correctionPropose",proof=trial["proof"]))["ids"]
        self.assertFalse(self.inspect(no)["ready"])
        self.call("/intake/review",self.action(yes),A)
        self.assertEqual([l["valueAsNumber"] for l in self.labs()],[15,96])
        ident,_ = self.submit((FIRST+self.second).replace("96","57"))
        args = dict(decisionId=ident, size=1)
        page = self.call("/intake/inspect",args,A)
        action = dict(decisionId=ident,proof=page["proof"],decision="APPLIED",
                      comment=page["opinions"]["APPLIED"][0],confirmed=True)
        self.call("/intake/inspect",dict(args,page=2),B)
        self.call("/intake/review",action,A,409)
        self.call("/intake/inspect",dict(args,page=2),A)
        self.call("/intake/review",action,A)
        self.assertEqual([l["valueAsNumber"] for l in self.labs()],[57,57])

    def test_approved_values_reach_large_page_reader_and_quality_results(self):
        extra = "".join(FIRST.replace("SAMPLE-A",f"PAGE-{i}") for i in range(1000))
        self.add({"bulk.csv":HEADER+extra})
        ident,_ = self.submit(FIRST.replace("96","17.75"))
        self.call("/intake/review",self.action(ident),A)
        actor = Actor(*self.owner, "核对")
        from app.lab_pages import build
        with self.svc.db.request_transaction(actor,browse=True) as conn:
            indexed = build(conn,self.tid)
            self.assertIsNotNone(indexed)
            details = indexed.details(conn,indexed.state["episodes"][0])
            selected, = [r for r in details if r["batchId"]==self.batch and r["localCode"]=="L1"]
            self.assertEqual((selected["valueAsNumber"],selected["valueAsConcept"]),(17.75,"17.75"))
        row = THIRD.replace("L1","JY_HBA1C").replace("mg/dL","%").replace("96","8")
        self.add({"assay.csv":HEADER+row})
        def issues():
            return [i for i in self.call("/qc/catalog")["qcIssues"] if i["ruleCode"]=="DQD-PLAUS-029"]
        self.assertFalse(issues())
        ident,_ = self.submit(row.replace(",8,",",80,"))
        self.call("/intake/review",self.action(ident),A)
        issue, = issues()
        self.assertIn("80.0 %",issue["rawConflictSnapshot"])
        ident,_ = self.submit(row.replace(",8,",",8.6,"))
        self.call("/intake/review",self.action(ident),A)
        self.assertFalse(issues())

    def test_altered_approval_evidence_blocks_current_read(self):
        ident,_ = self.submit(FIRST.replace("96","117"))
        self.call("/intake/review",self.action(ident),A)
        with self.svc.db.session() as c:
            c.execute("UPDATE intake_lab_corrections SET detail='{}' WHERE tenant_id=?",(self.tid,))
        self.call("/fusion/execute",{},status=409)
