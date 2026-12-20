"""医生多模态科研数据库全栈后端端到端单元测试（SQLite持久化 + 上传 + 融合 + 标注 + 数据集导出）."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.annotation_service import (  # noqa: E402
    delete_image_roi_annotation,
    delete_pathology_annotation,
    get_annotation_workspace,
    rerun_task_ai_prelabel,
    save_image_roi_annotation,
    save_pathology_annotation,
    update_annotation_task,
)
from app.dicom_pathology_utils import build_dicom_part10_bytes, parse_dicom_part10_pixels  # noqa: E402
from app.preannotation_hub import (  # noqa: E402
    export_open_annotation_format,
    import_open_annotation_format,
    list_preannotation_engines,
    probe_preannotation_engine,
    run_image_presegmentation_hub,
    update_preannotation_engine,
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
        self.assertEqual(batch["fileCount"], 11)
        self.assertGreaterEqual(len(batch["unmappedColumns"]), 2)

        # 重建 Service 验证 SQLite 持久化不会丢失数据
        svc2 = ResearchPlatformService(db_path=self.db_path, uploads_root=self.uploads_dir)
        state2 = svc2.get_bootstrap_state(self.tid)
        self.assertEqual(len(state2["episodes"]), 7)
        uploaded_ep = next(e for e in state2["episodes"] if e["rawSyxh"] == "DR_ZY20261201")
        self.assertEqual(set(uploaded_ep["modalitiesBitmap"]), {"HIS", "LIS", "EMR", "PACS"})
        self.assertEqual(uploaded_ep["alignmentMethod"], "TEMPORAL_WINDOW")

    def test_manual_orphan_fusion_and_qc_fix(self) -> None:
        st0 = self.svc.get_bootstrap_state(self.tid)
        # 种子数据应有 2 条孤儿记录（LAB_ORPHAN_01 + PACS_ORPHAN_01）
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
        lat_issue = next(i for i in st0["qcIssues"] if i["ruleCode"] == "CROSS-LATERALITY-001")
        resolve_qc_issue_in_db(self.svc.db, self.tid, lat_issue["issueId"], "AUTO_CLEANED")
        st_fixed = self.svc.get_bootstrap_state(self.tid)
        ep_lin = next(e for e in st_fixed["episodes"] if e["rawSyxh"] == "ZY202610019")
        self.assertEqual(ep_lin["crossModalQcStatus"], "PASS")
        self.assertEqual(ep_lin["primaryIcd10Code"], "C34.101")

    def test_emr_double_blind_annotation_and_pacs_roi_crud(self) -> None:
        ws = get_annotation_workspace(self.svc.db, self.tid)
        self.assertGreaterEqual(len(ws["tasks"]), 5)
        arb_task = next(t for t in ws["tasks"] if t["stage"] == "ARBITRATING")
        self.assertLess(arb_task["iaaF1"], 100.0)

        # 执行双盲仲裁 MERGE_UNION 定稿
        ws_after = update_annotation_task(
            self.svc.db, self.tid, arb_task["taskId"], arbitrate_strategy="MERGE_UNION", phenotype={"riskStratification": "高危根治术后随访"}
        )
        t_after = next(t for t in ws_after["tasks"] if t["taskId"] == arb_task["taskId"])
        self.assertEqual(t_after["stage"], "APPROVED")
        self.assertGreater(len(t_after["finalSpans"]), 0)

        # 测试 AI 预标注重跑
        rerun_ws = rerun_task_ai_prelabel(self.svc.db, self.tid, ws["tasks"][0]["taskId"])
        self.assertGreater(len(rerun_ws["tasks"][0]["aiSpans"]), 0)

        # 测试 PACS ROI 框新增与删除
        ep_with_pacs = next(t for t in ws["tasks"] if t["pacsSeriesList"])
        roi_res = save_image_roi_annotation(
            self.svc.db,
            self.tid,
            {
                "episodeId": ep_with_pacs["episodeId"],
                "pacsId": ep_with_pacs["pacsSeriesList"][0]["imageOccurrenceId"],
                "sliceIndex": 140,
                "bbox": {"x": 0.32, "y": 0.28, "w": 0.12, "h": 0.14},
                "findingTypeStd": "纯磨玻璃结节(pGGN)",
                "anatomicSiteStd": "右肺下叶",
                "lateralityStd": "RIGHT",
                "maxDiameterMm": 11.5,
                "radsGrade": "Lung-RADS 3",
            },
        )
        roi_id = roi_res["roiId"]
        ep_check = next(t for t in roi_res["workspace"]["tasks"] if t["episodeId"] == ep_with_pacs["episodeId"])
        self.assertTrue(any(f["imageFeatureId"] == roi_id for f in ep_check["imageFeatures"]))

        ws_del = delete_image_roi_annotation(self.svc.db, self.tid, roi_id)
        ep_check2 = next(t for t in ws_del["tasks"] if t["episodeId"] == ep_with_pacs["episodeId"])
        self.assertFalse(any(f["imageFeatureId"] == roi_id for f in ep_check2["imageFeatures"]))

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
            self.assertIn("emr_annotations.jsonl", names)
            self.assertIn("pacs_roi_annotations.json", names)
            self.assertIn("README_DATA_DICTIONARY.md", names)

        # 4. 核验国密 SM3 全链审计完整性
        verify = self.svc.verify_audit_chain(self.tid)
        self.assertTrue(verify["valid"])
        self.assertGreater(verify["checkedCount"], 0)

    def test_http_multipart_upload_and_dataset_zip_download(self) -> None:
        import threading
        import urllib.request
        from app.server import ReusableThreadingHTTPServer, make_request_handler

        httpd = ReusableThreadingHTTPServer(("127.0.0.1", 0), make_request_handler(self.svc, None))
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Health check
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health") as resp:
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
            with urllib.request.urlopen(req) as resp:
                up = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(up["code"], 200)
                self.assertEqual(up["data"]["ingestedCounts"]["visits"], 1)
                self.assertEqual(up["data"]["fileCount"], 11)

            # 3. Sample ZIP 下载与真实 DICOM/病理切片流接口验证
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/ingestion/sample-zip") as resp:
                sample_raw = resp.read()
                with zipfile.ZipFile(io.BytesIO(sample_raw), "r") as zf:
                    self.assertIn("his/his_visits.csv", zf.namelist())
                    self.assertIn("pathology/DR_ZY20261201_HE_40x.svg", zf.namelist())
                    dcm_raw = zf.read("pacs/HRCT_CHEST_1.0mm/slice_003.dcm")
                    parsed_dcm = parse_dicom_part10_pixels(dcm_raw)
                    self.assertIsNotNone(parsed_dcm)
                    assert parsed_dcm is not None
                    self.assertEqual(parsed_dcm["rows"], 128)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/pacs/series/PACS_001/dicom?slice=112") as resp:
                self.assertEqual(resp.headers.get("Content-Type"), "application/dicom")
                live_dcm = parse_dicom_part10_pixels(resp.read())
                self.assertIsNotNone(live_dcm)
                assert live_dcm is not None
                self.assertEqual(live_dcm["rows"], 400)
                self.assertEqual(live_dcm["cols"], 512)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/pacs/series/PACS_001/metadata") as resp:
                meta_res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(meta_res["code"], 200)
                self.assertEqual(meta_res["data"]["cols"], 512)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_dicom_part10_pixels_and_monai_medsam_presegmentation(self) -> None:
        dcm = build_dicom_part10_bytes(modality="CT", laterality="RIGHT", slice_index=112, total_slices=298)
        parsed = parse_dicom_part10_pixels(dcm)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["rows"], 160)
        self.assertLess(min(parsed["huPixels"]), -800)
        self.assertGreater(max(parsed["huPixels"]), 300)

        # MONAI Label 全片肺结节自动轮廓预分割
        monai_seg = run_image_presegmentation_hub(
            self.svc.db,
            self.tid,
            {"engineCode": "MONAI_LABEL", "modality": "PACS", "pacsId": "PACS_001", "sliceIndex": 112},
        )
        self.assertEqual(monai_seg["geometryType"], "POLYGON")
        self.assertGreaterEqual(len(monai_seg["polygon"]), 12)
        self.assertGreater(monai_seg["maxDiameterMm"], 5.0)
        self.assertEqual(monai_seg["laterality"], "RIGHT")

        # MedSAM 数字病理点提示分割 + 病理多边形 CRUD
        ws0 = get_annotation_workspace(self.svc.db, self.tid)
        task_with_slide = next(t for t in ws0["tasks"] if t["pathologySlides"])
        slide = task_with_slide["pathologySlides"][0]
        path_seg = run_image_presegmentation_hub(
            self.svc.db,
            self.tid,
            {
                "engineCode": "MEDSAM_PROMPT",
                "modality": "PATHOLOGY",
                "slideId": slide["slideId"],
                "promptPoint": {"x": 0.36, "y": 0.45},
            },
        )
        self.assertEqual(path_seg["geometryType"], "POLYGON")
        self.assertGreaterEqual(len(path_seg["coordinates"]), 12)

        saved_path = save_pathology_annotation(
            self.svc.db,
            self.tid,
            {
                "episodeId": task_with_slide["episodeId"],
                "slideId": slide["slideId"],
                "geometryType": "POLYGON",
                "coordinates": path_seg["coordinates"],
                "cellClass": path_seg["cellClass"],
                "qupathColor": path_seg["qupathColor"],
                "areaUm2": path_seg["areaUm2"],
            },
        )
        pa_id = saved_path["pathAnnoId"]
        t_chk = next(t for t in saved_path["workspace"]["tasks"] if t["taskId"] == task_with_slide["taskId"])
        self.assertTrue(any(a["pathAnnoId"] == pa_id for a in t_chk["pathologyAnnotations"]))
        ws_after_del = delete_pathology_annotation(self.svc.db, self.tid, pa_id)
        t_chk2 = next(t for t in ws_after_del["tasks"] if t["taskId"] == task_with_slide["taskId"])
        self.assertFalse(any(a["pathAnnoId"] == pa_id for a in t_chk2["pathologyAnnotations"]))

    def test_preannotation_engine_hub_and_open_format_interop(self) -> None:
        engines = list_preannotation_engines(self.svc.db, self.tid)
        codes = {e["engineCode"] for e in engines}
        self.assertEqual(codes, {"MONAI_LABEL", "MEDSAM_PROMPT", "LS_ML_BACKEND", "QWEN3_VLLM", "PADDLE_OCR", "PRESIDIO_PII"})

        probed = probe_preannotation_engine(self.svc.db, self.tid, "MONAI_LABEL")
        self.assertEqual(probed["lastStatus"], "LOCAL_READY")
        updated = update_preannotation_engine(
            self.svc.db,
            self.tid,
            "LS_ML_BACKEND",
            {"modelName": "ls-medcat-ner-v2", "enabled": True},
        )
        self.assertEqual(updated["modelName"], "ls-medcat-ner-v2")

        ws = get_annotation_workspace(self.svc.db, self.tid)
        task0 = next(t for t in ws["tasks"] if t["pathologySlides"] and t["pacsSeriesList"])
        tid0 = task0["taskId"]

        # Presidio PII 预打标与实体关系抽取
        ws_pii = rerun_task_ai_prelabel(self.svc.db, self.tid, tid0, engine_code="PRESIDIO_PII")
        t_pii = next(t for t in ws_pii["tasks"] if t["taskId"] == tid0)
        self.assertTrue(any(s["label"] == "隐私PHI" for s in t_pii["aiSpans"]))
        self.assertGreater(len(t_pii["relations"]), 0)

        # 导出并回导 Label Studio JSON、Doccano JSONL、COCO JSON、DICOM-SR、QuPath GeoJSON
        ls_xml, xml_name, _ = export_open_annotation_format(self.svc.db, self.tid, tid0, "label_studio_xml")
        self.assertTrue(xml_name.endswith(".xml"))
        self.assertIn("<Relations>", ls_xml.decode("utf-8"))

        ls_json, _, _ = export_open_annotation_format(self.svc.db, self.tid, tid0, "label_studio_json")
        imp_ls = import_open_annotation_format(
            self.svc.db, self.tid, {"taskId": tid0, "format": "label_studio_json", "content": ls_json.decode("utf-8")}
        )
        self.assertGreater(imp_ls["importedCount"], 0)

        doccano_raw, _, _ = export_open_annotation_format(self.svc.db, self.tid, tid0, "doccano_jsonl")
        imp_doc = import_open_annotation_format(
            self.svc.db, self.tid, {"taskId": tid0, "format": "doccano_jsonl", "content": doccano_raw.decode("utf-8")}
        )
        self.assertGreater(imp_doc["importedCount"], 0)

        coco_raw, _, _ = export_open_annotation_format(self.svc.db, self.tid, tid0, "coco_json")
        coco_obj = json.loads(coco_raw.decode("utf-8"))
        self.assertIn("annotations", coco_obj)
        imp_coco = import_open_annotation_format(
            self.svc.db, self.tid, {"taskId": tid0, "format": "coco_json", "content": coco_raw.decode("utf-8")}
        )
        self.assertGreaterEqual(imp_coco["importedCount"], 1)

        sr_raw, _, _ = export_open_annotation_format(self.svc.db, self.tid, tid0, "dicom_sr_json")
        self.assertEqual(json.loads(sr_raw.decode("utf-8"))["TemplateIdentifier"], "TID_1500_MEASUREMENT_REPORT")

        qp_raw, qp_name, _ = export_open_annotation_format(self.svc.db, self.tid, tid0, "qupath_geojson")
        self.assertTrue(qp_name.endswith(".geojson"))
        qp_obj = json.loads(qp_raw.decode("utf-8"))
        self.assertEqual(qp_obj["type"], "FeatureCollection")
        imp_qp = import_open_annotation_format(
            self.svc.db, self.tid, {"taskId": tid0, "format": "qupath_geojson", "content": qp_raw.decode("utf-8")}
        )
        self.assertGreaterEqual(imp_qp["importedCount"], 1)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])


if __name__ == "__main__":
    unittest.main()
