"""独立合成回归。仅启动新的回环服务，不加载示例数据。"""
import base64
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest import mock
from uuid import uuid4
import zipfile

from PIL import Image
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage

from app import server


def visits(*pairs):
    return "visit_id,patient_id,visit_type,department,admit_time,discharge_time\n" + "".join(
        f"{visit},{patient},INPATIENT,CARD,2032-06-14 07:00:00,2032-06-16 09:00:00\n"
        for visit, patient in pairs)


def notes(visit, patient):
    return f"visit_no,patient_id,doc_date,raw_text\n{visit},{patient},2032-06-14,合成归档文书\n"


def report(visit, patient, study, series=""):
    return ("visit_no,patient_id,study_date,study_uid,series_uid,modality,findings\n"
            f"{visit},{patient},2032-06-14,{study},{series},OT,合成配套报告\n")


def dicom(patient, study, series=""):
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=bytes(128))
    ds.SOPClassUID = SecondaryCaptureImageStorage
    ds.SOPInstanceUID = f"2.25.{uuid4().int}"
    ds.SeriesInstanceUID = series or f"2.25.{uuid4().int}"
    ds.StudyInstanceUID, ds.PatientID, ds.StudyDate = study, patient, "20320614"
    ds.Modality, ds.InstanceNumber = "OT", 1
    ds.Rows = ds.Columns = 2
    ds.BitsStored = ds.BitsAllocated = 8
    ds.HighBit, ds.PixelRepresentation, ds.SamplesPerPixel = 7, 0, 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelData = secrets.token_bytes(4)
    f = io.BytesIO()
    ds.save_as(f, enforce_file_format=True)
    return f.getvalue()


class IdentityBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.token = secrets.token_hex(32)
        with mock.patch("app.server.ensure_default_workspaces_and_seed") as seed:
            self.service = server.ResearchPlatformService(root/"new.sqlite3",root/"files")
            seed.assert_called_once()
        self.addCleanup(self.service.db.close_reader)
        handler = server.make_request_handler(self.service, self.token)
        self.httpd = server.ReusableThreadingHTTPServer(("127.0.0.1",0),handler)
        self.addCleanup(self.httpd.server_close)
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)
        self.tid = ""
        self.patient = "Ab"+uuid4().hex
        self.assertEqual(self.api("workspaces"), [])
        self.project("心内科合成归属")

    def api(self, path, body=None, *, reviewer=False, status=200):
        user = "checker" if reviewer else "author"
        headers = {"Content-Type":"application/json", "X-Research-User":user, "X-Research-Name":user,
                   "X-Research-Role":"REVIEWER" if reviewer else "OPERATOR", "X-Research-Token":self.token,
                   "X-LingShu-Tenant":self.tid}
        if path=="projects/member":
            headers.update({"X-Project-Role":"REVIEWER","X-Project-User":"checker","X-Project-Name":"checker"})
        conn = HTTPConnection("127.0.0.1",self.httpd.server_port,timeout=10)
        try:
            conn.request("GET" if body is None else "POST","/api/v1/"+path,
                         None if body is None else json.dumps(body).encode(),headers)
            resp = conn.getresponse()
            raw = resp.read()
            self.assertEqual(resp.status,status,path)
            if resp.getheader("Content-Type")=="image/png":
                return Image.open(io.BytesIO(raw)).convert("RGB")
            payload = json.loads(raw)
            return payload["data"] if status==200 else payload["message"]
        finally:
            conn.close()

    def project(self, title, *, allow_text=True):
        self.tid = ""
        fields = dict(visits=["episodeId","personId","anchorEventDate","deptName"],
                      labs=["episodeId","personId"],
                      notes=["episodeId","personId","anchorEventDate","deidCleanText"],
                      slides=["episodeId","personId","widthPx","heightPx","pageNumber","pageCount"],
                      images=["episodeId","personId","studyDateShifted","instanceSliceCount","modalityCode"])
        if not allow_text:
            fields.pop("notes")
        data = self.api("projects/create",dict(title=title,goal="合成测试",scope=dict(fields=fields)))
        self.tid, pid = data["tenantId"], data["projectId"]
        self.api("projects/member",dict(projectId=pid,revision=1,userId="checker",duty="REVIEW"))
        self.api("projects/authorize",dict(projectId=pid,revision=2,decision="APPROVED",comment="模拟批准"),reviewer=True)

    def upload(self, files, status=200, **meta):
        items = [dict(name=n, encoding="utf-8", content=c) if isinstance(c,str)
                 else dict(name=n,content=base64.b64encode(c).decode()) for n,c in files.items()]
        path = "ingestion/prepare" if meta else "ingestion/upload"
        return self.api(path,dict(packageName="独立归属",files=items,**meta),status=status)

    def rows(self, view="events"):
        return self.api("records",dict(view=view,includeBlocked=True,mode="LEXICAL_ONLY"))["rows"]

    def test_filename_exact_date_directory_and_replay(self):
        key = "20320614"
        files = {"visits.csv":visits((key,self.patient)), "notes.csv":notes(key,self.patient),
                 "归档_"+key+".txt":"按日期存放", key+"/附件.txt":"无来源证明",key+".txt":"仅文件名"}
        preview = self.upload(files,mode="preview")
        self.assertEqual(preview["counts"]["fileEvents"],3)
        self.assertEqual(self.rows(),[])
        self.upload(files,mode="commit",proof=preview["proof"])
        self.upload(files,409,mode="commit",proof=preview["proof"])
        rows = self.rows("notes")
        self.assertEqual((len(rows),sum(r["independent"] for r in rows)),(4,3))
        linked, = [r for r in rows if not r["independent"]]
        course = self.api("records/journey",dict(episodeId=linked["episodeId"]))
        self.assertEqual([r["text"] for r in course["details"]["notes"]],["合成归档文书"])

    def test_loose_image_date_and_folder_are_not_visit_keys(self):
        key = "20320614"
        f = io.BytesIO()
        Image.frombytes("RGB",(3,2),secrets.token_bytes(18)).save(f,format="PNG")
        files = {"visits.csv":visits((key,self.patient),("V2","Other"+self.patient)),
                 "notes.csv":notes("V2","Other"+self.patient),
                 "归档_"+key+".png":f.getvalue(), "V2/图像.png":f.getvalue(),
                 "无编号.png":f.getvalue()}
        result = self.upload(files)
        rows = self.rows("slides")
        real = [e for e in self.rows() if not e["independent"]]
        self.assertEqual(len(real),2)
        self.assertEqual(len(rows),3)
        self.assertEqual(sum(not r["independent"] for r in rows),0)
        self.assertEqual(len({r["episodeId"] for r in rows}),3)
        self.assertEqual(result["ingestedCounts"]["fileEvents"],3)
        self.assertTrue({r["personId"] for r in rows}.isdisjoint(e["personId"] for e in real))
        for e in real:
            course = self.api("records/journey",dict(episodeId=e["episodeId"]))
            self.assertFalse(course["details"]["slides"])
        self.assertFalse(self.rows("notes")[0]["independent"])
        board = self.api("projects")
        src = next(r for r in board["assets"] if r["id"]==result["batchId"])
        project = board["projects"][0]
        self.api("projects/bind",dict(projectId=project["id"],token=project["token"],version=board["version"],
                  sources=[{k:src[k] for k in ("id","signature","revision")}]))
        gid = self.api("projects")["projects"][0]["governanceId"]
        assets = self.api("fusion/associations",dict(batchId=gid))
        self.assertEqual(assets["counts"],{"INDEPENDENT":3})
        self.assertTrue(all(a["domain"]=="SLIDE" and not a["candidates"] and not a["personId"]
                            and not a["target"] for a in assets["rows"]))
        a = assets["rows"][0]
        self.api("fusion/associations",dict(batchId=gid,action="propose",asset=a["asset"],proof=a["proof"],
                 target=real[0]["episodeId"],basis=assets["basis"][0]),status=409)

    def test_zipped_multipage_tiff_stays_reviewable(self):
        key = "VS"+uuid4().hex[:8]
        pixels = [secrets.token_bytes(36),secrets.token_bytes(36)]
        pages = [Image.frombytes("RGB",(4,3),raw) for raw in pixels]
        raw, archive = io.BytesIO(),io.BytesIO()
        pages[0].save(raw,format="TIFF",save_all=True,append_images=pages[1:])
        with zipfile.ZipFile(archive,"w") as z:
            z.writestr("visits.csv",visits((key,self.patient)))
            z.writestr(key+"/归档.tiff",raw.getvalue())
        files = {key+".zip":archive.getvalue()}
        preview = self.upload(files,mode="preview")
        self.assertEqual(preview["counts"]["slides"],2)
        self.assertEqual(preview["counts"]["fileEvents"],1)
        self.upload(files,mode="commit",proof=preview["proof"])
        self.upload(files,409,mode="commit",proof=preview["proof"])
        data = self.api("records",dict(view="slides",layout="preview",includeBlocked=True))
        self.assertEqual((data["total"],data["independent"],data["patients"]),(2,1,0))
        thumbs = data["gallery"]["table"]["rows"]
        self.assertEqual(len(thumbs),2)
        self.assertEqual(len({t["episode"] for t in thumbs}),1)
        self.assertFalse(any(t["journey"] for t in thumbs))
        self.assertEqual({t["image"]["pageNumber"] for t in thumbs},{1,2})
        for t in thumbs:
            slide = t["image"]
            image = self.api("pathology/slides/"+slide["slideId"]+"/image")
            self.assertEqual(image.size,(4,3))
            self.assertEqual(image.tobytes(),pixels[slide["pageNumber"]-1])
        self.api("records/journey",dict(episodeId=thumbs[0]["episode"]),status=404)

    def test_same_batch_and_preview_reject_case_collision(self):
        files = {"visits.csv":visits(("V1",self.patient),("V2",self.patient.upper()))}
        for meta in (dict(mode="preview"),{}):
            msg = self.upload(files,409,**meta)
            self.assertIn("大小写",msg)
            self.assertNotIn(self.patient.lower(),msg.lower())
        self.assertEqual(self.rows(),[])
        self.assertEqual(self.api("projects")["assets"],[])
        self.assertFalse(any(p.is_file() for p in self.service.db.uploads_root.rglob("*")))

    def test_cross_batch_rollback_conflict_and_project_isolation(self):
        p = self.patient
        self.upload({"visits.csv":visits(("V1",p))})
        original, = self.rows()
        self.upload({"visits.csv":visits(("V1",p))},400)
        self.upload({"visits.csv":visits(("V1","Other"+p))},400)
        self.upload({"notes.csv":notes("V1",p.lower())},400)
        for files in ({"visits.csv":visits(("V2",p.lower()),("V3","Other"+p))},
                      {"notes.csv":notes("",p.lower())},
                      {"pacs.csv":f"patient_id,study_date,modality\n{p.lower()},2032-06-14,OT\n"}):
            self.assertIn("大小写", self.upload(files,409))
        self.assertEqual(self.rows(), [original])
        self.upload({"visits.csv":visits(("V2",p)), "notes.csv":notes("V1",p)})
        current = self.rows()
        self.assertEqual(len(current),2)
        self.assertEqual({r["personId"] for r in current},{original["personId"]})
        self.assertEqual(self.rows("notes")[0]["episodeId"],original["episodeId"])
        self.assertEqual(len(self.api("records/journey",dict(episodeId=original["episodeId"]))["timeline"]),2)
        self.project("独立来源项目")
        self.upload({"visits.csv":visits(("V1",p.lower()))})
        self.assertEqual(len(self.rows()),1)

    def test_asset_first_and_commit_rechecks_current_keys(self):
        self.upload({"notes.csv":notes("",self.patient)})
        self.upload({"visits.csv":visits(("V1",self.patient.upper()))},409)
        self.assertTrue(self.rows("notes")[0]["independent"])
        files = {"visits.csv":visits(("V2","Second"+self.patient))}
        preview = self.upload(files,mode="preview")
        self.upload({"visits.csv":visits(("V3","second"+self.patient))})
        msg = self.upload(files,409,mode="commit",proof=preview["proof"])
        self.assertIn("大小写",msg)
        self.assertEqual(len(self.rows()),2)

    def test_report_presence_tracks_text_not_access_to_image_sheet(self):
        patient = self.patient
        self.upload({"his.csv":visits(("V-A",patient))})
        self.upload({"only.dcm":dicom(patient,f"2.25.{uuid4().int}")})
        bare = self.rows("series")[0]["detail"]
        self.assertTrue(bare["hasPixels"])
        self.assertFalse(bare.get("reportAvailable"))
        self.assertTrue(bare["imageSheetAvailable"])
        version = self.api("release")["version"]
        sheet = self.api("records/reports",dict(version=version,domain="images",item=bare["imageOccurrenceId"]))
        self.assertEqual((sheet["selected"]["kind"],sheet["selected"]["sections"]),("index",[]))
        uid = f"2.25.{uuid4().int}"
        self.upload({"paired.dcm":dicom(patient,uid),"pacs.csv":report("V-A",patient,uid)})
        for details, key in (([r["detail"] for r in self.rows("series")],"imageOccurrenceId"),
                             (self.api("dashboard",dict(view="series"))["table"]["rows"],"item")):
            self.assertEqual(len(details),2)
            for row in details:
                self.assertTrue(row["imageSheetAvailable"])
                self.assertEqual(bool(row.get("reportAvailable")),row[key]!=bare["imageOccurrenceId"])

    def test_image_without_text_grant_never_embeds_report_in_episode(self):
        self.project("合成影像 · 只核对图像",allow_text=False)
        uid = f"2.25.{uuid4().int}"
        self.upload({"visits.csv":visits(("V1",self.patient)),
                     "only.dcm":dicom(self.patient,uid),"pacs.csv":report("V1",self.patient,uid)})
        row = self.rows("series")[0]
        self.assertTrue(row["detail"]["imageSheetAvailable"])
        self.assertFalse(row["detail"]["reportAvailable"])
        for evidence in (False,True):
            episode = self.api("records/episode",dict(episodeId=row["episodeId"],evidence=evidence))
            self.assertFalse("合成配套报告" in str(episode))
            self.assertFalse({"findings","impression"} & episode["pacsSeriesList"][0].keys())

    def test_report_presence_respects_scope_and_timeline_match(self):
        from app.records import linked_detail
        s = dict(batchId="B",imageOccurrenceId="A",studyInstanceUid="S",studyDateShifted="2032-01-01",
                 hasPixels=True,modalityCode="OT",bodyPartStdName="",alignmentSource="STUDY_TIMELINE")
        ep = dict(deptName="CARD",alignmentMethod="STUDY_TIMELINE",batchId="B",pacsSeriesList=[s],emrNotes=[])
        scope = dict(department="CARD",start="",end="",fields=dict(images=["episodeId"]))
        def flags():
            v=linked_detail(ep,s,"series",scope)
            return bool(v.get("imageSheetAvailable")),bool(v.get("reportAvailable"))
        s["findings"]="合成所见"
        self.assertEqual(flags(),(True,False))
        scope["fields"]["notes"]=["deidCleanText"]
        self.assertEqual(flags(),(True,True))
        s["findings"]=""
        self.assertEqual(flags(),(True,False))
        ep["emrNotes"].append(dict(sectionStdCode="FINDINGS",batchId="B",docDateShifted=s["studyDateShifted"],deidCleanText="合成所见"))
        self.assertEqual(flags(),(True,True))
        ep["pacsSeriesList"].append(dict(s,studyInstanceUid="T"))
        self.assertEqual(flags(),(True,False))
        scope["start"]="2032-01-02"
        self.assertEqual(flags(),(False,False))

    def test_study_index_without_text_requires_one_matching_series(self):
        p, study = self.patient, f"2.25.{uuid4().int}"
        self.upload({"visits.csv":visits(("V1",p),("V2",p)), "notes.csv":notes("V2",p)})
        index = f"visit_id,patient_id,study_date,study_uid,modality\nV2,{p},2032-06-14,{study},OT\n"
        self.upload({"pacs.csv":index,"wrong.dcm":dicom("Other"+p,study)},400)
        self.upload({"pacs.csv":index,"a.dcm":dicom(p,study),"b.dcm":dicom(p,study)},400)
        self.assertFalse(self.rows("series"))
        self.upload({"pacs.csv":index,"single.dcm":dicom(p,study)})
        row, = self.rows("series")
        self.assertEqual(row["episodeId"],self.rows("notes")[0]["episodeId"])
        self.assertTrue(row["detail"]["hasPixels"])
        self.assertFalse(row["detail"]["reportAvailable"])
        sheet = self.api("records/reports",dict(version=self.api("release")["version"],domain="images",filter="index"))
        self.assertFalse(sheet["selected"]["independent"])
        self.assertEqual((sheet["total"],sheet["selected"]["kind"],sheet["selected"]["sections"]),(1,"index",[]))

    def test_verified_report_with_pixels(self):
        p, uid = self.patient, "2.25."+str(uuid4().int)
        self.upload({"visits.csv":visits(("V1",p),("V2","Other"+p))})
        report = f"visit_no,patient_id,study_date,study_uid,modality,findings\nV1,{p},2032-06-14,{uid},OT,合成灰阶方格\n"
        self.upload({"pacs.csv":report,"V2.dcm":dicom("Other"+p,uid)},400)
        self.upload({"pacs.csv":report,"V2.dcm":dicom(p,uid)})
        version = self.api("release")["version"]
        result = self.api("records/reports",dict(version=version,domain="images",filter="linked"))
        self.assertEqual(result["total"],1)
        self.assertIn("合成灰阶方格",result["selected"]["sections"][0]["findings"])
        self.assertFalse(result["selected"]["independent"])
        self.upload({"notes.csv":notes("V1",p)})
        self.assertEqual(result["selected"]["episode"],self.rows("notes")[0]["episodeId"])

    def test_dicom_visit_and_inpatient_numbers_are_not_patient_keys(self):
        # 就诊号或住院号与他人的患者号碰巧相同，检查报告只有就诊键。
        for cross_batch in (False,True):
            for field in ("visit","inpatient"):
                with self.subTest(cross_batch=cross_batch,field=field):
                    self.project("交叉编号"+uuid4().hex[:8])
                    other = "Other"+self.patient
                    key, ward = (other,"WARD") if field=="visit" else ("V1",other)
                    table = visits((key,self.patient),("V2",other)).splitlines()
                    his = {"visits.csv":f"{table[0]},inpatient_no\n{table[1]},{ward}\n{table[2]},SECOND\n"}
                    if cross_batch:
                        self.upload(his)
                    study, series = (f"2.25.{uuid4().int}" for _ in range(2))
                    files = {"pacs.csv":report(key,"",study,series if field=="inpatient" else ""),
                             "neutral.dcm":dicom(other,study,series), "notes.csv":notes("V2",other)}
                    if not cross_batch:
                        files.update(his)
                    before = self.rows()
                    msg = self.upload(files,400)
                    self.assertIn("患者",msg)
                    self.assertNotIn(other,msg)
                    self.upload(files,400,mode="preview")
                    self.assertEqual(self.rows(),before)
                    self.assertFalse(self.rows("series"))
                    # 仅改正索引，同一原片必须能归到真正的患者，冲突批次不能占用 UID。
                    files["pacs.csv"] = report("V2",other,study,series if field=="inpatient" else "")
                    proof = self.upload(files,mode="preview")["proof"]
                    self.upload(files,mode="commit",proof=proof)
                    image, = self.rows("series")
                    note, = self.rows("notes")
                    self.assertFalse(image["independent"])
                    self.assertEqual((image["episodeId"],image["personId"]),(note["episodeId"],note["personId"]))

    def test_dicom_same_person_repeated_visits_and_study_report(self):
        p = self.patient
        study, later = (f"2.25.{uuid4().int}" for _ in range(2))
        files = {"visits.csv":visits(("V1",p),("V2",p)), "notes.csv":notes("V2",p),
                 "pacs.csv":report("V2",p,study),"first.dcm":dicom(p,study),"second.dcm":dicom(p,study)}
        self.upload(files)
        target = self.rows("notes")[0]["episodeId"]
        self.assertEqual([r["episodeId"] for r in self.rows("series")],[target,target])
        result = self.api("records/reports",dict(version=self.api("release")["version"],domain="images",filter="linked"))
        self.assertEqual((result["total"],result["records"]),(1,2))
        self.assertEqual(result["selected"]["sections"][0]["findings"],"合成配套报告")
        self.assertEqual(result["selected"]["episode"],target)
        self.upload({"pacs.csv":report("V1",p,study),"extra.dcm":dicom(p,study)},400)
        self.upload({"pacs.csv":report("V1","",later),"new.dcm":dicom(p,later)})
        journey = self.api("records/journey",dict(episodeId=target))
        self.assertEqual({r["episodeId"]:r["images"] for r in journey["timeline"]},
                         {r["episodeId"]:2 if r["episodeId"]==target else 1 for r in self.rows()})
        self.assertEqual(len(journey["timeline"]),2)

    def test_dicom_missing_keys_and_mismatched_study(self):
        p = self.patient
        self.upload({"visits.csv":visits(("V1",p),("V2",p))})
        for blank in ("","UNKNOWN"):
            study = "2.25."+str(uuid4().int)
            self.upload({"pacs.csv":report("V1",p,study),"missing.dcm":dicom(blank,study)},400)
            self.upload({"missing.dcm":dicom(blank,study)})
        study = "2.25."+str(uuid4().int)
        self.upload({"pacs.csv":report("",p,study),"patient-only.dcm":dicom(p,study)})
        standalone = self.rows("series")
        self.assertEqual(len(standalone),3)
        self.assertTrue(all(r["independent"] for r in standalone))
        self.assertFalse(any(r["seriesCount"] for r in self.rows() if not r["independent"]))
        # 检查 UID 不符，索引仍可单独核对，不能把报告与另一份原片组合。
        report_id, original_id = (f"2.25.{uuid4().int}" for _ in range(2))
        batch = self.upload({"pacs.csv":report("V1",p,report_id),"different.dcm":dicom(p,original_id)})
        data = self.api("records/reports",dict(version=self.api("release")["version"],domain="images",
                                               batchId=batch["batchId"]))
        self.assertEqual((data["total"],data["counts"]["linked"]),(2,0))

    def review(self, **action):
        plan = self.api("identity/preview",action)
        submitted = self.api("identity/submit",dict(action,token=plan["token"],reason="核对模拟来源"))
        decision = dict(id=submitted["id"],decision="APPROVED",comment="模拟独立复核",acknowledged=True)
        self.api("identity/review",decision,status=403)
        self.api("identity/review",decision,reviewer=True)
        return submitted["id"]

    def test_historical_conflict_is_reversible_without_rewriting_keys(self):
        self.upload({"visits.csv":visits(("V1",self.patient),("V2",self.patient))})
        initial = self.rows()
        # 仅在本用例新建的临时库模拟升级前状态，所有验证、复核与撤销走 HTTP。
        with self.service.db.session() as c:
            c.execute("UPDATE raw_visits SET id_card=? WHERE tenant_id=? AND syxh='V2'",(self.patient.upper(),self.tid))
        def keys():
            with self.service.db.session() as c:
                return list(map(tuple,c.execute("SELECT syxh,id_card FROM raw_visits WHERE tenant_id=? ORDER BY syxh",(self.tid,))))
        stored = keys()
        alerts = self.api("identity/alerts")
        self.assertEqual(len(alerts),1)
        alert, = alerts
        self.assertIn("大小写",alert["reason"])
        self.assertNotIn(self.patient.lower(),json.dumps(alert).lower())
        self.assertTrue(all(r.get("identityPending") and r["crossModalQcStatus"]=="CONFLICT_BLOCKED" for r in self.rows()))
        target = dict(episodeId=initial[0]["episodeId"])
        self.api("records/journey",target,status=409)
        kept = self.review(action="KEEP",case=alert["key"])
        self.assertEqual(len(self.api("records/journey",target)["timeline"]),2)
        self.review(action="UNDO",changeId=kept)
        self.api("records/journey",target,status=409)
        split = self.review(action="SPLIT",source=initial[0]["personId"],episodeIds=[target["episodeId"]])
        self.assertEqual(len({r["personId"] for r in self.rows()}),2)
        self.assertEqual(len(self.api("records/journey",target)["timeline"]),1)
        self.review(action="UNDO",changeId=split)
        self.api("records/journey",target,status=409)
        self.assertEqual(keys(),stored)
        self.assertEqual({r["personId"] for r in self.rows()},{r["personId"] for r in initial})
        self.upload({"visits.csv":visits(("V3","Other"+self.patient))})
        self.assertEqual(len(self.rows()),3)

    def alias_visits(self):
        p = self.patient
        self.upload({"visits.csv":visits(("V1",p),("V2",p),("V3","Other"+p)),
                     "anchor.csv":notes("V2",p)})
        return self.rows("notes")[0]["episodeId"]

    def alias_files(self, columns, key):
        p = self.patient
        return {"notes.csv":f"patient_id,doc_date,{columns},raw_text\n{p},2032-06-14,{key},模拟复核\n",
                "pacs.csv":f"study_date,modality,{columns},patient_id,study_uid\n2032-06-14,OT,{key},{p},2.25.{uuid4().int}\n",
                "labs.csv":f"exam_time,patient_id,item_code,item_name,val,unit,source_record_id,{columns}\n"
                           f"2032-06-14 15:00:00,{p},CAR01,肌酐,1.20,mg/dL,{uuid4().hex},{key}\n"}

    def test_visit_aliases_across_modalities(self):
        for cols, value in (("visit_id","V2"),("就诊流水号","V2"),("visit_no,visit_id","V2,V2"),
                            ("VISIT_ID,visit_no,就诊流水号","V2,V2,V2")):
            with self.subTest(columns=cols):
                self.project("合成别名复核"+cols)
                target = self.alias_visits()
                files = self.alias_files(cols,value)
                result = self.upload(files)
                self.assertEqual(result["held"],0)
                self.assertEqual([result["ingestedCounts"][k] for k in ("fileEvents","emrDocs","pacsSeries","labs")],[0,1,1,1])
                self.assertTrue(all(t["fieldMapping"]["syxh"]==cols.split(",")[0] for t in result["manifest"]))
                for view in ("notes","series","labs"):
                    rows = self.rows(view)
                    self.assertTrue(rows)
                    self.assertTrue(all(r["episodeId"]==target and not r["independent"] for r in rows))

    def test_visit_aliases_choose_distinct_visits_in_one_batch(self):
        p = self.patient
        files = self.alias_files("visit_id","V1")
        files["visits.csv"] = visits(("V1",p),("V2",p),("V3","Other"+p)).replace("visit_id","就诊流水号")
        files["pacs.csv"] = self.alias_files("就诊流水号","V2")["pacs.csv"]
        files["anchor.csv"] = notes("V2",p)
        result = self.upload(files)
        self.assertEqual((result["held"],result["ingestedCounts"]["fileEvents"]),(0,0))
        first, = self.rows("labs")
        second, = self.rows("series")
        self.assertNotEqual(first["episodeId"],second["episodeId"])
        self.assertEqual(first["personId"],second["personId"])
        self.assertEqual({r["episodeId"] for r in self.rows("notes")},{first["episodeId"],second["episodeId"]})
        bad = self.alias_files("visit_no,visit_id","V2,V3")["notes.csv"]
        item = dict(name="notes.csv",encoding="utf-8",content=bad)
        self.api("ingestion/upload",dict(files=[item],customMapping={"visit_id":"syxh"}),status=400)
        self.assertEqual(len(self.rows("notes")),2)

    def test_visit_alias_wrong_person_is_blocked(self):
        self.alias_visits()
        for alias in ("visit_id","就诊流水号"):
            for name,text in self.alias_files(alias,"V3").items():
                with self.subTest(alias=alias,table=name):
                    files = [dict(name=name,encoding="utf-8",content=text)]
                    status = 409 if name=="labs.csv" else 400
                    self.api("ingestion/upload",dict(files=files,gateMode="reject"),status=status)
                    if name=="labs.csv":
                        held = self.upload({name:text})
                        self.assertEqual(held["held"],1)
                        self.assertEqual([i["code"] for i in held["gate"]["issues"]],["CONFLICT"])
        self.assertEqual([len(self.rows(v)) for v in ("notes","series","labs")],[1,0,0])

    def test_visit_alias_conflict_and_explicit_selection(self):
        target = self.alias_visits()
        files = self.alias_files("visit_no,visit_id","V1,V2")
        for name,text in files.items():
            with self.subTest(table=name):
                msg = self.upload({name:text},400,mode="preview")
                self.assertIn("就诊",msg)
                self.assertNotIn("V1",msg)
                self.upload({name:text},400)
                headers = text.splitlines()[0].split(",")
                info = self.api("ingestion/preview-headers",dict(headers=headers))
                self.assertNotIn("syxh",info["recommendedTemplate"].values())
                item = dict(name=name,encoding="utf-8",content=text)
                self.api("ingestion/upload",dict(files=[item],customMapping={"patient_id":"pat_id_card"}),status=400)
                result = self.api("ingestion/upload",dict(files=[item],customMapping={"visit_id":"syxh"}))
                self.assertEqual(result["manifest"][0]["fieldMapping"]["syxh"],"visit_id")
        for view in ("notes","series","labs"):
            rows = self.rows(view)
            self.assertTrue(rows)
            self.assertTrue(all(r["episodeId"]==target for r in rows))

    def test_visit_alias_conflict_beyond_preview_and_saved_template(self):
        target = self.alias_visits()
        cols = ["visit_no","就诊流水号","patient_id","doc_date","raw_text"]
        text = ",".join(cols)+"\n"+f"V2,V2,{self.patient},2032-06-14,模拟一致\n"*9
        text += f"V1,V2,{self.patient},2032-06-14,模拟不同\n"
        files = {"notes.csv":text}
        self.assertIn("11",self.upload(files,400))
        mapping = [dict(sourceColumn=c,targetField=f) for c,f in zip(
            cols,["","syxh","pat_id_card","doc_date","raw_text"],strict=True)]
        tpl = self.api("ingestion/mapping-templates",dict(templateName="明确选列",sourceDomain="EMR",mappings=mapping))
        meta = dict(templateId=tpl["templateId"])
        preview = self.upload(files,mode="preview",**meta)
        self.upload(files,mode="commit",proof=preview["proof"],**meta)
        self.assertEqual([r["episodeId"] for r in self.rows("notes")],[target]*11)

    def test_visit_alias_ambiguous_his_and_generic_child_serial(self):
        p = self.patient
        row = visits(("V1",p)).replace("visit_id,","visit_id,就诊流水号,").replace("V1,","V1,V2,")
        self.upload({"visits.csv":row},400)
        self.upload({"visits.csv":row.replace("V1,V2,",",V2,")},400)
        self.upload({"visits.csv":visits(("V2",p)).replace("visit_id","流水号")})
        files = self.alias_files("流水号","V2")
        result = self.upload(files)
        self.assertEqual((result["held"],result["ingestedCounts"]["fileEvents"]),(1,2))
        self.assertTrue(all("syxh" not in r["fieldMapping"] for r in result["manifest"]))
        self.assertTrue(all(r["independent"] for v in ("notes","series") for r in self.rows(v)))
        for name,text in files.items():
            headers = text.splitlines()[0].split(",")
            info = self.api("ingestion/preview-headers",dict(headers=headers))
            self.assertNotEqual(info["recommendedTemplate"].get("流水号"),"syxh",name)


if __name__=="__main__":
    unittest.main()
