"""同号异值整批拒收。显式申请后只保存去标识的差异，人工复核不替换原记录。"""
import gzip
import io
import json

import openpyxl

import test_intake_review as intake
from test_intake_review import PATH, request
from test_lab_replay import VISIT, HEADER, FIRST, SECOND, THIRD
from test_project_spaces import A, B, VIEW, PICK, ProjectCase


class Corrections(ProjectCase):
    add = intake.Intake.add
    counts = intake.Intake.counts

    def setUp(self):
        super().setUp()
        self.start()
        self.grant()
        self.add({"his.csv": VISIT})
        self.old = self.add({"private.csv.gz": gzip.compress((HEADER + "\n" + FIRST + SECOND).encode())})["batchId"]
        self.body = request({"private-new.csv": HEADER + THIRD + FIRST.replace("96","97")})
        self.preview = dict(self.body, mode="correctionPreview")

    def submit(self):
        preview = self.call(PATH, self.preview)
        submit = dict(self.body, mode="correctionPropose", proof=preview["proof"])
        ident, = self.call(PATH, submit)["ids"]
        self.call(PATH, submit, status=409)
        return ident

    def test_explicit_submission_preserves_original_published_data_and_receipts(self):
        self.govern()
        cohort = self.act("cohort", name="合成", criteria=dict(domain="labs"))["id"]
        ds = self.freeze(cohort, selection=dict(PICK, fields=["localCode","valueAsNumber","unitStd"]))
        self.publish(ds, who=B)
        baseline = self.call("/projects/content", dict(datasetId=ds), VIEW)
        version = self.board()["version"]
        folder = self.svc.db.uploads_root/self.tid
        before = set(folder.rglob("*"))
        self.call(PATH, self.body, status=409)
        self.assertEqual(self.call("/intake/issues")["corrections"], [])
        preview = self.call(PATH, self.preview)
        self.assertEqual(preview["rows"], [dict(batchId=self.old, oldTable=1, oldLine=3, table=1, line=3, fields=["检验结果"])])
        self.assertEqual(self.call("/intake/issues")["corrections"], [])
        ident = self.submit()
        self.assertEqual(self.call(PATH, self.preview)["existing"], [ident])
        duplicate = request({"reordered.csv": HEADER + FIRST.replace("96","97") + SECOND})
        self.assertEqual(self.call(PATH, dict(duplicate, mode="correctionPreview"))["existing"], [ident])
        data = self.call("/intake/issues", actor=B)
        self.assertFalse(data["groups"] or data["history"])
        self.assertEqual(data["corrections"][0]["status"], "PENDING")
        page = self.call("/intake/inspect", dict(decisionId=ident), B)
        review = dict(decisionId=ident, proof=page["proof"], decision="SOURCE_RETURNED",
                      comment=page["opinions"]["SOURCE_RETURNED"][1])
        self.call("/intake/review", review, B)
        self.call("/intake/review", review, B,409)
        history, = self.call("/intake/issues")["corrections"]
        self.assertEqual((history["status"],history["comment"]),("SOURCE_RETURNED",review["comment"]))
        self.assertEqual(set(folder.rglob("*")), before)
        self.assertEqual(self.counts(), (1,2,0,2))
        self.assertEqual(self.board()["version"], version)
        self.assertEqual(self.call("/projects/content", dict(datasetId=ds), VIEW), baseline)
        with self.svc.db.session() as c:
            for table in ("intake_lab_rows", "intake_receipts"):
                self.assertEqual(c.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=?", (self.tid,)).fetchone()[0], 2)

    def test_review_scope_proof_tampering_and_fixed_opinions(self):
        self.call(PATH, self.preview, B,403)
        self.call(PATH, self.preview, VIEW,403)
        trial = self.call(PATH, self.preview)
        swapped = request({"private-new.csv": HEADER + FIRST.replace("96","900")})
        self.call(PATH, dict(swapped, mode="correctionPropose", proof=trial["proof"]), status=409)
        ident = self.submit()
        q = dict(decisionId=ident)
        self.call("/intake/inspect", q, VIEW,403)
        self.assertFalse(self.call("/intake/inspect", q)["opinions"])
        page = self.call("/intake/inspect", q, A)
        action = dict(q, proof=page["proof"], decision="REJECTED", comment=page["opinions"]["REJECTED"][0])
        self.call("/intake/review", action, status=403)
        self.call("/intake/review", action, B,409)
        self.call("/intake/review", dict(action, decision="APPROVE"), A,400)
        self.call("/intake/review", dict(action, comment="自由意见"), A,400)
        self.call("/intake/propose", action, status=403)
        self.assertEqual(self.call("/intake/review", action, A)["status"], "REJECTED")
        self.start("乙")
        self.grant()
        self.call("/intake/inspect", q, A,404)
        self.call("/intake/review", action, A,404)
        self.assertFalse(self.call("/intake/issues")["corrections"])

    def test_grouped_by_prior_batch_hidden_identity_and_no_unprotected_input(self):
        book = openpyxl.Workbook()
        book.active.append(HEADER.strip().split(","))
        book.active.append([])
        book.active.append(THIRD.strip().split(","))
        stream = io.BytesIO()
        book.save(stream)
        other = self.add({"readme.bin":b"table notes", "other.xlsx":stream.getvalue()})["batchId"]
        body = request({"private-upload.csv": HEADER.replace("method","method,private-column") +
                        (FIRST + SECOND + THIRD).replace("P1","private-patient").replace("酶法","private-method,private-text")})
        view = self.call(PATH, dict(body, mode="correctionPreview", size=2))
        self.assertEqual((view["batches"],view["total"],len(view["rows"])),(2,3,2))
        row, = self.call(PATH, dict(body, mode="correctionPreview", page=2, size=2))["rows"]
        self.assertEqual((row["batchId"], row["oldTable"], row["oldLine"],row["line"]), (other,1,3,4))
        self.assertEqual(set(row["fields"]), {"患者关联键","检验方法","未映射列"})
        response = self.call(PATH, dict(body, mode="correctionPropose", proof=view["proof"]))
        self.assertEqual(len(response["ids"]),2)
        history = self.call("/intake/issues",actor=B)["corrections"]
        self.assertEqual({d["batchId"]:d["count"] for d in history}, {self.old:2,other:1})
        with self.svc.db.session() as c:
            evidence = [r[0] for r in c.execute("SELECT detail FROM intake_lab_corrections WHERE tenant_id=?", (self.tid,))]
        for text in ("private", "SAMPLE", "2025-01", "P1", "V1", "酶法"):
            self.assertNotIn(text, json.dumps([view,history,evidence],ensure_ascii=False))

    def test_unauthenticated_original_or_modified_evidence_stops_the_action(self):
        preview = self.call(PATH, self.preview)
        file = self.svc.db.uploads_root/self.tid/self.old/"private.csv.gz"
        value = file.read_bytes()
        file.write_bytes(value[:-1]+bytes([value[-1]^1]))
        self.call(PATH, dict(self.body,mode="correctionPropose",proof=preview["proof"]), status=409)
        self.assertFalse(self.call("/intake/issues")["corrections"])
        file.write_bytes(value)
        ident = self.submit()
        page = self.call("/intake/inspect", dict(decisionId=ident), A)
        with self.svc.db.session() as c:
            c.execute("UPDATE intake_lab_corrections SET detail='{}' WHERE tenant_id=?", (self.tid,))
        self.call("/intake/review", dict(decisionId=ident, proof=page["proof"], decision="REJECTED",
                  comment=page["opinions"]["REJECTED"][0]), A,409)
