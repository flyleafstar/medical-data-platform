"""Inpatient lab selection through the project HTTP and release boundaries."""
import json

from app.identity import episode_id
from app.lab_timing import instant
from test_intake_review import ADMIT, LABS, request
from test_project_spaces import A, FIELDS, PICK, SCIENTIST, VIEW, ProjectCase


def rule(pick="first", window="hours", **changes):
    spec = dict(pick=pick, window=window)
    if window == "hours":
        spec.update(fromHour=0, toHour=24)
    return dict(dict(domain="labs", code="50931", unit="mg/dL", minimum=120, encounter=spec), **changes)


class StayCohort(ProjectCase):
    def setup_stays(self, fields=FIELDS):
        self.start(scope={"fields": {"labs": fields}})
        self.member(SCIENTIST, "RESEARCH")
        self.grant()
        visits = ADMIT + "".join(f"101,{i},2160-03-04 04:00:00,2160-03-05 12:00:00\n" for i in range(201, 213))
        tests = LABS + """1,101,201,50931,142,142,2160-03-04 08:00:00,mg/dL
2,101,201,50931,108,108,2160-03-04 05:00:00,mg/dL
3,101,202,50931,120,120,2160-03-04 04:00:00,mg/dL
4,101,202,50931,130,130,2160-03-04 06:00:00,mg/dL
5,101,203,50931,131,131,2160-03-05 04:00:00,mg/dL
6,101,204,50931,140,140,2160-03-04 03:59:59,mg/dL
7,101,205,50931,102,102,2160-03-04,mg/dL
8,101,205,50931,158,158,2160-03-04 04:10:00,mg/dL
9,101,206,50931,121,121,2160-03-04 04:11:00,mg/dL
10,101,206,50931,89,89,2160-03-04 04:11:00,mg/dL
11,101,207,50931,140,140,2160-03-04 04:59:59,mmol/L
12,101,208,50931,___,,2160-03-04 07:00:00,mg/dL
13,101,209,50912,123,123,2160-03-04 05:00:00,mg/dL
14,101,210,50931,0,0,2160-03-04 04:00:00,mg/dL
15,101,211,50931,123,123,2160-03-05 12:00:00,mg/dL
16,101,211,50931,155,155,2160-03-05 12:00:01,mg/dL
"""
        self.call("/ingestion/upload", request({"admissions.csv": visits}))
        self.call("/ingestion/upload", request({"labevents.csv": tests}))
        self.govern()

    def preview(self, spec=None, **options):
        return self.act("preview-cohort", SCIENTIST, criteria=spec or rule(), **options)

    def test_order_before_threshold_and_unknowns(self):
        self.setup_stays()
        x = self.preview()
        self.assertEqual((x["events"], x["patients"], x["hits"]), (1, 1, 1))
        self.assertEqual(x["screening"]["reasons"], dict(
            meets=1, otherMet=1, window=2, outside=1, noTime=1, tie=1,
            noItem=1, noLabs=1, unit=1, noValue=1, noneMet=1))
        key = self.preview(group="excluded", reason="otherMet")["page"]["rows"][0]["episodeId"]
        d = self.preview(episodeId=key, preview=x["preview"])["page"]
        self.assertEqual([(r["value"], r["seconds"], r["why"]) for r in d["rows"]],
                         [(108, 3600, "chosen"), (142, 14400, "unused")])
        for secret in ("MIMIC_", "2160-03-04 05:", "hadm", "loinc", "admitted", "lab_id", "BATCH_", "source_record"):
            self.assertNotIn(secret, json.dumps(d))
        self.preview(group="included", episodeId=key, status=404)
        self.preview(episodeId=episode_id("other", "MIMIC_H_201"), status=404)
        self.assertEqual(self.preview(rule("any"))["hits"], 5)
        self.assertEqual(self.preview(rule("first", "stay"))["events"], 3)
        self.assertEqual(self.preview(rule("last", "stay"))["events"], 4)
        self.assertEqual(self.preview(rule("max"))["events"], 3)
        self.assertEqual(self.preview(rule("min"))["events"], 1)
        self.assertEqual(self.preview(rule(minimum=0, maximum=0))["hits"], 1)
        zero = self.preview(rule(minimum=9999))
        self.assertEqual(zero["events"], 0)
        self.act("cohort", SCIENTIST, 400, name="空", criteria=rule(minimum=9999), preview=zero["preview"])

    def test_compare_is_per_stay_and_does_not_change_the_saved_definition(self):
        self.setup_stays()
        x = self.preview()
        other = self.preview(compare="last", side="other", preview=x["preview"])
        self.assertEqual(other["comparison"], dict(pick="last", both=1, current=0, other=1, neither=10))
        self.assertEqual(other["preview"], x["preview"])
        row, = other["page"]["rows"]
        self.assertEqual((row["chosen"]["value"], row["alternative"]["chosen"]["value"]), (108, 142))
        key = row["episodeId"]
        d = self.preview(compare="last", side="other", episodeId=key)["page"]
        self.assertEqual([r["value"] for r in d["rows"] if r.get("compared")], [142])
        self.assertNotIn("measurementId", json.dumps(d))
        self.assertNotIn("MIMIC_", json.dumps(d))
        self.preview(compare="last", side="both", episodeId=key, status=404)
        self.preview(compare="first", status=400)
        self.preview(compare="bad", status=400)
        self.preview(side="current", status=400)
        self.preview(compare="min", side="bad", status=400)
        any_rule = rule("any", "linked")
        linked = self.preview(any_rule, compare="first")
        self.assertEqual(linked["comparison"]["both"], self.preview(rule("first", "linked"))["events"])
        self.assertEqual(linked["preview"], self.preview(any_rule)["preview"])
        cohort = self.act("cohort", SCIENTIST, name="仅按首次入组", criteria=rule(), preview=other["preview"])
        self.assertEqual(cohort["events"], 1)
        self.assertNotIn("comparison", cohort)
        self.act("participants", SCIENTIST, 404, cohortId=cohort["id"], episodeId=key)

    def test_approved_selection_frozen_and_rechecked(self):
        self.setup_stays()
        proof = self.preview()["preview"]
        self.act("cohort", SCIENTIST, 409, name="旧试算", criteria=rule("any"), preview=proof)
        self.act("cohort", SCIENTIST, 409, name="未试算", criteria=rule())
        cohort = self.act("cohort", SCIENTIST, name="第一条", criteria=rule(), preview=proof)
        saved = self.act("participants", SCIENTIST, cohortId=cohort["id"], episodeId=episode_id(self.tid,"MIMIC_H_202"))
        self.assertEqual(saved["stay"]["chosen"]["value"], 120)
        self.act("participants", SCIENTIST, 404, cohortId=cohort["id"], episodeId=episode_id(self.tid,"MIMIC_H_201"))
        self.assertEqual(cohort["screening"]["rows"], {"hit":1,"item":2,"all":2})
        self.assertEqual(self.preview(removed="value")["page"]["total"], 4)
        item = self.act("preview-extract", SCIENTIST, cohortId=cohort["id"], selection=dict(PICK,rows="item"))
        self.assertEqual(item["total"], 2)
        key = self.freeze(cohort["id"], actor=SCIENTIST)
        self.publish(key)
        download = self.approve(key)
        self.assertEqual(json.loads(self.call(download, {}, VIEW)), {"localCode":"50931","valueAsNumber":120})
        self.assertEqual(self.call("/projects/content", {"datasetId":key}, VIEW)["total"], 1)
        # A changed competing result must not silently leave the first-only manifest usable.
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET val=121 WHERE tenant_id=? AND source_record_id='MIMIC_IV:4'", (self.tid,))
        self.call("/projects/content", {"datasetId":key}, VIEW, 409)
        self.call(download, {}, VIEW, 409)

    def test_permission_precision_and_tampered_original(self):
        self.setup_stays()
        for who in (VIEW,A):
            self.act("preview-cohort", who, 403, criteria=rule())
            self.act("preview-cohort", who, 403, view="items")
        for bad in (rule("typo"), rule(window="yesterday"), rule(unit=""), rule(domain="visits"), rule(query="x"),
                    rule(encounter=[]), rule(encounter=dict(window="hours", pick="any", fromHour=True, toHour=24)),
                    rule(encounter=dict(window="hours", pick="first", fromHour=24, toHour=24))):
            self.preview(bad,status=400)
        self.assertIsNone(instant("2160-01-01"))
        self.assertIsNone(instant("2160-01-01 00:00"))
        self.assertEqual(self.preview()["events"],1)
        original, = (self.svc.db.uploads_root/self.tid).rglob("labevents.csv")
        original.write_bytes(b"damaged")
        self.preview(status=409)
        self.assertGreater(self.preview(rule("any","linked"))["events"],1)

    def test_hospital_csv_requires_confirmed_keys_and_time_basis(self):
        self.start()
        self.member(SCIENTIST,"RESEARCH")
        self.grant()
        his = "syxh,id_card,visit_type,入院时间,出院时间,dept_name\n" + "".join(
            f"V{i},P1,住院,2025-03-04 03:00:00,2025-03-05 02:59:00,内科\n" for i in range(1,4))
        lis = "syxh,pat_id_card,检验时间,local_code,local_name,val,unit\n"
        records = lis + "V1,P1,2025-03-04 03:30:00,50931,测试,123,mg/dL\nV2,P1,2025-03-04,50931,测试,123,mg/dL\n"
        report = lis.replace("检验时间","报告日期") + "V3,P1,2025-03-04 04:00:00,50931,测试,135,mg/dL\n"
        self.call("/ingestion/upload",request({"his.csv":his,"lis.csv":records,"report.csv":report}))
        self.govern()
        data = self.preview()
        self.assertEqual(data["screening"]["reasons"], {"meets":1,"noTime":2})
        chosen = self.preview(group="included")["page"]["rows"][0]["chosen"]
        self.assertEqual((chosen["clock"],chosen["seconds"]), ("LIS",1800))
        self.assertEqual(self.preview(rule("any","linked"))["events"],3)

    def test_missing_approved_time_field(self):
        self.setup_stays([k for k in FIELDS if k!="measureTimeShifted"])
        self.preview(status=403)
        self.act("preview-cohort", SCIENTIST, 403, view="items")
