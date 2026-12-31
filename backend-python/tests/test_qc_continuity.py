"""单次随机合成输入验证单位规则的判定、隔离延续和独立复核。"""
from datetime import date, timedelta
import secrets
from unittest.mock import patch
from urllib.parse import quote

from app.extraction import SCHEMA
from app.identity import episode_id
from app.quality_checks import classify
from test_project_spaces import ProjectCase
from test_research_governance import A, ADMIN, OP, VIEW


def key():
    return "Q" + secrets.token_hex(8)


UNIT = "LAB-UNIT"
EXTREME = "DQD-PLAUS-029"


class Continuity(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()

    def workspace(self):
        self.owner = OP
        self.tid = self.svc.create_workspace(dict(name=key(), withSampleCases=False))["tenantId"]

    def upload(self, *rows):
        his = ["syxh,id_card,admit_date,discharge_date,dept_name"]
        labs = ["syxh,pat_id_card,exam_date,local_code,local_name,val,unit"]
        ids = []
        for code, name, value, unit in rows:
            visit, pid = key(), key()
            ids.append(episode_id(self.tid, visit))
            day = date.today() - timedelta(days=30+secrets.randbelow(300))
            his.append(f"{visit},{pid},{day},{day+timedelta(days=2)},{key()}")
            labs.append(f"{visit},{pid},{day},{code},{name},{value},{unit}")
        self.call("/ingestion/upload", dict(files=[
            dict(name=k+".csv", encoding="utf-8", content="\n".join(v)) for k,v in (("his",his),("labs",labs))]))
        return ids

    def enable(self, severity="BLOCKER"):
        self.call("/qc/rules", dict(ruleCode=UNIT, enabled=True, severity=severity,
                                    expectedVersion=self.call("/release")["version"]))

    def issues(self):
        return self.call("/qc/catalog")["qcIssues"]

    def resolve(self, issue, status, expected=200, actor=None):
        self.call("/qc/issues/"+quote(issue["issueId"], safe="")+"/resolve", dict(status=status), actor, expected)

    def review(self, issue):
        return dict(issueId=issue["issueId"], version=self.call("/release")["version"],
                    decision="APPROVED", reason="核对本次来源与单位口径")

    def test_detached_hold_keeps_its_key_without_reassigning_the_record(self):
        from app.qc_migration import preserve_blockers
        self.workspace()
        patient, visit = key(), key()
        day = date.today() - timedelta(days=30 + secrets.randbelow(365))
        his = f"syxh,id_card,admit_date,discharge_date\n{visit},{patient},{day},{day}\n"
        lis = f"syxh,pat_id_card,exam_date,local_code,val,unit\n,{patient},{day},JY_HBA1C,38,%\n"
        self.call("/ingestion/upload", dict(files=[
            dict(name=k+".csv", encoding="utf-8", content=v) for k,v in (("his",his),("lis",lis))]))
        self.assertFalse(self.issues())
        with self.svc.db.session() as db:
            # 仅在新建空测试库中模拟首次升级，再启动一次不能重复建单。
            raw = "SELECT * FROM raw_labs WHERE tenant_id=?"
            before = dict(db.execute(raw,(self.tid,)).fetchone())
            db.execute("ALTER TABLE qc_prior_holds RENAME TO empty_initial_table")
            for _ in range(2):
                preserve_blockers(db)
            self.assertEqual(db.execute("SELECT count(*) FROM qc_prior_holds").fetchone()[0],1)
        issue, = self.issues()
        rid = before["lab_id"]
        self.assertEqual((issue["issueId"],issue["recordKey"],issue["detached"]),("QC_"+rid+"_EXTREME",rid,True))
        self.assertEqual(self.call("/release")["blockedRows"],1)
        self.call("/qc/rules",dict(ruleCode=EXTREME,enabled=False),status=409)
        proposal = dict(episodeId=issue["episodeId"],recordId=rid,modality="LIS",action="LINK",basis="来源系统已确认归属")
        self.call("/fusion/links",proposal,status=409)
        self.resolve(issue,"QUARANTINED",actor=ADMIN)
        review = self.review(issue)
        self.call("/qc/review",review,ADMIN,403)
        self.call("/qc/review",review,A)
        self.assertEqual(self.issues(),[])
        self.assertEqual(self.call("/bootstrap")["episodes"][0]["lisMetricCount"],0)
        self.call("/fusion/links",proposal)
        pending, = self.call("/fusion/links",actor=A)["pending"]
        self.call("/fusion/links",dict(id=pending["id"],proof=pending["proof"],action="APPROVE"),A)
        active, = self.issues()
        self.assertEqual((active["recordKey"],active["status"],active.get("detached")),(rid,"OPEN",None))
        self.assertEqual(self.call("/release")["blockedRows"],1)
        with self.svc.db.session() as db:
            self.assertEqual(dict(db.execute(raw,(self.tid,)).fetchone()),before)

    def test_evidence_groups_and_strict_units(self):
        row = dict(localCode="51237",localItemName="INR(PT)",valueAsNumber=0,unitStd="-",measurementId=key())
        self.assertEqual(classify(UNIT,row), ("insufficient","uncertain"))
        self.assertEqual(classify(UNIT,row,{"mimicLabs":{row["measurementId"]}}), ("inapplicable","dimensionless"))
        self.assertEqual(classify(UNIT,dict(row,localCode="JY_FPG",localItemName="空腹血糖")), ("hits","missing"))
        self.assertEqual(classify(UNIT,dict(row,valueAsNumber=None,valueAsConcept="定性")), ("inapplicable","textOnly"))
        self.assertEqual(classify(EXTREME,dict(row,localCode="JY_HBA1C",valueAsNumber=60,unitStd="mmol/mol")),
                         ("inapplicable","otherUnit"))

    def test_open_blocker_is_not_a_missing_unit_diagnosis(self):
        self.workspace()
        uncertain, required, other, normal = self.upload(
            (key(),key(),0,"-"), ("JY_FPG","空腹血糖",7,""),
            ("JY_HBA1C",key(),90,"mmol/mol"), (key(),key(),-8,"g/L"))
        self.enable()
        check = next(r for r in self.call("/qc/preview")["checks"] if r["ruleCode"]==UNIT)
        self.assertEqual((check["hits"],check["insufficient"],check["missed"]), (1,1,2))
        issues = {i["episodeId"]:i for i in self.issues()}
        self.assertEqual(set(issues), {uncertain,required})
        self.assertIn("证据不足", issues[uncertain]["issueDetail"])
        self.assertNotIn("缺少必要", issues[uncertain]["issueDetail"])
        self.assertEqual(self.call("/release")["blockedRows"],2)
        self.call("/datasets", dict(name=key(), episodeIds=[uncertain]),status=400)
        self.call("/datasets", dict(name=key(), episodeIds=[other,normal]))
        self.call("/qc/rules",dict(ruleCode=UNIT,enabled=False),status=409)

    def test_warning_does_not_upgrade_uncertainty_to_hit(self):
        self.workspace()
        self.upload((key(),key(),0,""))
        self.enable("WARNING")
        self.assertEqual(self.issues(),[])
        self.assertEqual(self.call("/release")["blockedRows"],0)

    def test_quarantine_survives_change_and_needs_independent_review(self):
        self.workspace()
        eid, = self.upload(("JY_HBA1C",key(),53,"%"))
        issue, = self.issues()
        self.resolve(issue,"QUARANTINED",actor=ADMIN)
        # 用同一次新造记录模拟旧判定已不再适用。生产路径只读贴源值。
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET unit=? WHERE tenant_id=? AND lab_id=?",
                       ("mmol/mol",self.tid,issue["recordKey"]))
        for _ in range(2):
            ep, = self.call("/fusion/execute",{})
            self.assertEqual((ep["episodeId"],ep["crossModalQcStatus"]),(eid,"CONFLICT_BLOCKED"))
        held, = self.issues()
        self.assertEqual((held["issueId"],held["status"]), (issue["issueId"],"QUARANTINED"))
        self.assertNotIn("%", held["issueDetail"]+held["rawConflictSnapshot"])
        self.resolve(held,"OPEN",403)
        body = self.review(held)
        self.call("/qc/review",body,ADMIN,403)
        self.call("/qc/review",body,VIEW,403)
        self.call("/qc/review",dict(body,version=body["version"]+1),A,409)
        self.call("/qc/review",body,A)
        self.call("/qc/review",body,A,409)
        self.assertEqual(self.issues(),[])
        self.assertEqual(self.call("/release")["blockedRows"],0)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_project_recheck_never_waives_current_hit(self):
        self.start(key(), scope={"fields":{"labs":SCHEMA["labs"], "visits":SCHEMA["visits"]}})
        self.grant()
        self.upload(("JY_HBA1C",key(),30+secrets.randbelow(40),"%"))
        issue, = self.issues()
        self.resolve(issue, "QUARANTINED")
        self.resolve(issue, "OPEN", 403)
        body = self.review(issue)
        self.call("/qc/review",body,OP,403)
        self.call("/qc/review",body,A)
        active, = self.issues()
        self.assertEqual((active["issueId"], active["status"]), (issue["issueId"], "OPEN"))
        ep, = self.call("/fusion/execute",{})
        self.assertEqual(ep["crossModalQcStatus"], "CONFLICT_BLOCKED")

    def test_non_unit_review_uses_account_and_not_display_name(self):
        self.workspace()
        self.upload((key(),key(),14,"g/L"))
        self.call("/qc/rules", dict(ruleCode="STD-LAB", enabled=True, severity="BLOCKER",
                                    expectedVersion=self.call("/release")["version"]))
        issue, = self.issues()
        self.resolve(issue, "QUARANTINED", actor=ADMIN)
        self.resolve(issue, "OPEN", 403, actor=ADMIN)
        self.call("/qc/rules",dict(ruleCode="STD-LAB",enabled=False),status=409)
        body = self.review(issue)
        self.call("/qc/review",body,ADMIN,403,extra={"X-Research-Name":key()})
        same_name = {"X-Research-Name":quote("验收 "+ADMIN[0])}
        for actor, state in ((ADMIN,"SELF"), (OP,"FORBIDDEN"), (A,"READY")):
            for path in ("/qc/catalog", "/bootstrap"):
                held, = self.call(path,actor=actor,extra=same_name)["qcIssues"]
                self.assertEqual((held["reviewState"],held["canReview"]), (state,state=="READY"))
        ret = self.call("/qc/review",body,A,extra=same_name)
        self.assertEqual(ret,dict(issueId=issue["issueId"],status="APPROVED",currentStatus="OPEN"))
        self.assertEqual(self.call("/release")["blockedRows"],1)

    def test_unknown_originator_is_never_independent_by_default(self):
        from app.fusion_service import resolve_qc_issue_in_db
        self.workspace()
        self.upload(("JY_HBA1C",key(),35,"%"))
        issue, = self.issues()
        resolve_qc_issue_in_db(self.svc.db,self.tid,issue["issueId"],"QUARANTINED",operator=key())
        held, = self.call("/qc/catalog",actor=A)["qcIssues"]
        self.assertEqual((held["reviewState"],held["canReview"]), ("UNVERIFIED", False))
        self.call("/qc/review",self.review(issue),A,409)
        self.assertEqual(self.issues()[0]["status"],"QUARANTINED")

    def test_placeholder_actor_is_not_a_verified_originator(self):
        self.workspace()
        self.upload(("JY_HBA1C",key(),64,"%"))
        issue, = self.issues()
        self.resolve(issue,"QUARANTINED",actor=("unknown","OPERATOR"))
        held, = self.call("/qc/catalog",actor=A)["qcIssues"]
        self.assertEqual((held["reviewState"],held["canReview"]), ("UNVERIFIED", False))
        self.call("/qc/review",self.review(issue),A,409)

    def test_project_alias_and_tenant_are_checked_before_review(self):
        scope = {"fields":{"visits":["episodeId","deptName"]}}
        self.start(key(),scope=scope)
        self.grant()
        visit = key()
        day = date.today()-timedelta(days=10+secrets.randbelow(150))
        text = ("syxh,id_card,admit_date,dept_name,sex_name,local_diag_name\n"
                f"{visit},{key()},{day},内科,男,合成妊娠核对")
        self.call("/ingestion/upload",dict(files=[dict(name="his.csv",content=text,encoding="utf-8")]))
        issue, = self.issues()
        self.resolve(issue,"QUARANTINED")
        self.resolve(issue,"OPEN",403)
        held, = self.call("/qc/catalog",actor=A)["qcIssues"]
        self.assertTrue(held["canReview"])
        self.assertNotIn(visit,str(held))
        first = self.tid
        self.start(key(),scope=scope)
        self.grant()
        self.call("/qc/review",self.review(held),A,404)
        self.assertEqual(self.issues(),[])
        self.tid = first
        self.assertEqual(self.issues()[0]["status"],"QUARANTINED")
        ret = self.call("/qc/review",self.review(held),A)
        self.assertEqual(ret,dict(issueId=held["issueId"],status="APPROVED",currentStatus="OPEN"))

    def test_changed_his_does_not_cancel_existing_quarantine(self):
        self.workspace()
        visit = key()
        day = date.today()-timedelta(days=1+secrets.randbelow(200))
        text = ("syxh,id_card,admit_date,dept_name,sex_name,local_diag_name\n"
                f"{visit},{key()},{day},内科,男,合成妊娠核对")
        self.call("/ingestion/upload",dict(files=[dict(name="his.csv",content=text,encoding="utf-8")]))
        issue, = self.issues()
        self.resolve(issue,"QUARANTINED")
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_visits SET local_diag_name=? WHERE tenant_id=? AND syxh=?", (key(),self.tid,visit))
        self.assertEqual(self.call("/release")["blockedRows"],1)
        self.call("/qc/rules",dict(ruleCode=issue["ruleCode"],enabled=False),status=409)
        self.assertEqual(self.call("/qc/review",self.review(issue),A)["currentStatus"],"CLEARED")
        self.assertEqual(self.call("/release")["validRows"],1)

    def test_new_confirmed_ratio_is_not_a_blocker(self):
        self.workspace()
        visit, patient, event = [str(100000+secrets.randbelow(900000)) for _ in range(3)]
        day = date.today()-timedelta(days=60+secrets.randbelow(500))
        tables = {
            "admissions": ("subject_id,hadm_id,admittime,dischtime\n"
                           f"{patient},{visit},{day} 08:00:00,{day} 18:00:00"),
            "d_labitems": "itemid,label,fluid\n51237,INR(PT),Blood",
            "labevents": ("labevent_id,subject_id,hadm_id,itemid,value,valuenum,charttime,valueuom\n"
                          f"{event},{patient},{visit},51237,1.1,1.1,{day} 11:00:00,"),
        }
        self.call("/ingestion/upload",dict(files=[dict(name=k+".csv",content=v,encoding="utf-8")
                                                  for k,v in tables.items()]))
        self.enable()
        check = next(r for r in self.call("/qc/preview")["checks"] if r["ruleCode"]==UNIT)
        self.assertEqual(check["reasons"]["dimensionless"]["count"],1)
        self.assertFalse(self.issues())
        self.assertEqual(self.call("/release")["validRows"],1)

    def test_blocking_events_group_by_full_rule_not_by_ticket(self):
        from app.quality_checks import blocking_events
        custom = UNIT+"@"+key()
        one, two = key(), key()
        rows = [dict(ruleCode=code, episodeId=ref, status=status, severity=level)
                for code, ref, status, level in (
                    (UNIT, one, "OPEN", "CRITICAL"), (UNIT, one, "QUARANTINED", "BLOCKER"),
                    (UNIT, two, "OPEN", "BLOCKER"), (custom, one, "QUARANTINED", "WARNING"),
                    (custom, two, "OPEN", "WARNING"), (EXTREME, one, "MANUAL_FIXED", "CRITICAL"),
                    (EXTREME, two, "AUTO_CLEANED", "BLOCKER"))]
        self.assertEqual(blocking_events(iter(rows)), {UNIT:{one,two}, custom:{one}})

    def test_mandatory_ocr_review_is_a_real_gate_despite_warning_level(self):
        from app.quality_checks import blocking_events
        self.workspace()
        self.upload((key(), key(), 0, "g/L"))
        with self.svc.db.session() as db:
            db.execute("""INSERT INTO raw_emr_docs
                (doc_id,tenant_id,batch_id,syxh,pat_id_card,doc_date,doc_type,raw_text,created_at)
                SELECT ?,tenant_id,batch_id,syxh,id_card,admit_date,'EMR_PDF_OCR',?,created_at
                FROM raw_visits WHERE tenant_id=?""", (key(),key(),self.tid))
        ep, = self.call("/fusion/execute", {})
        issue, = self.issues()
        self.assertEqual(ep["crossModalQcStatus"], "CONFLICT_BLOCKED")
        self.assertEqual((issue["ruleCode"],issue["severity"],issue["status"]), ("EMR-OCR-REVIEW","WARNING","OPEN"))
        self.assertEqual(blocking_events([issue]), {"EMR-OCR-REVIEW":{ep["episodeId"]}})

    def test_scan_distinguishes_zero_unit_evidence_from_blockers(self):
        self.start(key(), scope={"fields":{"labs":SCHEMA["labs"], "visits":SCHEMA["visits"]}})
        self.grant()
        self.upload((key(),key(),0,""), ("JY_FPG","空腹血糖",0,""), (key(),key(),0,"g/L"))

        def scan():
            rows = self.call("/qc/scan")["items"]
            self.assertTrue(all(type(r["blockingEvents"]) is int for r in rows))
            return next(r for r in rows if r["code"] == UNIT)

        before = scan()
        self.assertEqual(before["blockingEvents"], 0)
        proposal = self.call("/qc/propose", dict(code=UNIT, severity="BLOCKER", proof=before["proof"],
                                                  basis="核实必要单位及来源"))
        self.call("/qc/review", dict(id=proposal["id"], decision="APPROVED", reason="合成资料独立核验"), A)
        after = scan()
        self.assertEqual((after["stats"],after["coverage"]), (before["stats"],before["coverage"]))
        self.assertEqual([after["coverage"][g] for g in ("hits","missed","insufficient","inapplicable")], [1,1,1,0])
        self.assertEqual((after["stats"]["events"],after["blockingEvents"],after["quarantined"]), (1,2,0))
        self.assertNotIn("blockingEvents", after["history"][0])
        self.call("/qc/scan", actor=VIEW, status=403)

    def test_custom_warning_blocks_only_during_quarantine(self):
        self.start(key())
        self.grant()
        self.upload(("JY_FPG","空腹血糖",0,""))
        trial = self.call("/qc/trial", dict(base=UNIT, local="JY_FPG"))
        row = trial["item"]
        self.assertEqual((row["code"],row["stats"]["hits"],row["blockingEvents"]), (UNIT+"@JY_FPG",1,0))
        proposal = self.call("/qc/propose", dict(code=row["code"], trialId=trial["trialId"], severity="WARNING",
                                                  proof=row["proof"], basis="合成原码试跑核实"))
        self.call("/qc/review",dict(id=proposal["id"], decision="APPROVED", reason="独立核验通过"), A)
        issue, = self.issues()
        self.assertEqual((issue["ruleCode"],issue["severity"]), (row["code"],"WARNING"))

        def counts():
            rows = {r["code"]:r["blockingEvents"] for r in self.call("/qc/scan")["items"]}
            return rows[UNIT], rows[row["code"]]

        self.assertEqual(counts(), (0,0))
        self.resolve(issue, "QUARANTINED")
        self.assertEqual(counts(), (0,1))
        self.call("/qc/review", self.review(issue), A)
        self.assertEqual(counts(), (0,0))

    def test_blockers_follow_granted_domain_and_shifted_parent_and_child(self):
        from app.crypto_utils import compute_patient_empi
        from app.incremental import EXTENDED, FILE, _key
        from datetime import datetime, timezone

        self.start(key(),scope={"fields":{"visits":SCHEMA["visits"]}})
        self.grant()
        self.upload(("JY_HBA1C",key(),43,"%"))
        self.assertEqual(self.issues(), [])
        self.assertEqual(self.call("/qc/builtin",dict(code=EXTREME))["items"][0]["blockingEvents"], 0)
        start = date.today()-timedelta(days=100+secrets.randbelow(200))
        self.start(key(),scope=dict(fields={"labs":["valueAsConcept"]}, department="NEURO",
                                    start=str(start),end=str(start+timedelta(days=1))))
        self.grant()
        rows = [",".join(EXTENDED)]
        stamp = datetime.now(timezone.utc).isoformat()
        for dept, admit, sample in (("NEURO",-1,0),("NEURO",0,2),("CARD",0,0),("NEURO",0,1)):
            visit, pid = key(), key()
            offset = compute_patient_empi(_key(self.tid, FILE, "PERSON", pid), self.tid)[2]
            day = start+timedelta(days=admit-offset)
            lab = start+timedelta(days=sample-offset)
            rows.append(f"{len(rows)},HIS,UPSERT,{visit},{visit},{pid},{day},{dept},{key()},{key()},,,{stamp},,,,,,,")
            for value in (40,50):
                rows.append(f"{len(rows)},LIS,UPSERT,{key()},{visit},{pid},{lab},,JY_HBA1C,{key()},{value},%,{stamp},,,,,,,")
        self.apply_feed({"source":"CSV","csv":"\n".join(rows)})
        issues = self.issues()
        self.assertEqual(len(issues), 2)
        self.assertEqual(len({i["episodeId"] for i in issues}), 1)
        self.resolve(issues[0],"QUARANTINED")
        row = self.call("/qc/builtin",dict(code=EXTREME))["items"][0]
        self.assertEqual(row["blockingEvents"], 1)
        with patch("app.quality_advisor.blocking_events", return_value={}):
            empty = self.call("/qc/builtin",dict(code=EXTREME))["items"][0]
        self.assertEqual(dict(row, blockingEvents=0), empty)
