"""授权终日包含至 23:59:59，临床事件的相对秒以实际入院时刻为准。"""
import json
import secrets
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

from app import stage_fields, variable_sources


def key():
    return secrets.token_hex(9)


class CourseCutoff(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2042, 1, 1, 23, 59, 50) + timedelta(days=secrets.randbelow(500))
        self.anchor = self.start.date() - timedelta(days=35 + secrets.randbelow(120))
        self.visit, self.patient, self.batch = key(), key(), key()
        self.episode = dict(rawSyxh=self.visit, visitTypeStd="INPATIENT", episodeId=key(), personId=key(),
                            anchorEventDate=str(self.anchor), batchId=self.batch, modalitiesBitmap=["HIS"],
                            lisDetails=[], crossModalQcStatus="PASS")
        self.scope = dict(start=str(self.anchor), end=str(self.anchor), department="",
                          fields={"visits":["episodeId","anchorEventDate"]},
                          variables=list(variable_sources.GRANTS))

    def prepare(self, duration, entries, **scope):
        scope = dict(self.scope, **scope)
        times = {self.visit:(self.patient, self.start, duration)}
        rows = [dict(domain="EVENT", seq=n, visit_key=self.visit, patient_key=self.patient,
                     event_kind=kind, event_code=code, event_value=value,
                     event_time=str(self.start + timedelta(seconds=seconds)))
                for n, (seconds, kind, code, value) in enumerate(entries, 1)]
        files = [(self.batch, "增量", {"relativePath":key()}, json.dumps(rows).encode())]
        observed = variable_sources.events(files, scope["variables"], {self.visit:self.episode}, times, scope)
        return variable_sources.with_course(None, self.episode, scope,
            prepared=({self.batch}, times, observed, {}, set()))

    def project(self, ep, **scope):
        result, = stage_fields.project(SimpleNamespace(unlinked_events=set()), [ep], dict(self.scope, **scope), "fusion")
        self.assertNotIn("_courseMidnight", json.dumps(result))
        self.assertNotIn(str(self.start), json.dumps(result))
        return result

    def test_same_day_discharge_and_followup(self):
        ep = self.prepare(7, [(0,"service","A","START"), (1,"treatment","RX","GIVEN"),
                              (4,"service","B","START"), (7,"diagnosis","I10","ICD10"),
                              (9,"followup","FU","0"), (10,"followup","LATE","1")])
        course = self.project(ep)["course"]
        self.assertEqual([e["seconds"] for e in course["events"]], [0,1,4,7,9])
        self.assertEqual(course["duration"], 7)
        self.assertNotIn("truncated", course)
        self.assertEqual([(s["start"],s["end"]) for s in course["segments"]], [(0,4),(4,7)])

    def test_midnight_discharge_without_service(self):
        for duration in (10,11):
            with self.subTest(duration=duration):
                ep = self.prepare(duration, [(1,"treatment","RX","GIVEN"), (9,"treatment","LAST","GIVEN"),
                                             (10,"treatment","LATE","GIVEN")], variables=["treatment"])
                course = self.project(ep, variables=["treatment"])["course"]
                self.assertEqual([e["seconds"] for e in course["events"]], [1,9])
                self.assertTrue(course["truncated"])
                self.assertFalse({"segments","duration","counts"} & course.keys())

    def test_midnight_admission_and_multiday_window(self):
        self.start = self.start.replace(hour=0, minute=0, second=0)
        end = str(self.anchor + timedelta(days=1))
        ep = self.prepare(172800, [(s,"treatment","RX","GIVEN") for s in (1,86400,172799,172800)], end=end)
        course = self.project(ep, end=end)["course"]
        self.assertEqual([e["seconds"] for e in course["events"]], [1,86400,172799])
        self.assertNotIn("duration", course)

    def test_second_projection_restricts_time_and_grants_independently(self):
        ep = self.prepare(12, [(0,"service","A","START"), (1,"treatment","RX","GIVEN"),
                               (9,"service","B","START"), (10,"treatment","LATE","GIVEN")], end="")
        self.assertEqual(len(ep["course"]["events"]), 4)
        course = self.project(ep, variables=["treatment"])["course"]
        self.assertEqual([e["code"] for e in course["events"]], ["RX"])
        self.assertFalse({"segments","duration","counts"} & course.keys())
        self.assertNotIn("course", self.project(ep, variables=[]))
        merged = self.project(ep)["course"]
        self.assertEqual([e["seconds"] for e in merged["events"]], [0,1,9])
        self.assertEqual([s["end"] for s in merged["segments"]], [9,10])
        self.assertNotIn("duration", merged)

    def test_missing_clock_cannot_authorize_a_later_second(self):
        ep = dict(self.episode, course=dict(duration=20, events=[
            dict(kind="treatment", code="RX", seconds=s) for s in (None,-1,0,1,9,10)]))
        for value in (None,0,-1,86401,True,"10"):
            with self.subTest(invalid=value):
                course = self.project(dict(ep, _courseMidnight=value))["course"]
                self.assertEqual([e["seconds"] for e in course["events"]], [0])
                self.assertNotIn("duration", course)

    def test_legacy_clipped_interval_still_bounds_treatment(self):
        ep = dict(self.episode, course=dict(truncated=True, segments=[dict(end=10)], events=[
            dict(kind="treatment", code="RX", seconds=s) for s in (1,9,10,11)]))
        result = self.project(ep, variables=["treatment"])["course"]
        self.assertEqual([e["seconds"] for e in result["events"]], [1,9])
        self.assertNotIn("segments", result)
        self.assertNotIn("duration", result)
