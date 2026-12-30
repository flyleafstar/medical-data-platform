import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_research_governance as gov
from test_research_governance import A, OP, VIEW, EMPTY
from app.batch_index import fingerprint
from app.incremental import COLUMNS

VISIT = "1,HIS,UPSERT,V1,V1,P1,2026-04-04,科室一,X1,合成诊断,,"
LAB = "2,LIS,UPSERT,L1,V1,P1,2026-04-04,,S1,合成检验,0,mg/dL"


class IncrementTests(unittest.TestCase):
    setUp = gov.ResearchApiTests.setUp
    api = gov.ResearchApiTests.api

    def feed(self, action="", body=None, *, who=OP, status=200):
        return self.api(who, "/feeds" + ("/" + action if action else ""), body, status=status, tid=EMPTY)

    def csv(self, *rows):
        return {"source": "CSV", "csv": "\n".join([",".join(COLUMNS), *rows])}

    def apply(self, body):
        check = self.feed("preview", body)
        self.assertEqual(check["status"], "PREVIEW", check)
        return self.feed("run", {**body, "token": check["token"]})

    def labs(self, **fields):
        return self.api(OP, "/records", {"view": "labs", **fields}, tid=EMPTY)

    def test_mapping_trace_checks_the_issuing_visit_and_rule(self):
        def call(path, body=None, status=200):
            return self.api(OP, path, body, tid=EMPTY, status=status)

        self.apply(self.csv(VISIT))
        source = next(i["id"] for i in call("/batches")["items"] if i["step"] == "ingest")
        self.apply(self.csv(LAB))
        self.apply(self.csv(VISIT.replace("1,HIS", "3,HIS").replace("V1", "V2"),
                            LAB.replace("2,LIS", "4,LIS").replace("V1", "V2").replace("L1", "L2")))
        call("/qc/rules", dict(ruleCode="STD-LAB", severity="WARNING", enabled=True,
                               expectedVersion=call("/qc/preview")["version"]))
        issues = {i["episodeId"]: i["termKey"] for i in call("/qc/catalog")["qcIssues"] if i["ruleCode"] == "STD-LAB"}
        batch = next(i for i in call("/batches")["items"] if i["step"] == "govern" and i["sources"] == [source])
        path = "/batches/scope"
        scope = call(path, {"id": batch["id"]})
        visit, = scope["refs"]
        trace = dict(id=batch["id"], termKey=issues.pop(visit), ruleCode="STD-LAB")
        self.assertEqual(call(path, trace), trace)
        other, = issues.values()
        call(path, dict(trace, termKey=other), 404)
        call(path, dict(trace, ruleCode="STD-DIAG"), 404)
        self.api(VIEW, path, trace, tid=EMPTY, status=403)
        self.assertEqual(call(path, {"id": batch["id"]}), scope)

    def test_full_late_change_retry_tombstone_snapshot_and_authorization(self):
        body = self.csv(VISIT, LAB)
        check = self.feed("preview", body)
        self.assertEqual((check["added"], check["end"]), (2, 2))
        self.assertEqual(self.labs()["total"], 0)
        self.feed("preview", body, who=A, status=403)
        self.feed(who=VIEW, status=403)
        self.feed("run", {**body, "token": "fake"}, status=409)
        self.assertEqual(self.labs()["total"], 0)
        self.assertEqual(self.apply(body)["added"], 2)
        ds = self.api(OP, "/datasets", {"name": "第一版"}, tid=EMPTY)
        version = self.api(OP, "/release", tid=EMPTY)["version"]
        self.api(A, "/release/publish", {"version": version, "comment": "核对来源"}, tid=EMPTY)
        self.assertEqual(self.apply(body)["skipped"], 2)
        self.assertEqual(self.api(OP, "/release", tid=EMPTY)["status"], "PUBLISHED")
        new = LAB.replace("2,LIS", "3,LIS").replace(",0,", ",109,").replace("04-04", "03-02")
        late = LAB.replace("2,LIS", "4,LIS").replace(",L1,", ",L2,")
        for wrong in (self.csv(new, late.replace("P1", "P2")), self.csv(late),
                      self.csv(new, new), self.csv(new.replace("109", "NaN")),
                      self.csv(LAB.replace(",0,", ",555,")), self.csv(new, late[:-5])):
            failure = self.feed("preview", wrong)
            self.assertEqual((failure["status"], failure["end"]), ("BLOCKED", 2))
            self.assertEqual(self.labs()["rows"][0]["detail"]["valueAsNumber"], 0)
        result = self.apply(self.csv(new, late))
        self.assertEqual((result["updated"], result["added"], result["end"]), (1, 1, 4))
        self.assertEqual(self.api(OP, "/release", tid=EMPTY)["status"], "DRAFT")
        self.assertEqual(self.labs()["rows"][0]["detail"]["valueAsNumber"], 109)
        self.assertEqual(self.labs(datasetId=ds["datasetId"])["rows"][0]["detail"]["valueAsNumber"], 0)
        self.assertEqual(self.feed("preview", self.csv("5,HIS,DELETE,V1,,,,,,,,"))["status"], "BLOCKED")
        self.assertEqual(self.apply(self.csv("5,LIS,DELETE,L1,,,,,,,,"))["deleted"], 1)
        self.api(OP, "/records", {"datasetId": ds["datasetId"]}, tid=EMPTY, status=409)
        self.assertEqual(self.labs()["total"], 1)
        self.assertEqual(self.apply(self.csv("6,LIS,DELETE,L2,,,,,,,,", "7,HIS,DELETE,V1,,,,,,,,"))["deleted"], 2)
        self.assertEqual(self.labs()["total"], 0)
        self.assertEqual(self.feed()["sources"][0]["watermark"], 7)
        with self.svc.db.session() as conn:
            rows = list(conn.execute("SELECT payload FROM feed_events"))
            self.assertEqual(len(rows), 7)
            self.assertNotIn('"P1"', "".join(r[0] for r in rows))

    def test_withdrawal_only_blocks_versions_containing_the_source(self):
        self.apply(self.csv(VISIT, LAB))
        old = self.api(OP, "/datasets", {"name": "补录前"}, tid=EMPTY)
        self.assertEqual(len(old["episodeIds"][0]), 36)
        self.apply(self.csv(LAB.replace("2,LIS", "3,LIS").replace(",L1,", ",L2,")))
        new = self.api(OP, "/datasets", {"name": "补录后"}, tid=EMPTY)
        self.apply(self.csv("4,LIS,DELETE,L2,,,,,,,,"))
        self.assertEqual(self.labs(datasetId=old["datasetId"])["total"], 1)
        self.api(OP, "/records", {"datasetId": new["datasetId"]}, tid=EMPTY, status=409)
        self.apply(self.csv("5,LIS,DELETE,L1,,,,,,,,", "6,HIS,DELETE,V1,,,,,,,,"))
        self.api(OP, "/records", {"datasetId": old["datasetId"]}, tid=EMPTY, status=409)

    def test_read_only_view_stale_source_and_checkpoint_loss(self):
        root = Path(self.svc.db.uploads_root).parent / "feeds"
        owned = root / EMPTY
        owned.mkdir(parents=True)
        src = root / "hospital.sqlite"
        (owned / "hospital.json").write_text(json.dumps({"engine": "sqlite", "database": str(src)}))
        with patch.dict(os.environ, PILOT_FEED_DIR=str(root)), sqlite3.connect(src) as db:
            db.execute(f"CREATE TABLE changes(change_no integer primary key,{','.join(COLUMNS[1:])})")
            db.execute("CREATE VIEW hospital_changes AS SELECT * FROM changes")
            db.execute("INSERT INTO changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", VISIT.split(","))
            db.commit()
            body = {"source": "hospital"}
            self.feed("preview", {"source": "../hospital"}, status=404)
            self.feed("preview", {**body, "csv": "untrusted"}, status=400)
            old = self.feed("preview", body)
            db.execute("INSERT INTO changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", LAB.split(","))
            db.commit()
            self.feed("run", {**body, "token": old["token"]}, status=409)
            applied = self.apply(body)
            self.assertEqual((applied["end"], applied["added"]), (2, 2))
            before = src.read_bytes()
            again = self.apply(body)
            self.assertEqual(again["status"], "UNCHANGED")
            self.assertEqual(src.read_bytes(), before)
            db.execute("DELETE FROM changes WHERE change_no=2")
            db.commit()
            self.feed("preview", body, status=409)
            self.assertEqual(self.feed()["sources"][1]["watermark"], 2)
            self.assertNotIn(str(src), str(self.feed()))

    def test_extended_view_ordering_specimen_and_range(self):
        head = ",".join(self.feed()["extended"])
        ts = "2026-04-03T13:00:00+08:00"
        visit = VISIT + "," + ts + ",,,,,,,"
        lab = LAB + "," + ts + ",Ser,T,55,90,ORDER123,SAMPLE123,REPORT123"
        payload = {"source": "CSV", "csv": "\n".join([head, visit, lab])}
        for bad in [lab.replace("55", "NaN"), lab.replace("55", "111"), lab.replace("+08:00", "")]:
            self.assertEqual(self.feed("preview", {**payload, "csv": "\n".join([head, visit, bad])})["status"], "BLOCKED")
        self.assertEqual(self.apply(payload)["added"], 2)
        row = self.labs()["rows"][0]["detail"]
        pending = "待核方法·" + fingerprint([EMPTY, "method", "T"])[:12]
        self.assertEqual([row[k] for k in ("specimen", "method", "unitStd", "rangeLow", "rangeHigh")],
                         ["Serum", pending, "mg/dL", 55, 90])
        with self.svc.db.session() as db:
            stored = db.execute("SELECT payload FROM feed_events WHERE seq=2").fetchone()[0]
            for key in ("ORDER123", "SAMPLE123", "REPORT123"):
                self.assertNotIn(key, stored)
                self.assertNotIn(key, str(row))
            self.assertEqual(json.loads(stored)["updated_at"], "2026-04-03T05:00:00.000000+00:00")
        next_lab = lab.replace("2,LIS", "3,LIS").replace("55,90", "57,92")
        wrong = next_lab.replace("04-03", "04-02")
        self.assertEqual(self.feed("preview", {**payload, "csv": head + "\n" + wrong})["status"], "BLOCKED")
        self.assertEqual(self.apply({**payload, "csv": head + "\n" + next_lab})["updated"], 1)
        current = self.labs()["rows"][0]["detail"]
        self.assertEqual((current["method"], current["rangeLow"], current["rangeHigh"]), (pending, 57, 92))
        second = lab.replace("2,LIS", "4,LIS").replace(",L1,", ",L2,")
        third = lab.replace("2,LIS", "5,LIS").replace(",L1,", ",L3,").replace(",Ser,", ",Urine,")
        self.apply({**payload, "csv": "\n".join([head, second, third])})
        term = next(t for t in self.api(OP, "/standards/catalog", tid=EMPTY)["items"] if t["count"] == 2)
        self.assertTrue(term["mixed"])
        self.api(OP, "/standards/submit", {"entries": [{"key": term["key"], "revision": 0, "basis": "未核对"}]}, tid=EMPTY, status=409)

    def test_method_and_unit_gate_after_correction(self):
        header = ",".join(self.feed()["extended"])
        stamp = "2026-04-04T12:00:00Z"
        visit = VISIT + "," + stamp + ",,,,,,,"
        lab = LAB.replace("合成检验", "肌酐") + "," + stamp + ",Ser,T,0,2,,,"

        def apply_and_read(*rows):
            self.apply({"source": "CSV", "csv": "\n".join([header, *rows])})
            return next(t for t in self.api(OP, "/standards/catalog", tid=EMPTY)["items"]
                        if t["domain"] == "MEASUREMENT_LIS")

        pending = apply_and_read(visit, lab)
        self.assertTrue(pending["sourceMethod"].startswith("待核方法·"))
        self.assertFalse(pending.get("candidate"))
        entry = dict(key=pending["key"], revision=pending["revision"], basis="缺少方法依据",
                     stdCode="2160-0", stdName="肌酐", version="TEST")
        self.api(OP, "/standards/submit", {"entries": [entry]}, tid=EMPTY, status=409)
        known = lab.replace("2,LIS", "3,LIS").replace(",T,", ",酶法,")
        term = apply_and_read(known)
        self.assertEqual((term["sourceSpecimen"], term["sourceMethod"], term["ucum"]), ("Serum", "酶法", "mg/dL"))
        self.assertEqual(term["candidate"]["stdCode"], "2160-0")
        invalid = apply_and_read(known.replace("3,LIS", "4,LIS").replace("mg/dL", "MG/DL"))
        self.assertEqual((invalid["unit"], invalid["ucum"]), ("MG/DL", ""))
        self.assertFalse(invalid.get("candidate"))

    def test_typed_results_match_quality_and_release_projection(self):
        import csv
        import io
        def payload(*rows):
            buf = io.StringIO()
            out = csv.writer(buf)
            out.writerow(self.feed()["typed"])
            for row in (VISIT.split(",") + ["", ""], *rows):
                out.writerow(row[:12] + ["2026-04-05T04:00:00Z"] + [""] * 7 + row[12:])
            return {"source": "CSV", "csv": buf.getvalue()}

        def line(i, kind, number="", unit="", text=""):
            return [str(i), "LIS", "UPSERT", "K" + str(i), "V1", "P1", "2026-04-04", "", "A", "合成检验",
                    number, unit, kind, text]

        for item in [line(2, "NUMBER", "2"), line(2, "NO_UNIT", "2", "mg"),
                     line(2, "NUMBER", "2", "mg", "3"), line(2, "UNKNOWN"), line(2, "TEXT"),
                     line(2, "EMPTY", text="x"), line(2, "WITHHELD", "1"), line(2, "NO_UNIT", "Inf")]:
            self.assertEqual(self.feed("preview", payload(item))["status"], "BLOCKED")
        output = self.apply(payload(line(2, "NUMBER", "0", "mg", "___"), line(3, "NO_UNIT", "2.5"),
                                    line(4, "TEXT", text="阴性"), line(5, "EMPTY"), line(6, "WITHHELD"),
                                    line(7, "TEXT", text="合成自由文本")))
        self.assertEqual(output["review"], {"NO_UNIT": 1, "EMPTY": 1, "WITHHELD": 1})
        check = self.api(OP, "/qc/preview", tid=EMPTY)
        hits = {t["ruleCode"]: t["hits"] for t in check["checks"]}
        self.assertEqual((hits["LAB-UNIT"], hits["LAB-VALUE"]), (0, 2))
        unit = next(t for t in check["checks"] if t["ruleCode"] == "LAB-UNIT")
        self.assertEqual(unit["reasons"]["uncertain"]["count"], 1)
        ds = self.api(OP, "/datasets", {"name": "不同结果"}, tid=EMPTY)
        frozen = [r["detail"] for r in self.labs(datasetId=ds["datasetId"])["rows"]]
        self.assertEqual(len(frozen), 6)
        self.assertEqual({r["valueAsNumber"] for r in frozen}, {0, 2.5, None})
        self.assertIn("阴性", str(frozen))
        self.assertNotIn("合成自由文本", str(frozen))
        self.assertEqual(sum(bool(r.get("resultTextWithheld")) for r in frozen), 2)

    def test_view_pagination_and_restart_guard(self):
        root = Path(self.svc.db.uploads_root).parent / "test-feed"
        (root / EMPTY).mkdir(parents=True)
        (root / EMPTY / "D.json").write_text('{"engine":"dm8","connect":{}}')
        (root / EMPTY / "R.json").write_text('{"engine":"doris","connect":{}}')
        from app import incremental
        from unittest.mock import MagicMock
        dm, mysql = MagicMock(), MagicMock()
        one, two = VISIT.split(","), LAB.split(",")
        for driver in (dm, mysql):
            db = driver.connect.return_value
            db.cursor.return_value.fetchmany.side_effect = [[one, two], [one, two], [one, two], [one, two], [two], [two]]
        with patch.dict(os.environ, PILOT_FEED_DIR=str(root)), patch.object(incremental, "LIMIT", 1), \
             patch.dict("sys.modules", dmPython=dm, pymysql=mysql):
            for name, driver, slot in [("D", dm, "?"), ("R", mysql, "%s")]:
                body = {"source": name}
                first = self.apply(body)
                self.assertTrue(first["more"])
                self.assertEqual((first["end"], first["added"]), (1, 1))
                second = self.apply(body)
                self.assertEqual((second["end"], second["added"], second["skipped"]), (2, 1, 0))
                self.assertFalse(second["more"])
                self.assertEqual(self.apply(body)["total"], 0)
                cursor = driver.connect.return_value.cursor.return_value
                command, args = cursor.execute.call_args.args
                self.assertTrue(command.startswith("SELECT "))
                self.assertIn("change_no >= " + slot, command)
                self.assertTrue(command.endswith("ORDER BY change_no LIMIT 3"))
                self.assertEqual(args, (2,))
            self.assertEqual(self.labs()["patients"], 2)
            self.assertEqual(self.labs()["total"], 2)
