"""Phase 0 生产模块单元测试：PACS DICOM 序列物理参数标准化与 Qwen3 网关契约测试."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.dicom_normalizer import RawDicomSeriesMeta, normalize_dicom_series  # noqa: E402
from app.qwen_gateway import (  # noqa: E402
    build_qwen3_embedding_payload,
    build_qwen3_emr_structuring_request,
    build_qwen3_rerank_payload,
)


class TestProdPhase0Modules(unittest.TestCase):
    def test_dicom_thin_chest_protocol_and_missing_slice_detection(self) -> None:
        meta = RawDicomSeriesMeta(
            study_instance_uid="1.2.840.113619.2.55.101",
            series_instance_uid="1.2.840.113619.2.55.101.2",
            modality="CT",
            body_part_examined="CHEST",
            series_description="Right Lung Thin 1.0mm Recon",
            slice_thickness_mm=1.0,
            contrast_bolus_agent=None,
            instance_numbers=[1, 2, 3, 5, 6],  # 缺失第 4 层
        )
        res = normalize_dicom_series(meta)
        self.assertEqual(res["std_protocol_code"], "CT_CHEST_PLAIN_THIN")
        self.assertEqual(res["radlex_body_part_code"], "RID1243")
        self.assertEqual(res["laterality_std"], "RIGHT")
        self.assertFalse(res["slice_continuity_pass"])
        self.assertEqual(res["missing_instance_numbers"], [4])

    def test_qwen3_guided_json_and_matryoshka_1024_payload(self) -> None:
        req = build_qwen3_emr_structuring_request("患者右肺上叶结节，否认脑转移。", enable_thinking=False)
        self.assertTrue(req["messages"][0]["content"].startswith("/no_think"))
        self.assertEqual(req["response_format"]["type"], "json_schema")

        emb = build_qwen3_embedding_payload(["早期肺腺癌薄层CT"], is_query=True, dimensions=1024)
        self.assertEqual(emb["dimensions"], 1024)
        self.assertIn("Instruct:", emb["input"][0])

        rr = build_qwen3_rerank_payload("心梗支架术后", ["文档1", "文档2"], top_n=5)
        self.assertEqual(rr["model"], "Qwen/Qwen3-Reranker-4B")


if __name__ == "__main__":
    unittest.main()
