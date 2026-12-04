"""智能表头字段映射引擎 (HIS/LIS/PACS) 单元测试."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.field_mapper import (  # noqa: E402
    STANDARD_FIELD_CATALOG,
    apply_mapping_template,
    suggest_column_mappings,
)


class TestFieldMapper(unittest.TestCase):
    def test_catalog_aligns_with_doris_cdm_domains(self) -> None:
        self.assertEqual(set(STANDARD_FIELD_CATALOG.keys()), {"HIS", "LIS", "PACS"})
        his_fields = {s.target_field for s in STANDARD_FIELD_CATALOG["HIS"]}
        lis_fields = {s.target_field for s in STANDARD_FIELD_CATALOG["LIS"]}
        pacs_fields = {s.target_field for s in STANDARD_FIELD_CATALOG["PACS"]}

        self.assertTrue({"raw_patient_key", "visit_occurrence_id", "admit_date_shifted", "primary_icd10_code"}.issubset(his_fields))
        self.assertTrue({"raw_patient_key", "measure_time_shifted", "loinc_code", "value_as_number", "unit_std"}.issubset(lis_fields))
        self.assertTrue({"raw_patient_key", "study_instance_uid", "modality_code", "slice_thickness_mm"}.issubset(pacs_fields))

    def test_suggest_lis_mapping_with_aliases_bigrams_and_sample_patterns(self) -> None:
        headers = ["col_a", "就诊流水", "化验子项名称", "col_val", "参考低值", "异常提示", "检验采样日期"]
        sample_rows = [
            {
                "col_a": "310104197805123456",
                "就诊流水": "ZY2025001",
                "化验子项名称": "糖化血红蛋白",
                "col_val": "7.2 %",
                "参考低值": "4.0",
                "异常提示": "HIGH",
                "检验采样日期": "2025-03-10 08:30:00",
            },
            {
                "col_a": "32050119651108231X",
                "就诊流水": "ZY2025002",
                "化验子项名称": "空腹血糖",
                "col_val": "6.8 mmol/L",
                "参考低值": "3.9",
                "异常提示": "H",
                "检验采样日期": "2025-03-11 09:15:00",
            },
        ]

        result = suggest_column_mappings(headers, sample_rows=sample_rows)
        self.assertEqual(result["inferred_domain"], "LIS")

        by_col = {item["source_column"]: item for item in result["column_suggestions"]}
        # 无意义列名 col_a 通过 18 位身份证正则识别出 raw_patient_key
        self.assertEqual(by_col["col_a"]["recommended_target"], "raw_patient_key")
        self.assertEqual(by_col["col_a"]["detected_value_pattern"], "id_card_18")
        # 无意义列名 col_val 通过数值+单位正则识别出 value_as_number
        self.assertEqual(by_col["col_val"]["recommended_target"], "value_as_number")
        self.assertEqual(by_col["col_val"]["detected_value_pattern"], "value_with_lab_unit")
        # 近似表头通过 bigram / 别名匹配命中目标字段
        self.assertEqual(by_col["化验子项名称"]["recommended_target"], "local_item_name")
        self.assertEqual(by_col["异常提示"]["recommended_target"], "abnormal_flag")
        self.assertEqual(by_col["检验采样日期"]["recommended_target"], "measure_time_shifted")

        # 每列最多返回 Top-3 候选且置信度降序排列
        for col_item in result["column_suggestions"]:
            cands = col_item["candidates"]
            self.assertLessEqual(len(cands), 3)
            self.assertGreaterEqual(len(cands), 1)
            confidences = [c["confidence"] for c in cands]
            self.assertEqual(confidences, sorted(confidences, reverse=True))

    def test_suggest_pacs_mapping_with_sequence_sample_rows_and_domain_detection(self) -> None:
        headers = ["病人号", "Study_UID", "设备模态", "扫描层厚", "检查日期", "RADS评级"]
        sample_rows = [
            ["P001", "1.2.840.113619.2.55.3.1001.1", "CT", "1.0mm", "2025-04-01", "Lung-RADS 4A"],
            ["P002", "1.2.840.113619.2.55.3.1002.2", "MR", "1.5 mm", "2025-04-02", "BI-RADS 4B"],
        ]

        result = suggest_column_mappings(headers, sample_rows=sample_rows)
        self.assertEqual(result["inferred_domain"], "PACS")
        template = result["recommended_template"]
        self.assertEqual(template["Study_UID"], "study_instance_uid")
        self.assertEqual(template["设备模态"], "modality_code")
        self.assertEqual(template["扫描层厚"], "slice_thickness_mm")
        self.assertEqual(template["检查日期"], "study_date_shifted")
        self.assertEqual(template["RADS评级"], "rads_grade")

    def test_suggest_his_mapping_and_domain_hint_override(self) -> None:
        headers = ["patient_id", "住院号", "就诊科室", "入院日期", "主诊断ICD码", "性别"]
        sample_rows = [
            {
                "patient_id": "P10001",
                "住院号": "IN20250101",
                "就诊科室": "心内科",
                "入院日期": "2025-01-12",
                "主诊断ICD码": "I21.401",
                "性别": "男",
            }
        ]
        result = suggest_column_mappings(headers, sample_rows=sample_rows, domain_hint="his")
        self.assertEqual(result["inferred_domain"], "HIS")
        self.assertEqual(result["domain_hint_used"], "HIS")
        tpl = result["recommended_template"]
        self.assertEqual(tpl["patient_id"], "raw_patient_key")
        self.assertEqual(tpl["住院号"], "visit_occurrence_id")
        self.assertEqual(tpl["就诊科室"], "dept_std_name")
        self.assertEqual(tpl["入院日期"], "admit_date_shifted")
        self.assertEqual(tpl["主诊断ICD码"], "primary_icd10_code")
        self.assertEqual(tpl["性别"], "gender_std_code")

        with self.assertRaises(ValueError):
            suggest_column_mappings(headers, domain_hint="UNKNOWN_DOMAIN")

    def test_apply_mapping_template_transforms_rows_and_reports_unmapped_and_missing(self) -> None:
        raw_rows = [
            {
                "身份证号": "310104197805123456",
                "住院号": "ZY001",
                "入院日期": "2025-03-01",
                "诊断名称": "肺恶性肿瘤",
                "备注杂项": "需人工核查",
                "无用列": "ignore_me",
            },
            {
                "身份证号": "   ",  # 空白视作缺失必填值
                "住院号": "ZY002",
                "入院日期": "2025-03-02",
                "诊断名称": "冠心病",
                "备注杂项": "",
                "无用列": "ignore_2",
            },
        ]
        # 故意漏映射 HIS 必填字段 dept_std_name，且显式忽略 "无用列"
        mapping = {
            "身份证号": "raw_patient_key",
            "住院号": "visit_occurrence_id",
            "入院日期": "admit_date_shifted",
            "诊断名称": "primary_icd10_name",
            "无用列": None,
        }

        out = apply_mapping_template(raw_rows, mapping, domain="HIS")
        self.assertEqual(out["domain"], "HIS")
        self.assertEqual(out["total_rows"], 2)
        self.assertEqual(out["unmapped_columns"], ["备注杂项", "无用列"])
        self.assertEqual(out["missing_required_fields"], ["dept_std_name"])

        # 两行都缺模板层缺失的 dept_std_name，第 2 行还缺 raw_patient_key
        self.assertEqual(out["valid_row_count"], 0)
        self.assertEqual(out["incomplete_row_count"], 2)
        self.assertEqual(out["row_missing_required"][0], ["dept_std_name"])
        self.assertEqual(out["row_missing_required"][1], ["raw_patient_key", "dept_std_name"])

        self.assertEqual(out["mapped_rows"][0]["raw_patient_key"], "310104197805123456")
        self.assertIsNone(out["mapped_rows"][1]["raw_patient_key"])

    def test_apply_mapping_template_all_required_present_passes_validation(self) -> None:
        raw_rows = [
            {
                "病人ID": "P001",
                "检查日期": "2025-05-01",
                "StudyUID": "1.2.840.113619.2.55.1",
                "模态": "CT",
                "操作员备注": "extra",
            }
        ]
        mapping = {
            "病人ID": "raw_patient_key",
            "检查日期": "study_date_shifted",
            "StudyUID": "study_instance_uid",
            "模态": "modality_code",
        }
        out = apply_mapping_template(raw_rows, mapping)  # 自动推断 PACS 域
        self.assertEqual(out["domain"], "PACS")
        self.assertEqual(out["missing_required_fields"], [])
        self.assertEqual(out["unmapped_columns"], ["操作员备注"])
        self.assertEqual(out["valid_row_count"], 1)
        self.assertEqual(out["incomplete_row_count"], 0)
        self.assertEqual(out["row_missing_required"], {})

    def test_header_only_and_empty_inputs(self) -> None:
        header_only = suggest_column_mappings(["身份证号码", "检验项目名称", "定量结果", "计量单位"])
        self.assertEqual(header_only["inferred_domain"], "LIS")
        self.assertEqual(header_only["recommended_template"]["身份证号码"], "raw_patient_key")
        self.assertEqual(header_only["recommended_template"]["检验项目名称"], "local_item_name")
        self.assertEqual(header_only["recommended_template"]["定量结果"], "value_as_number")
        self.assertEqual(header_only["recommended_template"]["计量单位"], "unit_std")

        empty_res = suggest_column_mappings([])
        self.assertEqual(empty_res["column_suggestions"], [])
        self.assertEqual(empty_res["recommended_template"], {})

        empty_apply = apply_mapping_template([], {"患者ID": "raw_patient_key"}, domain="HIS")
        self.assertEqual(empty_apply["total_rows"], 0)
        self.assertIn("visit_occurrence_id", empty_apply["missing_required_fields"])


if __name__ == "__main__":
    unittest.main()
