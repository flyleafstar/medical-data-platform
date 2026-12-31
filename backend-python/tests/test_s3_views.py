"""Only generated records, an empty database and actual project endpoints."""
import secrets
from datetime import datetime, timedelta, timezone

from app.extraction import SCHEMA
from test_project_spaces import A, VIEW, ref
from test_s2_course import EmptyCourseCase
import test_s3_intake as fresh


class StageViews(EmptyCourseCase):
    row = fresh.IntakeView.row
    ingest = fresh.IntakeView.ingest

    def project(self, fields=None):
        self.start("三阶段"+fresh.new_key()[:8], scope=dict(
            department="CARD", fields=fields or {k:SCHEMA[k] for k in ("visits","labs")}))
        self.grant()
        self.pid_raw, self.vid, self.labid, self.diag = [fresh.new_key() for _ in range(4)]
        offset = timedelta(seconds=secrets.randbelow(30_000_000))
        self.t0 = datetime(2047,1,1)+offset
        self.sent = datetime(2095,1,1,tzinfo=timezone.utc)+offset
        self.value = str(secrets.randbelow(590)+8)

    def dash(self, **filters):
        return self.call("/dashboard",filters)

    @staticmethod
    def params(d):
        s = d["dataScope"]
        return {k:s[k] for k in ("stage","stageBatch","stageVersion")} | {"scopeDigest":s["digest"],"version":d["version"]}

    def test_priority_and_read_only_navigation(self):
        self.project()
        self.assertFalse(self.dash()["dataScope"]["available"])
        src = self.ingest(self.row(1,"HIS"),self.row(2,"LIS"))
        self.assertEqual(self.dash()["dataScope"]["stage"],"intake")
        for stage in ("govern","fusion"):
            d = self.dash(stage=stage)
            self.assertFalse(d["dataScope"]["available"])
            self.assertEqual((d["counts"],d["table"]["total"]),({},0))
        board = self.board()
        task = self.act("bind",sources=[ref(a) for a in board["assets"] if a["id"]==src],
                        version=board["version"])["taskId"]
        for action, expected in (("start","intake"),("govern","govern"),("submit","govern"),("approve","fusion")):
            self.act("task", A if action=="approve" else None,taskId=task,action=action,comment="核实合成记录")
            self.assertEqual(self.dash()["dataScope"]["stage"], expected)
        for stage in ("intake","govern","fusion"):
            live = self.dash(stage=stage,stageBatch=src if stage=="intake" else "",view="labs")
            s = live["dataScope"]
            version, = s["versions"]
            d = self.dash(stage=stage,stageBatch=s["stageBatch"],stageVersion=version["id"],view="labs")
            self.assertEqual(d["table"],live["table"])
            self.assertFalse(d["versions"])
            r, = d["table"]["rows"]
            options = self.params(d)
            self.assertNotIn(self.pid_raw,str(d))
            for url, query in (("",dict(view="labs")),("/journey",dict(episodeId=r["episode"])),
                               ("/episode",dict(episodeId=r["episode"],evidence=True)),
                               ("/reports",dict(domain="labs",item=r["item"]))):
                request = dict(options,**query)
                result = self.call("/records"+url,request)
                self.assertIn(r["item"],str(result))
                self.assertNotIn("_sourceLoinc",str(result))
                self.call("/records"+url,dict(request,scopeDigest="0"*64),status=409)
                self.call("/records"+url,dict(request,stageVersion=""),status=409)
            self.call("/records/journey",dict(options,episodeId=r["episode"]),VIEW,403)
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM stage_versions").fetchone()[0],3)

    def test_partial_batch_restrictions_and_no_silent_fallback(self):
        self.project()
        visit = self.ingest(self.row(1,"HIS"))
        lab = self.ingest(self.row(2,"LIS"))
        d = self.dash(stage="intake",stageBatch=lab)
        self.assertEqual(d["counts"].get("labs"),1)
        self.assertNotIn("visits",d["counts"])
        self.assertNotIn(self.diag,str(d))
        self.assertNotIn("labs",self.dash(stage="intake",stageBatch=visit)["counts"])
        selection = dict(stage="intake",stageBatch=lab,stageVersion=d["dataScope"]["versions"][0]["id"])
        self.call("/dashboard",dict(selection,stageBatch=visit),status=404)
        self.call("/dashboard",dict(selection,stage="fusion"),status=404)
        self.call("/dashboard",dict(selection,batchId=visit),status=400)
        self.call("/dashboard",dict(stage="other"),status=400)
        self.call("/dashboard",dict(stageBatch=lab),status=400)
        self.call("/dashboard",selection,VIEW,403)
        self.project()
        self.call("/dashboard",selection,status=404)
        self.call("/records",self.params(d),status=404)

    def test_hidden_values_and_no_inferred_mapping_counts(self):
        self.project({"labs":["localCode"]})
        src = self.ingest(self.row(1,"HIS"),self.row(2,"LIS"))
        d = self.dash(stage="intake",stageBatch=src)
        self.assertEqual(d["counts"]["labs"],1)
        self.assertFalse({"mapped","unmapped","changed","before","visits"} & d["counts"].keys())
        r, = d["table"]["rows"]
        ep = self.call("/records/episode",dict(self.params(d),episodeId=r["episode"]))
        lab, = ep["lisDetails"]
        self.assertEqual(lab["localCode"],"CAR01")
        self.assertFalse(lab.get("valueAsNumber") or lab.get("unitStd") or lab.get("loincCode"))
        self.assertNotIn(self.diag,str(ep))

    package = fresh.IntakeView.package
    upload = fresh.IntakeView.upload

    def test_independent_files_do_not_create_people(self):
        self.start("独立资料"+fresh.new_key()[:8],scope={"fields":{k:SCHEMA[k] for k in ("images","visits")}})
        self.grant()
        def image():
            return dict(pat_id_card=fresh.new_key(),modality="CT",slice_count=1+secrets.randbelow(64),
                        study_date=str(datetime(2043,1,1)+timedelta(days=secrets.randbelow(200))),
                        body_part="CHEST",raw_series_desc="合成胸部序列",
                        study_uid="2.25."+str(secrets.randbits(100)),series_uid="2.25."+str(secrets.randbits(110)))
        batch = self.upload({"pacs":[image(),image()]})
        current = self.dash(stage="intake",stageBatch=batch)
        v, = current["dataScope"]["versions"]
        saved = self.dash(stage="intake",stageBatch=batch,stageVersion=v["id"])
        for d in (current,saved):
            self.assertEqual(d["counts"].get("assets"),2)
            self.assertEqual(d["counts"].get("series"),2)
            self.assertNotIn("patients",d["counts"])
            self.assertNotIn("visits",d["counts"])
            self.assertTrue(all(not r.get("journey") for r in d["table"]["rows"]))
            report = self.call("/records/reports",dict(self.params(d),domain="images"))
            self.assertEqual(report["total"],2)
