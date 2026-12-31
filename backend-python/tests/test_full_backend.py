"""医生多模态科研数据库全栈后端端到端单元测试（SQLite持久化 + 上传 + 融合 + 质控 + 数据集导出）."""

from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from uuid import uuid4

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.dicom_pathology_utils import (  # noqa: E402
    build_dicom_part10_bytes, parse_dicom_part10_pixels, read_dicom_header_summary,
)
from app.dataset_service import (  # noqa: E402
    create_research_dataset,
    export_dataset_artifact,
    list_research_datasets,
)
from app.fusion_service import resolve_qc_issue_in_db, save_manual_fusion_link  # noqa: E402
from app.ingestion_service import build_sample_research_zip, ingest_uploaded_files, preview_csv_headers_with_ai  # noqa: E402
from app.search_service import execute_multimodal_search  # noqa: E402
from app.server import ResearchPlatformService  # noqa: E402


class TestDoctorResearchPlatformBackend(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_path = Path(self._tmp.name)
        self.db_path = tmp_path / "research.db"
        self.uploads_dir = tmp_path / "uploads"
        self.svc = ResearchPlatformService(db_path=self.db_path, uploads_root=self.uploads_dir)
        self.tid = "HOSP_FIRST_AFFILIATED"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_workspace_creation_and_isolation(self) -> None:
        ws = self.svc.create_workspace({"hospitalName": "张医生甲状腺专病科研库", "ownerName": "张主任", "withSampleCases": False})
        self.assertTrue(ws["tenantId"].startswith("DOC_DB_"))
        self.assertEqual(ws["caseCount"], 0)

        # 新库初始为空，不影响默认科研库
        new_state = self.svc.get_bootstrap_state(ws["tenantId"])
        self.assertEqual(len(new_state["episodes"]), 0)
        default_state = self.svc.get_bootstrap_state(self.tid)
        self.assertEqual(len(default_state["episodes"]), 6)

    def test_real_zip_upload_persistence_and_ai_header_preview(self) -> None:
        preview = preview_csv_headers_with_ai(
            headers=["就诊号", "患者姓名", "身份证号", "科室", "入院日期", "主诊断", "自定义分组"],
            sample_rows=[{"就诊号": "ZY01", "患者姓名": "王某", "身份证号": "310104196501011234", "科室": "胸外科", "入院日期": "2026-12-01", "主诊断": "右肺上叶恶性肿瘤", "自定义分组": "实验组A"}],
        )
        self.assertEqual(preview["detectedDomain"], "HIS")
        self.assertGreaterEqual(len(preview["mappings"]), 6)

        zip_bytes = build_sample_research_zip()
        batch = ingest_uploaded_files(
            db=self.svc.db,
            tenant_id=self.tid,
            file_items=[{"name": "doctor_sample.zip", "relative_path": "doctor_sample.zip", "bytes": zip_bytes, "size": len(zip_bytes)}],
            package_name="doctor_sample.zip",
            source_type="UPLOAD_ZIP",
        )
        self.assertEqual(batch["ingestedCounts"]["visits"], 1)
        self.assertEqual(batch["ingestedCounts"]["labs"], 2)
        self.assertEqual(batch["ingestedCounts"]["emrDocs"], 1)
        self.assertEqual(batch["ingestedCounts"]["pacsSeries"], 1)
        self.assertEqual(batch["ingestedCounts"]["frames"], 5)
        self.assertEqual(batch["ingestedCounts"]["slides"], 1)
        self.assertEqual(batch["fileCount"], 11)
        self.assertGreaterEqual(len(batch["unmappedColumns"]), 2)

        # 重建 Service 验证 SQLite 持久化不会丢失数据
        svc2 = ResearchPlatformService(db_path=self.db_path, uploads_root=self.uploads_dir)
        state2 = svc2.get_bootstrap_state(self.tid)
        self.assertEqual(len(state2["episodes"]), 9)
        self.assertEqual(sum("HIS" in e["modalitiesBitmap"] for e in state2["episodes"]), 7)
        uploaded = [e for e in state2["episodes"] if e["batchId"] == batch["batchId"]]
        self.assertEqual(len(uploaded), 3)
        uploaded_ep, = [e for e in uploaded if e["rawSyxh"] == "DR_ZY20261201"]
        self.assertEqual(set(uploaded_ep["modalitiesBitmap"]), {"HIS", "LIS"})
        self.assertEqual(uploaded_ep["alignmentMethod"], "EXACT_APPLY_NO")
        self.assertEqual(uploaded_ep["lisMetricCount"], 1)
        pacs, = [e for e in uploaded if e["modalitiesBitmap"] == ["PACS"]]
        self.assertEqual(pacs["alignmentMethod"], "STANDALONE")
        series, = pacs["pacsSeriesList"]
        self.assertTrue(series["hasPixels"])
        self.assertEqual(series["instanceSliceCount"], 5)

        # 文件名含就诊号不构成同源证据。切片独立，散装文书留作未关联记录。
        slide, = [e for e in uploaded if e["modalitiesBitmap"] == ["PATHOLOGY"]]
        self.assertEqual(slide["alignmentMethod"], "STANDALONE")
        self.assertEqual(slide["modalitiesBitmap"], ["PATHOLOGY"])
        self.assertEqual(slide["pathologySlideCount"], 1)
        self.assertNotEqual(slide["personId"], uploaded_ep["personId"])
        doc, lab = sorted((r for r in state2["orphanRecords"] if r["batchId"] == batch["batchId"]),
                          key=lambda r: r["modality"])
        self.assertEqual((lab["modality"], lab["candidateEpisodeIds"]), ("LIS", [uploaded_ep["episodeId"]]))
        self.assertEqual((doc["modality"], doc["candidateEpisodeIds"]), ("EMR", []))

    def test_dicom_patient_id_cannot_be_replaced_by_another_key(self):
        patient, visit, inpatient = ("P" + uuid4().hex, "V" + uuid4().hex, "Z" + uuid4().hex)
        his = ("syxh,zyhm,id_card,dept_name,admit_date,discharge_date\n"
               f"{visit},{inpatient},{patient},心内科,2034-04-05,2034-04-08\n")

        def upload(key):
            dcm = build_dicom_part10_bytes(person_id=key, rows=32, cols=32)
            self.assertEqual(read_dicom_header_summary(dcm)["patientId"], key)
            files = [{"name": "his.csv", "bytes": his.encode()}, {"name": "one.dcm", "bytes": dcm}]
            return ingest_uploaded_files(self.svc.db, self.tid, files, package_name="原片归属核对")

        for name, wrong in (("就诊号", visit), ("住院号", inpatient), ("大小写", patient.lower()), ("空号", "")):
            with self.subTest(key=name), self.assertRaisesRegex(ValueError, "DICOM 患者编号"):
                upload(wrong)
        with self.svc.db.session() as conn:
            for table in ("raw_visits", "raw_pacs_series"):
                self.assertIsNone(conn.execute(f"SELECT 1 FROM {table} WHERE tenant_id=? AND syxh=?",
                                               (self.tid, visit)).fetchone())
        batch = upload(patient)
        with self.svc.db.session() as conn:
            row, = conn.execute("SELECT syxh, pat_id_card FROM raw_pacs_series WHERE tenant_id=? AND batch_id=?",
                                (self.tid, batch["batchId"]))
            self.assertNotEqual(row["syxh"], visit)
            from app.crypto_utils import sm3_hex
            asset_key = "DICOM_" + sm3_hex(f"{batch['batchId']}|{patient}")
            self.assertEqual(row["pat_id_card"], asset_key)
            asset, = conn.execute("SELECT channel,id_card FROM raw_visits WHERE tenant_id=? AND syxh=?",
                                  (self.tid, row["syxh"]))
            self.assertEqual(tuple(asset), ("ASSET", asset_key))

    def test_manual_orphan_fusion_and_qc_fix(self) -> None:
        st0 = self.svc.get_bootstrap_state(self.tid)
        # 两条独立记录未自动挂接。
        orphan_ids = {o["recordId"] for o in st0["orphanRecords"]}
        self.assertIn("LAB_ORPHAN_01", orphan_ids)
        self.assertIn("PACS_ORPHAN_01", orphan_ids)

        ep_lu = next(e for e in st0["episodes"] if e["rawSyxh"] == "ZY202610001")
        initial_lis = ep_lu["lisMetricCount"]
        initial_pacs = len(ep_lu["pacsSeriesList"])

        # 手动挂接孤儿检验与孤儿随访 CT 到陆振华事件包
        res1 = save_manual_fusion_link(self.svc.db, self.tid, ep_lu["episodeId"], "LIS", "LAB_ORPHAN_01", "LINK")
        res2 = save_manual_fusion_link(self.svc.db, self.tid, ep_lu["episodeId"], "PACS", "PACS_ORPHAN_01", "LINK")
        ep_after = next(e for e in res2["episodes"] if e["episodeId"] == ep_lu["episodeId"])
        self.assertEqual(ep_after["lisMetricCount"], initial_lis + 1)
        self.assertEqual(len(ep_after["pacsSeriesList"]), initial_pacs + 1)
        self.assertNotIn("LAB_ORPHAN_01", {o["recordId"] for o in res2["orphanRecords"]})

        # 测试跨模态左右肺侧别冲突修复
        lat_issue, = [i for i in st0["qcIssues"] if i["ruleCode"] == "CROSS-LATERALITY-001"]
        resolve_qc_issue_in_db(self.svc.db, self.tid, lat_issue["issueId"], "AUTO_CLEANED")
        st_fixed = self.svc.get_bootstrap_state(self.tid)
        ep_lin = next(e for e in st_fixed["episodes"] if e["rawSyxh"] == "ZY202610019")
        self.assertEqual(ep_lin["crossModalQcStatus"], "PASS")
        self.assertEqual(ep_lin["primaryIcd10Code"], "C34.101")

    def test_source_inventory_counts_records_instead_of_platform_marks(self):
        for ep in self.svc.get_bootstrap_state(self.tid)["episodes"]:
            self.assertEqual(len(ep["emrNotes"]), ep["emrDocumentCount"])
            self.assertEqual(len(ep["sourceImages"]), ep["pathologySlideCount"])
            self.assertNotIn("imageFeatures",ep)

    def test_search_negation_and_dataset_save_and_exports(self) -> None:
        # 1. 验证否定排除（“脑出血”在病历中均为“否认脑出血”，必须返回 0 命中且统计过滤数）
        neg_res = execute_multimodal_search(
            self.svc.db, self.tid, {"naturalLanguageQuery": "脑出血", "excludeNegatedAndFamilyHistory": True}
        )
        self.assertEqual(neg_res["total"], 0)
        self.assertGreaterEqual(neg_res["negatedFilteredCount"], 1)

        # 2. 检索无阻断全部事件包并保存为版本化科研数据集
        all_res = execute_multimodal_search(self.svc.db, self.tid, {"naturalLanguageQuery": ""})
        self.assertGreaterEqual(all_res["total"], 3)

        ds = create_research_dataset(
            self.svc.db,
            self.tid,
            {
                "name": "胸外科多模态基线科研集",
                "versionTag": "v1.0.0",
                "description": "首期医生个人科研数据冻结包",
                "episodeIds": [e["episodeId"] for e in all_res["items"]],
                "splitConfig": {"trainRatio": 0.6, "valRatio": 0.2, "seed": 42},
            },
        )
        self.assertEqual(ds["stats"]["crossSplitPatientOverlap"], 0)
        self.assertEqual(len(list_research_datasets(self.svc.db, self.tid)), 1)

        # 3. 依次验证 JSONL / CSV / ZIP 三种格式导出真文件
        j_bytes, j_name, _ = export_dataset_artifact(self.svc.db, self.tid, ds["datasetId"], "jsonl")
        self.assertTrue(j_name.endswith(".jsonl"))
        lines = [json.loads(ln) for ln in j_bytes.decode("utf-8").strip().splitlines()]
        self.assertEqual(len(lines), len(all_res["items"]))

        c_bytes, c_name, _ = export_dataset_artifact(self.svc.db, self.tid, ds["datasetId"], "csv")
        self.assertTrue(c_name.endswith(".csv"))
        self.assertTrue(c_bytes.startswith(b"\xef\xbb\xbf"))

        z_bytes, z_name, _ = export_dataset_artifact(self.svc.db, self.tid, ds["datasetId"], "zip")
        self.assertTrue(z_name.endswith(".zip"))
        with zipfile.ZipFile(io.BytesIO(z_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("manifest.json", names)
            self.assertIn("episodes.jsonl", names)
            self.assertIn("cohort_wide_table.csv", names)
            self.assertEqual(set(json.loads(zf.read("manifest.json"))["files"]),names)
            self.assertFalse(any("annotation" in n or "qupath" in n for n in names))
            self.assertIn("README_DATA_DICTIONARY.md", names)

        # 4. 核验国密 SM3 全链审计完整性
        verify = self.svc.verify_audit_chain(self.tid)
        self.assertTrue(verify["valid"])
        self.assertGreater(verify["checkedCount"], 0)

    def test_http_multipart_upload_and_dataset_zip_download(self) -> None:
        import threading
        import urllib.request
        from app.server import ReusableThreadingHTTPServer, make_request_handler

        import secrets
        token = secrets.token_urlsafe(32)
        headers = {"X-Research-Token": token, "X-Research-User": "operator",
                   "X-Research-Role": "OPERATOR", "X-Research-Name": "Operator"}

        def open_api(req):
            if isinstance(req, str):
                req = urllib.request.Request(req)
            for key, val in headers.items():
                req.add_header(key, val)
            return urllib.request.urlopen(req, timeout=10)

        httpd = ReusableThreadingHTTPServer(("127.0.0.1", 0), make_request_handler(self.svc, token))
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Health check
            with open_api(f"http://127.0.0.1:{port}/api/v1/health") as resp:
                h = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(h["code"], 200)
                self.assertEqual(h["data"]["status"], "UP")

            # 2. Multipart FormData 上传 sample zip
            boundary = "----MedGovTestBoundary98765"
            zip_bytes = build_sample_research_zip()
            meta_json = json.dumps({"packageName": "http_test_cohort.zip", "sourceDept": "胸外科"}).encode("utf-8")
            body = (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="metadata"\r\n\r\n'
            ).encode("utf-8") + meta_json + (
                f"\r\n--{boundary}\r\n"
                f'Content-Disposition: form-data; name="files"; filename="http_test_cohort.zip"\r\n'
                f"Content-Type: application/zip\r\n\r\n"
            ).encode("utf-8") + zip_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/ingestion/upload",
                data=body,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "X-LingShu-Tenant": self.tid,
                },
                method="POST",
            )
            with open_api(req) as resp:
                up = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(up["code"], 200)
                self.assertEqual(up["data"]["ingestedCounts"]["visits"], 1)
                self.assertEqual(up["data"]["fileCount"], 11)

            # 3. Sample ZIP 下载与真实 DICOM/病理切片流接口验证
            with open_api(f"http://127.0.0.1:{port}/api/v1/ingestion/sample-zip") as resp:
                sample_raw = resp.read()
                with zipfile.ZipFile(io.BytesIO(sample_raw), "r") as zf:
                    self.assertIn("his/his_visits.csv", zf.namelist())
                    self.assertIn("pathology/DR_ZY20261201_HE_40x.svg", zf.namelist())
                    his, = csv.DictReader(zf.read("his/his_visits.csv").decode("utf-8-sig").splitlines())
                    self.assertTrue(his["id_card"])
                    self.assertNotEqual(his["id_card"], his["syxh"])
                    patients = [read_dicom_header_summary(zf.read(n))["patientId"]
                                for n in zf.namelist() if n.endswith(".dcm")]
                    self.assertEqual(patients, [his["id_card"]] * 5)
                    dcm_raw = zf.read("pacs/HRCT_CHEST_1.0mm/slice_003.dcm")
                    parsed_dcm = parse_dicom_part10_pixels(dcm_raw)
                    self.assertIsNotNone(parsed_dcm)
                    assert parsed_dcm is not None
                    self.assertEqual(parsed_dcm["rows"], 128)

            with open_api(f"http://127.0.0.1:{port}/api/v1/bootstrap") as resp:
                episodes = json.load(resp)["data"]["episodes"]
                stored, = [s for e in episodes if e["batchId"] == up["data"]["batchId"] for s in e["pacsSeriesList"]]
            with open_api(f"http://127.0.0.1:{port}/api/v1/pacs/series/{stored['imageOccurrenceId']}/dicom?slice=3") as resp:
                with zipfile.ZipFile(io.BytesIO(zip_bytes)) as uploaded:
                    self.assertEqual(resp.read(), uploaded.read("pacs/HRCT_CHEST_1.0mm/slice_003.dcm"))

            with open_api(f"http://127.0.0.1:{port}/api/v1/pacs/series/PACS_001/dicom?slice=112") as resp:
                self.assertEqual(resp.headers.get("Content-Type"), "application/dicom")
                live_dcm = parse_dicom_part10_pixels(resp.read())
                self.assertIsNotNone(live_dcm)
                assert live_dcm is not None
                self.assertEqual(live_dcm["rows"], 400)
                self.assertEqual(live_dcm["cols"], 512)

            with open_api(f"http://127.0.0.1:{port}/api/v1/pacs/series/PACS_001/metadata") as resp:
                meta_res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(meta_res["code"], 200)
                self.assertEqual(meta_res["data"]["cols"], 512)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_dicom_part10_pixels_for_source_preview(self) -> None:
        dcm = build_dicom_part10_bytes(modality="CT", laterality="RIGHT", slice_index=112, total_slices=298)
        parsed = parse_dicom_part10_pixels(dcm)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["rows"], 160)
        self.assertLess(min(parsed["huPixels"]), -800)
        self.assertGreater(max(parsed["huPixels"]), 300)
        self.assertTrue(any(s["hasPixels"] for ep in self.svc.get_bootstrap_state(self.tid)["episodes"]
                            for s in ep["pacsSeriesList"]))

    def test_reading_sources_does_not_create_new_work(self):
        initial = self.svc.get_bootstrap_state(self.tid)
        with self.svc.db.session() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='annotation_tasks'").fetchone())
        self.assertNotIn("annotationSummary", initial)
        self.assertTrue(any(ep["sourceImages"] for ep in initial["episodes"]))

if __name__ == "__main__":
    unittest.main()
