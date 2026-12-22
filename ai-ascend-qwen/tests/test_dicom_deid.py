"""DICOM PS3.15 脱敏引擎与 Part 10 前导魔数校验单元测试."""

from __future__ import annotations

import re
import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.dicom_deid import (  # noqa: E402
    DEFAULT_UID_ROOT_PREFIX,
    DICOM_UID_MAX_LENGTH,
    PS315_TAG_RULES,
    deidentify_dicom_metadata,
    inspect_dicom_preamble,
    remap_dicom_uid,
)

VALID_UID_RE = re.compile(r"^(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))*$")


class TestDicomDeid(unittest.TestCase):
    def test_ps315_rule_catalog_covers_required_tags_and_actions(self) -> None:
        self.assertGreaterEqual(len(PS315_TAG_RULES), 25)
        required_keywords = {
            "PatientName",
            "PatientID",
            "PatientBirthDate",
            "PatientAddress",
            "InstitutionName",
            "ReferringPhysicianName",
            "AccessionNumber",
            "StudyDate",
            "SeriesDate",
            "StudyInstanceUID",
            "SeriesInstanceUID",
            "SOPInstanceUID",
        }
        self.assertTrue(required_keywords.issubset(PS315_TAG_RULES.keys()))
        actions_present = {rule.action for rule in PS315_TAG_RULES.values()}
        self.assertEqual(actions_present, {"REMOVE", "EMPTY", "HASH_UID", "SHIFT_DATE"})

    def test_remap_dicom_uid_is_deterministic_compliant_and_tenant_isolated(self) -> None:
        raw_uid = "1.2.840.113619.2.55.3.2831164355.101.1700000001.123"
        uid_a1 = remap_dicom_uid(raw_uid, tenant_salt="hospital_east_salt_v1")
        uid_a2 = remap_dicom_uid(raw_uid, tenant_salt="hospital_east_salt_v1")
        uid_b = remap_dicom_uid(raw_uid, tenant_salt="hospital_west_salt_v1")
        uid_other = remap_dicom_uid(raw_uid + ".99", tenant_salt="hospital_east_salt_v1")

        self.assertEqual(uid_a1, uid_a2)
        self.assertNotEqual(uid_a1, uid_b)
        self.assertNotEqual(uid_a1, uid_other)
        self.assertNotEqual(uid_a1, raw_uid)

        for uid in (uid_a1, uid_b, uid_other):
            self.assertLessEqual(len(uid), DICOM_UID_MAX_LENGTH)
            self.assertTrue(uid.startswith(f"{DEFAULT_UID_ROOT_PREFIX}."))
            self.assertRegex(uid, VALID_UID_RE)

        custom_uid = remap_dicom_uid(raw_uid, tenant_salt="salt", root_prefix="1.2.826.0.1.999")
        self.assertTrue(custom_uid.startswith("1.2.826.0.1.999."))
        self.assertLessEqual(len(custom_uid), DICOM_UID_MAX_LENGTH)
        self.assertRegex(custom_uid, VALID_UID_RE)

    def test_remap_dicom_uid_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            remap_dicom_uid("   ", tenant_salt="salt")
        with self.assertRaises(ValueError):
            remap_dicom_uid("1.2.3", tenant_salt="")
        with self.assertRaises(ValueError):
            remap_dicom_uid("1.2.3", tenant_salt="salt", root_prefix="1.2.abc")
        with self.assertRaises(ValueError):
            remap_dicom_uid("1.2.3", tenant_salt="salt", root_prefix="1.2.01")
        with self.assertRaises(ValueError):
            remap_dicom_uid("1.2.3", tenant_salt="salt", root_prefix="1." + "9" * 55)

    def test_deidentify_dicom_metadata_preserves_temporal_interval_and_cross_series_links(self) -> None:
        series_1_tags = {
            "PatientName": "ZHANG^SAN",
            "PatientID": "P00123456",
            "PatientBirthDate": "19680512",
            "PatientAddress": "上海市徐汇区医学院路180号",
            "InstitutionName": "复旦大学附属示例医院",
            "ReferringPhysicianName": "LI^SI",
            "AccessionNumber": "ACC20250301001",
            "StudyDate": "20250301",
            "SeriesDate": "20250304",
            "AcquisitionDateTime": "20250304142530.123000+0800",
            "StudyInstanceUID": "1.2.840.113619.2.55.1000",
            "SeriesInstanceUID": "1.2.840.113619.2.55.1000.1",
            "SOPInstanceUID": "1.2.840.113619.2.55.1000.1.1",
            "FrameOfReferenceUID": "1.2.840.113619.2.55.9999",
            "(0009,1010)": "GE_PRIVATE_PHI_BLOB",
            "Modality": "CT",
            "BodyPartExamined": "CHEST",
            "SliceThickness": 1.0,
            "Rows": 512,
            "Columns": 512,
            "BurnedInAnnotation": "NO",
        }
        original_snapshot = dict(series_1_tags)

        res1 = deidentify_dicom_metadata(series_1_tags, tenant_salt="tenant_a_2026", date_shift_days=-45)
        self.assertEqual(series_1_tags, original_snapshot)  # 不修改原始入参

        out1 = res1["deidentified_tags"]
        audit1 = res1["audit_summary"]
        scrub1 = res1["pixel_scrub_plan"]

        # EMPTY 类标签置空，REMOVE 类及私有标签已删除
        self.assertEqual(out1["PatientName"], "")
        self.assertEqual(out1["PatientID"], "")
        self.assertEqual(out1["PatientBirthDate"], "")
        self.assertEqual(out1["ReferringPhysicianName"], "")
        self.assertEqual(out1["AccessionNumber"], "")
        self.assertNotIn("PatientAddress", out1)
        self.assertNotIn("InstitutionName", out1)
        self.assertNotIn("(0009,1010)", out1)
        self.assertIn("(0009,1010)", audit1["removed_private_tags"])

        # 保距日期偏移：20250301 -> 20250115，20250304 -> 20250118，间隔严格保持 3 天
        self.assertEqual(out1["StudyDate"], "20250115")
        self.assertEqual(out1["SeriesDate"], "20250118")
        self.assertEqual(out1["AcquisitionDateTime"], "20250118142530.123000+0800")
        d_study = datetime.strptime(out1["StudyDate"], "%Y%m%d")
        d_series = datetime.strptime(out1["SeriesDate"], "%Y%m%d")
        self.assertEqual((d_series - d_study).days, 3)

        # 物理参数保留；仅处理元数据不能宣布完整文件脱敏已验证
        self.assertEqual(out1["Modality"], "CT")
        self.assertEqual(out1["SliceThickness"], 1.0)
        self.assertEqual(out1["PatientIdentityRemoved"], "NO")
        self.assertFalse(audit1["phi_clean_verified"])
        self.assertEqual(audit1["verification_status"], "PENDING_FILE_AND_PIXEL_REVIEW")

        # 常规无烧录标注 CT 不触发像素擦除
        self.assertFalse(scrub1["requires_pixel_scrub"])
        self.assertEqual(scrub1["risk_level"], "LOW")
        self.assertEqual(scrub1["mask_rois"], [])

        # 同检查另一序列使用相同租户盐，StudyInstanceUID 与 FrameOfReferenceUID 保持跨序列一致
        series_2_tags = {
            "StudyInstanceUID": "1.2.840.113619.2.55.1000",
            "SeriesInstanceUID": "1.2.840.113619.2.55.1000.2",
            "FrameOfReferenceUID": "1.2.840.113619.2.55.9999",
            "Modality": "CT",
        }
        res2 = deidentify_dicom_metadata(series_2_tags, tenant_salt="tenant_a_2026", date_shift_days=-45)
        self.assertEqual(
            res1["deidentified_tags"]["StudyInstanceUID"],
            res2["deidentified_tags"]["StudyInstanceUID"],
        )
        self.assertEqual(
            res1["deidentified_tags"]["FrameOfReferenceUID"],
            res2["deidentified_tags"]["FrameOfReferenceUID"],
        )
        self.assertNotEqual(
            res1["deidentified_tags"]["SeriesInstanceUID"],
            res2["deidentified_tags"]["SeriesInstanceUID"],
        )

    def test_deidentify_supports_tag_codes_and_malformed_dates(self) -> None:
        tags = {
            "(0010,0010)": "WANG^WU",
            "(0008,0080)": "某三甲医院",
            "(0008,0020)": "NOT_A_DATE",
            "SeriesDate": "2024-02-28",
            "Modality": "MR",
            "BurnedInAnnotation": "YES",
            "Rows": 600,
            "Columns": 800,
        }
        res = deidentify_dicom_metadata(tags, tenant_salt="salt_tagcode", date_shift_days=2)
        out = res["deidentified_tags"]
        self.assertEqual(out["(0010,0010)"], "")
        self.assertNotIn("(0008,0080)", out)
        self.assertEqual(out["(0008,0020)"], "")  # 非法日期降级清空
        self.assertIn("(0008,0020)", res["audit_summary"]["fallback_empty_date_tags"])
        self.assertEqual(out["SeriesDate"], "2024-03-01")  # 闰年 2024-02-29 正确跨越

        # BurnedInAnnotation=YES 即使 MR 也强制触发像素烧录擦除并给出四角 ROI
        plan = res["pixel_scrub_plan"]
        self.assertTrue(plan["requires_pixel_scrub"])
        self.assertEqual(plan["risk_level"], "HIGH")
        self.assertEqual(len(plan["mask_rois"]), 4)
        regions = {roi["region"] for roi in plan["mask_rois"]}
        self.assertEqual(regions, {"top_left", "top_right", "bottom_left", "bottom_right"})
        for roi in plan["mask_rois"]:
            self.assertGreaterEqual(roi["x"], 0)
            self.assertGreaterEqual(roi["y"], 0)
            self.assertLessEqual(roi["x"] + roi["width"], 800)
            self.assertLessEqual(roi["y"] + roi["height"], 600)

    def test_us_modality_triggers_high_risk_pixel_scrub_plan(self) -> None:
        res = deidentify_dicom_metadata(
            {"Modality": "US", "Rows": 768, "Columns": 1024, "BurnedInAnnotation": "NO"},
            tenant_salt="salt_us",
            date_shift_days=10,
        )
        plan = res["pixel_scrub_plan"]
        self.assertTrue(plan["requires_pixel_scrub"])
        self.assertEqual(plan["risk_level"], "HIGH")
        self.assertEqual(plan["recommended_method"], "CORNER_MASK_AND_VL_OCR_VERIFY")
        self.assertEqual(len(plan["mask_rois"]), 4)
        self.assertGreaterEqual(plan["mask_rois"][0]["width"], 350)

    def test_inspect_dicom_preamble_valid_invalid_and_polyglot_warning(self) -> None:
        valid_bytes = b"\x00" * 128 + b"DICM" + b"\x02\x00\x00\x00UL\x04\x00"
        ok = inspect_dicom_preamble(valid_bytes)
        self.assertTrue(ok["is_valid_dicom_part10"])
        self.assertTrue(ok["has_valid_magic"])
        self.assertTrue(ok["preamble_all_zero"])
        self.assertFalse(ok["suspicious_executable_header"])
        self.assertEqual(ok["magic_bytes_hex"], "4449434d")

        too_short = inspect_dicom_preamble(b"\x00" * 100)
        self.assertFalse(too_short["is_valid_dicom_part10"])
        self.assertEqual(too_short["byte_length"], 100)

        wrong_magic = inspect_dicom_preamble(b"\x00" * 128 + b"NOTD")
        self.assertFalse(wrong_magic["is_valid_dicom_part10"])
        self.assertFalse(wrong_magic["has_valid_magic"])

        polyglot = b"MZ" + b"\x00" * 126 + b"DICM"
        warn = inspect_dicom_preamble(polyglot)
        self.assertTrue(warn["is_valid_dicom_part10"])
        self.assertFalse(warn["preamble_all_zero"])
        self.assertTrue(warn["suspicious_executable_header"])


if __name__ == "__main__":
    unittest.main()
