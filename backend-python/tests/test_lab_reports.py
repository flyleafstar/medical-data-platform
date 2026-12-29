"""在隔离库验证加密原件、分组和测量逐行对应。"""
import gzip
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import openpyxl

from app.db import ResearchDatabase
from app.governance import Actor, Controls
from app.ingestion_service import ingest_uploaded_files
from app.lab_reports import provenance

HIS = "syxh,id_card,admit_date\nV1,P1,2025-01-01\nV2,P2,2025-01-01\n"
HEADER = "syxh,pat_id_card,检验时间,项目编码,项目名称,检验结果,单位,报告号,标本编号,标本类型\n"
FIRST = "V1,P1,2025-01-01 09:25,A,甲,2,mg,R-private,S-private,血清\n"


class LabReports(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = ResearchDatabase(root / "r.db", root / "uploads")
        self.addCleanup(self.db.close_reader)
        self.tid, self.actor = "reports", Actor("test", "OPERATOR", "检验")
        with self.db.session() as conn:
            conn.execute("INSERT INTO workspaces(tenant_id,tenant_code,hospital_name,created_at) VALUES (?,?,?,?)",
                         (self.tid, self.tid, "检验", "2026-01-01"))

    def upload(self, **files):
        items = [dict(name=name, bytes=raw.encode() if isinstance(raw, str) else raw) for name, raw in files.items()]
        with self.db.request_transaction(self.actor):
            return ingest_uploaded_files(self.db, self.tid, items, "分组")["batchId"]

    def read(self):
        with self.db.request_transaction(self.actor, browse=True) as conn:
            ctl = Controls(self.db, conn, self.tid, self.actor)
            before = conn.total_changes
            result = provenance(ctl)
            self.assertEqual(before, conn.total_changes)
            return result

    def test_mimic_physical_lines_and_distinct_same_time_samples(self):
        labs = """labevent_id,subject_id,hadm_id,itemid,value,valuenum,charttime,valueuom,specimen_id,comments
90,101,,50931,1,1,2160-03-04 11:00:00,mg,1001,"two
lines"
91,101,201,50931,0,0,2160-03-04 11:00:00,mg,1001,
92,101,201,50912,___,,2160-03-04 11:00:00,mg,1001,
93,101,201,50931,3,3,2160-03-04 11:00:00,mg,1002,
94,101,201,50931,4,4,2160-03-04,mg,,
95,101,201,50931,5,5,2160-03-04,mg,,
"""
        batch = self.upload(**{
            "hosp/admissions.csv": "subject_id,hadm_id,admittime,dischtime\n101,201,2160-03-04,2160-03-05",
            "hosp/labevents.csv.gz": gzip.compress(labs.encode()),
            "hosp/d_labitems.csv": "itemid,label,fluid\n50931,甲,Blood\n50912,乙,Blood\n",
        })
        index = self.read()
        self.assertEqual(list(index), [f"{batch}_ML{i}" for i in range(1, 6)])
        a, b, c, d, e = index.values()
        self.assertEqual((a["line"], b["line"], a["clock"], b["specimen"]), (4, 5, "11:00:00", "Blood"))
        self.assertEqual(a["kind"], "specimen")
        self.assertEqual(a["group"], b["group"])
        self.assertEqual(len({v["group"] for v in (a, c, d, e)}), 4)
        self.assertEqual(d["kind"], "single")
        self.assertNotIn("clock", d)

    def test_explicit_identifiers_only_and_no_free_text(self):
        rows = (FIRST + FIRST.replace("甲,2", "乙,阴性").replace("血清", "患者张三")
                + FIRST.replace("S-private,血清", "S-other,尿液") + FIRST.replace("R-private", "R-other")
                + FIRST.replace("V1,P1", "V2,P2") + FIRST.replace("R-private", "")
                + FIRST.replace("R-private,S-private", "NULL,-") * 2)
        self.upload(**{"his.csv": HIS, "张三-lis.tsv.gz": gzip.compress((HEADER + "\n" + rows).replace(",", "\t").encode())})
        index = self.read()
        a, b, c, d, e, f, g, h = index.values()
        self.assertEqual((a["line"], a["kind"], a["specimen"], a["clock"]), (3, "report", "血清", "09:25"))
        self.assertEqual(a["group"], b["group"])
        self.assertEqual((c["group"], c["specimen"]), (a["group"], "尿液"))
        self.assertEqual(len({v["group"] for v in index.values()}), 6)
        self.assertEqual((f["kind"], g["kind"], h["kind"]), ("specimen", "single", "single"))
        self.assertNotIn("specimen", b)
        for secret in ("-private", "张三", "2025-01-01", "V1", "P1"):
            self.assertNotIn(secret, json.dumps(index, ensure_ascii=False))

    def test_distinct_specimen_or_report_even_when_identifiers_overlap(self):
        header = HEADER.replace("报告号", "reportNo").replace("标本编号", "sample_id")
        sample = FIRST.replace("R-private,S-private", ",R-private")
        self.upload(**{"his.csv": HIS, "lis.csv": header + FIRST + sample * 2
                       + sample.replace("R-private", "S2") + FIRST.replace("01-01", "01-02")})
        a, b, c, d, e = self.read().values()
        self.assertEqual((a["kind"], b["kind"]), ("report", "specimen"))
        self.assertEqual(b["group"], c["group"])
        self.assertEqual(len({x["group"] for x in (a, b, d, e)}), 4)

    def test_known_titles_and_issued_time_are_separate_from_measurement(self):
        header = "报告名称,报告出具时间," + HEADER
        rows = ("CBC,2025-01-01 10:25," + FIRST
                + "Complete Blood Count,2025-01-03T01:02:03," + FIRST
                + "血常规,2024-12-31 10:00," + FIRST
                + "CBC 张三,2025-01-01 25:01," + FIRST
                + "R-11012345678,2025-02-30 13:00," + FIRST)
        self.upload(**{"his.csv": HIS, "lis.csv": header + rows})
        index = self.read()
        a, b, c, d, e = index.values()
        self.assertEqual((a["title"], a["issuedClock"]), ("CBC", "10:25"))
        self.assertEqual((b["title"], b["offsetDays"]), ("Complete Blood Count", 2))
        self.assertEqual(c["title"], "血常规")
        self.assertTrue(all(x["clock"] == "09:25" for x in index.values()))
        self.assertFalse(any("issuedClock" in x for x in (b, c, d, e)))
        self.assertFalse(any("offsetDays" in x for x in (a, c, d, e)))
        self.assertFalse(any("title" in x for x in (d, e)))
        self.assertNotIn("2025-01", json.dumps(index))

    def test_excel_source_is_scoped_to_sheet_and_preserves_blank_lines(self):
        book = openpyxl.Workbook()
        for sheet in (book.active, book.create_sheet("其他")):
            sheet.append(HEADER.strip().split(","))
            sheet.append([])
            sheet.append(FIRST.strip().split(","))
            sheet.append(FIRST.strip().split(","))
        buf = io.BytesIO()
        book.save(buf)
        self.upload(**{"his.csv": HIS, "lis.xlsx": buf.getvalue()})
        a, b, c, d = self.read().values()
        self.assertEqual((a["line"], b["line"]), (3, 4))
        self.assertEqual(a["group"], b["group"])
        self.assertEqual(c["group"], d["group"])
        self.assertNotEqual(a["group"], c["group"])
        self.assertNotEqual(a["source"], c["source"])

    def test_historic_report_mapping_and_untrusted_columns(self):
        header = HEADER.replace("检验时间", "报告日期").replace("报告号", "report_id")
        batch = self.upload(**{"his.csv": HIS, "lis.csv": header + FIRST * 2})
        with self.db.session() as conn:
            manifest = json.loads(conn.execute("SELECT manifest_json FROM import_batches").fetchone()[0])
            mapping = manifest[1]["fieldMapping"]
            mapping["lab_id"] = mapping.pop("report_id")
            conn.execute("UPDATE import_batches SET manifest_json=?", (json.dumps(manifest),))
        a, b = self.read().values()
        self.assertEqual((a["group"], a["kind"]), (b["group"], "report"))
        self.assertNotIn("clock", a)
        other = self.upload(**{"lis.csv": header.replace("标本编号", "report_no") + FIRST * 2})
        singles = [r for r in self.read().values() if r["batch"] == other]
        self.assertEqual([r["kind"] for r in singles], ["single", "single"])
        self.assertNotEqual(batch, other)

    def test_ambiguous_manifest_is_excluded_without_affecting_other_batches(self):
        corrupt = self.upload(**{"his.csv": HIS, "lis.csv": HEADER + FIRST})
        valid = self.upload(**{"lis.csv": HEADER + FIRST})
        with self.db.session() as conn:
            manifest = json.loads(conn.execute("SELECT manifest_json FROM import_batches WHERE batch_id=?",
                                               (corrupt,)).fetchone()[0])
            conn.execute("UPDATE import_batches SET manifest_json=? WHERE batch_id=?",
                         (json.dumps(manifest + [manifest[1]]), corrupt))
        self.assertEqual([r["batch"] for r in self.read().values()], [valid])

    def test_cache_invalidation_and_loss_of_authenticity(self):
        batch = self.upload(**{"his.csv": HIS, "lis.csv": HEADER + FIRST * 2})
        store = self.db.upload_store
        with patch.object(store, "read", wraps=store.read) as read, ThreadPoolExecutor(4) as pool:
            indexes = list(pool.map(lambda _: self.read(), range(8)))
            self.assertEqual(read.call_count, 1)
            self.assertEqual(len(indexes[0]), 2)
            self.assertTrue(all(index is indexes[0] for index in indexes))
        with self.db.session() as conn:
            conn.execute("UPDATE raw_labs SET val=7 WHERE lab_id=?", (batch + "_L1_001",))
        self.assertEqual(list(self.read()), [batch + "_L1_002"])
        original = store.root / self.tid / batch / "lis.csv"
        data = original.read_bytes()
        original.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        self.assertEqual(self.read(), {})
        original.write_bytes(data)
        self.assertEqual(len(self.read()), 1)
        original.unlink()
        self.assertEqual(self.read(), {})
        original.symlink_to(original.with_name("his.csv"))
        self.assertEqual(self.read(), {})
