"""新建空项目，用随机通用原表核验来源、原件、更正及就诊候选。"""
import io
import json
import secrets
from unittest.mock import patch

import openpyxl

from app.batch_index import fingerprint
from app.ingestion_service import LIS_FIELD_MAP
import test_intake_review as intake
from test_intake_review import LINK_FIELDS, PATH, request
from test_project_spaces import A, ref
from test_s2_course import EmptyCourseCase, fresh


def csv(row):
    return ",".join(row) + "\n" + ",".join(row.values()) + "\n"


class SourceReview(EmptyCourseCase):
    add = intake.Intake.add
    counts = intake.Intake.counts
    propose = intake.Intake.propose
    decision = intake.Intake.decision

    def setUp(self):
        super().setUp()
        self.start(fresh(), scope={"fields": LINK_FIELDS})
        self.grant()
        self.org, self.other, self.system, self.visit, self.patient = (fresh() for _ in range(5))
        self.day = f"{2030 + secrets.randbelow(50)}-01-{secrets.randbelow(24)+1:02}"
        self.his = dict(source_org=self.org, source_system=self.system, syxh=self.visit,
                        id_card=self.patient, visit_type="住院", admit_date=self.day+" 08:00:00",
                        discharge_date=self.day+" 18:00:00")
        self.lab = dict(source_org=self.org, source_system=self.system, source_record_id=fresh(),
                        syxh=self.visit, pat_id_card=self.patient, exam_date=self.day+" 09:00:00",
                        local_code="X"+str(1+secrets.randbelow(999)), local_name="合成指标",
                        val="0", unit="mg/dL", specimen_type="血清", method="合成法", extra=fresh())

    def original(self, batch):
        path = "/batches/evidence"
        proof = self.call(path, dict(id=batch), A)["proof"]
        row, = self.call(path, dict(id=batch, view="rows", domain="LIS", proof=proof), A)["rows"]
        return self.call(path, dict(id=batch, view="origin", row=row["id"], proof=proof), A)

    def check_values(self, batch, current):
        result = self.original(batch)
        self.assertEqual(result["status"], "verified", result)
        value, = [v for v in result["fields"] if v["label"] == "数值结果"]
        self.assertEqual((value["source"], value["current"]), ("0", current))
        for key in (self.patient, self.visit, self.org, self.system, self.lab["extra"]):
            self.assertNotIn(key, json.dumps(result))

    def correct(self, lab):
        body = request({"lis.csv":csv(lab)})
        self.call(PATH, body, status=409)
        preview = self.call(PATH, dict(body, mode="correctionPreview"))
        ident, = self.call(PATH, dict(body, mode="correctionPropose", proof=preview["proof"]))["ids"]
        page = self.call("/intake/inspect", dict(decisionId=ident), A)
        self.assertTrue(page["ready"])
        approval = dict(decisionId=ident, decision="APPLIED", proof=page["proof"],
                        comment=page["opinions"]["APPLIED"][0], confirmed=True)
        self.call("/intake/review", approval, status=403)
        self.assertEqual(self.call("/intake/review", approval, A)["status"], "APPLIED")
        return preview["changes"]

    def test_origin_uses_replay_digest_including_source_org(self):
        batch = self.add({"his.csv":csv(self.his), "lis.csv":csv(self.lab)})["batchId"]
        self.check_values(batch, "0")

    def test_corrections_replay_current_and_history(self):
        batch = self.add({"his.csv":csv(self.his), "lis.csv":csv(self.lab)})["batchId"]
        for revision, (old, new) in enumerate([("0","2"), ("2","5")], 1):
            changes = self.correct(dict(self.lab, val=new))
            self.assertEqual(changes, [dict(before=old, after=new, revision=revision)])
            self.check_values(batch, new)
        for val in ("0","2","5"):
            report = self.add({"repeat.csv":csv(dict(self.lab, val=val))})
            self.assertIsNone(report["batchId"])
            self.assertEqual(report["labReplay"]["duplicates"], 1)
            self.assertEqual(report["labReplay"].get("historical", 0), int(val != "5"))
        self.assertEqual(self.counts(), (1,1,0,1))
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT val_text FROM raw_labs").fetchone()[0], "0")

    def test_alias_and_legacy_unmapped_org_have_same_digest(self):
        self.his.pop("source_org")
        self.lab["来源机构"] = self.lab.pop("source_org")
        # 按旧版列映射接收本次原件，退出后按现行映射核验及重传。
        legacy = {k:v for k,v in LIS_FIELD_MAP.items() if k != "source_org"}
        with patch.dict(LIS_FIELD_MAP, legacy, clear=True):
            batch = self.add({"his.csv":csv(self.his), "lis.csv":csv(self.lab)})["batchId"]
        with self.svc.db.session() as db:
            digest, = db.execute("SELECT digest FROM intake_lab_rows").fetchone()
            manifest, = db.execute("SELECT manifest_json FROM import_batches").fetchone()
        sheet, = [m for m in json.loads(manifest) if m["modality"] == "LIS"]
        self.assertNotIn("source_org", sheet["fieldMapping"])
        fields = dict(self.lab)
        fields.pop("source_record_id")
        fields.pop("source_system")
        extra = {k:fields.pop(k) for k in ("来源机构","extra")}
        self.assertEqual(digest, fingerprint([self.tid,fields,extra]))
        self.check_values(batch, "0")
        self.assertEqual(self.add({"lis.csv":csv(self.lab)})["labReplay"]["duplicates"], 1)
        self.correct(dict(self.lab, val="1"))
        self.check_values(batch, "1")

    def test_without_org_or_system(self):
        for key in ("source_org", "source_system"):
            self.his.pop(key)
            self.lab.pop(key)
        batch = self.add({"his.csv":csv(self.his), "lis.csv":csv(self.lab)})["batchId"]
        self.check_values(batch, "0")
        self.correct(dict(self.lab, val="3"))
        self.check_values(batch, "3")

    def test_no_source_columns_remains_unkeyed(self):
        for key in ("source_org", "source_system"):
            self.his.pop(key)
            self.lab.pop(key)
        self.lab.pop("source_record_id")
        result = self.add({"his.csv":csv(self.his), "lis.csv":csv(self.lab)})
        self.assertEqual(result["labReplay"]["unkeyed"], 1)
        self.check_values(result["batchId"], "0")
        body = request({"retry.csv":csv(self.lab)})
        pre = self.call(PATH, body)
        self.assertEqual((pre["labReplay"]["suspected"], pre["labReplay"]["duplicates"]), (1,0))
        self.call(PATH, dict(body, mode="commit", proof=pre["proof"]), status=409)
        self.assertEqual(self.counts(), (1,1,0,1))

    def test_workbook_and_csv_share_origin_and_physical_line(self):
        book = openpyxl.Workbook()
        self.lab["source_organization"] = self.lab.pop("source_org")
        book.active.append(list(self.lab))
        book.active.append([])
        book.active.append(list(self.lab.values()))
        buf = io.BytesIO()
        book.save(buf)
        batch = self.add({"his.csv":csv(self.his), "lis.xlsx":buf.getvalue()})["batchId"]
        self.assertIn("第 3 行", self.original(batch)["locator"])
        self.assertEqual(self.add({"lis.csv":csv(self.lab)})["labReplay"]["duplicates"], 1)
        self.correct(dict(self.lab, val="4"))
        self.check_values(batch, "4")

    def test_changed_organization_or_other_content_cannot_be_applied(self):
        self.lab["来源机构"] = self.lab.pop("source_org")
        batch = self.add({"his.csv":csv(self.his), "lis.csv":csv(self.lab)})["batchId"]
        self.check_values(batch, "0")
        for key in ("来源机构", "extra", "method"):
            changed = {**self.lab, key:fresh()}
            self.call(PATH, request({"lis.csv":csv(changed)}), status=409)
            body = request({"lis.csv":csv(dict(changed, val="3"))})
            pre = self.call(PATH, dict(body, mode="correctionPreview"))
            self.assertEqual(pre["changes"], [None])
            ident, = self.call(PATH, dict(body, mode="correctionPropose", proof=pre["proof"]))["ids"]
            page = self.call("/intake/inspect", dict(decisionId=ident), A)
            self.assertFalse(page["ready"])
            self.assertNotIn("APPLIED", page["opinions"])
            self.call("/intake/review", dict(decisionId=ident, decision="APPLIED", confirmed=True,
                      comment="已核对来源和结果，同意更正", proof=page["proof"]), A, 409)
        self.check_values(batch, "0")

    def window(self):
        result = self.add({"lis.csv":csv(dict(self.lab, syxh=""))})
        self.assertEqual((result["held"],self.counts()[1]), (1,0))
        return result["batchId"]

    def stay(self, **kwargs):
        return self.add({"his.csv":csv({**self.his,"syxh":fresh(),**kwargs})})["batchId"]

    def group(self, kind):
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual(group["kind"],kind)
        detail = self.call("/intake/inspect",group)
        self.assertEqual(detail["canLink"], kind == "UNIQUE")
        if kind == "CONFLICT":
            self.assertFalse(detail["canPatientOnly"])
        if kind != "UNIQUE":
            self.call("/intake/propose",dict(group, action="LINK", reason="核对就诊来源", proof=detail["proof"]),status=400)
        return group

    def test_january_review_unaffected_by_october_then_late_overlap(self):
        self.stay(syxh=self.visit)
        october = self.day.replace("-01-", "-10-")
        self.stay(source_org=self.other, admit_date=october+" 08:00:00", discharge_date=october+" 18:00:00")
        self.window()
        ident = self.propose(self.group("UNIQUE"))
        self.assertEqual(self.counts()[1], 0)
        self.call("/intake/review", dict(decisionId=ident, decision="APPROVE", comment="本人复核"), status=403)
        self.assertEqual(self.decision(ident)["status"], "LINKED")
        with self.svc.db.session() as db:
            self.assertEqual(tuple(db.execute("SELECT syxh,pat_id_card FROM raw_labs").fetchone()),
                             (self.visit,self.patient))
        self.stay(source_org=self.other, admit_date=self.day+" 09:00:01")
        self.assertEqual(self.call("/intake/issues")["history"][0]["status"], "LINKED")
        self.stay(source_org=self.other, admit_date=self.lab["exam_date"])
        self.group("CONFLICT")
        self.assertEqual(self.call("/intake/issues")["history"][0]["status"], "RECHECK")
        self.assertEqual(self.counts()[1], 1)

    def test_multiple_pending_and_incomplete_candidates(self):
        self.window()
        self.stay()
        ident = self.propose(self.group("UNIQUE"))
        self.stay(discharge_date=self.lab["exam_date"])
        self.decision(ident, status=409)
        self.decision(ident, decision="RETURN")
        self.group("MULTIPLE")
        self.stay(discharge_date="")
        self.group("PRECISION")
        self.stay(source_org=self.other, admit_date=self.day, discharge_date=self.day)
        self.group("CONFLICT")

    def test_archived_candidate_never_proves_a_link(self):
        batch = self.stay()
        self.window()
        self.group("UNIQUE")
        item = next(i for i in self.board()["assets"] if i["id"] == batch)
        self.call("/batches/change",dict(ref(item),action="archive"))
        self.group("MISSING")

    def test_imprecise_sample_does_not_bypass_conflicting_source(self):
        self.lab["exam_date"] = self.day
        self.stay()
        self.window()
        self.group("PRECISION")
        self.stay(source_org=self.other)
        self.group("CONFLICT")

    def test_archived_lab_blocks_pending_approval(self):
        self.stay()
        batch = self.window()
        ident = self.propose(self.group("UNIQUE"))
        item = next(i for i in self.board()["assets"] if i["id"] == batch)
        self.call("/batches/change",dict(ref(item),action="archive"))
        self.assertTrue(self.call("/intake/inspect",dict(decisionId=ident),A)["paused"])
        self.decision(ident, status=409)
        self.assertEqual(self.counts()[1], 0)

    def test_unrelated_source_alone_does_not_prove_patient(self):
        self.stay(source_org=self.other, admit_date=self.day+" 09:00:01")
        self.window()
        self.group("CONFLICT")

    def test_changed_digest_is_not_trusted(self):
        batch = self.add({"his.csv":csv(self.his), "lis.csv":csv(self.lab)})["batchId"]
        with self.svc.db.session() as db:
            db.execute("UPDATE intake_lab_rows SET digest=? WHERE tenant_id=?", (fingerprint(fresh()), self.tid))
        self.assertEqual(self.original(batch)["status"], "unavailable")
        body = request({"lis.csv":csv(dict(self.lab, val="8"))})
        self.call(PATH, dict(body, mode="correctionPreview"), status=409)
