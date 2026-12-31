"""Offline regressions for the public-format pipeline. No patient records or network required."""
import datetime as dt
import gzip
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pydicom
from PIL import Image
from pypdf import PdfWriter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import file_inputs
from app.quality_review import verify_ocr
from app.governance import Actor, Controls, RequestError
from app.dicom_input import is_mosaic
from app.crypto_utils import deidentify_clinical_text
from app.dataset_service import published_episode
from app.db import ResearchDatabase, SCHEMA_SQL
from app.dicom_input import inspect_dicom, series_groups, volume_geometry
from app.dicom_pathology_utils import build_dicom_part10_bytes
from app.fusion_service import compute_tenant_multimodal_state, resolve_qc_issue_in_db
from app.ingestion_service import ingest_uploaded_files
from app.seed import ensure_default_workspaces_and_seed
from app.slide_service import inspect_slide, render_slide

HIS = "syxh,id_card,admit_date,local_diag_name\nV01,P01,2025-01-01,右肺上叶未见异常"
ADMIT = "subject_id,hadm_id,admittime,dischtime\n101,201,2160-03-04,2160-03-05"
LABS = ("labevent_id,subject_id,hadm_id,itemid,value,valuenum,charttime,valueuom,flag\n"
        "31,101,201,501,0,0,2160-03-04,mg,\n"
        "32,101,201,502,<0.2,,2160-03-04,mmol/L,abnormal\n"
        "33,101,,503,NEGATIVE,,2160-03-04,,\n"
        "34,101,202,504,6,6,2160-03-04,g,")


def dicom(i=1, z=0.0):
    ds = pydicom.dcmread(io.BytesIO(build_dicom_part10_bytes(person_id="P01", slice_index=i)))
    ds.StudyDate = "20250101"
    ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = f"2.25.34567{i}"
    ds.FrameOfReferenceUID = "2.25.310005"
    ds.ImageOrientationPatient = [1., 0., 0., 0., 1., 0.]
    ds.ImagePositionPatient = [0., 0., z]
    ds.PixelSpacing = [1.5, 0.5]
    out = io.BytesIO()
    ds.save_as(out, enforce_file_format=True)
    return out.getvalue()


class OfflineFormats(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = ResearchDatabase(self.root / "r.db", self.root / "uploads", os.urandom(32))
        self.tid = "DOC_LUNG_COHORT"
        ensure_default_workspaces_and_seed(self.db)

    def upload(self, files):
        with self.db.request_transaction(None):
            return ingest_uploaded_files(self.db, self.tid, [
                {"name": name, "bytes": data.encode() if isinstance(data, str) else data}
                for name, data in files.items()
            ], "synthetic")

    def state(self):
        with self.db.session() as conn:
            return compute_tenant_multimodal_state(conn, self.tid)

    def assert_no_task_table(self):
        with self.db.session() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='annotation_tasks'").fetchone())

    def review(self,ep,text,**kw):
        actor = Actor("test","OPERATOR","校对员")
        with self.db.request_transaction(actor) as conn:
            return verify_ocr(Controls(self.db,conn,self.tid,actor),{
                "docId":ep["emrNotes"][0]["noteChunkId"],"text":text,"episodeId":ep["episodeId"],
                "revision":0,"confirmed":True,**kw})

    def test_recompute_preserves_each_saved_window(self):
        from app.server import ResearchPlatformService
        service = ResearchPlatformService.__new__(ResearchPlatformService)
        service.db = self.db
        before = self.state()["fusionPolicies"]
        self.assertGreater(len({p["pacsWindowPreDays"] for p in before}), 1)
        self.assertEqual(service.execute_fusion(self.tid)["fusionPolicies"], before)
        self.assertEqual(self.state()["fusionPolicies"], before)

    def test_categorical_results_and_hidden_text_are_distinguishable(self):
        ep = {"emrNotes": [], "pacsSeriesList": [], "imageFeatures": [], "lisDetails": [
            {"valueAsNumber": None, "valueAsConcept": value}
            for value in ("NEG", "Ven.", "POS", "NEG 13900001111", None)
        ]}
        clean = published_episode(ep)
        self.assertEqual([r["valueAsConcept"] for r in clean["lisDetails"]], ["NEG", "Ven.", "POS", None, None])
        self.assertTrue(clean["lisDetails"][3]["resultTextWithheld"])
        self.assertNotIn("resultTextWithheld", clean["lisDetails"][4])
        self.assertEqual(published_episode(clean), clean)

    def test_migration_preserves_legacy_review_and_schema(self):
        path = self.root / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript(SCHEMA_SQL.replace("    source_record_id TEXT NOT NULL DEFAULT '',\n", ""))
        conn.execute("""CREATE TABLE annotation_tasks(task_id TEXT PRIMARY KEY, tenant_id, episode_id,
                     person_id, doc_id, stage, note, updated_at, UNIQUE(tenant_id,episode_id))""")
        conn.execute("CREATE INDEX saved_review_idx ON annotation_tasks(stage)")
        schema = "SELECT name,sql FROM sqlite_master WHERE tbl_name='annotation_tasks' ORDER BY name"
        original = conn.execute(schema).fetchall()
        insert = ("INSERT INTO annotation_tasks(task_id, tenant_id, episode_id, person_id, doc_id, stage, note, updated_at)"
                  " VALUES (?, 'T', 'EP', 'P', ?, 'APPROVED', '保留复核记录', '2020-10-01')")
        conn.execute(insert, ("task1", "doc1"))
        conn.commit()
        conn.close()
        key = os.urandom(32)
        for _ in range(2):
            old = ResearchDatabase(path, self.root / "old-uploads", key)
        with old.session() as conn:
            self.assertEqual(tuple(conn.execute("SELECT task_id,stage,note FROM annotation_tasks").fetchone()),
                             ("task1", "APPROVED", "保留复核记录"))
            self.assertEqual([tuple(r) for r in conn.execute(schema)], original)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(insert, ("task2", "doc2"))
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertIn("source_record_id", {r["name"] for r in conn.execute("PRAGMA table_info(raw_labs)")})

    def test_raw_mimic_exact_keys_partial_counts_and_batch_replay(self):
        files = {"admissions.csv.gz": gzip.compress(ADMIT.encode()), "labevents.csv": LABS}
        result = self.upload(files)
        self.assertEqual(result["mimic"], dict(admissions=1, labRows=4, linkedLabs=2, noAdmissionId=1, unmatchedVisit=1))
        ep, = self.state()["episodes"]
        self.assertEqual(ep["patientAgeBand"], "未提供")
        by_code = {l["localCode"]: l for l in published_episode(ep)["lisDetails"]}
        self.assertEqual(by_code["501"]["valueAsNumber"], 0)
        self.assertEqual(by_code["501"]["abnormalFlag"], "UNKNOWN")
        self.assertEqual(by_code["502"]["valueAsConcept"], "<0.2")
        self.assertEqual(by_code["502"]["abnormalFlag"], "ABNORMAL")
        files_before = list(self.db.uploads_root.rglob("*.csv"))
        for bad in (files, {"labevents.csv": LABS.replace("31,101", "91,101")},
                    {"labevents.csv": LABS.replace("31,101", "95,102")},
                    {"labevents.csv": LABS.replace("32,101", "31,101")}):
            with self.assertRaises(ValueError):
                self.upload(bad)
        self.assertEqual(len(self.state()["episodes"][0]["lisDetails"]), 2)
        self.assertEqual(files_before, list(self.db.uploads_root.rglob("*.csv")))

    def test_compressed_encodings_and_uncertain_temporal_links(self):
        visits = HIS + "\nV02,P01,2025-01-02,复查"
        labs = ("lab_id\tpat_id_card\texam_date\tlocal_name\tval\tunit\n"
                "L1\tP01\t2025-01-01\t血糖\t-2\tmmol/L\n"
                "L2\tP01\t2024-12-18\t钠\t3.5\tmmol/L")
        self.upload({"his.csv.gz": gzip.compress(visits.encode("gb18030")),
                     "lis.tsv.gz": gzip.compress(labs.encode("utf-16"))})
        state = self.state()
        self.assertEqual([len(o["candidateEpisodeIds"]) for o in state["orphanRecords"]], [2, 2])
        self.assertEqual(sum(ep["lisMetricCount"] for ep in state["episodes"]), 0)
        with self.db.session() as db:
            values = [db.execute("SELECT val FROM raw_labs WHERE tenant_id=? AND lab_id=?",
                                 (self.tid, o["recordId"])).fetchone()[0] for o in state["orphanRecords"]]
        self.assertCountEqual(values, [-2, 3.5])
        self.assertFalse(any(ep["primaryIcd10Code"] for ep in state["episodes"]))
        self.assertIn("右肺上叶未见异常", [ep["primaryIcd10Name"] for ep in state["episodes"]])

    def test_workbook_multisheet_leading_zeroes_and_formula(self):
        book = openpyxl.Workbook()
        a = book.active
        a.append(["syxh", "id_card", "admit_date"])
        a.append([12, "CODE", dt.date(2025, 1, 2)])
        a["A2"].number_format = "00000"
        b = book.create_sheet("检验")
        b.append(["syxh", "local_name", "val", "exam_date"])
        b.append(["00012", "合成项目", 0, dt.date(2025, 1, 2)])
        def save():
            blob = io.BytesIO()
            book.save(blob)
            return blob.getvalue()
        self.upload({"records.xlsx": save()})
        with self.db.session() as conn:
            row = conn.execute("SELECT syxh,admit_date FROM raw_visits WHERE tenant_id=?", (self.tid,)).fetchone()
            self.assertEqual(tuple(row), ("00012", "2025-01-02"))
        self.assertEqual(self.state()["episodes"][0]["lisDetails"][0]["valueAsNumber"], 0)
        b["C2"] = "=1+1"
        with self.assertRaisesRegex(ValueError, "公式"):
            list(file_inputs.read_workbook(save(), ".xlsx"))
        book.close()

    def test_decompression_budget_and_bad_spreadsheets(self):
        with patch.object(file_inputs, "MAX_BYTES", 20), self.assertRaises(ValueError):
            self.upload({"a.tsv.gz": gzip.compress(b"alpha" * 6)})
        for path in ("table.csv.gz", "table.xlsx", "table.xls"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.upload({path: b"not a table"})
        self.assertFalse(any(f.is_file() for f in self.db.uploads_root.rglob("*")))

    def test_multiple_notes_one_visit_preserves_each_source(self):
        header = "syxh,patient_id,doc_date,raw_text\nV01,P01,2025-01-01,"
        self.upload({
            "his.csv": HIS,
            "first.csv": header + "𠀀初次复核，第二次复核",
            "second.csv": header + "本次报告",
            "third.csv": header + "记录正文",
        })
        ep, = self.state()["episodes"]
        notes = ep["emrNotes"]
        self.assertEqual(len({n["noteChunkId"] for n in notes}),3)
        self.assertEqual({n["deidCleanText"] for n in notes}, {"𠀀初次复核，第二次复核", "本次报告", "记录正文"})
        self.assert_no_task_table()

    def test_loose_notes_preserve_text_without_claiming_a_visit_by_filename(self):
        self.upload({
            "his.csv": HIS, "V01_01.txt": "𠀀初次复核，第二次复核",
            "V01_02.json": json.dumps({"resourceType": "DiagnosticReport", "text": {"div": "<div>本次报告</div>"}}),
            "V01_03.xml": '<ClinicalDocument><id>非正文</id><structuredBody><section><text>记录正文</text>'
                          '</section></structuredBody></ClinicalDocument>',
        })
        state = self.state()
        ep, = state["episodes"]
        self.assertEqual(ep["emrNotes"], [])
        with self.db.session() as conn:
            rows = conn.execute("""SELECT doc_id, syxh, pat_id_card, storage_rel_path, raw_text
                FROM raw_emr_docs WHERE tenant_id=?""", (self.tid,)).fetchall()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all((r["syxh"], r["pat_id_card"]) == ("", "") for r in rows))
        self.assertEqual({r["storage_rel_path"]: r["raw_text"] for r in rows}, {
            "V01_01.txt": "𠀀初次复核，第二次复核", "V01_02.json": "本次报告", "V01_03.xml": "记录正文"})
        self.assertCountEqual([r["recordId"] for r in state["orphanRecords"]], [r["doc_id"] for r in rows])
        self.assert_no_task_table()

    def test_archive_name_cannot_attach_anonymous_files(self):
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as archive:
            archive.writestr("his.csv", HIS)
            archive.writestr("unknown.txt", "待核对的合成记录")
        self.upload({"V01.zip": blob.getvalue()})
        self.assert_no_task_table()
        self.assertEqual(len(self.state()["orphanRecords"]), 1)

    def test_reject_invalid_narratives_and_unreadable_files_without_partial_import(self):
        bundle = {"resourceType": "Bundle", "entry": [{"resource": {"resourceType": "DiagnosticReport",
                                                                     "conclusion": "记录"}}] * 2}
        for path, content in (("bad.xml", '<!DOCTYPE note><note>示例</note>'), ("bad.json", json.dumps(bundle)),
                              ("bad.pdf", b"invalid"), ("bad.txt", b"hi\0there"),
                              ("bad.svg", '<svg width="10" height="10"><image href="https://example.org"/></svg>'),
                              ("bad.ndpi", b"invalid"), ("bad.svs", b"invalid")):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.upload({"his.csv": HIS, path: content})
        self.assertEqual(self.state()["episodes"], [])
        self.assertFalse(any(f.is_file() for f in self.db.uploads_root.rglob("*")))

    def test_english_header_redaction_survives_ocr_and_recheck(self):
        xml = b"""<ClinicalDocument xmlns="urn:hl7-org:v3"><recordTarget>
            <patient><name><given>Test</given><given>M</given><family>Person</family></name></patient>
            </recordTarget><structuredBody><section><text>TEST PERSON seen by Dr Example
            on February 4, 2022</text></section></structuredBody></ClinicalDocument>"""
        doc = file_inputs.extract_document(xml, ".xml")
        source = (doc + "\nReport for Test Person (MRN: 01234) issued 3-Mar 2021\n"
                  "CBCReportforTest.Person(MRN:A-123)issued3-Mar2021\n"
                  "file:///private/report name.htm\nsigned:DrTestPerson\n"
                  "subject : Example Patient effective : 09/01/2020 performer : Practitioner/015\n"
                  "Haemoglobin g/L 176\nmRNA 0.9\n2020-04-15")
        result = deidentify_clinical_text(source, date_offset_days=-5)["deid_text"]
        for forbidden in ("person", "example", "01234", "a-123", "file://", "practitioner/015",
                          "2022", "3-mar", "09/01/2020"):
            self.assertNotIn(forbidden, result.lower())
        self.assertIn("Haemoglobin g/L 176\nmRNA 0.9\n2020-04-10", result)
        self.assertEqual(result.count("[MRN_REDACTED]"), 2)
        self.assertEqual(result.count("[DATE_REDACTED]"), 4)
        self.assertEqual(deidentify_clinical_text(result, date_offset_days=0)["deid_text"], result)

    def test_device_and_fhir_references_hidden_without_removing_clinical_codes(self):
        text = ("Cardiac Pacemaker (01)00643169007222(17)160128(21)EXAMPLE123 "
                "Device/example01/_history/4 Observation/based-on Organization/4829 "
                "ServiceRequest/ab-4 Patient/abby-2 LOINC 718-7 Haemoglobin 176 g/L")
        masked = deidentify_clinical_text(text)["deid_text"]
        self.assertEqual(masked.count("[REFERENCE_REDACTED]"), 5)
        self.assertIn("Cardiac Pacemaker [DEVICE_REDACTED]", masked)
        self.assertIn("LOINC 718-7 Haemoglobin 176 g/L", masked)
        for marker in ("643169", "EXAMPLE123", "_history", "4829", "based-on", "abby-2"):
            self.assertNotIn(marker, masked)
        self.assertEqual(deidentify_clinical_text(masked)["deid_text"], masked)

    def test_independent_files_and_visits_do_not_claim_an_exact_link(self):
        self.upload({"example.txt": "独立文书", "one.dcm": dicom()})
        self.upload({"his.csv": HIS})
        episodes = self.state()["episodes"]
        self.assertCountEqual([e["alignmentMethod"] for e in episodes], ["STANDALONE", "STANDALONE", "VISIT_ONLY"])
        self.assertTrue(all(e["alignmentConfidence"] is None for e in episodes))
        image, = [p for e in episodes for p in e["pacsSeriesList"]]
        self.assertEqual(image["alignmentSource"], "STANDALONE")

    def test_pending_scan_visible_in_qc_and_resolved_only_by_review(self):
        with patch.object(file_inputs, "extract_pdf", return_value=("影像示例", 1, [1], [])):
            self.upload({"scan.pdf": b"fake pdf"})
        task, = self.state()["episodes"]
        issue, = self.state()["qcIssues"]
        self.assertEqual((issue["suggestedOperator"],issue["episodeId"]), ("REVIEW_OCR",task["episodeId"]))
        for action in ("MANUAL_FIXED","AUTO_CLEANED","QUARANTINED"):
            with self.assertRaisesRegex(ValueError, "OCR"):
                resolve_qc_issue_in_db(self.db,self.tid,issue["issueId"],action)
        self.review(task,task["emrNotes"][0]["deidCleanText"])
        self.assertEqual(self.state()["qcIssues"], [])

    def test_review_requires_exact_source_event_and_explicit_confirmation(self):
        with patch.object(file_inputs,"extract_pdf",return_value=("识别文字",1,[1],[])):
            self.upload({"scan.pdf":b"fake pdf"})
        ep, = self.state()["episodes"]
        for bad in ({"docId":"wrong"},{"episodeId":"other"},{"confirmed":False},{"revision":1},{"revision":False}):
            with self.assertRaises((ValueError,RequestError)):
                self.review(ep,"识别文字",**bad)
        self.assertTrue(self.state()["qcIssues"])

    def test_upgrade_keeps_only_exact_approved_scans_verified(self):
        with patch.object(file_inputs, "extract_pdf", return_value=("识别文字", 1, [1], [])):
            self.upload({"scan.pdf": b"synthetic pdf"})
        ep, = self.state()["episodes"]
        doc = ep["emrNotes"][0]["noteChunkId"]
        with self.db.session() as conn:
            conn.execute("CREATE TABLE annotation_tasks(tenant_id,episode_id,doc_id,stage)")
            conn.executemany("INSERT INTO annotation_tasks VALUES (?,?,?,?)", [
                ("other", ep["episodeId"], doc, "APPROVED"),
                (self.tid, "other", doc, "APPROVED"),
                (self.tid, ep["episodeId"], "other", "APPROVED"),
                (self.tid, ep["episodeId"], doc, "PENDING"),
            ])
        self.assertTrue(self.state()["qcIssues"])
        with self.db.session() as conn:
            conn.execute("UPDATE annotation_tasks SET stage='APPROVED' WHERE stage='PENDING'")
        self.assertEqual(self.state()["episodes"][0]["crossModalQcStatus"], "PASS")
        with self.db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM qc_ocr_reviews").fetchone()[0], 0)

    def test_corrected_scan_preserves_dates_and_source_and_rejects_stale_review(self):
        source = "检验项目 2024-01-10\n检验结果 <0.02"
        with patch.object(file_inputs, "extract_pdf", return_value=(source, 1, [1], [])):
            self.upload({"scan.pdf": b"synthetic pdf"})
        ep, = self.state()["episodes"]
        doc = ep["emrNotes"][0]["deidCleanText"]
        for invalid in ("", doc + " 13900001111", doc + " 2025-01-01", doc + " MRN: 12345"):
            with self.assertRaises((ValueError,RequestError)):
                self.review(ep,invalid)
        corrected = doc.replace("检验结果", "检验结果为")
        self.assertEqual(self.review(ep,corrected)["revision"],1)
        with self.assertRaises(RequestError):
            self.review(ep,corrected)
        self.assertEqual(self.state()["episodes"][0]["emrNotes"][0]["deidCleanText"],corrected)
        self.assertEqual(self.state()["episodes"][0]["crossModalQcStatus"], "PASS")
        with self.db.session() as conn:
            self.assertEqual(conn.execute("SELECT raw_text FROM raw_emr_docs WHERE tenant_id=?", (self.tid,)).fetchone()[0], source)
            self.assertEqual(conn.execute("SELECT count(*) FROM emr_ocr_corrections").fetchone()[0], 1)

    def test_blank_pdf_remains_an_attachment(self):
        writer, out = PdfWriter(), io.BytesIO()
        writer.add_blank_page(width=420, height=510)
        writer.write(out)
        result = self.upload({"blank.pdf": out.getvalue()})
        self.assertEqual(result["ingestedCounts"]["emrDocs"], 0)
        self.assert_no_task_table()

    def test_read_only_images_are_excluded_from_the_public_projection(self):
        self.upload({"image.dcm":dicom()})
        ep, = self.state()["episodes"]
        self.assertTrue(ep["pacsSeriesList"][0]["hasPixels"])
        public = published_episode(ep)
        self.assertNotIn("sourceImages", public)
        self.assertNotIn("hasPixels", public["pacsSeriesList"][0])

    def test_raster_orientation_and_extension_check(self):
        jpeg = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (43, 61), "green").save(jpeg, "JPEG", exif=exif)
        raw = jpeg.getvalue()
        slide = inspect_slide(raw, "region.jpg")
        self.assertEqual((slide["width"], slide["height"]), (61, 43))
        decoded, mime = render_slide(raw, "region.jpg", False)
        self.assertEqual(mime, "image/png")
        with Image.open(io.BytesIO(decoded)) as png:
            self.assertEqual(png.size, (61, 43))
            self.assertFalse(png.getexif())
        for suffix in ("png", "tiff", "ndpi", "svs"):
            with self.assertRaises(ValueError):
                inspect_slide(raw, "region." + suffix)

    def test_tiff_stack_preserves_16_bit_values_and_separate_page_ids(self):
        import numpy as np
        import tifffile
        levels = np.arange(3 * 64 * 80, dtype=np.uint16).reshape((3, 64, 80))
        out = io.BytesIO()
        tifffile.imwrite(out, levels, photometric="minisblack")
        raw = out.getvalue()
        result = self.upload({"stack.tif": raw})
        self.assertEqual(result["ingestedCounts"]["slides"], 3)
        pages = self.state()["episodes"][0]["sourceImages"]
        self.assertEqual([p["pageNumber"] for p in pages], [1, 2, 3])
        self.assertEqual({p["pageCount"] for p in pages}, {3})
        self.assertEqual(len({p["slideId"] for p in pages}), 3)
        for i in range(3):
            image, _ = render_slide(raw, "stack.tif", False, page_number=i + 1)
            with Image.open(io.BytesIO(image)) as frame:
                np.testing.assert_array_equal(levels[i], np.asarray(frame))
        with self.assertRaises(ValueError):
            render_slide(raw, "stack.tif", False, page_number=4)

    def test_series_requires_regular_spacing_and_one_frame_of_reference(self):
        instances = [inspect_dicom(dicom(i, 1.25 * i), f"{8-i}.ima") for i in (4, 2, 1, 3)]
        ordered, = series_groups(instances)
        self.assertEqual([f["location"] for f in ordered], [1.25, 2.5, 3.75, 5.0])
        self.assertEqual(volume_geometry(ordered), dict(sourcePlane="AXIAL", spacingBetweenSlices=1.25))
        for changed in (dict(reference="2.25.8"), dict(position=[0, 0, 5.8]), dict(frames=2),
                        dict(orientation=[0, 1, 0, 0, 0, 1])):
            self.assertIsNone(volume_geometry(ordered[:-1] + [{**ordered[-1], **changed}]))
        with self.assertRaises(ValueError):
            list(series_groups([ordered[0], ordered[0]]))

    def test_mr_mosaic_is_a_composite_not_a_physical_slice(self):
        items = [inspect_dicom(dicom(i, i * 1.25), f"{i}.ima") for i in range(1, 5)]
        # Regular-looking position tags cannot make a set of tiled images into a 3D stack.
        items[0]["hdr"]["imageType"] = "['ORIGINAL', 'PRIMARY', 'M', 'ND', 'MOSAIC']"
        with self.assertRaisesRegex(ValueError, "拼接图"):
            list(series_groups(items))
        for item in items:
            item["hdr"]["imageType"] = items[0]["hdr"]["imageType"]
        ordered, = series_groups(items)
        self.assertIsNone(volume_geometry(ordered))
        self.assertTrue(is_mosaic(ordered[0]["hdr"]))

    def test_damaged_middle_frame_fails_before_any_rows_are_committed(self):
        raw = dicom()
        ds = pydicom.dcmread(io.BytesIO(raw))
        ds.NumberOfFrames = 3
        ds.PixelData *= 3
        ds.compress(pydicom.uid.RLELossless)
        frames = list(pydicom.encaps.generate_frames(ds.PixelData, number_of_frames=3))
        ds.PixelData = pydicom.encaps.encapsulate([frames[0], b"corrupted", frames[2]])
        damaged = io.BytesIO()
        ds.save_as(damaged, enforce_file_format=True)
        with self.assertRaisesRegex(ValueError, "DICOM"):
            self.upload({"his.csv": HIS, "bad.dcm": damaged.getvalue()})
        self.assertFalse(self.state()["episodes"])
        with self.assertRaisesRegex(ValueError, "512 MiB"):
            inspect_dicom(raw, "large.ima", remaining=1)

    def test_contrast_and_concordant_chest_metadata_reach_the_protocol(self):
        ds = pydicom.dcmread(io.BytesIO(dicom()))
        ds.BodyPartExamined = ""
        ds.SeriesDescription = "3MM"
        ds.StudyDescription = "CT PE CHEST"
        ds.ProtocolName = "PE/Thorax"
        ds.ContrastBolusAgent = "CONTRAST"
        def encoded():
            stream = io.BytesIO()
            ds.save_as(stream, enforce_file_format=True)
            return stream.getvalue()
        self.upload({"ct.dcm": encoded()})
        series, = self.state()["episodes"][0]["pacsSeriesList"]
        self.assertEqual(series["bodyPartStdName"], "胸部")
        self.assertEqual(series["contrastPhase"], "CONTRAST_UNSPECIFIED")
        self.assertNotIn("PLAIN", series["stdProtocolCode"])
        ds.StudyDescription = "CT CHEST ABDOMEN"
        self.assertFalse(inspect_dicom(encoded(), "mixed.dcm")["anatomy"])
        ds.BodyPartExamined = "ABDOMEN"
        self.assertEqual(inspect_dicom(encoded(), "abd.dcm")["anatomy"], "ABDOMEN")

    def test_studies_series_frames_and_viewer_scope(self):
        from app.imaging import browse
        files = {}
        # Two exams on the same date. Keep four instances in three series.
        for i, study, series in [(1,1,1),(2,1,2),(3,1,1),(4,2,3)]:
            ds = pydicom.dcmread(io.BytesIO(dicom(i, float(i))))
            ds.StudyInstanceUID = f"2.25.4001{study}"
            ds.SeriesInstanceUID = f"2.25.4002{series}"
            if series==3:
                ds.Modality = "MR"
                ds.SeriesDescription = "MPR Collection"
            out = io.BytesIO()
            ds.save_as(out, enforce_file_format=True)
            files[f"{i}.dcm"] = out.getvalue()
        self.upload(files)
        actor = Actor("test","OPERATOR","核对员")
        with self.db.request_transaction(actor) as conn:
            ctl = Controls(self.db,conn,self.tid,actor)
            all_data = browse(ctl,{})
            self.assertEqual(all_data["counts"],dict(exams=2,series=3,stored=3,multi=1,slides=0))
            multi, = browse(ctl,{"modality":"multi"})["table"]["rows"]
            self.assertEqual(sorted(s["frames"] for s in multi["series"]),[1,2])
            self.assertFalse(multi["journey"])
            focus = dict(episodeId=multi["episode"],seriesKey=multi["series"][1]["seriesKey"])
            self.assertEqual(browse(ctl,focus)["table"]["rows"],[multi])
            for bad in (dict(focus,episodeId="other"),dict(focus,seriesKey="missing")):
                self.assertEqual(browse(ctl,bad)["table"]["rows"],[])
            self.assertNotIn("studyInstanceUid",str(multi))
            self.assertNotIn("seriesInstanceUid",str(multi))
            self.assertEqual(browse(ctl,{"modality":"SEG"})["table"]["total"],0)
            self.assertEqual(browse(ctl,{"page":99,"size":1})["table"]["page"],2)
            from app.records import handle
            from app.imaging import sources, source_for
            panel = handle(ctl,"POST /records",dict(view="series",layout="preview",size=1,includeBlocked=True))
            self.assertEqual(1,len(panel["rows"]))
            self.assertEqual(2,panel["gallery"]["table"]["total"])
            self.assertEqual(all_data["counts"],panel["gallery"]["counts"])
            # A CT search must not match the letters in MR's "Collection".
            for query,expected in (("ct",2),("MR",1),("Collection",1)):
                found = handle(ctl,"POST /records",dict(view="series",layout="preview",query=query,includeBlocked=True))
                self.assertEqual(expected,found["total"])
                self.assertEqual(expected,found["gallery"]["counts"]["series"])
            e = dict(episodeId=multi["episode"],personId="a")
            s = dict(imageOccurrenceId=focus["seriesKey"],studyDateShifted="2020-01-01",modalityCode="MR",
                     instanceSliceCount=2,hasPixels=True)
            live = sources([dict(e,pacsSeriesList=[s])])
            self.assertEqual(s,source_for(live,e,s))
            self.assertFalse(source_for(live,dict(e,personId="b"),s))
            self.assertFalse(source_for(live,e,dict(s,instanceSliceCount=3)))

    def test_incomplete_dicom_series_rejects_batch_before_linking(self):
        raw = dicom()
        ds = pydicom.dcmread(io.BytesIO(raw))
        index = ("syxh,study_date,study_uid,series_uid,slice_count\n"
                 f"V01,2025-01-01,{ds.StudyInstanceUID},{ds.SeriesInstanceUID},")
        with self.assertRaisesRegex(ValueError, "帧数"):
            self.upload({"his.csv": HIS, "pacs.csv": index + "2", "image.dcm": raw})
        self.assertFalse(self.state()["episodes"])
        self.upload({"his.csv": HIS, "pacs.csv": index, "image.dcm": raw})
        self.assertEqual(self.state()["episodes"][0]["pacsSeriesList"][0]["instanceSliceCount"], 1)

    def test_index_matches_existing_visit_and_preview(self):
        self.upload({"his.csv": HIS})
        raw = dicom()
        ds = pydicom.dcmread(io.BytesIO(raw))
        index = ("syxh,pat_id_card,study_date,study_uid,series_uid,modality,slice_count\n"
                 f"V01,P01,2025-01-01,{ds.StudyInstanceUID},{ds.SeriesInstanceUID},CT,1")
        self.upload({"pacs.csv": index, "image.dicom": raw})
        ep, = self.state()["episodes"]
        series, = ep["pacsSeriesList"]
        self.assertTrue(series["hasPixels"])
        self.assertEqual(series["instanceSliceCount"],1)
        self.assertNotIn("imageFeatures",ep)
        self.assert_no_task_table()


if __name__ == "__main__":
    unittest.main()
