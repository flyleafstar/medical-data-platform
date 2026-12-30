"""项目范围收窄后，检验更正的定位、复核和历史也须重核。"""
import csv
from datetime import datetime, timedelta
import io
import json
import secrets
from unittest.mock import patch

from test_project_spaces import A, ProjectCase

PATH = "/ingestion/prepare"
FIELDS = {"labs": ["valueAsNumber", "measureTimeShifted", "localCode"]}
LIMITED = dict(fields=FIELDS, department="CARD", start="2040-01-01", end="2040-12-31")


def key():
    return secrets.token_hex(10)


def package(**tables):
    files = []
    for name, rows in tables.items():
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        files.append(dict(name=name+".csv", encoding="utf-8", content=out.getvalue()))
    return dict(packageName=key(), profile="general", files=files)


class ScopedCorrections(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        with self.svc.db.session() as c:
            for table in ("raw_visits", "raw_labs", "intake_decisions", "intake_lab_revisions"):
                self.assertEqual(c.execute("SELECT count(*) FROM "+table).fetchone()[0], 0)

    def load(self, scope):
        self.start(name="检验更正"+key()[:6], scope=scope)
        self.grant()
        t = datetime(2040, 1, 2) + timedelta(seconds=secrets.randbelow(86400))
        def visit(dept, days=185):
            return dict(id_card=key(), syxh=key(), dept_name=dept, visit_type="INPATIENT",
                        admit_date=str(t+timedelta(days=days)), discharge_date=str(t+timedelta(days=610)),
                        local_diag_name="合成诊断", local_diag_code=key()[:8])
        def lab(v, days):
            return dict(pat_id_card=v["id_card"], syxh=v["syxh"], source_record_id=key(),
                        exam_date=str(t+timedelta(days=days)), local_code=key()[:6], local_name="合成检验",
                        val=str(10+secrets.randbelow(70)), unit="mg/dL")
        allowed, outside, early = visit("CARD"), visit("OTHER"), visit("CARD",0)
        # 分别覆盖父子均在窗内、异科、仅检验越界、仅父就诊越界。
        labs = [lab(allowed,220), lab(outside,220), lab(allowed,580), lab(early,220)]
        data = package(his=[allowed,outside,early], lis=labs)
        p = self.call(PATH,dict(data,mode="preview"))
        self.assertEqual(self.call(PATH,dict(data,mode="commit",proof=p["proof"]))["held"],0)
        self.corrected = [dict(row,val=str(100+secrets.randbelow(90))) for row in labs]
        self.other = [dict(row,unit="g/L") for row in labs]

    def restrict(self):
        with self.svc.db.session() as c:
            c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?", (json.dumps(LIMITED),self.tid))

    def submit(self, rows):
        body = package(lis=rows)
        p = self.call(PATH, dict(body,mode="correctionPreview"))
        ident, = self.call(PATH,dict(body,mode="correctionPropose",proof=p["proof"]))["ids"]
        return ident,p

    def inspect(self, ident):
        return self.call("/intake/inspect",dict(decisionId=ident),A)

    def tickets(self):
        return {r["id"]:r["count"] for r in self.call("/intake/issues",actor=A)["corrections"]}

    def test_mixed_preview_only_admits_visible_labs(self):
        self.load(LIMITED)
        with self.svc.db.session() as db:
            original = dict(db.execute("SELECT lab_id,val_text FROM raw_labs WHERE tenant_id=?", (self.tid,)))
        self.assertEqual(len(original),4)
        ident, preview = self.submit(self.corrected)
        self.assertEqual((preview["total"],preview["tickets"],preview["rows"][0]["oldLine"]),(1,1,2))
        self.assertEqual(self.tickets(),{ident:1})
        page = self.inspect(ident)
        self.assertTrue(page["ready"])
        self.assertEqual(page["changes"][0]["after"],self.corrected[0]["val"])
        self.assertEqual(self.call("/intake/review",dict(decisionId=ident,proof=page["proof"],decision="APPLIED",
                         comment=page["opinions"]["APPLIED"][0],confirmed=True),A)["status"],"APPLIED")
        self.assertEqual(self.tickets(),{ident:1})
        for row in self.corrected[1:]:
            self.call(PATH,dict(package(lis=[row]),mode="correctionPreview"),status=409)
        with self.svc.db.session() as db:
            self.assertEqual(dict(db.execute("SELECT lab_id,val_text FROM raw_labs WHERE tenant_id=?", (self.tid,))),original)
            self.assertEqual(db.execute("SELECT count(*) FROM intake_lab_revisions WHERE tenant_id=?",(self.tid,)).fetchone()[0],1)

    def test_no_location_or_rejection_after_scope_loss(self):
        self.load(dict(fields=FIELDS))
        ids = [self.submit([r])[0] for r in self.corrected]
        previous = {ident:self.inspect(ident) for ident in ids[1:]}
        self.restrict()
        self.assertEqual(self.tickets(),{ids[0]:1})
        for ident,row in zip(ids[1:],self.corrected[1:]):
            old = previous[ident]
            self.assertTrue(old["ready"] and old["proof"])
            page = self.inspect(ident)
            self.assertFalse(page["rows"] or page["opinions"] or page["ready"] or page["proof"])
            self.assertNotIn(row["val"],json.dumps(page))
            self.call(PATH,dict(package(lis=[row]),mode="correctionPreview"),status=409)
            for decision in ("REJECTED","SOURCE_RETURNED","APPLIED"):
                self.call("/intake/review",dict(decisionId=ident, decision=decision,proof=old["proof"],
                          comment=old["opinions"][decision][0],confirmed=True),A,409)
        self.assertTrue(self.inspect(ids[0])["ready"])

    def test_scope_rechecked_on_submit_and_duplicate_lookup(self):
        self.load(dict(fields=FIELDS))
        body = package(lis=self.corrected)
        before = self.call(PATH, dict(body,mode="correctionPreview"))
        self.restrict()
        self.call(PATH, dict(body,mode="correctionPropose",proof=before["proof"]),status=409)
        self.assertEqual(self.tickets(),{})
        ident,_ = self.submit(self.corrected)
        duplicate = self.call(PATH,dict(body,mode="correctionPreview"))
        self.assertEqual((duplicate["existing"],duplicate["total"]),([ident],0))
        current,other,early,_ = self.corrected
        for conflict in (dict(current,syxh=other["syxh"]), dict(current,pat_id_card=other["pat_id_card"]),
                         dict(current,exam_date=early["exam_date"])):
            self.call(PATH,dict(package(lis=[conflict]),mode="correctionPreview"),status=409)

    def test_partly_visible_ticket_cannot_be_reviewed_as_a_whole(self):
        self.load(dict(fields=FIELDS))
        ident,_ = self.submit(self.corrected)
        previous = self.inspect(ident)
        self.restrict()
        page = self.inspect(ident)
        self.assertEqual(self.tickets(),{ident:1})
        self.assertEqual([r["oldLine"] for r in page["rows"]],[2])
        self.assertEqual([r["after"] for r in page["changes"]],[self.corrected[0]["val"]])
        self.assertFalse(page["ready"] or page["proof"] or page["opinions"])
        self.call("/intake/review",dict(decisionId=ident,proof=previous["proof"],decision="APPLIED",
                  comment=previous["opinions"]["APPLIED"][0],confirmed=True),A,409)
        self.call("/intake/review",dict(decisionId=ident,proof=page["proof"],decision="REJECTED",
                  comment=previous["opinions"]["REJECTED"][0]),A,409)
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM intake_lab_revisions").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT status FROM intake_decisions WHERE id=?",(ident,)).fetchone()[0],
                             "PENDING")

    def test_return_only_ticket_needs_verifiable_source_position(self):
        self.load(dict(fields=FIELDS))
        yes,no = [self.submit([row])[0] for row in self.other[:2]]
        self.restrict()
        self.assertEqual(self.tickets(),{yes:1})
        self.assertIn("SOURCE_RETURNED",self.inspect(yes)["opinions"])
        hidden = self.inspect(no)
        self.assertFalse(hidden["rows"] or hidden["opinions"] or hidden["proof"])
