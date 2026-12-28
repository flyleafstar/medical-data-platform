"""Offline regression tests. Fixtures contain no real study members."""
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

import numpy as np
from PIL import Image
import pydicom
from pydicom.uid import ExplicitVRLittleEndian, MRImageStorage, generate_uid

import test_research_governance as gov
from test_research_governance import A, B, OP, VIEW
from app import oncology_service as svc
from app.oncology_ispy import MEASUREMENTS, cache_path, frame_info, frame_layout, import_ispy, render_frame, series_record
from app.oncology_msk import band, flags_for, packed, read_rows, read_samples
from app.oncology_schema import PHASES, SCHEMA, partitions


class LogicTests(unittest.TestCase):

    def test_ispy_requires_mr_not_seg_and_complete_followup_but_allows_zeros(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(SCHEMA)
        keys = (1, 2, 3)
        names = iter(("ok", "mask-only", "missing-event"))
        clinical = {k: dict.fromkeys(MEASUREMENTS, 0) for k in keys}
        outcomes = {k: {"PCR": 0, "RFS": 0, "rfs_ind": 0} for k in keys}
        outcomes[3]["rfs_ind"] = None
        scans = {}
        for k in keys:
            scans[k] = {}
            for phase in PHASES:
                mod = "SEG" if k == 2 and phase == "T2" else "MR"
                scans[k][phase] = [(phase, mod, "scan", 1, f"{k}-{phase}", "verified",
                                    b"hash", 1, 16, 16, '{"sex":["F"]}')]
        with patch("app.oncology_ispy.clinical_tables", return_value=(clinical, outcomes)), \
                patch("app.oncology_ispy.read_series", return_value=(scans, {"series":12})):
            stats = import_ispy(Path("."), Path("."), db, "test", lambda: next(names))
        self.assertEqual(stats["fourPhasePatients"], 2)
        self.assertEqual(stats["measurementsAndOutcome"], 2)
        self.assertEqual(stats["fourPhaseWithOutcome"], 1)
        observed = dict(db.execute("SELECT ref, issues FROM oncology_patients"))
        self.assertEqual(observed, {"ok": "", "mask-only": "LD_WITHOUT_PHASE", "missing-event": "MISSING_RFS"})
        self.assertEqual(db.execute("SELECT ref FROM oncology_patients WHERE has_path AND has_all_phases").fetchall(),
                         [("ok",)])
    def test_temporal_eligibility_requires_different_days_and_named_drug(self):
        case = {"diagnosis": [[-3]], "treatment": [[-3, 0, None, "X"], [0, 0, None, None]],
                "progression": [[-1, "Y"], [1, "N"]]}
        self.assertEqual(flags_for(case)[5:7], (False, 0))
        case["treatment"].append([1, 2, None, "X"])
        self.assertEqual(flags_for(case)[5:7], (False, 0))
        case["progression"].append([2, "Indeterminate"])
        self.assertEqual(flags_for(case)[5:7], (True, 0))
        case["progression"].extend([[3, "N"], [3, "Y"], [4, "Y"]])
        self.assertEqual(flags_for(case)[5:7], (True, 2))
        del case["diagnosis"]
        self.assertEqual(flags_for(case)[5:7], (False, 0))

    def test_unmapped_sample_invalid_columns_and_age(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sample = folder / "data_clinical_sample.txt"
            sample.write_text("PATIENT_ID\tSAMPLE_ID\nunknown\tS1\n")
            with self.assertRaisesRegex(ValueError, "归属"):
                read_samples(folder, {"fake"}, {})
            for text in ("X\tX\n", "X\tY\nshort\n"):
                sample.write_text(text)
                with self.assertRaises(ValueError):
                    list(read_rows(folder, "clinical_sample", {}))
        self.assertEqual([band(v) for v in (None, 76.4, 90)], ["未提供", "70–79", "80+"])
        with self.assertRaises(ValueError):
            band(-20)

    def test_study_partition_independent_of_order_and_multicancer_membership(self):
        group = {str(k): {"NSCLC"} for k in range(100)}
        original = partitions(group)
        group["0"].add("COLON")
        self.assertEqual(original, partitions(dict(reversed(group.items()))))
        self.assertEqual([list(original.values()).count(k) for k in ("TRAIN", "VAL", "TEST")], [70, 15, 15])
        with self.assertRaises(ValueError):
            partitions({"a": set()})

    def test_mixed_frame_sizes_and_rgb_secondary_capture(self):
        planes = [[256, 256, 2, 1], [512, 512, 1, 1], [480, 380, 2, 3]]
        row = dict(frames=5, instances=3, rows=256, cols=256)
        row["layout"] = json.dumps(frame_layout(planes, row))
        self.assertEqual(frame_info(row, 2), (0, 1, 256, 256, False))
        self.assertEqual(frame_info(row, 3), (1, 0, 512, 512, False))
        self.assertEqual(frame_info(row, 4), (2, 0, 480, 380, True))
        self.assertEqual(frame_info(row, 5), (2, 1, 480, 380, True))
        with self.assertRaises(ValueError):
            frame_layout(planes[:-1], row)
        with self.assertRaises(ValueError):
            frame_info(row, 6)

    def test_mr_content_survives_repacking_but_changed_slice_is_refused(self):
        meta = pydicom.dataset.FileMetaDataset()
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds = pydicom.dataset.FileDataset(None, {}, file_meta=meta, preamble=bytes(128))
        ds.PatientID, ds.Modality = "SYNTHETIC", "MR"
        ds.add_new((0x0011, 0x1010), "LO", "SECRET_PRIVATE")
        ds.SOPClassUID, ds.SOPInstanceUID = MRImageStorage, generate_uid()
        ds.Rows, ds.Columns, ds.SamplesPerPixel = 3, 4, 1
        ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 0
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.PixelData = (np.arange(12, dtype="<u2") * 1000).tobytes()
        buf = io.BytesIO()
        ds.save_as(buf, enforce_file_format=True)
        data = buf.getvalue()
        hashes = hashlib.sha256(data).digest()
        row = dict(tenant_id="A", exam="study", series_key="test", instances=1, frames=1, modality="MR", rows=3, cols=4, archive="a"*36, layout="{}",
                   checksum=hashlib.sha256(hashes).hexdigest(), frame_hashes=hashes)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            file = cache_path(folder, row["archive"])
            file.parent.mkdir()
            with self.assertRaises(ValueError):
                series_record(folder, row["archive"], 0, {})
            images = []
            for year in (2001, 2022):
                with ZipFile(file, "w") as z:
                    z.writestr(ZipInfo("0000.dcm", (year, 1, 1, 0, 0, 0)), data)
                png = render_frame(folder, row, 1)
                self.assertEqual(Image.open(io.BytesIO(png)).size, (4, 3))
                self.assertNotIn(b"SYNTHETIC", png)
                images.append(png)
            self.assertEqual(*images)
            raw = render_frame(folder, row, 1, dicom=True)
            received = pydicom.dcmread(io.BytesIO(raw))
            np.testing.assert_array_equal(received.pixel_array, ds.pixel_array)
            self.assertEqual(received.BitsAllocated, 16)
            self.assertNotIn("PatientID", received)
            self.assertNotIn(b"SECRET_PRIVATE", raw)
            self.assertNotIn(ds.SOPInstanceUID.encode(), raw)
            second = pydicom.dcmread(io.BytesIO(render_frame(folder, dict(row, series_key="other"), 1, dicom=True)))
            self.assertEqual(second.StudyInstanceUID, received.StudyInstanceUID)
            self.assertNotEqual(second.SeriesInstanceUID, received.SeriesInstanceUID)
            self.assertNotEqual(raw, render_frame(folder, dict(row, tenant_id="B"), 1, dicom=True))
            for frame in (0, 2):
                with self.assertRaises(ValueError):
                    render_frame(folder, row, frame)
            with ZipFile(file, "w") as z:
                z.writestr("0000.dcm", data[:-1]+b"X")
            with self.assertRaisesRegex(ValueError, "实例摘要"):
                render_frame(folder, row, 1)
            with self.assertRaisesRegex(ValueError, "实例摘要"):
                render_frame(folder, row, 1, dicom=True)


def synthetic_msk(root, conn, tid, make_ref):
    for i in range(3):
        ref = make_ref()
        payload = packed({"profile": {"osMonths": 5}, "events": {"diagnosis": [[-3]], "progression": [[2, "N"]]},
                          "samples": []})
        row = (tid, ref, "Female", "50–59", "II", "LIVING", 2, 1, 1, 1, 0, 0, 1, 1, i, 0, "", payload,
               ("TRAIN", "VAL", "TEST")[i])
        conn.execute("INSERT INTO oncology_patients VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
        conn.execute("INSERT INTO oncology_members VALUES (?,?,?,?,?)",
                     (tid, ref, "NSCLC", "synthetic", "|EGFR|" if i == 2 else ""))
    return {"patients": 3, "events": 6, "files": {"fixture.txt": 3}}


class OncologyHttpTests(unittest.TestCase):
    api = gov.ResearchApiTests.api

    def setUp(self):
        gov.ResearchApiTests.setUp(self)
        self.tid = self.api(OP, "/workspaces", {"hospitalName": "离线合成肿瘤测试", "withSampleCases": False})["tenantId"]
        OncologyHttpTests.prepare_study(self)

    def prepare_study(self):
        folder = self.svc.db.uploads_root.parent / "test-cache"
        self.file = folder / "sources/msk/fixture.txt"
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"synthetic-study-only")
        manifest = folder / "index.json"
        manifest.write_text(json.dumps([{"file": "msk/fixture.txt", "size": self.file.stat().st_size,
                                         "sha256": hashlib.sha256(self.file.read_bytes()).hexdigest()}]))
        self.enterContext(patch.multiple(svc, CACHE=folder, MANIFEST=manifest, import_msk=synthetic_msk))

    def call(self, who, path, body=None, **kw):
        return self.api(who, path, body, tid=self.tid, **kw)

    def version(self):
        return self.call(OP, "/release")["version"]

    def load(self):
        stats = self.call(OP, "/oncology/import", {"study": "msk"})
        self.assertEqual(stats["patients"], 3)
        return self.call(OP, "/oncology/search", {})["patients"][0]["ref"]

    def test_trace_keeps_the_source_cohort(self):
        ref = self.load()
        with self.svc.db.session() as c:
            c.execute("UPDATE oncology_members SET cohort='BREAST' WHERE tenant_id=? AND ref=?", (self.tid, ref))
        for batch in self.call(OP, "/batches")["items"]:
            if batch["step"] == "ingest" or batch["cohort"] == "BREAST":
                body = dict(id=batch["id"], view="rows", query=ref)
                row, = self.call(OP, "/batches/evidence", body)["rows"]
                self.assertEqual(row["case"]["cohort"], "BREAST")
                found = self.call(OP, "/oncology/search", {"filters": dict(ref=ref, cohort=row["case"]["cohort"])})
                self.assertEqual(found["patients"][0]["ref"], ref)

    def test_only_empty_workspace_editor_and_fixed_source(self):
        self.api(OP, "/oncology/import", {"study": "msk"}, status=409)
        self.call(A, "/oncology/import", {"study": "msk"}, status=403)
        for bad in ({"study": "msk", "path": "other"}, {"study": []}, {}, {"study": "unknown"}):
            self.call(OP, "/oncology/import", bad, status=400)
        self.load()
        for actor, expected in ((OP, 3), (VIEW, 0)):
            workspace = next(w for w in self.call(actor, "/workspaces") if w["tenantId"] == self.tid)
            self.assertEqual(workspace["caseCount"], expected)
        self.call(OP, "/oncology/import", {"study": "msk"}, status=409)
        self.call(OP, "/ingestion/upload", {}, status=403)
        self.call(VIEW, "/oncology/summary", status=403)
        files = list(self.svc.db.uploads_root.rglob("fixture.txt"))
        self.assertEqual(len(files), 1)
        self.assertNotIn(self.file.read_bytes(), files[0].read_bytes())
        self.assertEqual(self.svc.db.upload_store.read(files[0]), self.file.read_bytes())

    def test_preparation_is_readonly_editor_only_and_rechecks_exact_bytes(self):
        route = "/oncology/preparation/msk"
        before = self.version()
        for who in (VIEW, A):
            self.call(who, route, status=403)
        raw = self.file.read_bytes()
        self.file.write_bytes(b"")
        self.assertEqual(self.call(OP, route), {"study":"msk", "files":0, "total":1, "ready":False})
        self.file.write_bytes(b"x"*len(raw))
        self.assertTrue(self.call(OP, route)["ready"])
        self.call(OP, "/oncology/import", {"study":"msk"}, status=400)
        self.assertEqual(self.version(), before)
        self.file.write_bytes(raw)
        self.load()
        self.call(OP, route, status=409)

    def test_study_batches_use_patient_progress_and_fixed_partition(self):
        ref = self.load()
        self.call(VIEW, "/batches", status=403)
        op = lambda path, data=None, **kw: self.call(OP, "/batches" + path, data, **kw)
        self.assertEqual({i["step"] for i in op("")["items"]},{"ingest","govern"})
        batch = next(i for i in op("")["items"] if i["step"]=="govern" and i["cohort"]=="NSCLC")
        self.assertEqual(batch["counts"]["cases"],3)
        op("/queue", {"kind":"text"},status=410)
        receipt = op("/create", {"step": "dataset", "name": "病程验收", "versionTag": "v1", "version": self.version(),
                     "parents": [{k: batch[k] for k in ("revision", "signature", "id")}]})
        ds, = self.call(OP, "/datasets")
        self.assertEqual(ds["datasetId"], receipt["id"])
        self.assertIn(ref,ds["episodeIds"])
        self.assertEqual(len(ds["episodeIds"]),3)
        self.assertNotIn("markedPatients",ds["stats"])
        self.assertEqual(ds["filterCriteria"]["cohort"], "NSCLC")
        self.assertEqual(ds["splitConfig"]["strategy"], "STUDY_PATIENT")
        self.assertEqual(set(ds["episodeIds"]),set(ds["splits"]))
        self.assertLessEqual(set(ds["splits"].values()),{"TRAIN","VAL","TEST"})

    def test_wrong_input_and_partial_import_roll_back(self):
        original = self.file.read_bytes()
        self.file.write_bytes(b"x" * len(original))
        self.call(OP, "/oncology/import", {"study": "msk"}, status=400)
        self.file.write_bytes(original)
        def bad(*args):
            synthetic_msk(*args)
            raise ValueError("模拟解析过程中断")
        with patch.object(svc, "import_msk", bad):
            self.call(OP, "/oncology/import", {"study": "msk"}, status=400)
        self.assertFalse(list(self.svc.db.uploads_root.rglob("fixture.txt")))
        self.assertEqual(self.version(), 1)
        self.load()

    def test_cohort_gene_criteria_and_authorization(self):
        ref = self.load()
        for bad in ({"filters": {"cohort": "ISPY"}}, {"page": 0}, {"pageSize": 101},
                    {"filters": {"gene": "*"}}, {"filters": {"criteria": ["unknown"]}}):
            self.call(OP, "/oncology/search", bad, status=400)
        for gene, n in (("EGFR", 1), ("egfr", 1), ("EGF", 0)):
            res = self.call(OP, "/oncology/search", {"filters": {"gene": gene}})
            self.assertEqual(res["stats"]["total"], n)
        mark = {"ref": ref, "target": "diagnosis.0", "tag": "TEST", "version": self.version()}
        for role in (A,OP,VIEW):
            self.call(role, "/oncology/annotations", mark, status=410)
        self.call(OP,"/oncology/annotations",mark,method="DELETE",status=410)
        self.assertNotIn("annotations",self.call(OP, "/oncology/patients/"+ref))
        self.assertNotIn("tags",self.call(OP, "/oncology/summary"))
        self.call(OP,"/oncology/search",{"filters":{"criteria":["marked"]}},status=400)

    def test_dataset_browser_is_bound_to_frozen_members_and_split(self):
        self.load()
        all_ids = {p["ref"] for p in self.call(OP, "/oncology/search", {})["patients"]}
        ds = self.call(OP, "/oncology/datasets", {"name": "纵向数据集", "versionTag": "v2", "version": self.version(),
                                                "filters": {"criteria": ["repeat"]}})
        scope = {"datasetId": ds["datasetId"]}
        member = ds["episodeIds"][0]
        self.call(OP, "/oncology/search", {**scope, "layout":"preview"}, status=400)
        self.call(VIEW, "/oncology/search", scope, status=403)
        self.call(OP, "/oncology/search", {"datasetId": "missing"}, status=404)
        self.call(OP, "/oncology/search", {**scope, "filters": {"cohort": "OTHER"}}, status=400)
        self.call(A, "/release/publish", {"comment": "验收", "version": self.version()})
        self.call(VIEW, "/oncology/search", {**scope,"layout":"preview"}, status=403)
        for actor in (OP, VIEW):
            result = self.call(actor, "/oncology/search", scope)
            self.assertEqual([item["ref"] for item in result["patients"]], [member])
            self.assertEqual(result["patients"][0]["split"], "TEST")
            self.assertEqual(self.call(actor, "/oncology/search", {**scope, "split": "TRAIN"})["stats"]["total"], 0)
            record = {**scope, "ref": member}
            self.assertEqual(self.call(actor, "/oncology/record", record)["ref"], member)
            self.call(actor, "/oncology/record", {**record, "split": "TRAIN"}, status=404)
            self.call(actor, "/oncology/record", {**scope, "ref": next(iter(all_ids - {member}))}, status=404)

    def test_frozen_study_record_filters_and_export_survive_source_update(self):
        ref = self.load()
        ds = self.call(OP,"/oncology/datasets", {"name":"留存病程","versionTag":"A","version":self.version()})
        scope = {"datasetId":ds["datasetId"]}
        record = {**scope,"ref":ref}
        old = self.call(OP,"/oncology/record",record)
        with self.svc.db.session() as db:
            db.execute("UPDATE oncology_patients SET stage='CHANGED' WHERE ref=?", (ref,))
        self.assertEqual(self.call(OP, "/oncology/record",record),old)
        self.assertEqual(self.call(OP, "/oncology/search", {**scope,"filters":{"stage":"CHANGED"}})["stats"]["total"],0)
        new = self.call(OP,"/snapshots/freeze",{**scope,"versionTag":"B","version":self.version()})
        self.assertEqual(self.call(OP,"/snapshots/compare",{**scope,"targetId":new["datasetId"]})["changed"],1)
        self.assertEqual(self.call(OP,"/oncology/record",{**record,"datasetId":new["datasetId"]})["stage"],"CHANGED")
        self.call(A,"/release/publish",{"comment":"复核快照","version":self.version()})
        export = self.call(VIEW,"/exports",{**scope,"format":"jsonl","purpose":"重现早期病程","maxDownloads":1,"expiresInHours":1})
        for who in (A,B):
            self.call(who,"/exports/"+export["id"]+"/review",{"decision":"APPROVE","comment":"复核病程"})
        self.assertNotIn(b"CHANGED", self.call(VIEW,"/exports/"+export["id"]+"/download",{}))

    def test_saved_versions_publish_double_review_quota_and_revocation(self):
        ref = self.load()
        def save(criteria, tag, status=200):
            return self.call(OP, "/oncology/datasets", {"name": "测试", "versionTag": tag, "version": self.version(),
                                                        "filters": {"criteria": criteria}}, status=status)
        all_rows = save([], "v1")
        before = self.version()
        save(["repeat"], "V1", status=409)
        self.assertEqual(self.version(), before)
        subset = save(["repeat"], "v2")
        self.assertEqual(len(subset["episodeIds"]), 1)
        self.assertTrue(set(subset["splits"].items()) <= set(all_rows["splits"].items()))
        self.call(A, "/release/publish", {"comment": "验收", "version": self.version()})
        self.assertFalse(self.call(VIEW, "/oncology/summary")["manifest"])
        self.assertEqual(self.call(VIEW, "/oncology/patients/" + ref)["ref"], ref)
        for i in range(2):
            receipt = self.call(VIEW, "/exports", {"datasetId": subset["datasetId"], "purpose": "合成数据测试",
                                                   "format": "zip", "expiresInHours": 1, "maxDownloads": 1})
            path = "/exports/" + receipt["id"]
            decision = {"decision": "APPROVE", "comment": "仅验收"}
            self.call(A, path + "/review", decision)
            self.call(A, path + "/review", decision, status=403)
            self.call(B, path + "/review", decision)
            if not i:
                raw = self.call(VIEW, path + "/download", {})
                with ZipFile(io.BytesIO(raw)) as archive:
                    self.assertEqual(json.loads(archive.read("manifest.json"))["patients"], 1)
                    self.assertEqual(json.loads(archive.read("patients.jsonl"))["split"], "TEST")
                self.call(VIEW, path + "/download", {}, status=403)
            else:
                self.call(B, "/release/revoke", {"comment": "撤回", "version": self.version()})
                self.call(VIEW, path + "/download", {}, status=409)
                self.call(VIEW, "/oncology/patients/" + ref, status=403)
        self.assertTrue(self.call(B, "/audit/verify")["valid"])
