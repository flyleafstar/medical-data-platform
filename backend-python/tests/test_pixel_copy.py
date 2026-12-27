"""Pixel copies have separate authorization, bytes, review evidence and withdrawal."""
import base64
import hashlib
import io
import json
import zipfile
from unittest.mock import patch

import numpy as np
from PIL import Image
import pydicom

from test_project_spaces import ProjectCase, A, B, VIEW, PICK
from test_intake_review import image, request

FIELDS = ["modalityCode","pixelCopyId"]
BOX = [3,4,10,12]


def decoded(value):
    return np.asarray(Image.open(io.BytesIO(base64.b64decode(value))))


class Pixels(ProjectCase):
    def setUp(self):
        super().setUp()
        self.start(scope={"fields":{"images":FIELDS}})
        self.grant()
        ds = pydicom.dcmread(io.BytesIO(image()))
        ds.PatientName = "Protected^Example"
        ds.BurnedInAnnotation = "YES"
        ds.WindowCenter,ds.WindowWidth,ds.RescaleSlope,ds.RescaleIntercept = 100,200,1,0
        pixels = ds.pixel_array.copy()
        pixels[:25,:25] = 180
        ds.PixelData = pixels.tobytes()
        stream = io.BytesIO()
        ds.save_as(stream,enforce_file_format=True)
        self.original = stream.getvalue()
        self.call("/ingestion/upload",request({"scan.dcm":self.original}))
        self.series = self.call("/pixels")["series"][0]["seriesId"]
        self.key = self.start_job()
        detector = patch("app.pixel_copy.detect",return_value=[BOX])
        self.detect = detector.start()
        self.addCleanup(detector.stop)

    def start_job(self):
        return self.call("/pixels/start",{"seriesId":self.series})["jobId"]

    def frame(self,actor=None,action="view",status=200,**kw):
        return self.call("/pixels/frame",dict(jobId=self.key,action=action,frame=1,**kw),actor,status)

    def submit(self, status=200):
        self.call("/pixels/submit",dict(jobId=self.key,confirmed=True),status=status)

    def approve_copy(self,actor=A,decision="APPROVE",status=200):
        self.call("/pixels/review",dict(jobId=self.key,confirmed=True,decision=decision,comment="已对照原帧"),actor,status)

    def test_mask_edit_and_roles(self):
        self.call("/pixels",actor=VIEW,status=403)
        self.call("/pixels/start",dict(seriesId=self.series),A,403)
        self.frame(A,status=403)
        self.frame(VIEW,status=403)
        scanned = self.frame(action="scan")
        self.assertNotIn("original",scanned)
        self.assertEqual([BOX],scanned["auto"])
        self.submit(409)
        result = self.frame()
        raw,clean = decoded(result["original"]),decoded(result["clean"])
        self.assertTrue(raw[4:16,3:13].all())
        self.assertFalse(clean[4:16,3:13].any())
        self.assertTrue(np.array_equal(raw[16:],clean[16:]))
        opts = {"action":"edit","stamp":result["stamp"]}
        for box in [[-1,0,2,2],[1,0,0,2],[1.1,0,1,1],[1,0,100000,1]]:
            self.frame(**opts,manual=[box],status=400)
        self.frame(**opts,manual=[],skip=[0],status=400)
        edit = self.frame(**opts,manual=[[0,0,20,20]],skip=[0],reason="原框位置误检")
        self.assertFalse(decoded(edit["clean"])[:20,:20].any())
        self.frame(**opts,manual=[],status=409)
        self.submit()
        self.frame(action="edit",manual=[],stamp=edit["stamp"],status=403)
        self.approve_copy(self.owner,status=403)
        self.approve_copy(status=409)
        reviewed = self.frame(A)
        self.assertEqual(edit["clean"],reviewed["clean"])
        self.approve_copy(B,status=409)
        self.approve_copy(decision="RETURN")
        self.key = self.start_job()
        self.submit(409)
        self.assertEqual(edit["clean"],self.frame()["clean"])
        self.submit()
        self.frame(A)
        self.approve_copy()
        self.assertEqual("RETURNED",self.call("/pixels")["series"][0]["history"][0]["status"])
        self.assertEqual(1,self.detect.call_count)

    def test_new_version_pixel_zip_and_revocation(self):
        result = self.frame()
        self.submit()
        self.frame(A)
        self.approve_copy()
        self.govern()
        cohort = self.act("cohort",name="影像入组",criteria={"domain":"images"})["id"]
        spec = dict(PICK,domain="images",fields=FIELDS)
        plain = self.freeze(cohort,selection=dict(spec,fields=["modalityCode"]))
        self.assertFalse(self.call("/datasets",actor=A)[0]["canPublish"])
        self.assertTrue(self.call("/datasets",actor=B)[0]["canPublish"])
        self.publish(plain,who=A,status=403)
        self.publish(plain,who=B)
        table = self.call(self.approve(plain,"zip"),{},VIEW)
        self.assertEqual(3,len(zipfile.ZipFile(io.BytesIO(table)).namelist()))
        version = self.freeze(cohort,"v2",spec)
        route = "/projects/content"
        draft = self.call(route,dict(datasetId=version))
        self.assertNotIn("previewCopies",draft)
        body = dict(datasetId=version,copyId=draft["rows"][0]["pixelCopyId"],frame=1)
        self.call(route,body,status=409)
        self.publish(version,who=B)
        self.assertTrue(self.call(route,dict(datasetId=version),VIEW)["previewCopies"])
        self.call(route,dict(body,datasetId=plain),VIEW,404)
        self.call(route,dict(body,copyId="unknown"),VIEW,404)
        self.call(route,dict(body,frame=2),VIEW,400)
        preview = self.call(route,body,VIEW)
        self.assertEqual((1,1),(preview["frame"],preview["frames"]))
        link = self.approve(version,"zip")
        content = self.call(link,{},VIEW)
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            row = json.loads(z.read("records.jsonl"))
            meta, = json.loads(z.read("manifest.json"))["pixels"]
            self.assertEqual("pixels/"+row["pixelCopyId"]+"/00001.png",meta["path"])
            clean = z.read(meta["path"])
            self.assertEqual(base64.b64decode(result["clean"]),clean)
            self.assertEqual(base64.b64decode(preview["png"]),clean)
            self.assertEqual(hashlib.sha256(clean).hexdigest(),meta["sha256"])
            self.assertEqual({},Image.open(io.BytesIO(clean)).info)
            self.assertNotIn(b"Protected",clean)
        from app.dicom_input import indexed_frame
        with self.svc.db.session() as c:
            src = c.execute("SELECT * FROM raw_pacs_series WHERE tenant_id=?",(self.tid,)).fetchone()
            self.assertEqual(self.original,indexed_frame(self.svc.db,self.tid,src,1))
            self.assertFalse(src["pixel_deid_verified"])
        self.call("/pixels/revoke",dict(jobId=self.key,comment="撤销测试"),A)
        self.call(route,body,VIEW,404)
        self.call(link,{},VIEW,409)
        self.assertEqual([plain],[d["datasetId"] for d in self.call("/datasets",actor=VIEW)])
        self.assertEqual("REVOKED",self.call("/pixels")["series"][0]["status"])

    def test_source_change_rejected(self):
        self.frame()
        with patch("app.pixel_copy.indexed_frame",return_value=image(PatientID="OTHER")):
            self.frame(status=409)
        self.start("隔离项目",scope={"fields":{"images":FIELDS}})
        self.grant()
        self.frame(status=404)
        self.assertFalse(self.call("/pixels")["series"])

    def test_unapproved_series_cannot_be_frozen_as_pixels(self):
        self.govern()
        cohort = self.act("cohort",name="待复核",criteria={"domain":"images"})["id"]
        self.act("preview-extract",cohortId=cohort,selection=dict(PICK,domain="images",fields=FIELDS),status=409)

    def test_large_mask_blocks_submission_until_explained(self):
        self.detect.return_value = [[0,0,25,25]]
        with patch("app.pixel_copy.large",return_value=True):
            result = self.frame()
            self.assertTrue(result["large"])
            self.submit(409)
            self.frame(action="edit",stamp=result["stamp"],manual=[],status=400)
            self.frame(action="edit",stamp=result["stamp"],manual=[],reason="确认覆盖合成测试区")
            self.submit()


class Detector(ProjectCase):
    def test_real_local_ocr_and_destructive_fill_on_copy_only(self):
        from PIL import ImageDraw, ImageFont
        from app.pixel_copy import detect, redact, large
        raw = Image.new("L",(512,512),10)
        ImageDraw.Draw(raw).text((18,20),"TEST ID 123456",fill=240,font=ImageFont.load_default(size=26))
        plan = dict(size=raw.size,auto=detect(raw),skip=[],manual=[])
        self.assertTrue(plan["auto"])
        self.assertNotIn("123456",json.dumps(plan))
        clean = np.asarray(Image.open(io.BytesIO(redact(raw.copy(),plan))))
        self.assertGreater((np.asarray(raw)>100).sum(),200)
        self.assertEqual(0,int((clean>100).sum()))
        self.assertFalse(large(plan))
        self.assertTrue(large(dict(plan,manual=[[0,0,300,300]])))
        self.assertTrue(large(dict(plan,manual=[[0,10,490,60]])))
