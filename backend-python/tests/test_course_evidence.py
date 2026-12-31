"""新建项目，核对转科时刻回执和独立事件批次的融合留存。"""
import json
import secrets
from datetime import datetime, timedelta
from unittest.mock import patch

from app import lab_timing
from test_project_spaces import A, FIELDS, VIEW, ref
from test_s2_course import EmptyCourseCase
from test_s2_feed import key, revision, text


class CourseEvidence(EmptyCourseCase):
    def prepare(self, grants, fields=None):
        scope = dict(fields=fields or dict(labs=FIELDS,
            visits=["episodeId","anchorEventDate","deptName","primaryIcd10Code"]))
        if grants:
            scope["variables"] = grants
        self.start(key(),scope=scope)
        self.grant()
        self.visit, self.patient, self.hidden = key(), key(), key()
        self.start_time = datetime(2045,1,1) + timedelta(seconds=secrets.randbelow(30000000))
        self.seq = 0
        self.his = self.feed(dict(domain="HIS", record_key=self.visit, visit_type="INPATIENT",
            department="CARD", admitted_at=self.at(0), discharged_at=self.at(90), item_code=self.hidden),
            self.event(0,"service","CARD","START"))

    def at(self, sec):
        return str(self.start_time + timedelta(seconds=sec))

    def event(self, sec, kind, code, value):
        return dict(domain="EVENT",event_time=self.at(sec),event_kind=kind,event_code=code,event_value=value)

    def feed(self, *entries):
        rows = []
        for entry in entries:
            self.seq += 1
            when = entry.get("admitted_at") or entry.get("event_time") or entry["sampled_at"]
            row = dict(record_key=key(), visit_key=self.visit, patient_key=self.patient,
                       operation="UPSERT",event_date=when[:10])
            rows.append(revision(row, self.seq, **entry))
        return self.apply_feed(dict(source="CSV", csv=text(rows)))["runId"]

    def transfer(self):
        self.prepare(["service","treatment"])
        middle = self.feed(self.event(30,"service","OTHER","START"))
        self.feed(self.event(60,"service","CARD","START"),self.event(45,"treatment","TX","GIVEN"))
        self.feed(*(dict(domain="LIS",sampled_at=self.at(t),item_name="肌酐",item_code="CR",
                         unit="mg/dL",result_kind="NUMBER",result_value=str(v),specimen="血清",method="酶法")
                    for t,v in ((30,0),(60,3))))
        with self.svc.db.session() as c:
            old, = c.execute("SELECT summary FROM feed_runs WHERE tenant_id=? AND run_id=?",
                             (self.tid,middle)).fetchone()
            c.execute("UPDATE feed_runs SET summary=json_remove(summary,'$.clockHash') WHERE tenant_id=? AND run_id=?",
                      (self.tid,middle))
        self.govern()
        return middle, old

    def restore(self, middle, old):
        with self.svc.db.session() as c:
            c.execute("UPDATE feed_runs SET summary=? WHERE tenant_id=? AND run_id=?", (old,self.tid,middle))

    def bind_only(self, *batches, replace=False):
        board = self.board()
        sources = [ref(a) for a in board["assets"] if a["id"] in batches]
        return self.act("bind",sources=sources,version=board["version"],replace=replace,comment="核实范围")["taskId"]

    def review(self, task):
        for action in ("start","govern","submit","approve"):
            self.act("task",A if action=="approve" else None,taskId=task,action=action,comment="复核新合成事件")

    def test_only_event_inventory_and_task_authorization(self):
        self.prepare(["treatment"])
        batch = self.feed(self.event(1,"treatment","TX","GIVEN"),self.event(40,"service","OTHER","START"))
        hidden = self.feed(self.event(95,"followup","FU","0"))
        task = self.bind_only(batch)
        eid = self.call("/catalog")["episodes"][0]["episodeId"]
        self.assertEqual(self.board()["projects"][0]["inventory"]["members"],0)
        self.assertEqual(self.act("inspect",taskId=task)["total"],0)
        self.act("inspect",taskId=task,member=eid,status=404)
        self.review(task)
        dash = self.call("/dashboard",dict(stage="fusion",view="events"))
        self.assertEqual(dash["counts"]["events"],1)
        with self.subTest(path="board"):
            self.assertEqual(self.board()["projects"][0]["inventory"]["members"],1)
        gov = (key(),"OPERATOR")
        self.member(gov,"GOVERN")
        for actor in (self.owner,A,gov):
            with self.subTest(path="inspect",actor=actor[1]):
                listing = self.act("inspect",actor,taskId=task)
                self.assertEqual([r["ref"] for r in listing["rows"]],[eid])
                member = self.act("inspect",actor,taskId=task,member=eid)
                self.assertEqual(member["modalitiesBitmap"],["EVENT"])
                self.assertEqual([(r["code"],r["batch"]) for r in member["course"]["events"]],[("TX",batch)])
                for marker in (self.his,self.hidden,self.visit,self.patient,hidden,"CARD","OTHER","_courseMidnight"):
                    self.assertNotIn(marker,json.dumps(member))
        self.member(gov,"REMOVE")
        self.act("inspect",gov,taskId=task,member=eid,status=403)
        replacement = self.bind_only(hidden,replace=True)
        self.review(replacement)
        self.act("inspect",taskId=task,status=409)
        self.assertEqual(self.board()["projects"][0]["inventory"]["members"],0)
        self.assertEqual(self.act("inspect",taskId=replacement)["total"],0)
        self.act("inspect",taskId=replacement,member=eid,status=404)

    def test_task_projects_only_granted_lab_code(self):
        self.prepare([],dict(labs=["localCode"]))
        code = key()
        batch = self.feed(dict(domain="LIS",sampled_at=self.at(3),item_name="肌酐",item_code=code,
                               unit="mg/dL",result_kind="NUMBER",result_value="5",specimen="血清",method="酶法"),
                          self.event(1,"treatment","TX","GIVEN"))
        task = self.bind_only(self.his,batch)
        self.review(task)
        row, = self.act("inspect",taskId=task)["rows"]
        detail = self.act("inspect",taskId=task,member=row["ref"])
        self.assertEqual(detail["modalitiesBitmap"],["LIS"])
        self.assertNotIn("course",detail)
        lab, = detail["lisDetails"]
        self.assertEqual(lab["localCode"],code)
        self.assertFalse(any(lab.get(k) for k in ("unitStd","localItemName","measureTimeShifted","valueAsNumber")))
        for marker in (self.hidden,self.visit,self.patient,self.his,"CARD","GIVEN","mg/dL","血清","酶法"):
            self.assertNotIn(marker,json.dumps(detail,ensure_ascii=False))

    def test_task_summary_scans_event_batch_once(self):
        self.prepare(["treatment"])
        people = [dict(visit_key=key(),patient_key=key()) for _ in range(16)]
        anchors = self.feed(*(dict(domain="HIS",record_key=p["visit_key"],visit_type="INPATIENT",
            department="CARD",admitted_at=self.at(0),discharged_at=self.at(90),**p) for p in people))
        batch = self.feed(*(dict(self.event(1,"treatment","TX","GIVEN"),**p) for p in people))
        task = self.bind_only(batch)
        self.review(task)
        with patch.object(lab_timing,"originals",wraps=lab_timing.originals) as scan:
            project = self.board()["projects"][0]
            self.assertEqual(project["inventory"]["members"],len(people))
            self.assertEqual([c.args[1] for c in scan.call_args_list],[{batch},{anchors}])
            scan.reset_mock()
            body = dict(projectId=project["id"],token=project["token"],taskId=task)
            listing = self.call("/projects/inspect",body)
            self.assertEqual(listing["total"],len(people))
            self.assertEqual([c.args[1] for c in scan.call_args_list],[{batch},{anchors}])
            scan.reset_mock()
            member = self.call("/projects/inspect",dict(body,member=listing["rows"][0]["ref"]))
            self.assertEqual([e["batch"] for e in member["course"]["events"]],[batch])
            self.assertEqual([c.args[1] for c in scan.call_args_list],[{batch},{anchors}])

    def test_mixed_task_drops_unselected_labs_and_his_before_and_after_review(self):
        self.prepare(["treatment"])
        def sample(sec, val):
            return dict(domain="LIS",sampled_at=self.at(sec),item_name="肌酐",item_code="CR",
                        unit="mg/dL",result_kind="NUMBER",result_value=str(val),specimen="血清",method="酶法")
        other = self.feed(sample(6,76543))
        batch = self.feed(sample(5,0),self.event(1,"treatment","TX","GIVEN"))
        task = self.bind_only(batch)
        eid = self.call("/catalog")["episodes"][0]["episodeId"]
        for phase in ("start","govern","submit","approve"):
            self.act("task",A if phase=="approve" else None,taskId=task,action=phase,comment="核对混合批次")
            with self.subTest(phase=phase):
                member = self.act("inspect",taskId=task,member=eid)
                self.assertEqual(member["modalitiesBitmap"],["LIS"])
                self.assertEqual(member["lisMetricCount"],1)
                lab, = member["lisDetails"]
                self.assertEqual((lab["batchId"],lab["valueAsNumber"]),(batch,0))
                self.assertFalse({"specimen","method","loincCode","_sourceLoinc"} & lab.keys())
                for marker in (self.his,other,self.hidden,"CARD","rawSyxh"):
                    self.assertNotIn(marker,json.dumps(member))
                if phase=="approve":
                    self.assertEqual(member["course"]["events"][0]["code"],"TX")
                else:
                    self.assertNotIn("course",member)

    def test_missing_receipt_in_episode_and_journey(self):
        receipt = self.transfer()
        body = dict(episodeId=self.call("/catalog")["episodes"][0]["episodeId"])
        detail = self.call("/records/episode",body)
        for data in (detail,self.call("/records/journey",body)["details"]):
            self.assertEqual(data["course"]["segments"],[])
            self.assertEqual(data["course"]["counts"]["unknown"],2)
            self.assertIn("TX",[e["code"] for e in data["course"]["events"]])
        self.assertTrue(all(r["serviceStatus"]=="unknown" and "service" not in r for r in detail["lisDetails"]))
        self.restore(*receipt)
        restored = self.call("/records/episode",body)
        self.assertEqual({r["sampleSeconds"]:r["service"] for r in restored["lisDetails"]},{30:"OTHER",60:"CARD"})

    def test_missing_receipt_blocks_only_service_selection(self):
        receipt = self.transfer()
        cohort = self.act("cohort",name=key(),criteria=dict(domain="visits"))["id"]
        plan = dict(firstHours=24,beforeHours=24,afterHours=24,days=30,treatment="TX",
                    labs=[dict(key="cr",code="CR",unit="mg/dL",metrics=["first"])])
        def preview(service):
            return self.act("preview-extract",cohortId=cohort,
                            selection=dict(domain="analysis",plan=dict(plan,service=service)))["rows"][0]
        self.assertEqual(preview("")["cr_first"],0)
        self.assertIsNone(preview("CARD")["cr_first"])
        self.assertFalse(self.act("preview-cohort",view="variable-options")["service"])
        self.restore(*receipt)
        self.assertEqual(preview("OTHER")["cr_first"],0)
        self.assertEqual(preview("CARD")["cr_first"],3)

    def test_standalone_event_batch_survives_fusion_and_version(self):
        self.prepare(["treatment","followup"])
        batch = self.feed(self.event(1,"treatment","TX","GIVEN"),self.event(60,"service","OTHER","START"),
                          self.event(91,"followup","FU","0"))
        board = self.board()
        source = next(ref(a) for a in board["assets"] if a["id"] == batch)
        task = self.act("bind",sources=[source],version=board["version"])["taskId"]
        for action in ("start","govern","submit","approve"):
            self.act("task",A if action=="approve" else None,taskId=task,action=action,comment="复核合成病程")
        live = self.call("/dashboard",dict(stage="fusion",view="events"))
        scope = live["dataScope"]
        version, = scope["versions"]
        saved = self.call("/dashboard",dict(stage="fusion",stageBatch=scope["stageBatch"],
                                            stageVersion=version["id"],view="events"))
        for mode, dashboard in (("live",live),("saved",saved)):
            with self.subTest(mode=mode):
                self.assertEqual(dashboard["table"]["total"],1)
                self.assertFalse(dashboard["counts"].get("visits"))
                s = dashboard["dataScope"]
                args = dict(stage="fusion",stageBatch=s["stageBatch"],stageVersion=s["stageVersion"],
                            scopeDigest=s["digest"],episodeId=dashboard["table"]["rows"][0]["episode"])
                ep = self.call("/records/episode",args)
                course = self.call("/records/journey",args)["details"]["course"]
                self.assertEqual(ep["modalitiesBitmap"],["EVENT"])
                self.assertFalse(any(ep.get(k) for k in ("visitOccurrenceId","deptName","anchorEventDate","primaryIcd10Code")))
                self.assertFalse({"duration","truncated","segments","counts"} & course.keys())
                self.assertEqual(ep["course"],course)
                self.assertEqual([(e["code"],e["seconds"],e["batch"]) for e in course["events"]],
                                 [("TX",1,batch),("FU",91,batch)])
                for hidden in (self.his,self.hidden,self.visit,self.patient,"OTHER","CARD","_courseMidnight"):
                    self.assertNotIn(hidden,json.dumps([ep,course]))
                self.call("/records/episode",args,VIEW,403)
