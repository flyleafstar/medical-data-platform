"""Qwen3 NL2Plan 多模态检索计划、Qwen3-VL PDF OCR 与 VllmAscendClient 单元测试."""

from __future__ import annotations

import json
import sys
import unittest
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.qwen_gateway import (  # noqa: E402
    VllmAscendClient,
    VllmAscendError,
    build_qwen3_embedding_payload,
    build_qwen3_nl2multimodal_plan_prompt,
    build_qwen3_rerank_payload,
    build_qwen3_vl_pdf_ocr_payload,
)


class TestQwenGatewayExtensions(unittest.TestCase):
    def test_nl2multimodal_plan_prompt_schema_and_modality_constraints(self) -> None:
        req = build_qwen3_nl2multimodal_plan_prompt(
            "近两年右肺上叶磨玻璃结节>=8mm、薄层CT平扫，排除脑转移和既往肺结核史的患者",
            available_modalities=["his", "pacs", "emr"],
        )
        self.assertEqual(req["model"], "Qwen/Qwen3-32B-W8A8")
        self.assertEqual(req["temperature"], 0.0)
        self.assertTrue(req["messages"][0]["content"].startswith("/no_think"))
        self.assertEqual(req["response_format"]["type"], "json_schema")

        json_schema = req["response_format"]["json_schema"]
        self.assertTrue(json_schema["strict"])
        schema = json_schema["schema"]
        self.assertEqual(
            schema["properties"]["target_modalities"]["items"]["enum"],
            ["HIS", "PACS", "EMR"],
        )
        for required_key in (
            "target_modalities",
            "structured_filters",
            "semantic_queries",
            "negated_exclusions",
            "temporal_constraints",
        ):
            self.assertIn(required_key, schema["required"])

        # enable_thinking=True 时不注入 /no_think，且缺省包含全部 4 模态
        req_think = build_qwen3_nl2multimodal_plan_prompt(
            "高龄心梗PCI术后随访队列",
            enable_thinking=True,
        )
        self.assertFalse(req_think["messages"][0]["content"].startswith("/no_think"))
        self.assertEqual(
            req_think["response_format"]["json_schema"]["schema"]["properties"]["target_modalities"]["items"]["enum"],
            ["HIS", "LIS", "EMR", "PACS"],
        )

        with self.assertRaises(ValueError):
            build_qwen3_nl2multimodal_plan_prompt("   ")
        with self.assertRaises(ValueError):
            build_qwen3_nl2multimodal_plan_prompt("肺结节", available_modalities=["INVALID_MOD"])

    def test_vl_pdf_ocr_payload_constructs_multimodal_image_url_and_schema(self) -> None:
        raw_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        payload = build_qwen3_vl_pdf_ocr_payload(
            raw_b64,
            doc_hint="病理检验报告单",
            model_name="Qwen/Qwen3-VL-32B-Instruct",
        )
        self.assertEqual(payload["model"], "Qwen/Qwen3-VL-32B-Instruct")
        self.assertEqual(payload["response_format"]["type"], "json_schema")

        user_content = payload["messages"][1]["content"]
        self.assertIsInstance(user_content, list)
        self.assertEqual(user_content[0]["type"], "text")
        self.assertIn("病理检验报告单", user_content[0]["text"])
        self.assertEqual(user_content[1]["type"], "image_url")
        self.assertEqual(
            user_content[1]["image_url"]["url"],
            f"data:image/png;base64,{raw_b64}",
        )

        # 已有 data:image/jpeg;base64,... 前缀时直接保留不重复拼接
        existing_data_url = f"data:image/jpeg;base64,{raw_b64}"
        payload_jpeg = build_qwen3_vl_pdf_ocr_payload(existing_data_url)
        self.assertEqual(payload_jpeg["messages"][1]["content"][1]["image_url"]["url"], existing_data_url)

        with self.assertRaises(ValueError):
            build_qwen3_vl_pdf_ocr_payload("")

    def test_vllm_ascend_client_headers_timeout_and_end_to_end_calls(self) -> None:
        captured: list[dict[str, Any]] = []

        def mock_transport(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
            raw_body = req.data.decode("utf-8") if req.data else None
            captured.append(
                {
                    "url": req.full_url,
                    "method": req.get_method(),
                    "auth": req.get_header("Authorization"),
                    "content_type": req.get_header("Content-type"),
                    "custom": req.get_header("X-tenant-id"),
                    "timeout": timeout,
                    "body": json.loads(raw_body) if raw_body else None,
                }
            )
            if req.full_url.endswith("/health"):
                return 200, {"Content-Type": "text/plain"}, b"OK"
            if req.full_url.endswith("/v1/embeddings"):
                return 200, {"Content-Type": "application/json"}, json.dumps(
                    {"data": [{"embedding": [0.1, 0.2], "index": 0}]}
                ).encode("utf-8")
            if req.full_url.endswith("/v1/rerank"):
                return 200, {"Content-Type": "application/json"}, json.dumps(
                    {"results": [{"index": 0, "relevance_score": 0.94}]}
                ).encode("utf-8")

            # chat/completions：模拟带 <think>...</think> 与 JSON 输出的 Qwen3 响应
            plan_json = {
                "query_intent_summary": "筛选薄层CT右肺磨玻璃结节患者并排除脑转移",
                "target_modalities": ["HIS", "PACS", "EMR"],
                "structured_filters": {
                    "his": {"icd10_codes": ["C34"]},
                    "lis": [],
                    "pacs": {"modalities": ["CT"], "max_slice_thickness_mm": 1.5},
                },
                "semantic_queries": ["右肺上叶磨玻璃结节"],
                "negated_exclusions": ["脑转移"],
                "temporal_constraints": {"anchor_event": "", "window_days_before": None, "window_days_after": None},
            }
            chat_resp = {
                "id": "chatcmpl-ascend-001",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": f"<think>分析查询意图...</think>\n{json.dumps(plan_json, ensure_ascii=False)}",
                        },
                    }
                ],
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(chat_resp, ensure_ascii=False).encode("utf-8")

        client = VllmAscendClient(
            base_url="http://ascend-npu.internal:8091/",
            api_key="ascend-secret-token",
            timeout_seconds=12.5,
            default_headers={"X-Tenant-Id": "hosp-01"},
            transport=mock_transport,
        )

        self.assertTrue(client.health_check())
        plan = client.plan_multimodal_search(
            "右肺磨玻璃结节薄层CT，排除脑转移",
            available_modalities=["HIS", "PACS", "EMR"],
            timeout_seconds=25.0,
        )
        self.assertEqual(plan["negated_exclusions"], ["脑转移"])
        self.assertEqual(plan["structured_filters"]["pacs"]["max_slice_thickness_mm"], 1.5)

        emb_resp = client.embeddings(build_qwen3_embedding_payload(["肺结节"], is_query=True))
        self.assertEqual(len(emb_resp["data"]), 1)

        rr_resp = client.rerank(build_qwen3_rerank_payload("肺结节", ["右肺结节"]))
        self.assertAlmostEqual(rr_resp["results"][0]["relevance_score"], 0.94)

        # 验证注入的 transport 收到的请求头、URL 与超时参数
        chat_call = captured[1]
        self.assertEqual(chat_call["url"], "http://ascend-npu.internal:8091/v1/chat/completions")
        self.assertEqual(chat_call["method"], "POST")
        self.assertEqual(chat_call["auth"], "Bearer ascend-secret-token")
        self.assertEqual(chat_call["content_type"], "application/json")
        self.assertEqual(chat_call["custom"], "hosp-01")
        self.assertEqual(chat_call["timeout"], 25.0)
        self.assertEqual(chat_call["body"]["response_format"]["json_schema"]["name"], "med_multimodal_search_plan")

    def test_vllm_ascend_client_ocr_and_error_handling(self) -> None:
        def ocr_transport(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
            ocr_obj = {
                "document_type": "出院记录",
                "full_text": "出院诊断：右肺上叶腺癌。",
                "sections": [{"heading": "出院诊断", "content": "右肺上叶腺癌"}],
                "has_burned_in_phi": True,
                "detected_phi_texts": [
                    {"category": "PATIENT_NAME", "text": "张三", "region_hint": "TOP_LEFT"}
                ],
                "low_confidence_spans": [],
            }
            payload = {"choices": [{"message": {"content": json.dumps(ocr_obj, ensure_ascii=False)}}]}
            return 200, {"Content-Type": "application/json"}, json.dumps(payload, ensure_ascii=False).encode("utf-8")

        ocr_client = VllmAscendClient("http://localhost:8094", transport=ocr_transport)
        ocr_res = ocr_client.ocr_medical_page("AAAA", doc_hint="出院记录")
        self.assertTrue(ocr_res["has_burned_in_phi"])
        self.assertEqual(ocr_res["detected_phi_texts"][0]["region_hint"], "TOP_LEFT")

        # HTTP 503 异常处理
        err_client = VllmAscendClient(
            "http://localhost:8091",
            transport=lambda req, timeout: (503, {}, b'{"error": "npu busy"}'),
        )
        self.assertFalse(err_client.health_check())
        with self.assertRaises(VllmAscendError) as ctx:
            err_client.chat_completions({"model": "Qwen/Qwen3-32B-W8A8", "messages": []})
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("npu busy", ctx.exception.response_body)

        # 非法 JSON 响应异常处理
        bad_json_client = VllmAscendClient(
            "http://localhost:8091",
            transport=lambda req, timeout: (200, {}, b"<html>502 gateway</html>"),
        )
        with self.assertRaises(VllmAscendError):
            bad_json_client.post_json("/v1/embeddings", {"input": ["a"]})

        # 传输层异常包装为 VllmAscendError
        def broken_transport(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
            raise TimeoutError("simulated timeout")

        timeout_client = VllmAscendClient("http://localhost:8091", transport=broken_transport)
        with self.assertRaises(VllmAscendError):
            timeout_client.post_json("/v1/chat/completions", {"messages": []})

    def test_extract_emr_structured_strips_markdown_code_fence(self) -> None:
        emr_obj = {
            "laterality_summary": "RIGHT",
            "clinical_stage": "IA2",
            "entities": [
                {"text": "右肺上叶结节", "category": "影像病灶特征", "assertion": "AFFIRMED", "std_hint": "R91.1"},
                {"text": "脑转移", "category": "疾病诊断", "assertion": "NEGATED", "std_hint": "C79.3"},
            ],
        }
        fenced = f"```json\n{json.dumps(emr_obj, ensure_ascii=False)}\n```"

        def emr_transport(req: urllib.request.Request, timeout: float) -> tuple[int, dict[str, str], bytes]:
            resp = {"choices": [{"message": {"content": fenced}}]}
            return 200, {"Content-Type": "application/json"}, json.dumps(resp, ensure_ascii=False).encode("utf-8")

        client = VllmAscendClient("http://localhost:8091", "tok-123", 15.0, emr_transport)
        parsed = client.extract_emr_structured("患者右肺上叶结节，否认脑转移。")
        self.assertEqual(parsed["laterality_summary"], "RIGHT")
        self.assertEqual(len(parsed["entities"]), 2)


if __name__ == "__main__":
    unittest.main()
