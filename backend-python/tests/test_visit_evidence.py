"""通用检验的就诊归属，仅使用新建项目和合成原表。"""
import secrets

import test_intake_review as intake
from test_project_spaces import ref
from test_s2_course import EmptyCourseCase, fresh


class VisitEvidence(EmptyCourseCase):
    add = intake.Intake.add
    counts = intake.Intake.counts
    propose = intake.Intake.propose
    decision = intake.Intake.decision

    def setUp(self):
        super().setUp()
        self.start(scope={"fields": intake.LINK_FIELDS})
        self.grant()
        self.v, self.p = ("T" + secrets.token_hex(5) for _ in range(2))
        self.his = ("syxh,id_card,visit_type,admit_date,discharge_date\n"
                    f"{self.v},{self.p},住院,2041-06-02 08:00:00,2041-06-03 12:00:00\n")
        self.lis = ("syxh,pat_id_card,exam_date,local_code,val,unit\n"
                    f"{self.v},,2041-06-02 09:00:00,K,0,mmol/L\n")

    def test_legacy_feed_without_discharge_does_not_invent_an_end(self):
        self.apply(f"1,HIS,UPSERT,{self.v},{self.v},{self.p},2041-06-02,心内科,R,合成登记,,")
        with self.svc.db.session() as db:
            row = db.execute("SELECT admit_date,discharge_date FROM raw_visits WHERE tenant_id=?", (self.tid,)).fetchone()
        self.assertEqual(tuple(row),("2041-06-02",""))

    def test_unlabelled_same_package_only_and_rejected_rows_never_link(self):
        first = self.add({"lis.csv":self.lis,"his.csv":self.his})
        self.assertEqual(first["counts"]["labs"],1)
        batch = self.call("/ingestion/upload",intake.request({"second.csv":self.lis.replace(",0,",",4,")}))
        self.assertEqual(batch["ingestedCounts"]["labs"],0)
        self.assertEqual(self.counts(),(1,1,1,2))
        group, = self.call("/intake/issues")["groups"]
        detail = self.call("/intake/inspect",group)
        self.assertFalse(detail["canLink"])
        self.assertEqual(set(detail["rows"][0]),{"ref","line","table"})
        for action in ("LINK","PATIENT_ONLY"):
            self.call("/intake/propose",dict(group, action=action, proof=detail["proof"],reason="归属依据不足"),status=400)

    def test_named_visit_requires_matching_organization_system_and_time(self):
        self.add({"his.csv":"来源机构,来源系统,"+self.his.replace("\n"+self.v,"\nA,S1,"+self.v)})
        head,row = self.lis.splitlines()
        bad = row.replace("09:00","07:59")
        empty = row.replace(",K,",",K4,")
        sample = "source_record_id,source_org,source_system,"+head+"\n"+"\n".join(
            [f"L1,A,S1,{row}", f"L2,B,S1,{row}", f"L3,A,S2,{row}", f"L4,A,,{empty}", f"L5,A,S1,{bad}"])
        batch = self.add({"lis.csv":sample})
        self.assertEqual(batch["counts"]["labs"],1)
        self.assertEqual(self.counts(),(1,1,4,2))
        with self.svc.db.session() as db:
            key, = db.execute("SELECT syxh,pat_id_card,val FROM raw_labs WHERE tenant_id=?", (self.tid,)).fetchall()
            self.assertEqual(tuple(key),(self.v,self.p,0))

    def test_skipped_identifiers_cannot_turn_conflicts_into_empty_keys(self):
        text = self.lis + self.lis.splitlines()[1].replace(self.v+",,", self.v+",Other,") + "\n"
        response = self.call("/ingestion/upload", dict(intake.request({"his.csv": self.his, "lis.csv": text}),
                                                        customMapping={"pat_id_card": ""}))
        self.assertEqual(response["held"], 1)
        self.assertEqual(self.counts(), (1,1,1,1))
        row, = self.call("/intake/inspect", dict(batchId=response["batchId"], kind="CONFLICT"))["rows"]
        self.assertEqual(set(row), {"ref","line","table"})
        self.assertEqual(row["line"], 3)

    def test_zero_filled_keys_do_not_prove_a_missing_patient(self):
        his = self.his.replace(self.p, "00000") + self.his.splitlines()[1].replace(self.v, "0") + "\n"
        lis = self.lis + self.lis.splitlines()[1].replace(self.v, "0") + "\n"
        self.add({"his.csv": his, "lis.csv": lis})
        self.assertEqual(self.counts(), (2,0,2,1))

    def test_placeholder_source_is_not_evidence_and_late_wrong_system_is_hidden(self):
        his = "source_system," + self.his.replace("\n"+self.v, "\n0,"+self.v)
        lis = "source_system," + self.lis.replace("\n"+self.v, "\n0,"+self.v)
        self.add({"his.csv": his, "lis.csv": lis})
        self.assertEqual(self.counts(), (1,0,1,1))
        new = self.v + "B"
        late = lis.replace("0,"+self.v+",,", "LAB,"+new+","+self.p+",")
        batch = self.add({"lis.csv": late})
        self.add({"his.csv": his.replace("0,"+self.v, "HOSP,"+new)})
        group = dict(batchId=batch["batchId"], kind="CONFLICT")
        result = self.call("/intake/inspect", group)
        self.assertEqual(set(result["rows"][0]), {"ref","line","table"})
        self.assertFalse(result["canLink"] or result["canPatientOnly"])
        self.assertEqual(self.counts(), (2,0,2,3))

    def test_legacy_upload_cannot_borrow_unlabelled_visit_from_another_batch(self):
        self.tid = self.svc.create_workspace(dict(name=fresh(), withSampleCases=False))["tenantId"]
        self.call("/ingestion/upload", intake.request({"his.csv": self.his}))
        self.call("/ingestion/upload", intake.request({"lis.csv": self.lis}), status=400)
        self.assertEqual(self.counts(), (1,0,0,1))
        explicit = self.lis.replace(self.v+",,", self.v+","+self.p+",")
        self.call("/ingestion/upload", intake.request({"lis.csv": explicit}))
        self.assertEqual(self.counts(), (1,1,0,2))

    def test_archived_visit_not_reused_even_for_matching_source(self):
        his = "source_system," + self.his.replace("\n"+self.v,"\nS1,"+self.v)
        lis = "source_system," + self.lis.replace("\n"+self.v,"\nS1,"+self.v)
        batch = self.add({"his.csv":his})
        item = next(x for x in self.board()["assets"] if x["id"]==batch["batchId"])
        self.call("/batches/change",dict(ref(item),action="archive"))
        self.add({"lis.csv":lis})
        self.assertEqual(self.counts(),(1,0,1,2))

    def test_unique_window_requires_independent_approval_and_rechecks_source(self):
        his = "source_system," + self.his.replace("\n"+self.v,"\nS1,"+self.v)
        head,row = self.lis.replace(self.v+",,",","+self.p+",").splitlines()
        batch = self.add({"his.csv":his,"lis.csv":f"source_record_id,source_system,{head}\nK1,S1,{row}\nK2,S2,{row}\n"})
        self.assertEqual(self.counts(),(1,0,2,1))
        group = dict(batchId=batch["batchId"],kind="UNIQUE")
        self.assertEqual(self.call("/intake/inspect",group)["total"],1)
        key = self.propose(group)
        self.call("/intake/review",dict(decisionId=key, decision="APPROVE",comment="不可自审"),status=403)
        self.assertEqual(self.counts(),(1,0,2,1))
        self.assertEqual(self.decision(key)["status"],"LINKED")
        self.assertEqual(self.counts(),(1,1,2,1))
