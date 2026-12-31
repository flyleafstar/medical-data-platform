"""真实项目 HTTP 路由、临时库、合成输入。患者层不创建就诊，也不进入住院投影。"""
import json
from unittest.mock import patch

import test_intake_review as intake
from test_intake_review import ADMIT, HIT, LABS, STAY
from test_lab_conditions import HEAD, HIS, result
from test_lab_replay import FIRST, HEADER, VISIT
from test_project_spaces import A, B, OTHER, SCIENTIST, VIEW, ProjectCase, ref
import test_reconciliation as accounting
import test_unlinked_labs as original

OUTSIDE = HIT.replace("03-04 04", "03-07 04")
LATER = STAY.replace(",201,", ",202,").replace("-04 ", "-07 ").replace("-05 ", "-08 ")
PATIENT = "PATIENT_ONLY"


class PatientLayer(ProjectCase):
    add = intake.Intake.add
    counts = intake.Intake.counts
    propose = intake.Intake.propose
    decision = intake.Intake.decision
    read = accounting.Reconciliation.read
    verify = accounting.Reconciliation.verify
    unlinked = original.UnlinkedLabs.read

    def setUp(self):
        super().setUp()
        self.start(scope={"fields":intake.LINK_FIELDS})
        self.grant()

    def rows(self, actor=None, status=200, **kw):
        return self.call("/intake/inspect",dict(view="patientLabs",**kw),actor,status)

    def queue(self, **kw):
        return self.call("/intake/issues",**kw)

    def load(self, rows=OUTSIDE, stays=STAY):
        batch = self.add({"admissions.csv":ADMIT+stays,"labevents.csv":LABS+rows})["batchId"]
        return dict(batchId=batch,kind="OUTSIDE")

    def reject(self, group, status=400):
        pre = self.call("/intake/inspect",group)
        self.assertFalse(pre["canPatientOnly"])
        self.call("/intake/propose",dict(group,proof=pre["proof"],action=PATIENT,reason="核对身份来源"),status=status)

    def test_independent_review_no_visit_projection_and_audited_read(self):
        group = self.load()
        batch = group["batchId"]
        item = self.call("/intake/inspect",group)
        self.assertFalse(item["canLink"])
        self.assertTrue(item["canPatientOnly"])
        candidate, = item["rows"]
        self.assertTrue(candidate["personId"].startswith("EMPI_"))
        self.assertNotIn("episodeId",candidate)
        self.assertNotIn("2160-03-07",str(candidate))
        self.assertEqual(self.unlinked()["total"],1)
        key = self.propose(group,PATIENT)
        self.verify(batch,review=1)
        self.assertEqual(self.rows()["total"],0)
        self.call("/intake/review",dict(decisionId=key,decision="APPROVE",comment="禁止自审"),status=403)
        self.decision(key,decision="RETURN")
        self.assertEqual(self.rows()["total"],0)
        self.verify(batch,open=1)
        key = self.propose(group,PATIENT)
        self.assertEqual(self.decision(key)["status"],PATIENT)
        self.decision(key,409)
        self.assertEqual(self.counts(),(1,0,1,1))
        self.assertFalse(self.queue()["groups"])
        self.verify(batch,patientOnly=1)
        self.assertEqual(self.read(batch,view="rows",group="withoutLabs")["total"],1)
        self.assertEqual(self.read(batch,view="rows",domain="PATIENT_LAB")["rows"][0]["id"],candidate["ref"])
        self.assertEqual(self.read(batch,view="rows",domain="HOLD")["total"],0)
        self.assertEqual(self.unlinked()["total"],0)
        episode, = self.call("/fusion/execute",{})
        self.assertEqual(episode["lisMetricCount"],0)
        self.assertEqual(episode["personId"],candidate["personId"])
        page = self.rows(A)
        self.assertEqual((page["patients"],page["total"]),(1,1))
        row, = page["rows"]
        self.assertEqual((row["personId"],row["ref"],row["decisionId"],row["line"]),
                         (episode["personId"],candidate["ref"],key,2))
        self.assertEqual((row["value"],row["unit"],row["code"]),(43,"mmol/L","400"))
        for term in ("MIMIC_", "2160-03-07", "episodeId", "04:00:00", "labevent_id", "patient_proof"):
            self.assertNotIn(term,str(page))
        for query in ("400", "mmol/L",row["personId"].lower(),row["ref"]):
            self.assertEqual(self.rows(query=query)["total"],1)
        for key in ("ref","batchId","personId"):
            self.assertEqual(self.rows(**{key:"unknown"})["total"],0)
        self.member(OTHER,"GOVERN")
        self.assertEqual(self.rows(OTHER)["rows"],[row])
        self.member(SCIENTIST,"RESEARCH")
        for who in [VIEW,SCIENTIST]:
            self.rows(who,403)
        with self.svc.db.session() as c:
            events = set(r[0] for r in c.execute("SELECT action_code FROM audit_chain WHERE tenant_id=?",(self.tid,)))
            self.assertTrue({"INTAKE_PATIENT_ONLY","INTAKE_PATIENT_READ","INTAKE_PATIENT_INSPECT"}<=events)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])
        self.start("乙")
        self.rows(status=403)
        self.grant()
        self.assertEqual(self.rows(ref=row["ref"])["total"],0)

    def test_new_stay_requires_new_link_decision_preserving_original(self):
        group = self.load()
        batch = group["batchId"]
        old = self.propose(group,PATIENT)
        self.decision(old)
        before = self.read(batch)
        run = self.call("/batches/execute",dict(id=batch,proof=before["proof"]))["runId"]
        prior = self.rows()["rows"][0]
        self.add({"admissions.csv":ADMIT+LATER})
        self.assertEqual(self.rows()["total"],0)
        self.assertEqual(self.unlinked()["total"],1)
        self.verify(batch,open=1)
        q = self.queue()
        self.assertEqual(q["history"][0]["status"],"RECHECK")
        new, = q["groups"]
        self.assertEqual(new["kind"],"UNIQUE")
        detail = self.call("/intake/inspect",new)
        self.assertTrue(detail["canLink"])
        row, = detail["rows"]
        self.assertEqual((row["previousPatientDecision"],row["previousPersonId"]),(old,prior["personId"]))
        self.assertEqual(self.counts(),(2,0,1,2))
        link = self.propose(new)
        self.assertEqual(self.rows()["total"],0)
        self.assertEqual(self.decision(link)["status"],"LINKED")
        self.verify(batch,linked=1)
        self.assertEqual(self.counts(),(2,1,1,2))
        self.assertEqual(self.rows()["total"],0)
        self.assertEqual(self.read(batch,runId=run)["balance"],before["balance"])
        self.assertEqual(self.queue()["history"][-1]["superseded"],1)
        labs = [l for e in self.call("/fusion/execute",{}) for l in e["lisDetails"]]
        self.assertEqual([l["alignmentSource"] for l in labs],["REVIEWED_WINDOW"])
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT status FROM intake_decisions WHERE id=?",(old,)).fetchone()[0],PATIENT)
            self.assertEqual(c.execute("SELECT count(*) FROM intake_patient_proofs WHERE decision=?",(old,)).fetchone()[0],1)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_split_patient_key_never_guesses_and_rejects_stale_ticket(self):
        group = self.load(OUTSIDE+OUTSIDE.replace("1,101","2,101"),STAY+STAY.replace(",201,",",203,"))
        rows = self.call("/intake/inspect",group)["rows"]
        self.decision(self.propose(group,PATIENT,selected=[rows[0]["ref"]]))
        key = self.propose(group,PATIENT)
        first = self.call("/fusion/execute",{})[0]
        proposal = dict(action="SPLIT",source=first["personId"],episodeIds=[first["episodeId"]])
        token = self.call("/identity/preview",proposal)["token"]
        change = self.call("/identity/submit",dict(proposal,token=token,reason="核对患者归属"))
        self.call("/identity/review",dict(id=change["id"],decision="APPROVED",comment="已核实归属",acknowledged=True),A)
        self.assertEqual(self.rows()["total"],0)
        self.assertTrue(self.call("/intake/inspect",dict(decisionId=key),B)["stale"])
        self.decision(key,409)
        self.decision(key,decision="RETURN")
        issue, = self.queue()["groups"]
        self.assertEqual((issue["kind"],issue["count"]),("CONFLICT",2))
        self.reject(issue)
        self.verify(group["batchId"],open=2)
        self.assertEqual(self.counts(),(2,0,2,1))

    def test_invalid_result_unknown_or_explicit_visit_and_withheld(self):
        rows = (OUTSIDE+OUTSIDE.replace("1,101","2,105")+OUTSIDE.replace("1,101,,","3,101,999,")
                +OUTSIDE.replace("1,101","4,101").replace(",43,43,",",___,,")
                +OUTSIDE.replace("1,101","5,101").replace(",43,43,",",secret-value,,")
                +OUTSIDE.replace("1,101","6,101").replace(",43,43,",",,,")
                +OUTSIDE.replace("1,101","7,101").replace("2160-","xxxx-"))
        group = self.load(rows)
        for issue in self.queue()["groups"]:
            self.reject(issue)
        pre = self.call("/intake/inspect",group)
        self.assertEqual(pre["patientOnlyCount"],1)
        eligible, = [r for r in pre["rows"] if r.get("canPatientOnly")]
        self.decision(self.propose(group,PATIENT,selected=[eligible["ref"]]))
        self.verify(group["batchId"],open=6,patientOnly=1)
        self.assertEqual(self.rows()["total"],1)
        self.assertNotIn("secret",str(self.rows()))
        for issue in self.queue()["groups"]:
            self.decision(self.propose(issue,"EXCLUDE"))
        self.verify(group["batchId"],excluded=6,patientOnly=1)

    def test_filtered_group_proof_never_includes_ineligible_rows(self):
        rows = (OUTSIDE+OUTSIDE.replace("1,101","2,101")+
                OUTSIDE.replace("1,101","3,101").replace(",43,43,",",secret-value,,"))
        group = self.load(rows)
        scope = dict(group,patientFilter="eligible")
        page = self.call("/intake/inspect",dict(scope,size=1))
        self.assertEqual((page["available"],page["total"],page["groupCount"]),(2,2,3))
        skipped = self.call("/intake/inspect",dict(group,patientFilter="other"))
        self.assertNotIn("secret",str(skipped))
        self.assertIn("定性结果",skipped["rows"][0]["patientIssue"])
        body = dict(scope,action=PATIENT,proof=page["proof"],reason="核对患者级来源")
        self.call("/intake/propose",dict(body,action="EXCLUDE"),status=400)
        self.call("/intake/propose",dict(body,patientFilter=""),status=409)
        self.call("/intake/propose",dict(body,selected=[skipped["rows"][0]["ref"]]),status=409)
        key = self.call("/intake/propose",body)["id"]
        self.call("/intake/inspect",dict(decisionId=key,patientFilter="eligible"),A,403)
        self.decision(key)
        self.verify(group["batchId"],open=1,patientOnly=2)
        self.assertEqual(self.rows()["total"],2)

    def test_ambiguous_lab_codes_follow_the_same_privacy_check_in_snapshots(self):
        stays = HIS+HIS.splitlines(True)[1].replace("V1","V2")
        rows = [result(i,"11:00:00",i).replace(",V1,P1,",",,P1,").replace(",S1,",","+code+",")
                for i,code in enumerate(("Q123456A","Q1234567A","P1"),1)]
        batch = self.add({"his.csv":stays,"labs.csv":HEAD+"".join(rows)})["batchId"]
        group = self.call("/intake/inspect",dict(batchId=batch,kind="MULTIPLE"))
        self.assertEqual(len(group["rows"]),3)
        self.assertEqual({r.get("code") for r in group["rows"]},{"Q123456A",None})
        args = dict(view="held",stage="intake",stageBatch=batch)
        now = self.call("/dashboard",args)
        snapshot, = now["dataScope"]["versions"]
        for data in (now,self.call("/dashboard",dict(args,stageVersion=snapshot["id"]))):
            table = data["table"]
            self.assertEqual(table["total"],3)
            self.assertNotIn("Q1234567A",str(table))
            self.assertIn("Q123456A",str(table))
            self.assertNotIn("P1",[v for row in table["rows"] for v in row["cells"]])
            self.assertEqual({row["cells"][table["columns"].index("数值")] for row in table["rows"]},{1,2,3})

    def test_project_scope_and_generic_lis(self):
        self.start("获准字段",scope={"fields":{"labs":["personId","localCode"]}})
        self.grant()
        row = result(1,"02:00:00",34).replace(",V1,P1,",",,P1,").replace("01-01 ","01-04 ")
        batch = self.add({"a.csv":HIS,"b.csv":HEAD+row})["batchId"]
        group = dict(batchId=batch,kind="OUTSIDE")
        view = self.call("/intake/inspect",group)
        self.assertTrue(view["canPatientOnly"])
        self.assertNotIn("value",view["rows"][0])
        self.decision(self.propose(group,PATIENT))
        self.verify(batch,patientOnly=1)
        line, = self.rows()["rows"]
        self.assertEqual(line["code"],"S1")
        self.assertTrue({"name","value","unit","date","concept"}.isdisjoint(line))
        for term in ("mg/dL","34.0","source-private","2025","演示指标"):
            self.assertEqual(self.rows(query=term)["total"],0)
        for scope in (dict(fields=dict(labs=["localCode"])),dict(fields=dict(labs=["personId","localCode"]),department="内科")):
            with self.svc.db.session() as c:
                c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(scope),self.tid))
            self.rows(status=403)

    def test_tamper_and_scope_recheck(self):
        group = self.load()
        key = self.propose(group,PATIENT)
        self.decision(key)
        with self.svc.db.session() as c:
            c.execute("UPDATE intake_patient_proofs SET proof='stale' WHERE decision=?",(key,))
        self.assertEqual(self.rows()["total"],0)
        self.verify(group["batchId"],open=1)
        self.assertEqual(self.queue()["history"][0]["status"],"RECHECK")
        self.decision(self.propose(group,"EXCLUDE"))
        self.verify(group["batchId"],excluded=1)

    def test_unapproved_batch_is_blocked_and_only_verified_rows_are_considered(self):
        group = self.load()
        board = self.board()
        self.act("bind",sources=[ref(a) for a in board["assets"] if a["step"]=="ingest"],version=board["version"])
        key = self.propose(group,PATIENT)
        self.assertIn("接入异常"," ".join(self.board()["projects"][0]["errors"]))
        self.decision(key)
        self.assertNotIn("接入异常"," ".join(self.board()["projects"][0]["errors"]))
        self.assertEqual(self.board()["inventory"]["labs"],0)
        self.assertFalse(self.board()["projects"][0]["ready"])

    def archive(self,batch,action="archive"):
        item = next(x for x in self.board()["assets"] if x["id"]==batch)
        self.call("/batches/change",dict(ref(item),action=action))

    def test_previous_link_is_suspended_if_downgraded_to_patient_only(self):
        batch = self.load(HIT)["batchId"]
        key = self.propose(dict(batchId=batch,kind="UNIQUE"))
        self.decision(key)
        self.verify(batch,linked=1)
        extra = self.add({"admissions.csv":ADMIT+STAY.replace(",201,",",202,")})["batchId"]
        multiple = dict(batchId=batch,kind="MULTIPLE")
        self.assertFalse(self.call("/intake/inspect",multiple)["canLink"])
        self.decision(self.propose(multiple,PATIENT))
        self.verify(batch,patientOnly=1)
        self.assertEqual(self.rows()["total"],1)
        self.assertEqual(self.unlinked()["total"],0)
        self.assertFalse(self.queue()["groups"])
        self.assertEqual(self.counts(),(2,1,1,2))
        self.assertEqual(sum(e["lisMetricCount"] for e in self.call("/fusion/execute",{})),0)
        self.archive(extra)
        self.verify(batch,open=1)
        self.assertEqual(self.rows()["total"],0)
        self.decision(self.propose(dict(batchId=batch,kind="UNIQUE")))
        self.assertEqual(self.counts(),(2,1,1,2))
        self.verify(batch,linked=1)
        self.assertEqual(sum(e["lisMetricCount"] for e in self.call("/fusion/execute",{})),1)

    def test_only_changed_row_reopens_and_frozen_snapshot_excludes_patient_records(self):
        linked = HIT.replace("1,101,,400","3,101,201,402")
        group = self.load(OUTSIDE+OUTSIDE.replace("1,101","2,101").replace("07 04","10 04")+linked)
        batch = group["batchId"]
        self.decision(self.propose(group,PATIENT))
        self.assertEqual(self.rows(size=1,page=2)["page"],2)
        self.verify(batch,linked=1,patientOnly=2)
        self.govern()
        self.act("preview-cohort",criteria=dict(domain="labs",code="400"),status=400)
        cohort = self.act("cohort", name="仅原关联",criteria=dict(domain="labs",code="402"))["id"]
        version = self.freeze(cohort)
        self.publish(version,status=403)
        self.publish(version,who=B)
        self.add({"admissions.csv":ADMIT+LATER})
        self.verify(batch,linked=1,open=1,patientOnly=1)
        self.assertEqual(self.queue()["history"][-1]["recheckCount"],1)
        self.assertEqual(self.rows()["total"],1)
        content = self.call("/projects/content",dict(datasetId=version),VIEW)
        self.assertEqual(content["total"],1)
        self.assertEqual(content["rows"][0]["localCode"],"402")

    def test_source_paused_and_patient_merged_both_require_reapproval(self):
        self.add({"admissions.csv":ADMIT+STAY+STAY.replace("101,201","102,203")})
        batch = self.add({"labevents.csv":LABS+OUTSIDE})["batchId"]
        group = dict(batchId=batch,kind="OUTSIDE")
        self.decision(self.propose(group,PATIENT))
        prior, = self.rows()["rows"]
        people = [e["personId"] for e in self.call("/fusion/execute",{})]
        target = next(pid for pid in people if pid!=prior["personId"])
        proposal = dict(action="MERGE",source=prior["personId"],target=target)
        token = self.call("/identity/preview",proposal)["token"]
        change = self.call("/identity/submit",dict(proposal,token=token,reason="核对原件归属"))
        self.call("/identity/review",dict(id=change["id"],decision="APPROVED",comment="合并确认"),A)
        self.assertEqual(self.rows()["total"],0)
        new = self.call("/intake/inspect",group)["rows"][0]
        self.assertEqual((new["previousPersonId"],new["personId"]),(prior["personId"],target))
        self.decision(self.propose(group,PATIENT))
        self.assertEqual(self.rows(personId=target)["total"],1)
        self.assertEqual(self.rows(personId=prior["personId"])["total"],0)
        self.archive(batch)
        self.assertEqual(self.rows()["total"],0)
        self.reject(group)
        self.archive(batch,"restore")
        self.assertEqual(self.rows()["total"],0)
        self.verify(batch,open=1)
        self.decision(self.propose(group,PATIENT))
        self.verify(batch,patientOnly=1)

    def test_precision_and_qualitative_review_do_not_guess_visits(self):
        self.start("定性结果",scope={"fields":{"labs":["personId","valueAsConcept","localCode"]}})
        self.grant()
        group = self.load(HIT.replace("43,43", "NEG,").replace(" 04:00:00",""))
        group["kind"]="PRECISION"
        preview = self.call("/intake/inspect",group)
        self.assertFalse(preview["canLink"])
        self.assertTrue(preview["canPatientOnly"])
        self.decision(self.propose(group,PATIENT))
        row, = self.rows()["rows"]
        self.assertEqual(row["concept"],"NEG")
        self.assertTrue({"date","unit","value","episodeId"}.isdisjoint(row))
        self.verify(group["batchId"],patientOnly=1)

    def test_unresolved_demographics_block_patient_only(self):
        visits = HIS.replace("dept_name","dept_name,sex_name").replace("内科","内科,F")
        visits += visits.splitlines(True)[1].replace('V1','V2').replace(',F',',M')
        row = result(1,"02:00:00",34).replace(",V1,P1,",",,P1,").replace("01-01 ","01-04 ")
        batch = self.add({"his.csv":visits,"lis.csv":HEAD+row})["batchId"]
        self.reject(dict(batchId=batch,kind="OUTSIDE"))

    def test_identity_conflicts_do_not_make_a_unique_stay(self):
        visits = HIS.replace("dept_name","dept_name,sex_name").replace("内科","内科,F")
        visits += visits.splitlines(True)[1].replace("V1","V2").replace(",F",",M").replace("2025-","2026-")
        row = result(1,"02:00:00",34).replace(",V1,P1,",",,P1,")
        batch = self.add({"his.csv":visits,"lis.csv":HEAD+row})["batchId"]
        self.reject(dict(batchId=batch,kind="CONFLICT"))

    def test_foreign_patient_namespace_cannot_match_demo_by_time(self):
        self.add({"admissions.csv":ADMIT+STAY})
        row = result(1,"04:01:00",34).replace(",V1,P1,",",,MIMIC_P_101,").replace("2025-01-01","2160-03-04")
        batch = self.add({"lis.csv":HEAD+row})["batchId"]
        self.reject(dict(batchId=batch,kind="CONFLICT"))

    def test_explicit_identifiers_never_cross_import_domains_in_either_order(self):
        generic = {"lis.csv":HEADER+FIRST.replace("V1,P1","MIMIC_H_201,MIMIC_P_101")}
        mimic = {"labevents.csv":LABS+HIT.replace("101,,","101,201,")}
        pairs = [({"admissions.csv":ADMIT+STAY},generic),
                 ({"his.csv":VISIT.replace("V1,P1","MIMIC_H_201,MIMIC_P_101")},mimic)]
        for i,pair in enumerate(pairs):
            for reverse in (0,1):
                self.start(f"来源隔离{i}{reverse}")
                self.grant()
                self.add(pair[reverse])
                self.add(pair[1-reverse])
                self.assertEqual(self.counts(),(1,0,1,2))
                group, = self.queue()["groups"]
                self.assertEqual(group["kind"],"CONFLICT")
                self.assertFalse(self.call("/intake/inspect",group)["canLink"])

    def test_first_overlap_lists_both_stays_and_minute_never_guesses_seconds(self):
        visit = VISIT.replace("2025-01-02 00:00:00","2025-01-01 09:00:00")
        second = visit.splitlines(True)[1].replace("V1","V2").replace("09:00:00","12:00:00")
        row = FIRST.replace("V1,P1",",P1")
        for i,(start,stamp,expected) in enumerate([("09:00:00","09:00:00","MULTIPLE"),("09:00:01","09:00","PRECISION")]):
            self.start(f"边界{i}",scope={"fields":intake.LINK_FIELDS})
            self.grant()
            self.add({"his.csv":visit+second.replace("08:00:00",start),"lis.csv":HEADER+row.replace("09:00:00",stamp)})
            group, = self.queue()["groups"]
            self.assertEqual(group["kind"],expected)
            page = self.call("/intake/inspect",group)
            self.assertFalse(page["canLink"])
            if i==0:
                item, = page["rows"]
                self.assertEqual(item["candidateCount"],2)
                self.assertEqual(set(item["candidates"]),{e["episodeId"] for e in self.call("/fusion/execute",{})})

    def test_clock_formats_preserve_the_same_instant(self):
        values = ["2025/01/01","2025.01.01","2025-1-1","2025-01-01"]
        rows = "".join(FIRST.replace("V1,P1",",P1").replace("2025-01-01",d).replace("SAMPLE-A",f"X{i}")
                       for i,d in enumerate(values))
        self.add({"his.csv":VISIT,"lis.csv":HEADER+rows})
        group, = self.queue()["groups"]
        self.assertEqual((group["kind"],group["count"]),("UNIQUE",4))

    def test_archiving_lab_source_blocks_submission_and_approval_and_reopens_link(self):
        self.add({"admissions.csv":ADMIT+STAY})
        batch = self.add({"labevents.csv":LABS+HIT})["batchId"]
        group, = self.queue()["groups"]
        key = self.propose(group)
        self.archive(batch)
        self.assertTrue(self.call("/intake/inspect",dict(decisionId=key),A)["stale"])
        self.decision(key,409)
        self.decision(key,decision="RETURN")
        paused, = self.queue()["groups"]
        page = self.call("/intake/inspect",paused)
        self.assertFalse(page["canLink"] or page["canPatientOnly"])
        self.call("/intake/propose",dict(paused,proof=page["proof"],action="LINK",reason="已暂停来源"),status=400)
        self.archive(batch,"restore")
        self.decision(self.propose(group))
        self.archive(batch)
        self.assertEqual(self.queue()["history"][0]["status"],"RECHECK")
        self.archive(batch,"restore")
        self.assertEqual(self.call("/fusion/execute",{})[0]["lisMetricCount"],0)
        self.decision(self.propose(group))
        self.assertEqual(self.call("/fusion/execute",{})[0]["lisMetricCount"],1)

    def test_source_receipt_follows_reassessment_without_double_counting(self):
        batch = self.load(HIT)["batchId"]
        self.decision(self.propose(dict(batchId=batch,kind="UNIQUE")))
        self.add({"admissions.csv":ADMIT+STAY.replace(",201,",",202,")})
        self.decision(self.propose(dict(batchId=batch,kind="MULTIPLE"),PATIENT))
        result = self.call("/intake/manifest",dict(action="preview",kind="MIMIC_LIS",
            manifest="record_key\n1\n",through="2160-03-04",sources=[batch]))
        self.assertEqual([result["counts"][k] for k in ("received","found","patient")],[1,1,1])

    def test_proposal_and_review_bind_latest_patient_evidence(self):
        group = self.load()
        preview = self.call("/intake/inspect",group)
        key = self.propose(group,PATIENT)
        self.add({"admissions.csv":ADMIT+LATER})
        self.assertTrue(self.call("/intake/inspect",dict(decisionId=key),A)["stale"])
        self.decision(key,409)
        self.decision(key,decision="RETURN")
        self.call("/intake/propose",dict(group,proof=preview["proof"],action=PATIENT,reason="已过期依据"),status=409)
        self.verify(group["batchId"],open=1)

    def test_cached_listing_checks_scope_again_and_counts_only_active_approved_rows(self):
        from app import patient_labs
        from app.governance import Actor, Controls
        group = self.load()
        self.decision(self.propose(group,PATIENT))
        first, = self.rows()["rows"]
        actor = Actor(*self.owner,"核对员")
        with patch.object(patient_labs,"current",side_effect=AssertionError("重复读取")):
            self.assertEqual(self.rows(query="400")["rows"],[first])
            with self.svc.db.request_transaction(actor,browse=True) as conn:
                control = Controls(self.svc.db,conn,self.tid,actor)
                self.assertEqual(patient_labs.counts(control),{first["personId"]:1})
                self.assertEqual(patient_labs.counts(control,group["batchId"]),{first["personId"]:1})
                self.assertEqual(patient_labs.counts(control,"unknown"),{})
        restricted = dict(fields=dict(labs=["personId","localCode"]))
        with self.svc.db.session() as c:
            c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(restricted),self.tid))
        reduced, = self.rows()["rows"]
        self.assertNotIn("value",reduced)
        self.assertEqual(self.rows(query="43.0")["total"],0)
        with self.svc.db.session() as c:
            c.execute("UPDATE project_spaces SET status='RETURNED' WHERE tenant_id=?",(self.tid,))
        self.rows(status=403)
        with self.svc.db.request_transaction(actor,browse=True) as c:
            self.assertEqual(patient_labs.counts(Controls(self.svc.db,c,self.tid,actor)),{})

    def test_applicant_removed_or_reassigned_cannot_be_approved_but_can_be_returned(self):
        batch = self.load(OUTSIDE+HIT.replace("1,101","2,101"))["batchId"]
        for action,kind,duty in [(PATIENT,"OUTSIDE",None),("LINK","UNIQUE","RESEARCH"),("EXCLUDE","OUTSIDE","RESEARCH")]:
            with self.subTest(action=action):
                self.member(OTHER,"GOVERN")
                group = dict(batchId=batch,kind=kind)
                preview = self.call("/intake/inspect",group,OTHER)
                request = dict(group,proof=preview["proof"],action=action,reason="按当前来源核验申请")
                key = self.call("/intake/propose",request,OTHER)["id"]
                before = self.call("/intake/inspect",dict(decisionId=key),A)
                self.assertFalse(before["stale"])
                self.member(OTHER,"REMOVE")
                if duty:
                    self.member(OTHER,duty)
                self.call("/intake/review",dict(decisionId=key,proof=before["proof"],decision="APPROVE",
                                                comment="旧凭据不得生效"),A,409)
                self.assertTrue(self.call("/intake/inspect",dict(decisionId=key),A)["stale"])
                self.decision(key,409)
                self.verify(batch,review=1,open=1)
                self.assertEqual(self.rows()["total"],0)
                self.assertEqual(self.counts(),(1,0,2,1))
                self.assertEqual(self.decision(key,decision="RETURN")["status"],"RETURNED")
                self.verify(batch,open=2)
                if duty:
                    self.member(OTHER,"REMOVE")
        self.decision(self.propose(dict(batchId=batch,kind="OUTSIDE"),PATIENT))
        self.verify(batch,patientOnly=1,open=1)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_review_receipt_binds_applicant_and_requested_action(self):
        batch = self.load(HIT)["batchId"]
        self.member(OTHER,"GOVERN")
        key = self.propose(dict(batchId=batch,kind="UNIQUE"))
        for column,value in (("author",OTHER[0]),("action","EXCLUDE")):
            before = self.call("/intake/inspect",dict(decisionId=key),A)
            with self.svc.db.session() as c:
                c.execute(f"UPDATE intake_decisions SET {column}=? WHERE tenant_id=? AND id=?",(value,self.tid,key))
            self.call("/intake/review",dict(decisionId=key,proof=before["proof"],decision="APPROVE",
                                            comment="不得批准变更的申请"),A,409)
        self.decision(key,decision="RETURN")
        self.verify(batch,open=1)

    def test_inspect_scopes_explicit_missing_visit_unique_target_and_summary_fields(self):
        rows = HIT+OUTSIDE.replace("1,101,,","2,101,987,")
        for title,fields,granted in [
            ("仅影像",{"images":["personId","episodeId"]},set()),
            ("仅检验编码",{"labs":["localCode"]},{"code"}),
            ("仅结果",{"labs":["valueAsNumber"]},{"value"}),
            ("仅值和单位",{"labs":["valueAsNumber","unitStd"]},{"value","unit"}),
        ]:
            with self.subTest(scope=title):
                self.start(title,scope={"fields":fields})
                self.grant()
                batch = self.load(rows)["batchId"]
                for kind in ("UNIQUE","MISSING"):
                    item = dict(batchId=batch,kind=kind)
                    page = self.call("/intake/inspect",item)
                    self.assertFalse(page["canLink"])
                    self.assertFalse(page["canPatientOnly"])
                    self.assertEqual(set(page["rows"][0])-{"ref","line","table"},granted)
                header = "to_patient_id,visit_start_datetime,visit_concept_name,gender_concept_name,4000-1_X,4000-1_X.1\n"
                sample = "SAMPLE,01/01/2025,Inpatient Visit,Female,9,9\n"
                ny = self.add({"clinical.csv":header+sample,"x.dcm":intake.image()},profile="ny")
                for kind in ("SUMMARY","DUPLICATE"):
                    page = self.call("/intake/inspect",dict(batchId=ny["batchId"],kind=kind))
                    row, = page["rows"]
                    self.assertEqual(set(row)-{"ref","line","table"},granted-{"unit"})

    def test_inspect_narrowed_scope_masks_prior_patient_visit_and_overlapping_candidates(self):
        batch = self.load(HIT)["batchId"]
        key = self.propose(dict(batchId=batch,kind="UNIQUE"))
        self.decision(key)
        self.add({"admissions.csv":ADMIT+STAY.replace(",201,",",202,")})
        group = dict(batchId=batch,kind="MULTIPLE")
        visible = self.call("/intake/inspect",group)["rows"][0]
        self.assertIn("previousEpisodeId",visible)
        self.assertEqual(len(visible["candidates"]),2)
        self.decision(self.propose(group,PATIENT))
        self.add({"admissions.csv":ADMIT+STAY.replace(",201,",",203,")})
        with self.svc.db.session() as c:
            c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                      (json.dumps(dict(fields=dict(labs=["localCode"]))),self.tid))
        for request in [group,dict(decisionId=key)]:
            page = self.call("/intake/inspect",request,A)
            self.assertFalse(page["canPatientOnly"])
            row, = page["rows"]
            self.assertEqual(row["code"],"400")
            for key in ("value","unit","date","previousPersonId","previousEpisodeId","candidates","candidateCount",
                        "personId","episodeId","minutesFromAdmission"):
                self.assertNotIn(key,row)

    def test_patient_only_with_only_person_and_qualitative_grant(self):
        self.start("仅患者和定性",scope={"fields":{"labs":["personId","valueAsConcept"]}})
        self.grant()
        group = self.load(OUTSIDE.replace("43,43","NEG,"))
        page = self.call("/intake/inspect",group)
        self.assertTrue(page["canPatientOnly"])
        self.assertEqual(page["rows"][0]["concept"],"NEG")
        self.decision(self.propose(group,PATIENT))
        row, = self.rows()["rows"]
        self.assertEqual(row["concept"],"NEG")
        self.assertTrue({"name","code","unit","value","date","episodeId"}.isdisjoint(row))

    def test_review_rechecks_scope_and_binds_inspected_fields(self):
        batch = self.load(HIT+OUTSIDE.replace("1,101","2,101"))["batchId"]
        link = self.propose(dict(batchId=batch,kind="UNIQUE"))
        patient = self.propose(dict(batchId=batch,kind="OUTSIDE"),PATIENT)
        before = self.call("/intake/inspect",dict(decisionId=link),A)
        def narrow(*fields):
            with self.svc.db.session() as c:
                c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                          (json.dumps(dict(fields=dict(labs=fields))),self.tid))
        narrow("personId","episodeId","localCode")
        current = self.call("/intake/inspect",dict(decisionId=link),A)
        self.assertTrue(current["canLink"])
        self.assertNotIn("minutesFromAdmission",current["rows"][0])
        self.call("/intake/review",dict(decisionId=link,proof=before["proof"],decision="APPROVE",
                                        comment="需先核对最新明细"),A,409)
        narrow("localCode")
        for key in (link, patient):
            page = self.call("/intake/inspect",dict(decisionId=key),A)
            self.assertTrue(page["stale"])
            self.assertFalse(page["canLink"] or page["canPatientOnly"])
            self.decision(key,409)
            self.assertEqual(self.decision(key,decision="RETURN")["status"],"RETURNED")
        self.verify(batch,open=2)
        self.assertEqual(self.counts(),(1,0,2,1))
