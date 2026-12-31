"""普通科研库。每例独立空库，随机来源和患者键，不启用示例工作区。"""
from datetime import date, timedelta
import io
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import pydicom

from app import server
from app.dicom_pathology_utils import build_dicom_part10_bytes
from app.fusion_service import compute_tenant_multimodal_state, save_manual_fusion_link
from app.ingestion_service import ingest_uploaded_files


def key():
    return secrets.token_hex(10)


class LegacyOwnership(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.enterContext(patch.dict("os.environ", PILOT_FEED_DIR=tmp.name))
        with patch.object(server, "ensure_default_workspaces_and_seed"):
            svc = server.ResearchPlatformService(root/"new.db", root/"uploads")
        self.db = svc.db
        self.addCleanup(self.db.close_reader)
        self.assertEqual(svc.list_workspaces(), [])
        self.tid = svc.create_workspace({"name":"合成"+key()})["tenantId"]
        self.v, self.p = key(), "p"+key()
        self.day = date(2040, 1, 1) + timedelta(days=secrets.randbelow(1400))

    def his(self, *pairs):
        return "syxh,id_card,admit_date,discharge_date,dept_name\n" + "".join(
            f"{v},{p},{self.day},{self.day+timedelta(days=2)},CARD\n" for v,p in pairs)

    def lis(self, *pairs):
        return "syxh,pat_id_card,exam_date,local_name,val,unit\n" + "".join(
            f"{v},{p},{self.day},合成{key()},{secrets.randbelow(90)},mg/dL\n" for v,p in pairs)

    def media(self, visit, patient):
        return {"notes.csv": "syxh,pat_id_card,doc_date,raw_text\n"
                             f"{visit},{patient},{self.day},合成记录{key()}\n",
                "pacs.csv": "syxh,pat_id_card,study_date,study_uid,modality,findings\n"
                            f"{visit},{patient},{self.day},2.25.{uuid4().int},CT,合成检查{key()}\n"}

    def upload(self, files):
        items = [{"name":n,"bytes":v.encode() if isinstance(v,str) else v} for n,v in files.items()]
        return ingest_uploaded_files(self.db, self.tid, items, key())

    def state(self):
        with self.db.session() as c:
            return compute_tenant_multimodal_state(c, self.tid, window_override=(60,60))

    def visit(self, syxh):
        return next(e for e in self.state()["episodes"] if e["rawSyxh"]==syxh)

    def link(self, ep, kind, rid, action="LINK"):
        return save_manual_fusion_link(self.db, self.tid, ep["episodeId"], kind, rid, action, operator=key())

    def test_later_same_visit_number_different_patient(self):
        other, repeat = key(), key()
        first = self.upload({"his.csv":self.his((other,self.p)),
                             "lis.csv":self.lis((self.v,self.p), (repeat,self.p))})
        self.assertEqual(len(self.state()["orphanRecords"]), 2)
        self.upload({"his.csv":self.his((self.v,key()), (repeat,self.p))})
        self.assertEqual(self.visit(repeat)["lisMetricCount"], 1)
        self.assertEqual(self.visit(other)["lisMetricCount"], 0)
        self.assertEqual(self.visit(self.v)["lisMetricCount"], 0)
        orphan, = self.state()["orphanRecords"]
        self.assertEqual((orphan["batchId"],orphan["modality"]),(first["batchId"],"LIS"))
        self.assertEqual(orphan["candidateEpisodeIds"], [])
        for v in (self.v,other):
            with self.assertRaises(ValueError):
                self.link(self.visit(v),"LIS",orphan["recordId"])

    def test_no_visit_key_even_with_unique_window(self):
        self.upload({"his.csv":self.his((self.v,self.p)), "lis.csv":self.lis(("",self.p)),
                     **self.media("",self.p)})
        ep = self.visit(self.v)
        self.assertEqual(ep["modalitiesBitmap"], ["HIS"])
        state = self.state()
        self.assertEqual([e["modalitiesBitmap"] for e in state["episodes"] if "HIS" not in e["modalitiesBitmap"]], [["EMR"]])
        self.assertCountEqual([r["modality"] for r in state["orphanRecords"]], ["LIS","PACS"])
        self.upload({"his.csv":self.his((key(),key()))})
        foreign, = [e for e in self.state()["episodes"] if "HIS" in e["modalitiesBitmap"] and e["rawSyxh"]!=self.v]
        for row in state["orphanRecords"]:
            with self.assertRaises(ValueError):
                self.link(foreign,row["modality"],row["recordId"])

    def test_existing_sources_are_rechecked_without_rewriting(self):
        self.upload({"his.csv":self.his((self.v,self.p)), "lis.csv":self.lis((self.v,self.p)),
                     **self.media(self.v,self.p)})
        self.assertEqual(set(self.visit(self.v)["modalitiesBitmap"]), {"HIS","LIS","EMR","PACS"})
        for visit, patient in ((self.v,key()),(self.v,""),(self.v,self.p.upper()),("",self.p)):
            with self.subTest(missing_visit=not visit, missing_patient=not patient, case_only=patient==self.p.upper()):
                with self.db.session() as c:
                    for table in ("raw_labs","raw_emr_docs","raw_pacs_series"):
                        c.execute(f"UPDATE {table} SET syxh=?,pat_id_card=? WHERE tenant_id=?", (visit,patient,self.tid))
                state = self.state()
                self.assertEqual(state["episodes"][0]["modalitiesBitmap"], ["HIS"])
                self.assertCountEqual([r["modality"] for r in state["orphanRecords"]], ["LIS","EMR","PACS"])
                with self.db.session() as c:
                    for table in ("raw_labs","raw_emr_docs","raw_pacs_series"):
                        self.assertEqual([tuple(r) for r in c.execute(
                            f"SELECT syxh,pat_id_card FROM {table} WHERE tenant_id=?", (self.tid,))],[(visit,patient)])

    def test_manual_exact_relink_and_recheck(self):
        repeat, foreign = key(), key()
        self.upload({"his.csv":self.his((self.v,self.p),(repeat,self.p),(foreign,key()))})
        self.upload({"lis.csv":self.lis((self.v,self.p)), **self.media(self.v,self.p)})
        ep = self.visit(self.v)
        for domain,field,rid in (("LIS","lisDetails","measurementId"),("EMR","emrNotes","noteChunkId"),
                                 ("PACS","pacsSeriesList","imageOccurrenceId")):
            record = ep[field][0][rid]
            with self.subTest(domain=domain):
                self.link(ep,domain,record,"UNLINK")
                for v in (foreign,repeat):
                    with self.assertRaises(ValueError):
                        self.link(self.visit(v),domain,record)
                self.link(ep,domain,record)
                self.assertEqual(self.visit(self.v)[field][0][rid],record)
        wrong = self.visit(repeat)["episodeId"]
        with self.db.session() as c:
            c.execute("UPDATE fusion_links SET episode_id=?,action='LINK' WHERE tenant_id=?", (wrong,self.tid))
        self.assertEqual(self.visit(repeat)["modalitiesBitmap"], ["HIS"])
        self.assertEqual(len(self.state()["orphanRecords"]), 3)
        with self.db.session() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM fusion_links WHERE tenant_id=? AND episode_id=? AND action='LINK'",
                                       (self.tid,wrong)).fetchone()[0],3)

    def test_unmatched_visit_cannot_wait_for_missing_patient(self):
        with self.assertRaises(ValueError):
            self.upload({"his.csv":self.his((key(),key())), "lis.csv":self.lis((self.v,""))})
        self.assertEqual(self.state()["episodes"], [])

    def test_exact_same_package_owns_verified_missing_patient(self):
        self.upload({"his.csv":self.his((self.v,self.p)), "lis.csv":self.lis((self.v,""))})
        self.assertEqual(self.visit(self.v)["lisMetricCount"],1)
        with self.assertRaises(ValueError):
            self.upload({"lis.csv":self.lis((self.v,key()))})
        self.assertEqual(self.visit(self.v)["lisMetricCount"],1)

    def test_dicom_without_visit_is_independent_and_keyed_report_is_exact(self):
        def series(patient):
            study, series_id = f"2.25.{uuid4().int}", f"2.25.{uuid4().int}"
            data = build_dicom_part10_bytes(study, series_id, patient, rows=32, cols=32)
            ds = pydicom.dcmread(io.BytesIO(data))
            ds.StudyDate = self.day.strftime("%Y%m%d")
            buf = io.BytesIO()
            ds.save_as(buf)
            return study, buf.getvalue()
        his = self.his((self.v,self.p))
        with self.assertRaisesRegex(ValueError, "DICOM 患者编号"):
            self.upload({"his.csv":his, "bad.dcm":series(key())[1]})
        uid, image = series(self.p)
        pacs = ("syxh,pat_id_card,study_date,study_uid,modality,findings\n"
                f"{self.v},{self.p},{self.day},{uid},CT,合成{key()}\n")
        self.upload({"his.csv":his, "unkeyed.dcm":series(self.p)[1], "linked.dcm":image, "pacs.csv":pacs})
        self.assertEqual(len(self.visit(self.v)["pacsSeriesList"]), 1)
        linked, = self.visit(self.v)["pacsSeriesList"]
        self.assertTrue(linked["hasPixels"] and linked["findings"])
        own, = [e for e in self.state()["episodes"] if e["alignmentMethod"]=="STANDALONE"]
        self.assertEqual(own["modalitiesBitmap"], ["PACS"])

    def test_cross_batch_media_cannot_borrow_patient_from_visit_number(self):
        self.upload({"his.csv":self.his((self.v,self.p))})
        for name, data in self.media(self.v,"").items():
            with self.subTest(domain=name), self.assertRaises(ValueError):
                self.upload({name:data})
        self.assertEqual(self.visit(self.v)["modalitiesBitmap"], ["HIS"])
        self.upload(self.media(self.v,self.p))
        self.assertCountEqual(self.visit(self.v)["modalitiesBitmap"], ["HIS","EMR","PACS"])
