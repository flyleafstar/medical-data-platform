"""CARD-S3 多模态阶段回归。每例用新的临时 SQLite 和随机原件，仅调用本机服务层。"""
from contextlib import contextmanager
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
from secrets import randbelow, token_bytes, token_hex
import tempfile
import unittest
from uuid import uuid4

from PIL import Image
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage

from app import dashboard, intake, project_service, records, reports
from app.db import ResearchDatabase
from app.extraction import SCHEMA
from app.governance import Actor, Controls, RequestError
from app.project_scope import Plan, ProjectIndex


def key():
    return token_hex(12)


def uid():
    return f"2.25.{uuid4().int}"


def dicom(patient, study, day, number):
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=bytes(128))
    ds.SOPClassUID, ds.SOPInstanceUID = SecondaryCaptureImageStorage, uid()
    ds.StudyInstanceUID, ds.SeriesInstanceUID = study, uid()
    ds.PatientID, ds.StudyDate = patient, day.replace("-", "")
    ds.Modality, ds.InstanceNumber, ds.SeriesNumber = "OT", 1, number
    ds.BodyPartExamined = "CHEST"
    ds.Rows, ds.Columns = 6, 8
    ds.BitsStored = ds.BitsAllocated = 8
    ds.HighBit, ds.PixelRepresentation, ds.SamplesPerPixel = 7, 0, 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelData = token_bytes(48)
    f = BytesIO()
    ds.save_as(f, enforce_file_format=True)
    return f.getvalue()


class StageMedia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.assertFalse(any(self.root.iterdir()))
        self.db = ResearchDatabase(self.root/"new.sqlite", self.root/"files")
        self.addCleanup(self.db.close_reader)
        self.tid, self.pid, self.patient, self.visit, self.study = key(), key(), key(), key(), uid()
        self.author = Actor(key(), "OPERATOR", "录入员")
        self.checker = Actor(key(), "REVIEWER", "复核员")
        self.start = datetime(2036,1,1) + timedelta(seconds=randbelow(500*86400))
        self.day = self.start.date().isoformat()
        tag = "".join("甲乙丙丁戊己庚辛壬癸"[randbelow(10)] for _ in range(6))
        self.note, self.finding = "首批观察记录" + tag, "首批合成所见" + tag
        self.fields = {k:SCHEMA[k] for k in ("visits","notes","images","slides")}
        with self.db.session() as c:
            for table in ("workspaces","raw_visits","raw_emr_docs","raw_pacs_series","pathology_slides","stage_versions"):
                self.assertEqual(c.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
            c.execute("INSERT INTO workspaces(tenant_id,tenant_code,hospital_name,created_at) VALUES(?,?,?,?)",
                      (self.tid,key(),"合成项目",str(self.start)))
            c.execute("""INSERT INTO research_projects(tenant_id,project_id,title,goal,owner_id,owner_name,
                     due,mode,kinds_json,state,revision,created_at,updated_at)
                     VALUES(?,?,?,?,?,?,'','quality','[]','ACTIVE',1,?,?)""",
                      (self.tid,self.pid,key(),"三阶段复核",self.author.id,self.author.name,str(self.start),str(self.start)))
            c.execute("INSERT INTO project_spaces(tenant_id,project_id,scope,status) VALUES(?,?,?,'APPROVED')",
                      (self.tid,self.pid,json.dumps(dict(fields=self.fields))))
            for actor, duty in ((self.author,"OWNER"),(self.checker,"REVIEW")):
                c.execute("INSERT INTO project_members VALUES(?,?,?,?,?)",
                          (self.tid,actor.id,actor.name,actor.role,duty))

    @contextmanager
    def request(self, *, review=False, write=False):
        actor = self.checker if review else self.author
        with self.db.request_transaction(actor,browse=not write) as c:
            yield Controls(self.db,c,self.tid,actor)

    def upload(self, files):
        items = [dict(name=k,bytes=v.encode() if isinstance(v,str) else v) for k,v in files.items()]
        meta = dict(packageName=key(),profile="general")
        with self.request(write=True) as ctl:
            preview = intake.prepare(ctl,items,dict(meta,mode="preview"))
        with self.request(write=True) as ctl:
            return intake.prepare(ctl,items,dict(meta,mode="commit",proof=preview["proof"]))["batchId"]

    def package(self, *, later=False, loose=False, pixels=0):
        study = uid() if later else self.study
        note = "后批随诊存档" if later else self.note
        finding = "后批补录所见" if later else self.finding
        files = {"pacs.csv":"visit_id,patient_id,study_date,study_uid,modality,body_part,slice_count,findings,impression\n"
                 f"{self.visit},{self.patient},{self.day},{study},OT,CHEST,{pixels or 1},{finding},合成结论\n",
                 "notes.csv":"visit_id,patient_id,doc_date,raw_text\n"
                 f"{self.visit},{self.patient},{self.day},{note}\n"}
        if not later:
            files["his.csv"] = ("visit_id,patient_id,visit_type,department,admit_time,discharge_time\n"
                    f"{self.visit},{self.patient},INPATIENT,CARD,{self.start},{self.start+timedelta(days=2)}\n")
        for i in range(pixels):
            files[f"acq{i}.dcm"] = dicom(self.patient,study,self.day,i+1)
        if loose:
            files["notes.csv"] += f",{self.patient},{self.day},缺就诊号独立文书\n"
            files["pacs.csv"] += f",{self.patient},{self.day},{uid()},OT,CHEST,1,独立检查所见,独立结论\n"
            files["unlinked.txt"] = "无编号散装文书"
            img = BytesIO()
            Image.frombytes("L",(23,17),token_bytes(23*17)).save(img,"PNG")
            files["scan.png"] = img.getvalue()
        return files

    def advance(self, batches, *, replace=False):
        task = None
        for action in ("bind","start","govern","submit","approve"):
            with self.request(write=True, review=action=="approve") as ctl:
                idx = ProjectIndex(ctl)
                plan = Plan(idx,idx.projects[self.pid])
                body = dict(projectId=self.pid,token=plan.token,version=ctl.release["version"],comment="合成专项复核")
                if action=="bind":
                    body.update(sources=[idx.items[b] for b in batches],replace=replace)
                    task = project_service.route_project(ctl,"POST /projects/bind",body,())["taskId"]
                else:
                    body.update(taskId=task,action=action)
                    project_service.route_project(ctl,"POST /projects/task",body,())
        return plan.gov["id"]

    def dash(self, stage, batch, version="", view="events", **extra):
        with self.request() as ctl:
            result = dashboard.handle(ctl,dict(stage=stage,stageBatch=batch,stageVersion=version,view=view,**extra))
        self.assertTrue(result["dataScope"]["available"],stage)
        return result

    def drill(self, page, route, **params):
        info = page["dataScope"]
        body = {k:info[k] for k in ("stage","stageBatch","stageVersion")}
        body.update(scopeDigest=info["digest"],version=page["version"],**params)
        with self.request() as ctl:
            if route=="reports":
                return reports.handle(ctl,dict(domain="images",**body))
            return records.handle(ctl,"POST /records"+route,body)

    def stages(self, batch, gid):
        for stage, bid in (("intake",batch),("govern",gid),("fusion",gid)):
            info = self.dash(stage,bid)["dataScope"]
            self.assertTrue(info["versions"])
            for version in ("", info["versions"][0]["id"]):
                yield stage,bid,version

    def test_scoped_media(self):
        first = self.upload(self.package())
        later = self.upload(self.package(later=True))
        gid = self.advance([first])
        for stage,bid,version in self.stages(first,gid):
            with self.subTest(stage=stage,saved=bool(version)):
                page = self.dash(stage,bid,version,"series")
                self.assertEqual((page["counts"]["series"],page["counts"]["notes"]),(1,1))
                row, = page["table"]["rows"]
                info = self.drill(page,"/episode",episodeId=row["episode"],evidence=True)
                self.assertEqual([r["batchId"] for r in info["pacsSeriesList"]],[first])
                self.assertEqual([r["batchId"] for r in info["emrNotes"]],[first])
                report = self.drill(page,"reports",item=row["item"])
                self.assertEqual(report["selected"]["batch"],first)
                note, = info["emrNotes"]
                doc = self.drill(page,"/episode",episodeId=row["episode"],document=note["noteChunkId"])
                self.assertEqual(doc["text"], self.note)
                self.assertNotIn(later,json.dumps([info,report,doc]))

    def test_independent_with_and_without_patient(self):
        batch = self.upload(self.package(loose=True))
        gid = self.advance([batch])
        for stage,bid,version in self.stages(batch,gid):
            page = self.dash(stage,bid,version,"visits")
            eid = page["table"]["rows"][0]["episode"]
            fused = stage=="fusion"
            with self.subTest(stage=stage,saved=bool(version),check="assets"):
                self.assertEqual((page["counts"].get("assets",0), page["counts"].get("repeat",0)),
                                 (0 if fused else 4, 0))
                assets = self.dash(stage,bid,version,"assets")["table"]["rows"]
                self.assertEqual(sorted(a["asset"]["domain"] for a in assets),[] if fused else ["EMR","EMR","PACS","SLIDE"])
                for a in assets:
                    link = a["asset"]
                    self.assertEqual((link["asset"],link["batchId"]),(a["episode"],batch))
                    self.assertTrue(link["item"])
                    self.assertNotIn(self.patient,json.dumps(a))
                    if link["domain"]=="EMR":
                        text = self.drill(page,"/episode",episodeId=a["episode"],document=link["item"])
                        self.assertTrue(text["independent"])
                    if link["domain"]=="PACS":
                        sheet = self.drill(page,"reports",item=link["item"])
                        self.assertTrue(sheet["selected"]["independent"])
            with self.subTest(stage=stage,saved=bool(version),check="journey"):
                journey = self.drill(page,"/journey",episodeId=eid)
                self.assertEqual(len(journey["timeline"]),1)
                self.assertEqual(len(journey["details"]["images"]),1)
                self.assertEqual(len(journey["details"]["notes"]),1)
            with self.subTest(stage=stage,saved=bool(version),check="documents"):
                notes = self.drill(page,"",view="notes",mode="LEXICAL_ONLY")["rows"]
                self.assertEqual(len(notes),1 if fused else 3)
                self.assertEqual(sum(r["independent"] for r in notes),0 if fused else 2)
                for r in notes:
                    if r["episodeId"]!=eid:
                        with self.assertRaises(RequestError) as err:
                            self.drill(page,"/journey",episodeId=r["episodeId"])
                        self.assertEqual(err.exception.status,404)
            with self.subTest(stage=stage,saved=bool(version),check="images"):
                sheets = self.drill(page,"reports")["rows"]
                self.assertEqual(len(sheets),1 if fused else 2)
                self.assertEqual(sum(s["independent"] for s in sheets),0 if fused else 1)
            with self.subTest(stage=stage,saved=bool(version),check="slides"):
                slides = self.dash(stage,bid,version,"slides",layout="preview")["table"]["rows"]
                self.assertEqual(len(slides),0 if fused else 1)
                if slides:
                    self.assertEqual(slides[0]["cells"][1:3],(23,17))

    def test_authorized_pacs_text(self):
        batch = self.upload(self.package())
        gid = self.advance([batch])
        with self.request() as ctl:
            ordinary = reports.handle(ctl,dict(domain="images",version=ctl.release["version"]))
            self.assertEqual(ordinary["counts"]["report"],1)
            self.assertEqual(ordinary["selected"]["sections"][0]["findings"], self.finding)
        for stage,bid,version in self.stages(batch,gid):
            with self.subTest(stage=stage,saved=bool(version)):
                page = self.dash(stage,bid,version,"series")
                report = self.drill(page,"reports",item=page["table"]["rows"][0]["item"])
                self.assertTrue(report["textAllowed"])
                self.assertEqual((report["selected"]["kind"], len(report["selected"]["sections"])), ("report", 1))
                self.assertEqual(report["selected"]["sections"][0]["findings"], self.finding)
                self.assertEqual(report["selected"]["sections"][0]["impression"],"合成结论")

    def test_dicom_study_group_and_metadata(self):
        batch = self.upload(self.package(pixels=2))
        gid = self.advance([batch])
        with self.request() as ctl:
            ordinary = reports.handle(ctl,dict(domain="images",version=ctl.release["version"]))
            self.assertEqual((ordinary["total"],ordinary["records"],ordinary["counts"]["linked"]),(1,2,1))
        for stage,bid,version in self.stages(batch,gid):
            page = self.dash(stage,bid,version,"series",layout="preview")
            rows = page["table"]["rows"]
            with self.subTest(stage=stage,saved=bool(version),check="metadata"):
                self.assertEqual(len(rows),2)
                self.assertEqual([r["cells"][4] for r in rows],[1,1])
                self.assertNotIn(self.study,json.dumps(page))
                self.assertNotIn(self.patient,json.dumps(page))
                self.assertNotIn(self.visit,json.dumps(page))
            with self.subTest(stage=stage,saved=bool(version),check="same_study"):
                report = self.drill(page,"reports")
                self.assertEqual((report["total"],report["records"]),(1,2))
                self.assertEqual(len(report["selected"]["exam"]["series"]),2)
            if not version:
                with self.subTest(stage=stage,check="registered_pixels"):
                    self.assertEqual(sum(r["cells"][5]=="已登记" for r in rows),2)

    def test_note_review_scope(self):
        from app import note_checks
        batch = self.upload(self.package())
        gid = self.advance([batch])
        for stage,bid,version in self.stages(batch,gid):
            page = self.dash(stage,bid,version,"notes")
            rec = page["table"]["rows"][0]
            with self.subTest(stage=stage,saved=bool(version)):
                self.assertEqual(rec["check"],stage!="intake" and not version)
                self.assertEqual(page["counts"].get("pending",0),int(stage!="intake"))
                notes = self.drill(page,"/journey",episodeId=rec["episode"])["details"]["notes"]
                self.assertEqual(bool(notes[0]["status"]),stage!="intake")
        with self.db.session() as conn:
            fields = {**self.fields, "notes":["episodeId","noteDomain"]}
            conn.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(dict(fields=fields)),self.tid))
        with self.request() as ctl, self.assertRaises(RequestError) as err:
            note_checks.check(ctl,dict(episodeId=rec["episode"],docId=rec["item"]))
        self.assertEqual(err.exception.status,403)
        page = self.dash("fusion",gid,view="notes")
        self.assertNotEqual(page["table"]["rows"][0]["tab"],"emr")
        self.assertFalse(page["counts"].get("pending"))

    def test_only_metadata_granted(self):
        with self.db.session() as conn:
            fields = dict(visits=["episodeId"],images=["episodeId","modalityCode"],
                          notes=["episodeId","noteDomain"],slides=["episodeId"])
            conn.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(dict(fields=fields)),self.tid))
        batch = self.upload(self.package())
        gid = self.advance([batch])
        for stage,bid,version in self.stages(batch,gid):
            page = self.dash(stage,bid,version,"series")
            rec = page["table"]["rows"][0]
            with self.subTest(stage=stage,saved=bool(version),check="no_text"):
                self.assertIsNone(rec["cells"][4])
                sheet = self.drill(page,"reports",item=rec["item"])
                self.assertFalse(sheet["textAllowed"])
                self.assertEqual(sheet["selected"]["sections"],[])
                ep = self.drill(page,"/episode",episodeId=rec["episode"])
                self.assertFalse(ep["emrNotes"][0]["deidCleanText"])
                with self.assertRaises(RequestError) as err:
                    self.drill(page,"/episode",episodeId=rec["episode"],document=ep["emrNotes"][0]["noteChunkId"])
                self.assertEqual(err.exception.status,403)
            for view in ("events","series"):
                with self.subTest(stage=stage,saved=bool(version),check=view):
                    result = self.drill(page,"",view=view,mode="LEXICAL_ONLY")
                    self.assertEqual(result["total"],1)
                    self.assertFalse(result.get("frames"))
                    self.assertNotIn("首批", json.dumps(result,ensure_ascii=False))

    def test_history_after_later_upload_and_rebind(self):
        first = self.upload(self.package())
        gid = self.advance([first])
        frozen = [(stage,bid,v) for stage,bid,v in self.stages(first,gid) if v]
        stale = self.dash("intake","","","notes")
        later = self.upload(self.package(later=True))
        with self.assertRaises(RequestError) as err:
            self.drill(stale,"reports")
        self.assertEqual(err.exception.status,409)
        new_gid = self.advance([first,later],replace=True)
        self.assertNotEqual(new_gid,gid)
        live = self.dash("fusion",new_gid,view="series")
        self.assertEqual((live["counts"]["series"],live["counts"]["notes"]),(2,2))
        latter = self.dash("intake",later,view="series")
        other_item = latter["table"]["rows"][0]["item"]
        later_doc = self.dash("intake",later,view="notes")["table"]["rows"][0]["item"]
        for stage,bid,version in frozen:
            with self.subTest(stage=stage):
                page = self.dash(stage,bid,version,"series")
                self.assertEqual(page["dataScope"]["stageVersion"],version)
                self.assertEqual((page["counts"]["series"],page["counts"]["notes"]),(1,1))
                eid = page["table"]["rows"][0]["episode"]
                epi = self.drill(page,"/episode",episodeId=eid)
                text = self.drill(page,"/episode",episodeId=eid,document=epi["emrNotes"][0]["noteChunkId"])
                self.assertEqual(text["text"], self.note)
                self.assertEqual([r["batch"] for r in self.drill(page,"reports")["rows"]],[first])
                with self.assertRaises(RequestError) as denied:
                    self.drill(page,"reports",item=other_item)
                self.assertEqual(denied.exception.status,404)
                with self.assertRaises(RequestError) as denied:
                    self.drill(page,"/episode",episodeId=eid,document=later_doc)
                self.assertEqual(denied.exception.status,404)
                with self.assertRaises(RequestError) as denied:
                    self.dash(stage,bid,version,"series",layout="preview",activeItem=other_item)
                self.assertEqual(denied.exception.status,404)
                journey = self.drill(page,"/journey",episodeId=eid)
                self.assertEqual(len(journey["details"]["images"]),1)
                self.assertEqual(len(journey["details"]["notes"]),1)
                self.assertNotIn(later,json.dumps([epi,journey]))

    def test_same_record_changed_after_capture(self):
        batch = self.upload(self.package())
        gid = self.advance([batch])
        frozen = [(s,b,v) for s,b,v in self.stages(batch,gid) if v]
        # 仅改本例临时库，模拟之后同号元数据和文书的变化。
        with self.db.session() as conn:
            conn.execute("UPDATE raw_pacs_series SET slice_count=8 WHERE tenant_id=? AND batch_id=?",(self.tid,batch))
            conn.execute("UPDATE raw_emr_docs SET raw_text='新修订合成文本' WHERE tenant_id=? AND batch_id=?",(self.tid,batch))
        now = self.dash("intake",batch,view="series")
        self.assertEqual(now["table"]["rows"][0]["cells"][4],8)
        for stage,bid,version in frozen:
            with self.subTest(stage=stage):
                page = self.dash(stage,bid,version,"series")
                row, = page["table"]["rows"]
                self.assertEqual(row["cells"][4],1)
                sheet = self.drill(page,"reports",item=row["item"])
                self.assertEqual(sheet["selected"]["exam"]["series"][0]["frames"],1)
                episode = self.drill(page,"/episode",episodeId=row["episode"])
                self.assertEqual(episode["emrNotes"][0]["deidCleanText"], self.note)

    def test_scope_digest_stage_and_batch_boundaries(self):
        first = self.upload(self.package())
        later = self.upload(self.package(later=True))
        gid = self.advance([first])
        page = self.dash("intake",first,view="series")
        frozen = page["dataScope"]["versions"][0]["id"]
        wrong = self.dash("intake",later,view="series")
        wrong["dataScope"]["digest"] = page["dataScope"]["digest"]
        with self.assertRaises(RequestError) as err:
            self.drill(wrong,"reports")
        self.assertEqual(err.exception.status,409)
        for stage,bid in (("intake",later),("govern",gid),("fusion",gid)):
            with self.subTest(stage=stage):
                with self.assertRaises(RequestError) as err:
                    self.dash(stage,bid,frozen,"series")
                self.assertEqual(err.exception.status,404)
        with self.db.session() as conn:
            reduced = dict(self.fields,notes=["episodeId","noteDomain"])
            conn.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                         (json.dumps(dict(fields=reduced)),self.tid))
        with self.assertRaises(RequestError) as err:
            self.dash("intake",first,frozen,"series")
        self.assertIn(err.exception.status,(403,404))

    def test_reject_wrong_patient_without_partial_import(self):
        first = self.upload(self.package())
        for name in ("pacs.csv","notes.csv"):
            with self.subTest(kind=name):
                malformed = self.package(later=True)[name].replace(self.patient,key())
                with self.assertRaisesRegex(ValueError,"患者"):
                    self.upload({name:malformed})
        page = self.dash("intake","","","series")
        self.assertEqual([s["id"] for s in page["dataScope"]["sources"]],[first])
        self.assertEqual((page["counts"]["series"],page["counts"]["notes"]),(1,1))

    def test_gallery_and_independent_scan(self):
        first = self.upload(self.package(loose=True))
        late = self.upload(self.package(later=True))
        gid = self.advance([first])
        for stage,bid,version in self.stages(first,gid):
            with self.subTest(stage=stage,saved=bool(version)):
                page = self.dash(stage,bid,version,"images")
                self.assertEqual(page["counts"]["series"],1 if stage=="fusion" else 2)
                self.assertEqual(page["counts"]["slides"],0 if stage=="fusion" else 1)
                self.assertNotIn(late,json.dumps(page["table"]))
                data = self.drill(page,"",view="series",layout="preview",mode="LEXICAL_ONLY")
                self.assertEqual(data["total"],page["counts"]["series"])
                self.assertNotIn(late,json.dumps(data))
                self.assertNotIn(self.study,json.dumps(data))
                self.assertNotIn(self.patient,json.dumps(data))
                self.assertNotIn(self.visit,json.dumps(data))

if __name__ == "__main__":
    unittest.main()
