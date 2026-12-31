"""Synthetic original-file persistence, fail-closed decryption and patient association."""
import io
import os
import zipfile
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import ResearchDatabase
from app.dicom_pathology_utils import build_dicom_part10_bytes
from app.ingestion_service import build_sample_research_zip, ingest_uploaded_files, preview_csv_headers_with_ai
from app.dicom_input import indexed_frame
from app.seed import ensure_default_workspaces_and_seed
from app.upload_store import UploadStore


class ResearchUploadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = os.urandom(32)
        self.db = ResearchDatabase(self.root / "research.sqlite3", self.root / "uploads", self.key)
        self.tid = "DOC_LUNG_COHORT"
        ensure_default_workspaces_and_seed(self.db)

    def upload(self, files):
        with self.db.request_transaction(None):
            return ingest_uploaded_files(self.db, self.tid, [
                {"name": name, "bytes": content.encode() if isinstance(content, str) else content}
                for name, content in files.items()
            ], "synthetic")

    def test_authenticated_files_survive_restart_but_not_swapping_or_tampering(self):
        store = self.db.upload_store
        file = store.root / self.tid / "batch" / "切片.png"
        file.parent.mkdir(parents=True)
        data = b"synthetic-original-content"
        store.write(file, data)
        ciphertext = file.read_bytes()
        self.assertNotIn(data, ciphertext)
        self.assertEqual(UploadStore(store.root, self.key).read(file), data)
        with self.assertRaises(ValueError):
            UploadStore(store.root, os.urandom(32)).read(file)
        other = file.with_name("other.png")
        other.write_bytes(ciphertext)
        with self.assertRaises(ValueError):
            store.read(other)
        for changed in [data, ciphertext[:-1], ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])]:
            file.write_bytes(changed)
            with self.assertRaises(ValueError):
                store.read(file)
        with self.assertRaises(ValueError):
            store.write(self.root / "outside", data)

    def test_multivisit_package_never_assigns_ambiguous_records_to_first_patient(self):
        self.upload({
            "his.csv": "syxh,id_card,admit_date\nV1,P1,2026-01-01\nV10,P2,2026-01-02",
            "lis.csv": "lab_id,local_name,val,exam_date\nL1,合成检验,2,2026-01-01",
            "V1_note.csv": "syxh,pat_id_card,doc_date,raw_text\nV10,P2,2026-01-02,合成文本",
            "unknown.txt": "未关联", "scan.pdf": zipfile.ZipFile(io.BytesIO(build_sample_research_zip())).read("emr/pathology_scan.pdf")
        })
        with self.db.session() as conn:
            labs = conn.execute("SELECT pat_id_card FROM raw_labs WHERE tenant_id=?", (self.tid,)).fetchall()
            docs = conn.execute("SELECT syxh,pat_id_card FROM raw_emr_docs WHERE tenant_id=?", (self.tid,)).fetchall()
        self.assertEqual([r[0] for r in labs], [""])
        self.assertCountEqual([tuple(r) for r in docs], [("V10", "P2"), ("", "")])

    def test_only_explicit_visit_key_can_link_a_note_to_one_of_two_visits(self):
        self.upload({
            "his.csv": "syxh,id_card,admit_date\nV1,P1,2026-01-01\nV10,P1,2026-01-01",
            "V1.csv": "syxh,doc_date,raw_text\nV10,2026-01-01,明确就诊",
            "V10.csv": "patient_id,doc_date,raw_text\nP1,2026-01-01,仅有患者",
            "V10_note.txt": "仅有文件名",
        })
        with self.db.session() as conn:
            rows = conn.execute("""SELECT d.raw_text,d.syxh,d.pat_id_card,v.channel
                FROM raw_emr_docs d LEFT JOIN raw_visits v USING(tenant_id,syxh)
                WHERE d.tenant_id=?""", (self.tid,)).fetchall()
        docs = {r["raw_text"]: r for r in rows}
        self.assertEqual(len(rows), 3)
        self.assertEqual(docs["明确就诊"]["syxh"], "V10")
        self.assertEqual(docs["明确就诊"]["pat_id_card"], "P1")
        self.assertEqual(docs["仅有患者"]["channel"], "ASSET")
        self.assertEqual(docs["仅有患者"]["pat_id_card"], "P1")
        self.assertEqual(docs["仅有文件名"]["syxh"], "")
        self.assertEqual(docs["仅有文件名"]["pat_id_card"], "")

    def test_conflicting_patient_columns_are_not_resolved_by_column_order(self):
        headers = ["syxh", "patient_id", "pat_id_card", "doc_date", "raw_text"]
        preview = preview_csv_headers_with_ai(headers)
        self.assertNotIn("pat_id_card", preview["recommendedTemplate"].values())
        his = "syxh,id_card,admit_date\nV1,P1,2026-01-01"
        prefix = ",".join(headers) + "\n" + "V1,P1,P1,2026-01-01,一致\n" * 9
        for pair in ("P1,P2", "P2,P1", ",P2"):
            with self.subTest(pair=pair), self.assertRaisesRegex(ValueError, "第 11 行患者编号列不一致"):
                self.upload({"his.csv": his, "notes.csv": prefix + f"V1,{pair},2026-01-01,错人"})
            self.assertFalse(any(p.is_file() for p in self.db.uploads_root.rglob("*")))
        self.upload({"his.csv": his, "notes.csv": prefix})
        with self.db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM raw_emr_docs WHERE tenant_id=?",
                                          (self.tid,)).fetchone()[0], 9)

    def test_conflicting_visit_or_missing_date_rolls_back_database_and_originals(self):
        his = "syxh,id_card,admit_date\nV1,P1,2026-01-01"
        for files in [
            {"his.csv": his, "lis.csv": "syxh,pat_id_card,exam_date,local_name,val\nV1,P2,2026-01-01,合成,1"},
            {"his.csv": his, "notes.csv": "syxh,patient_id,doc_date,raw_text\nV1,P2,2026-01-01,错人"},
            {"his.csv": his, "notes.csv": "syxh,patient_id,doc_date,raw_text\nV9,P1,2026-01-01,就诊不存在"},
            {"his.csv": his, "notes.csv": "syxh,visit_id,doc_date,raw_text\nV1,V9,2026-01-01,就诊冲突"},
            {"his.csv": his.replace("P1", ""), "notes.csv": "syxh,doc_date,raw_text\nV1,2026-01-01,来源缺患者"},
            {"his.csv": his + "\nV1,P2,2026-01-02"},
            {"his.csv": his.replace("2026-01-01", "invalid")},
            {"his.csv": his, "image.dcm": build_dicom_part10_bytes(person_id="P2")},
        ]:
            with self.assertRaises(ValueError):
                self.upload(files)
            self.assertFalse(any(p.is_file() for p in self.db.uploads_root.rglob("*")))
            with self.db.session() as conn:
                self.assertFalse(conn.execute("SELECT 1 FROM raw_visits WHERE tenant_id=?", (self.tid,)).fetchone())
                self.assertFalse(conn.execute("SELECT 1 FROM raw_emr_docs WHERE tenant_id=?", (self.tid,)).fetchone())
                self.assertFalse(conn.execute("SELECT 1 FROM import_batches WHERE tenant_id=?", (self.tid,)).fetchone())

    def test_dicom_directory_cannot_interleave_different_series(self):
        originals = {f"{i}.dcm": build_dicom_part10_bytes(series_uid=f"1.2.3.{i}") for i in (1, 2)}
        result = self.upload(originals)
        self.assertEqual(result["ingestedCounts"]["pacsSeries"], 2)
        with self.db.session() as conn:
            series = conn.execute("SELECT * FROM raw_pacs_series WHERE tenant_id=?", (self.tid,)).fetchall()
            self.assertEqual(len({r["series_uid"] for r in series}), 2)
            self.assertCountEqual([indexed_frame(self.db, self.tid, r, 1) for r in series], originals.values())

    def test_csv_fields_preserve_quoted_values_and_reject_column_mismatch(self):
        header = "syxh,id_card,dept_name,admit_date\n"
        for invalid in ["V1,P1,A,B,2026-01-01", "V1,P1,2026-01-01", 'V1,P1,"mismatch']:
            with self.assertRaises(ValueError):
                self.upload({"his.csv": header + invalid})
        self.upload({"his.csv": header + 'V1,P1,"合成,科室""一""",2026-01-01'})
        with self.db.session() as conn:
            dept = conn.execute("SELECT dept_name FROM raw_visits WHERE tenant_id=?", (self.tid,)).fetchone()
        self.assertEqual(dept[0], '合成,科室"一"')
