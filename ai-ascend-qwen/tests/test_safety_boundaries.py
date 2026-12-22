"""合成反例回归：禁止真实模型/网络调用，不宣称实际影像完成脱敏。"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.dicom_deid import deidentify_dicom_metadata  # noqa: E402
from app.dicom_normalizer import RawDicomSeriesMeta, normalize_dicom_series  # noqa: E402
from app.qwen_gateway import VllmAscendClient, VllmAscendError  # noqa: E402


def deidentify(tags):
    return deidentify_dicom_metadata(tags, tenant_salt="synthetic-only", date_shift_days=2)


def mock_client(value, *, dict_content=False):
    def transport(request, timeout):
        content = value if dict_content else json.dumps(value)
        return 200, {}, json.dumps({"choices": [{"message": {"content": content}}]}).encode()
    return VllmAscendClient("http://unused.invalid", transport=transport)


class SafetyBoundaryTests(unittest.TestCase):
    def setUp(self):
        guard = patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden in test"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_nested_sequences_clear_sensitive_tags_and_keep_uid_links(self):
        tags = {
            "SOPInstanceUID": "1.2.3",
            "ReferencedPatientSequence": [{
                "PatientName": "SYNTHETIC_ONLY",
                "PatientAddress": "SYNTHETIC_ADDRESS",
                "(0009,1010)": "SYNTHETIC_PRIVATE",
                "ReferencedImageSequence": ({
                    "(0008,1155)": "1.2.3",
                    "(0010,0020)": "SYNTHETIC_ID",
                    "StudyDate": "20260101",
                },),
            }],
        }
        original = copy.deepcopy(tags)
        result = deidentify(tags)
        first = result["deidentified_tags"]["ReferencedPatientSequence"][0]
        second = first["ReferencedImageSequence"][0]
        self.assertEqual(tags, original)
        self.assertEqual(first["PatientName"], "")
        self.assertNotIn("PatientAddress", first)
        self.assertNotIn("(0009,1010)", first)
        self.assertEqual(second["(0010,0020)"], "")
        self.assertEqual(second["StudyDate"], "20260103")
        self.assertEqual(second["(0008,1155)"], result["deidentified_tags"]["SOPInstanceUID"])
        self.assertIn("ReferencedPatientSequence[0].PatientName", result["audit_summary"]["emptied_tags"])
        self.assertFalse(result["audit_summary"]["phi_clean_verified"])

    def test_numeric_and_keyword_pixel_tags_give_identical_plans(self):
        named = {"Modality": "US", "BurnedInAnnotation": "YES", "Rows": 600, "Columns": 800}
        coded = {"0008,0060": "US", "(0028,0301)": "YES", "(0028,0010)": 600, "0028,0011": 800}
        self.assertEqual(deidentify(named)["pixel_scrub_plan"], deidentify(coded)["pixel_scrub_plan"])
        self.assertTrue(deidentify(coded)["pixel_scrub_plan"]["requires_pixel_scrub"])

    def test_conflicting_tag_aliases_are_rejected(self):
        with self.assertRaises(ValueError):
            deidentify({"Modality": "CT", "(0008,0060)": "US"})

    def test_processing_plan_never_claims_pixels_or_file_verified(self):
        for modality, burned in (("US", "YES"), ("CT", "NO"), ("", "")):
            with self.subTest(modality=modality):
                result = deidentify({
                    "Modality": modality, "BurnedInAnnotation": burned,
                    "PatientIdentityRemoved": "YES", "(0012,0062)": "YES",
                    "DeidentificationMethod": "PREVIOUS_UNVERIFIED_CLAIM",
                })
                self.assertFalse(result["audit_summary"]["phi_clean_verified"])
                self.assertFalse(result["pixel_scrub_plan"]["pixel_processing_completed"])
                self.assertTrue(result["pixel_scrub_plan"]["requires_pixel_review"])
                self.assertEqual(result["deidentified_tags"]["PatientIdentityRemoved"], "NO")
                self.assertEqual(result["deidentified_tags"]["(0012,0062)"], "NO")

    def test_empty_series_cannot_pass_continuity(self):
        result = normalize_dicom_series(RawDicomSeriesMeta("1", "2", "CT", "CHEST", "CHEST", 1.0, None, []))
        self.assertFalse(result["slice_continuity_pass"])
        self.assertEqual(result["continuity_status"], "NO_INSTANCES")
        self.assertFalse(result["geometry_verified"])

    def test_model_result_missing_required_fields_is_rejected(self):
        for dict_content in (False, True):
            with self.subTest(dict_content=dict_content), self.assertRaises(VllmAscendError):
                mock_client({"unexpected": True}, dict_content=dict_content).extract_emr_structured("synthetic")

    def test_model_result_nested_invalid_enum_is_rejected_without_echoing_values(self):
        result = {"entities": [{"text": "SYNTHETIC_PRIVATE_TEXT", "category": "INVALID", "assertion": "AFFIRMED", "std_hint": ""}], "laterality_summary": "RIGHT", "clinical_stage": ""}
        with self.assertRaises(VllmAscendError) as ctx:
            mock_client(result).extract_emr_structured("synthetic")
        self.assertIn("entities.0.category", str(ctx.exception))
        self.assertNotIn("SYNTHETIC_PRIVATE_TEXT", str(ctx.exception))
        self.assertEqual(ctx.exception.response_body, "")

    def test_model_result_extra_fields_are_rejected(self):
        result = {"entities": [], "laterality_summary": "RIGHT", "clinical_stage": "", "sql": "SYNTHETIC_EXTRA"}
        with self.assertRaises(VllmAscendError):
            mock_client(result).extract_emr_structured("synthetic")

    def test_search_plan_uses_current_request_modality_constraint(self):
        plan = {
            "query_intent_summary": "synthetic", "target_modalities": ["PACS"],
            "structured_filters": {"his": {}, "lis": [], "pacs": {}},
            "semantic_queries": ["synthetic"], "negated_exclusions": [], "temporal_constraints": {},
        }
        self.assertEqual(mock_client(plan).plan_multimodal_search("synthetic", ["PACS"]), plan)
        with self.assertRaises(VllmAscendError):
            mock_client(plan).plan_multimodal_search("synthetic", ["HIS"])

    def test_model_result_non_finite_number_is_rejected(self):
        plan = {
            "query_intent_summary": "synthetic", "target_modalities": ["PACS"],
            "structured_filters": {"his": {}, "lis": [], "pacs": {"max_slice_thickness_mm": float("nan")}},
            "semantic_queries": ["synthetic"], "negated_exclusions": [], "temporal_constraints": {},
        }
        with self.assertRaises(VllmAscendError):
            mock_client(plan).plan_multimodal_search("synthetic")

    def test_ocr_result_wrong_boolean_type_is_rejected(self):
        result = {
            "document_type": "synthetic", "full_text": "synthetic", "sections": [],
            "has_burned_in_phi": "false", "detected_phi_texts": [], "low_confidence_spans": [],
        }
        with self.assertRaises(VllmAscendError):
            mock_client(result).ocr_medical_page("AAAA")


if __name__ == "__main__":
    unittest.main()
