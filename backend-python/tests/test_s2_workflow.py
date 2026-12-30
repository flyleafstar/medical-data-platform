"""仅用当次生成的就诊及增量行，核对跨批次病程。"""
import json
from datetime import datetime, timedelta

from test_project_spaces import A, FIELDS, ref
from test_s2_course import EmptyCourseCase
from test_s2_feed import key, revision, text


def changes():
    start = datetime(2052, 6, 9, 7, 13, 11)
    visit = key()
    ids = dict(visit_key=visit, patient_key=key(), operation="UPSERT")
    def row(n, domain, seconds, **values):
        at = start + timedelta(seconds=seconds)
        return revision(dict(ids, domain=domain, record_key=visit if domain=="HIS" else key(),
                             event_date=str(at.date()), **values), n)
    def event(n, kind, at, code, value):
        return row(n,"EVENT",at,event_kind=kind,event_code=code,
                   event_time=str(start+timedelta(seconds=at)),event_value=value)
    def sample(n, at):
        return row(n,"LIS",at,department="CARD",item_code="K1",item_name="钾",unit="mmol/L",
                   result_kind="NUMBER",result_value=str(n),specimen="血清",method="电极法",
                   sampled_at=str(start+timedelta(seconds=at)))
    return [
        row(1,"HIS",0,department="CARD",admitted_at=str(start),discharged_at=str(start+timedelta(days=2)),
            visit_type="INPATIENT",item_code="I50.9"),
        event(2,"service",0,"CARD","START"),sample(3,60),sample(4,120),
        event(5,"service",60,"OTHER","START"),event(6,"service",120,"CARD","START"),
        event(7,"treatment",80,"RXA","GIVEN"),event(8,"diagnosis",172800,"I50.9","ICD10"),
        event(9,"followup",259200,"FU30","0"),
    ]


class CarePath(EmptyCourseCase):
    def setup_project(self, grants):
        self.start(scope=dict(department="CARD", variables=grants,
                              fields=dict(visits=["personId","episodeId"],labs=FIELDS)))
        self.grant()
        self.rows = changes()
        self.first = self.load(self.rows[:4])

    def load(self, rows):
        body = dict(source="CSV", csv=text(rows))
        pre = self.call("/feeds/preview",body)
        self.assertEqual(pre["status"],"PREVIEW",pre)
        return self.call("/feeds/run",dict(body,token=pre["token"]))["runId"]

    def episode(self):
        return self.call("/catalog")["episodes"][0]["episodeId"]

    def test_late_transfer_in_journey_and_episode(self):
        grants = ["treatment","diagnosis","followup","service"]
        self.setup_project(grants)
        self.load(self.rows[4:8])
        body = dict(episodeId=self.episode())
        detail = self.call("/records/episode",body)
        self.assertEqual([r["count"] for r in detail["course"]["segments"]],[0,1,1])
        self.load(self.rows[8:])
        events = self.call("/records/episode",body)["course"]
        self.assertEqual(events["events"][-1]["value"],"0")
        self.assertEqual(events["events"][-1]["line"],9)
        journey = self.call("/records/journey",body)["details"]["course"]
        self.assertCountEqual(journey.pop("grants"),grants)
        self.assertEqual(journey,events)
        self.assertNotIn(self.rows[0]["patient_key"],json.dumps(journey))
        correction = revision(self.rows[4],10,event_time=self.rows[4]["event_time"][:-2]+"12")
        self.load([correction])
        changed = self.call("/records/episode",body)["course"]
        self.assertEqual([r["count"] for r in changed["segments"]],[1,0,1])
        self.load([revision(dict(domain="EVENT",operation="DELETE",record_key=self.rows[8]["record_key"]),11)])
        self.assertFalse(any(e["kind"]=="followup" for e in self.call("/records/episode",body)["course"]["events"]))

    def test_ungranted_service_and_sample_clock(self):
        self.setup_project(["followup"])
        self.load(self.rows[4:])
        body = dict(episodeId=self.episode())
        detail = self.call("/records/episode",body)
        for lab in detail["lisDetails"]:
            self.assertFalse({"service","sampleSeconds","serviceStatus"} & lab.keys())
        for data in (detail, self.call("/records/journey",body)["details"]):
            course = data["course"]
            self.assertEqual([e["kind"] for e in course["events"]],["followup"])
            self.assertNotIn("segments",course)

    def test_missing_transfer_batch_cannot_extend_first_service(self):
        self.setup_project(["service"])
        self.load(self.rows[4:6])
        board = self.board()
        source = next(ref(a) for a in board["assets"] if a["id"] == self.first)
        task = self.act("bind",sources=[source],version=board["version"])["taskId"]
        for action in ("start","govern","submit","approve"):
            self.act("task",A if action=="approve" else None,taskId=task,action=action,comment="合成验收")
        inspected = self.act("inspect",taskId=task,member=self.episode())
        self.assertNotIn("rawSyxh",inspected)
        self.assertFalse({"specimen","method","loincCode"} & inspected["lisDetails"][0].keys())
        cohort = self.act("cohort",name="限科筛选",criteria={"domain":"visits"})["id"]
        plan = dict(labs=[dict(key="k",code="K1",unit="mmol/L",metrics=["first"])],
                    service="CARD",firstHours=24,beforeHours=24,afterHours=24,days=30)
        table = self.act("preview-extract",cohortId=cohort,selection=dict(domain="analysis",plan=plan))
        self.assertIsNone(table["rows"][0]["k_first"])
        self.assertFalse({"method","specimen","loinc","standardEdition","mappingStatus"} &
                         table["dictionary"]["k_first"].keys())

    def test_text_lab_still_has_a_service(self):
        self.setup_project(["service"])
        self.load(self.rows[4:])
        self.load([revision(self.rows[2],10,result_kind="TEXT",result_text="阴性",result_value="",
                            item_code="TXT",item_name="定性试验",unit="")])
        detail = self.call("/records/episode",dict(episodeId=self.episode()))
        lab = next(r for r in detail["lisDetails"] if r["localCode"]=="TXT")
        self.assertEqual((lab.get("service"),lab.get("sampleSeconds")),("OTHER",60))

    def test_course_end_cannot_expose_out_of_scope_discharge(self):
        from app.variable_sources import with_course
        from types import SimpleNamespace
        from unittest.mock import patch
        clock = datetime(2050,4,2,21,30)
        visit = key()
        ep = dict(rawSyxh=visit,visitTypeStd="INPATIENT",anchorEventDate="2050-06-01",
                  batchId=key(),lisDetails=[])
        scope = dict(variables=["service"],department="",start="",end="2050-06-01")
        observed = [dict(kind="service",code="CARD",value="START",seconds=0,line=1)]
        data = ({visit:(key(),clock,120000)}, {}, {visit:observed}, {})
        with self.svc.db.session() as db, patch("app.variable_sources.records",return_value=data):
            course = with_course(SimpleNamespace(conn=db,tid=key()),ep,scope)["course"]
        self.assertNotIn("duration",course)
        self.assertEqual(course["segments"][0]["end"],9000)
