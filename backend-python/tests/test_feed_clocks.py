"""第四版增量契约。使用临时科研库及单独的只读来源。"""
import csv
import io
import json
from unittest.mock import patch

import test_feed_coverage as coverage
import test_incremental as inc
from test_intake_review import request
from test_project_spaces import FIELDS, SCIENTIST, VIEW, ProjectCase
from app.incremental import COLUMNS, EXTENDED, TYPED

TIMED = TYPED + ["visit_type", "admitted_at", "discharged_at", "sampled_at"]
STAMP = "2031-09-17T18:24:09+08:00"
BASE = dict(operation="UPSERT", visit_key="SYN-V84", patient_key="SYN-P28", event_date="2031-09-16",
            updated_at=STAMP)
HIS = dict(BASE, change_no=1, domain="HIS", record_key="SYN-V84", department="合成心内科",
           item_code="TEST-D98", item_name="合成诊断甲")
LIS = dict(BASE, change_no=2, domain="LIS", record_key="SYN-L42", item_code="TEST-T43",
           item_name="合成指标乙", result_value="0.83", result_kind="NUMBER", unit="ng/L")
VISIT = dict(HIS, visit_type="住院", admitted_at="2031-09-16T08:03:05")
LAB = dict(LIS, sampled_at="2031-09-16 09:12:36")


def payload(*rows, columns=TIMED):
    buf = io.StringIO()
    out = csv.DictWriter(buf, columns)
    out.writeheader()
    out.writerows(rows)
    return {"source": "CSV", "csv": buf.getvalue()}


class CleanProject(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()


class MissingVisitType(CleanProject):
    def test_missing_visit_type_does_not_hide_general_lab_search(self):
        self.start("心内科合成增量")
        self.grant()
        self.apply("1,HIS,UPSERT,CV01,CV01,CP01,2025-08-10,心内科,,,,",
                   "2,LIS,UPSERT,CL01,CV01,CP01,2025-08-10,,CARD01,合成指标,7,ng/L",
                   "3,LIS,UPSERT,CL02,CV01,CP01,2025-08-11,,CARD01,合成指标,9,ng/L")
        self.call("/ingestion/upload", request({"独立记录.txt":"合成文书"}))
        self.govern()
        for view in ("items", "variable-options"):
            self.assertEqual(self.act("preview-cohort", view=view), dict(stays=0, missingVisitType=1, items=[]))
            self.act("preview-cohort", VIEW, 403, view=view)
        self.assertEqual(self.act("preview-cohort", criteria={"domain":"labs"})["hits"], 2)

    def test_missing_visit_type_respects_reviewed_project_scope(self):
        self.start("心内科合成混合就诊", scope=dict(fields={"labs":FIELDS}, department="心内科",
                                               start="2025-01-01", end="2025-12-31"))
        self.member(SCIENTIST, "RESEARCH")
        self.grant()
        visits = """syxh,id_card,visit_type,入院时间,出院时间,dept_name
V1,P1,,2025-08-10,2025-08-11,心内科
V2,P1,,2025-08-12,2025-08-13,呼吸科
V3,P1,,2024-08-12,2024-08-13,心内科
V4,P1,,2026-08-12,2026-08-13,心内科
V5,P1,门诊,2025-08-14,2025-08-14,心内科
V6,P1,住院,2025-08-15,2025-08-16,心内科
"""
        labs = """syxh,pat_id_card,检验时间,local_code,local_name,val,unit
V1,P1,2025-08-10,OTHER,合成指标二,15,ng/L
V6,P1,2025-08-15,CARD01,合成指标,7,ng/L
"""
        self.call("/ingestion/upload", request({"his.csv":visits, "lis.csv":labs}))
        self.govern()
        for view in ("items", "variable-options"):
            options = self.act("preview-cohort", SCIENTIST, view=view)
            self.assertEqual((options["stays"], options["missingVisitType"]), (1, 1))
            self.assertEqual([r["code"] for r in options["items"]], ["CARD01"])
        result = self.act("preview-cohort", SCIENTIST, criteria=dict(
            domain="labs", code="CARD01", unit="ng/L", minimum=1,
            encounter=dict(window="hours", pick="first", fromHour=0, toHour=24)))
        self.assertEqual(result["screening"]["reasons"], {"noTime":1})


class FeedClockTests(CleanProject):
    apply = inc.IncrementTests.apply

    def setUp(self):
        super().setUp()
        self.start(name="合成心内科增量时刻核对")
        self.grant()

    def feed(self, action="", body=None, status=200):
        return self.call("/feeds" + ("/" + action if action else ""), body, status=status)

    def labs(self):
        return self.call("/records", {"view": "labs"})

    def first(self, status=200):
        return self.act("preview-cohort", status=status, group="included", criteria=dict(
            domain="labs", code=LAB["item_code"], unit=LAB["unit"], minimum=0,
            encounter=dict(window="hours", pick="first", fromHour=0, toHour=24)))

    def test_verified_time_across_batches_and_cell_evidence(self):
        self.apply(payload(dict(VISIT, discharged_at="2031-09-21 12:00:00")))
        self.apply(payload(dict(LAB, event_date="2031-09-17", sampled_at="2031-09-17 08:03:05"),
                           dict(LAB, change_no=3, record_key="SYN-L43", result_value="0")))
        self.govern()
        data = self.first()
        self.assertEqual(data["events"], 1)
        chosen = data["page"]["rows"][0]["chosen"]
        self.assertEqual((chosen["seconds"], chosen["value"]), (4171, 0))
        self.assertNotIn(LAB["sampled_at"], str(data))
        cohort = self.act("cohort", name="时点", criteria=dict(domain="labs", code=LAB["item_code"]))
        plan = dict(firstHours=24, beforeHours=24, afterHours=24, days=30,
                    labs=[dict(key="v", code=LAB["item_code"], unit=LAB["unit"], metrics=["first"])])
        selection = dict(cohortId=cohort["id"], selection=dict(domain="analysis", plan=plan))
        preview = self.act("preview-extract", **selection)
        self.assertEqual(preview["rows"][0]["v_first"], 0)
        row = self.act("preview-extract", **selection, field="v_first",
                       episodeId=preview["rows"][0]["episodeId"], proof=preview["proof"])
        self.assertEqual((row["anchor"]["line"], row["sources"][0]["line"]), (1, 3))
        self.assertNotIn(LAB["sampled_at"], str(row))
        with self.svc.db.session() as conn:
            conn.execute("UPDATE feed_events SET payload=replace(payload,'09:12:36','09:12:37') "
                         "WHERE tenant_id=? AND seq=3", (self.tid,))
        self.first(status=409)

    def test_open_stay_does_not_invent_discharge_or_first(self):
        self.apply(payload(VISIT, LAB))
        self.govern()
        self.assertEqual(self.first()["screening"]["reasons"], {"noTime": 1})

    def test_last_correction_not_stale_timestamp(self):
        self.apply(payload(dict(VISIT, discharged_at="2031-09-18 14:30:00"), LAB))
        self.apply(payload(dict(LAB, change_no=3, sampled_at="2031-09-16 08:03:19")))
        self.govern()
        self.assertEqual(self.first()["page"]["rows"][0]["chosen"]["seconds"], 14)

    def visit(self):
        with self.svc.db.session() as db:
            return tuple(db.execute("""SELECT visit_type,admit_date,discharge_date FROM raw_visits
                                      WHERE tenant_id=?""", (self.tid,)).fetchone())

    def test_source_times_are_private_and_normalized_before_replay(self):
        self.assertEqual(self.feed().get("timed"), TIMED)
        body = payload(VISIT, LAB)
        preview = self.feed("preview", body)
        self.assertEqual(self.labs()["total"], 0)
        done = self.apply(body)
        self.assertEqual(done["added"], 2)
        self.assertEqual(self.labs()["total"], 1)
        self.assertEqual(self.visit(), ("INPATIENT", "2031-09-16", ""))
        with self.svc.db.session() as db:
            visit, lab = [json.loads(r[0]) for r in db.execute(
                "SELECT payload FROM feed_events WHERE tenant_id=? ORDER BY seq", (self.tid,))]
        self.assertEqual((visit["visit_type"], visit["admitted_at"], visit["discharged_at"]),
                         ("INPATIENT", "2031-09-16 08:03:05", ""))
        self.assertEqual(lab["sampled_at"], LAB["sampled_at"])
        for stamp in (visit["admitted_at"], VISIT["admitted_at"], lab["sampled_at"]):
            self.assertNotIn(stamp, str((preview, done, self.feed(), self.labs())))
        replay = payload(dict(VISIT, visit_type="INPATIENT", admitted_at=visit["admitted_at"]), LAB)
        self.assertEqual(self.apply(replay)["skipped"], 2)
        wrong = payload(dict(LAB, sampled_at="2031-09-16 09:12:37"))
        self.assertEqual(self.feed("preview", wrong)["status"], "BLOCKED")

    def test_clock_only_change_binds_token_and_replaces_latest_time(self):
        self.apply(payload(VISIT, LAB))
        changed = dict(LAB, change_no=3, sampled_at="2031-09-16T09:12:37")
        preview = self.feed("preview", payload(changed))
        other = payload(dict(changed, sampled_at="2031-09-16T09:12:38"))
        self.feed("run", dict(other, token=preview["token"]), status=409)
        self.assertEqual(self.feed()["sources"][0]["watermark"], 2)
        self.assertEqual(self.apply(other)["updated"], 1)
        with self.svc.db.session() as db:
            rows = db.execute("""SELECT json_extract(payload,'$.sampled_at') FROM feed_events
                               WHERE tenant_id=? AND seq>=2 ORDER BY seq""", (self.tid,))
            self.assertEqual([r[0] for r in rows], [LAB["sampled_at"], "2031-09-16 09:12:38"])

    def test_clocks_and_domains_fail_closed_with_no_partial_page(self):
        for fields in (dict(visit_type=""), dict(visit_type="未知"), dict(sampled_at=LAB["sampled_at"]),
                       dict(admitted_at=""), dict(admitted_at="2031-09-15 23:59:59"),
                       dict(discharged_at="2031-09-16 08:03:04"), dict(discharged_at="2031-09-18")):
            with self.subTest(fields=fields):
                self.assertEqual(self.feed("preview", payload(dict(VISIT, **fields)))["status"], "BLOCKED")
        bad = ("", "2031-09-16", "2031-09-16 09:12", "2031-09-16 09:12:36.0", "2031-09-16 24:00:00",
               "2031-09-16T09:12:36+08:00", "2031-09-16T09:12:36Z", "2031-09-17T00:00:00")
        for fields in (dict(visit_type="急诊"), dict(admitted_at=VISIT["admitted_at"]),
                       dict(discharged_at=LAB["sampled_at"]), *(dict(sampled_at=t) for t in bad)):
            with self.subTest(fields=fields):
                fail = self.feed("run", payload(VISIT, dict(LAB, **fields)))
                self.assertEqual((fail["status"], fail["line"], fail["end"]), ("BLOCKED", 2, 0))
        self.assertEqual(self.feed()["sources"][0]["watermark"], 0)
        self.assertEqual(self.apply(payload(VISIT, LAB))["added"], 2)

    def test_old_keys_can_gain_times_but_not_lose_them_by_downgrade(self):
        self.apply(payload(HIS, columns=EXTENDED))
        self.apply(payload(LIS, columns=TYPED))
        self.assertEqual(self.apply(payload(HIS, LIS))["skipped"], 2)
        visit = dict(VISIT, change_no=3, visit_type="急诊", discharged_at="2031-09-17T00:00:00")
        self.assertEqual(self.apply(payload(visit, dict(LAB, change_no=4)))["updated"], 2)
        self.assertEqual(self.visit(), ("EMERGENCY", "2031-09-16", "2031-09-17"))
        for row in (HIS, LIS):
            old = payload(dict(row, change_no=5, updated_at="2031-09-18T00:00:00Z"), columns=TYPED)
            self.assertEqual(self.feed("preview", old)["status"], "BLOCKED")
        for row in (dict(LAB, patient_key="SYN-P99"), dict(VISIT, updated_at="2031-09-15T00:00:00Z")):
            self.assertEqual(self.feed("preview", payload(dict(row, change_no=5)))["status"], "BLOCKED")
        correction = dict(VISIT, change_no=5, visit_type="门诊", admitted_at="2031-09-15 23:00:00",
                          event_date="2031-09-15")
        self.assertEqual(self.apply(payload(correction))["updated"], 1)
        self.assertEqual(self.visit(), ("OUTPATIENT", "2031-09-15", ""))
        remove = dict(change_no=6, operation="DELETE", domain="LIS", record_key="SYN-L42", updated_at=STAMP)
        delete_visit = dict(remove, change_no=7, domain="HIS", record_key="SYN-V84")
        self.assertEqual(self.apply(payload(remove, delete_visit))["deleted"], 2)

    def test_readonly_view_upgrades_checkpoint_and_restores_original_timed_row(self):
        original = ",".join(str(HIS.get(k, "")) for k in COLUMNS)
        db, config = coverage.source(self, self.tid, original)
        source = {"source": "H"}
        self.assertEqual(self.apply(source)["end"], 1)
        other = self.feed("preview", payload(dict(LAB, change_no=1)))
        self.assertEqual((other["status"], other["end"]), ("BLOCKED", 0))
        self.assertIn("对应就诊", other["error"])
        for column in TIMED[len(COLUMNS):]:
            db.execute(f"ALTER TABLE hospital_changes ADD COLUMN {column} TEXT")
        config.write_text(json.dumps(dict(json.loads(config.read_text()), contract=4)))
        for row in (dict(VISIT, change_no=2), dict(LAB, change_no=3)):
            db.execute(f"INSERT INTO hospital_changes VALUES({','.join('?' for _ in TIMED)})",
                       [row.get(k) for k in TIMED])
        db.executemany("INSERT INTO hospital_manifest VALUES(?,?,?,?)",
                       [("HIS", "SYN-V84", "UPSERT", 2), ("LIS", "SYN-L42", "UPSERT", 3)])
        db.execute("ALTER TABLE hospital_changes RENAME TO events")
        db.execute("CREATE VIEW hospital_changes AS SELECT * FROM events")
        db.execute("UPDATE events SET sampled_at='2031-09-16 09:12:36' WHERE change_no=1")
        self.assertEqual(self.feed("preview", source)["status"], "BLOCKED")
        db.execute("UPDATE events SET sampled_at=NULL WHERE change_no=1")
        self.assertEqual(self.apply(source)["end"], 3)
        self.assertEqual(self.apply(source)["status"], "UNCHANGED")
        with self.svc.db.session() as conn:
            conn.execute("DELETE FROM raw_visits WHERE tenant_id=?", (self.tid,))
        repair = dict(source, mode="repair", repairSeq="2")
        self.assertEqual(self.apply(repair)["end"], 3)
        self.assertEqual(self.visit(), ("INPATIENT", "2031-09-16", ""))
        self.assertEqual(self.feed("reconcile", source)["status"], "MATCHED")
