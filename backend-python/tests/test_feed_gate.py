"""增量门槛。所有写入仅发生在每个用例的临时科研库。"""
import csv
import io
import unittest
from unittest.mock import patch

import test_incremental as inc
from test_project_spaces import ProjectCase
from app.incremental import COLUMNS, TYPED

STAMP = "2026-04-05T04:00:00Z"
VISIT = dict(zip(COLUMNS, inc.VISIT.split(",")), updated_at=STAMP)
LAB = dict(zip(COLUMNS, inc.LAB.split(",")), updated_at=STAMP, result_kind="NUMBER")


def payload(*rows):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, TYPED)
    writer.writeheader()
    writer.writerows(rows)
    return {"source": "CSV", "csv": buf.getvalue()}


class FeedGateTests(unittest.TestCase):
    setUp = inc.IncrementTests.setUp
    api = inc.IncrementTests.api
    feed = inc.IncrementTests.feed
    apply = inc.IncrementTests.apply
    labs = inc.IncrementTests.labs

    def blocked(self, *rows, start=0, action="preview"):
        result = self.feed(action, payload(*rows))
        self.assertEqual((result["status"], result["start"], result["end"]), ("BLOCKED", start, start))
        self.assertEqual(result["line"], len(rows))
        self.assertNotIn("token", result)
        return result["error"]

    def test_require_real_keys_item_and_business_date_before_writing(self):
        for fields in (dict(patient_key="  "), dict(patient_key="NaN"), dict(patient_key="未提供"),
                       dict(record_key="null", visit_key="null"), dict(department="--"),
                       dict(event_date="2026-02-29"), dict(event_date="20260404"), dict(event_date="2026-W13-5"),
                       dict(updated_at="0001-01-01T00:00:00+08:00"), dict(updated_at="2026-04-04T00:00:00")):
            with self.subTest(fields=fields):
                self.blocked(dict(VISIT, **fields))
        for fields in (dict(record_key="N/A"), dict(visit_key="___"), dict(patient_key="unknown"),
                       dict(patient_key="错误归属"), dict(item_code=" NULL "), dict(item_name="未知"),
                       dict(order_key="N/A"), dict(specimen_key="___"), dict(report_key="NaN"),
                       dict(unit="--"), dict(unit="未知"), dict(unit="NO_UNIT"), dict(unit="NA"),
                       dict(result_value="1_0"), dict(result_value="1e-900"), dict(result_value="1e999999999999999999999"),
                       dict(result_value="1", result_text="1.0000000000000001"),
                       dict(ref_low="10", ref_high="9"), dict(ref_high="inf"), dict(ref_low="0_1"),
                       dict(result_kind="TEXT", result_value="", result_text="NULL"),
                       dict(result_kind="TEXT", result_value="", result_text="___"),
                       dict(result_kind="EMPTY"), dict(result_kind="WITHHELD", result_value="", result_text="0"),
                       dict(result_kind=""), dict(change_no=1), dict(change_no=3)):
            with self.subTest(fields=fields):
                self.blocked(VISIT, dict(LAB, **fields))
        self.assertEqual(self.feed()["sources"][0]["watermark"], 0)
        self.assertEqual(self.labs()["total"], 0)

    def test_missing_states_and_true_qualitative_results_stay_distinct(self):
        text = dict(LAB, result_kind="TEXT", unit="", result_value="")
        rows = [VISIT, dict(LAB, item_code="NA", item_name="Na", result_text="___"), dict(LAB, unit="nA"),
                dict(LAB, result_kind="NO_UNIT", unit=""),
                *(dict(text, result_text=value) for value in ("阴性", "未检出", "-", "+", "NONE")),
                dict(text, result_kind="EMPTY"), dict(text, result_kind="WITHHELD")]
        for i, row in enumerate(rows[1:], 2):
            row.update(change_no=i, record_key=f"K{i}")
        body = payload(*rows)
        expected = {"NO_UNIT": 1, "EMPTY": 1, "WITHHELD": 1}
        self.assertEqual(self.feed("preview", body)["review"], expected)
        self.assertEqual(self.apply(body)["review"], expected)
        with self.svc.db.session() as conn:
            values = conn.execute("SELECT val,val_text FROM raw_labs WHERE tenant_id=?", (inc.EMPTY,)).fetchall()
        self.assertCountEqual([tuple(v) for v in values], [(0, "___"), (0, "0"), (0, "0"),
                              *((None, v) for v in ("阴性", "未检出", "-", "+", "NONE", "", "___"))])
        replay = self.apply(body)
        self.assertEqual(replay["skipped"], len(rows))
        self.assertNotIn("review", replay)

    def test_confirmation_rolls_back_partial_correction_and_rejects_wrong_delete_owner(self):
        self.apply(payload(VISIT, LAB))
        change = dict(LAB, change_no=3, result_value="1")
        error = self.blocked(change, dict(LAB, change_no=4, record_key="L2", item_name="___"),
                             start=2, action="run")
        self.assertIn("项目", error)
        self.assertEqual(self.labs()["rows"][0]["detail"]["valueAsNumber"], 0)
        delete = dict(change_no=3, domain="LIS", operation="DELETE", record_key="L1", updated_at=STAMP)
        for fields in (dict(patient_key="另一个人"), dict(visit_key="另一次就诊")):
            self.blocked(dict(delete, **fields), start=2, action="run")
        state = self.feed()
        self.assertEqual(state["sources"][0]["watermark"], 2)
        self.assertNotIn("另一个人", str(state["history"]))
        self.assertEqual(self.apply(payload(delete))["deleted"], 1)

    def test_legacy_checkpoint_can_replay_but_not_change_or_bypass_new_gate(self):
        old = dict(LAB, item_name="未知")
        with patch("app.incremental.is_missing", return_value=False):
            self.apply(payload(VISIT, old))
        self.assertEqual(self.apply(payload(old))["skipped"], 1)
        self.blocked(dict(old, result_value="7"), start=2)
        self.blocked(dict(old, change_no=3), start=2)
        self.assertEqual(self.apply(payload(old, dict(LAB, change_no=3)))["updated"], 1)

    def test_duplicate_on_page_boundary_does_not_commit_first_copy(self):
        first = dict(zip(COLUMNS, inc.VISIT.split(",")))
        with patch("app.incremental.LIMIT", 1), patch("app.incremental.sources", return_value={"demo": None}), \
             patch("app.incremental.pull", return_value=[first, first]):
            result = self.feed("preview", {"source": "demo"})
            self.assertEqual((result["status"], result["end"]), ("BLOCKED", 0))
            self.assertIn("重复", result["error"])
            self.assertEqual(self.feed()["sources"][1]["watermark"], 0)

    def test_legacy_unit_marker_is_flagged_not_assumed_to_be_a_unit(self):
        body = inc.IncrementTests.csv(self, inc.VISIT, inc.LAB.replace("mg/dL", "-"))
        self.assertEqual(self.feed("preview", body)["review"]["NO_UNIT"], 1)
        self.assertEqual(self.apply(body)["review"]["NO_UNIT"], 1)
        self.assertEqual(self.labs()["rows"][0]["detail"]["unitStd"], "-")
        self.blocked(dict(LAB, change_no=3, unit="-"), start=2)


class ProjectFeedGateTests(ProjectCase):
    def test_empty_blocks_entire_page_while_withheld_is_only_a_status(self):
        self.start()
        self.grant()
        self.apply(inc.VISIT)
        version = self.board()["version"]
        absent = dict(LAB, change_no=3, record_key="L2", result_kind="EMPTY", unit="", result_value="")
        later = dict(LAB, change_no=4, record_key="L3", result_kind="NO_UNIT", unit="")
        for bad in (absent, dict(absent, result_kind="TEXT", result_text="NULL"),
                    dict(absent, result_kind="TEXT", result_text="EMPTY")):
            for action in ("preview", "run"):
                result = self.call("/feeds/" + action, payload(LAB, bad, later))
                self.assertEqual((result["status"], result["line"], result["start"], result["end"]),
                                 ("BLOCKED", 2, 1, 1))
                self.assertIn("整批未写入", result["error"])
        self.assertEqual(self.call("/feeds")["sources"][0]["watermark"], 1)
        self.assertEqual(self.board()["version"], version)
        body = payload(LAB, dict(absent, result_kind="WITHHELD"), later)
        preview = self.call("/feeds/preview", body)
        self.assertEqual(preview["review"], {"NO_UNIT": 1, "EMPTY": 0, "WITHHELD": 1})
        done = self.call("/feeds/run", dict(body, token=preview["token"]))
        self.assertEqual((done["added"], done["end"]), (3, 4))
        with self.svc.db.session() as conn:
            rows = conn.execute("SELECT val,val_text FROM raw_labs WHERE tenant_id=?", (self.tid,)).fetchall()
        self.assertCountEqual([tuple(v) for v in rows], [(0, "0"), (None, "___"), (0, "0")])
