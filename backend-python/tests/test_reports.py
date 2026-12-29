"""Authenticated report projection, linkage and fail-closed fallback on synthetic inputs."""
import io
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pydicom

from app.clinical_labels import MIMIC, lab_display
from app.db import ResearchDatabase
from app.dicom_input import indexed_frame
from app.governance import Actor, Controls, RequestError
from app.ingestion_service import ingest_uploaded_files
from app.journey import course
from app.reports import handle
from test_public_formats import dicom

HEAD = "report_id,pat_id_card,exam_date,local_code,local_name,val,unit,range_low,range_high,flag\n"
CBC = HEAD + ("private-123,P01,2025-01-01 10:10,A,甲,2,g/L,1,3,H\n"
              "private-123,P01,2025-01-01 10:12,B,乙,0,g/L,1,3,\n"
              "private-123,P01,2025-01-01 10:13,C,丙,患者姓名不可展示,,,,\n")
PACS = ("患者编号,检查日期,StudyInstanceUID,模态,检查所见,诊断意见\n"
        "P01,2025-01-01,2.25.40011,CT,姓名：测试甲 住院号：A987654 肺部所见,报告医师：测试乙 复查\n")


def images():
    files = {}
    for n in (1,2):
        ds = pydicom.dcmread(io.BytesIO(dicom(n)))
        ds.StudyInstanceUID = "2.25.40011"
        ds.SeriesInstanceUID = f"2.25.40011.{n}"
        ds.PatientName = "Private^Name"
        ds.InstitutionName = "Private hospital"
        ds.add_new((0x0011,0x0010), "LO", "Private")
        buf = io.BytesIO()
        ds.save_as(buf, enforce_file_format=True)
        files[f"{n}.dcm"] = buf.getvalue()
    return files


class Reports(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = ResearchDatabase(root/"r.db", root/"uploads")
        self.addCleanup(self.db.close_reader)
        self.actor = Actor("qa","OPERATOR","治理人员")
        self.tid = "reports"
        with self.db.session() as c:
            c.execute("INSERT INTO workspaces(tenant_id,tenant_code,hospital_name,created_at) VALUES (?,?,?,?)",
                      (self.tid,self.tid,"检验","2026-01-01"))

    def upload(self, files, profile="general"):
        with self.db.request_transaction(self.actor) as c:
            items = [dict(name=k,bytes=v.encode() if isinstance(v,str) else v) for k,v in files.items()]
            result = ingest_uploaded_files(self.db,self.tid,items,"核验",profile=profile)
            Controls(self.db,c,self.tid,self.actor).changed("upload")
            return result

    def read(self, domain="labs", fields=None, role="OPERATOR", duty="OWNER", **params):
        actor = Actor("qa",role,"核对")
        with self.db.request_transaction(actor,browse=True) as c:
            ctl = Controls(self.db,c,self.tid,actor)
            if fields:
                ctl.space = dict(scope=json.dumps({"fields":fields}),duty=duty,status="APPROVED",state="ACTIVE",due="")
            return handle(ctl, {"version":ctl.release["version"], "domain":domain, **params})

    def test_independent_report_never_creates_a_hospital_visit(self):
        self.assertEqual(self.upload({"lis.csv":CBC})["held"],3)
        self.assertFalse(self.read()["total"])
        info = self.upload({"lis.csv":CBC},"lis")
        self.assertEqual(info["ingestedCounts"]["visits"],0)
        result = self.read(query="乙",filter="report")
        self.assertEqual((result["total"],result["records"]),(1,3))
        s = result["selected"]
        self.assertTrue(s["independent"])
        self.assertFalse(s["person"])
        self.assertEqual(self.read(personId="P01")["total"],0)
        self.assertEqual(s["abnormal"],2)
        self.assertEqual([v["line"] for v in s["labs"]],[2,3,4])
        a,b,c = s["labs"]
        self.assertEqual((a["abnormalFlag"],a["flagSource"]),("HIGH","source"))
        self.assertEqual((b["valueAsNumber"],b["abnormalFlag"],b["flagSource"]),(0,"LOW","range"))
        self.assertTrue(c["withheld"])
        for value in ("private-123","患者姓名不可展示","2025-01-01","P01"):
            self.assertNotIn(value,str(s))
        with self.db.request_transaction(self.actor,browse=True) as conn:
            ctl = Controls(self.db,conn,self.tid,self.actor)
            with self.assertRaises(RequestError):
                course(ctl,ctl.clinical_state()["episodes"],dict(episodeId=s["episode"]))

    def test_standalone_import_rejects_mixed_missing_and_conflicting_keys(self):
        for bad in (CBC.replace("P01","P02",1), CBC.replace("private-123","",1), CBC.replace("2025","invalid",1),
                    CBC.replace("pat_id_card","syxh"), CBC.replace("report_id","lab_id")):
            with self.assertRaises(ValueError):
                self.upload({"lis.csv":bad},"lis")
        with self.assertRaises(ValueError):
            self.upload({"lis.csv":CBC,"other.csv":CBC},"lis")
        self.assertEqual(self.read()["total"],0)

    def test_chinese_labels_are_searchable_without_changing_the_source_or_grants(self):
        self.assertEqual(len(MIMIC), 498)
        self.assertEqual(sum("待核" in zh for _,zh in MIMIC.values()), 46)
        self.assertEqual(MIMIC["52033"], ("Specimen Type", "标本类型"))
        self.assertTrue(all(name and any("\u4e00" <= c <= "\u9fff" for c in zh) for name,zh in MIMIC.values()))
        values = {"localCode":"52033", "valueAsConcept":"ART."}
        self.assertEqual(lab_display(values), values)
        self.assertNotIn("displayName", lab_display(dict(values,localItemName="院内自定义")))
        projected = lab_display(values, MIMIC["52033"][1])
        self.assertEqual(projected["displayValue"], "动脉血（ART.）")
        self.assertNotIn("localItemName", projected)
        self.assertNotIn("displayValue", lab_display(dict(values,resultTextWithheld=True), "标本类型"))
        self.assertNotIn("displayName", lab_display({"valueAsNumber":1}, "标本类型"))
        cbc = CBC.replace("A,甲", "770-8,Neutrophils").replace("B,乙", "751-8,Neutrophils")
        self.upload({"lis.csv":cbc}, "lis")
        report = self.read(query="中性粒细胞绝对计数")["selected"]
        self.assertEqual(report["id"], self.read(query="Neutrophils")["selected"]["id"])
        self.assertEqual([r["displayName"] for r in report["labs"][:2]], ["中性粒细胞百分比", "中性粒细胞绝对计数"])
        self.assertEqual(report["labs"][0]["localItemName"], "Neutrophils")
        scope = {"labs":["localCode", "valueAsNumber"]}
        self.assertEqual(self.read(fields=scope,query="中性粒细胞")["total"], 0)
        self.assertNotIn("displayName", str(self.read(fields=scope)))

    def test_local_code_does_not_imply_mimic_and_original_panel_stays_searchable(self):
        raw = dict(measurementId="B1_L0_1", batchId="B1", localCode="50931", localItemName="Glucose", specimen="Urine")
        self.assertEqual(lab_display(raw), raw)
        self.assertEqual(lab_display(dict(raw,measurementId="B1_ML1",specimen="Blood"))["displayName"], "血糖（葡萄糖）")
        data = CBC.replace("report_id,", "report_name,report_id,").replace("private-123,", "CBC,private-123,")
        self.upload({"lis.csv":data}, "lis")
        self.assertEqual(self.read(query="血常规")["selected"]["title"], "血常规")
        self.assertEqual(self.read(query="CBC")["total"], 1)
        self.assertEqual(self.read(query="CBC", fields={"labs":["localCode"]})["total"], 0)

    def test_scope_change_item_and_batch_cannot_expand_the_selection(self):
        first,second = [self.upload({"lis.csv":CBC},"lis")["batchId"] for _ in range(2)]
        item = self.read(batchId=first)["selected"]["labs"][0]["item"]
        self.assertEqual(self.read(item=item,size=1,page=2)["selected"]["batch"], first)
        fields = {"labs":["localCode","valueAsNumber"]}
        projected = self.read(fields=fields)["selected"]
        self.assertFalse(projected["episode"] or projected["date"] or projected["abnormal"])
        self.assertNotIn("localItemName", str(projected))
        self.assertEqual(self.read(fields=fields,query="乙")["total"],0)
        for bad in (dict(batchId=second,item=item), dict(item="not-found"),dict(version=0),
                    dict(fields=fields,duty="RESEARCH"),dict(role="VIEWER"),dict(datasetId="bad"),
                    dict(batchId=""),dict(personId=""),dict(personId="other",item=item),dict(episodeId="other",item=item),dict(domain="images",fields=fields)):
            with self.assertRaises(RequestError):
                self.read(**bad)

    def test_study_report_matches_both_series_and_displays_only_whitelisted_tags(self):
        self.upload({"report.csv":PACS, **images()})
        result = self.read("images",filter="linked",query="肺部")
        self.assertEqual((result["total"],result["records"]),(1,2))
        s = result["selected"]
        self.assertEqual(len(s["sections"]),1)
        for text in ("测试甲","测试乙","A987654","2.25.40011","Private"):
            self.assertNotIn(text,str(s))
        self.assertIn("复查",str(s))
        limited = self.read("images",fields={"images":["episodeId"]})["selected"]
        self.assertEqual(limited["kind"],"index")
        self.assertFalse(limited["pixels"])
        self.assertNotIn("肺部",str(limited))
        self.assertNotIn("modalityLabel", str(limited))
        self.assertNotIn("modality",str(limited))
        for v in s["exam"]["series"]:
            self.assertEqual(self.read("images",item=v["seriesKey"])["selected"]["id"],s["id"])
            with self.db.session() as conn:
                row = conn.execute("SELECT * FROM raw_pacs_series WHERE pacs_id=?",(v["seriesKey"],)).fetchone()
                def frame(preview):
                    raw = indexed_frame(self.db,self.tid,row,1,preview=preview)
                    return pydicom.dcmread(io.BytesIO(raw))
                original,shown = frame(False),frame(True)
                np.testing.assert_array_equal(shown.pixel_array, original.pixel_array)
                self.assertNotIn("PatientID", shown)
                self.assertNotIn("Private", str(shown))
                for tag in ("SOPInstanceUID","FrameOfReferenceUID","StudyInstanceUID","SeriesInstanceUID"):
                    self.assertNotEqual(shown[tag].value,original[tag].value)
                self.assertEqual(frame(False).PatientID,"P01")

    def test_query_follows_the_section_to_its_series_without_modifying_the_index(self):
        data = PACS.replace("模态,", "模态,SeriesInstanceUID,").replace("CT,", "CT,2.25.40011.1,")
        data += "P01,2025-01-01,2.25.40011,CT,2.25.40011.2,另一个序列所见,独有描述\n"
        self.upload({"report.csv":data, **images()})
        selected = self.read("images", query="独有描述")["selected"]
        seq = next(s for s in selected["sections"] if "独有描述" in s["impression"])["sequences"]
        self.assertEqual(len(seq), 1)
        first, second = selected["exam"]["series"]
        self.assertEqual(selected["initialSeries"], selected["exam"]["series"][seq[0]-1]["seriesKey"])
        self.assertNotEqual(self.read("images",query="复查")["selected"]["initialSeries"], selected["initialSeries"])
        other = second if seq[0]==1 else first
        self.assertEqual(self.read("images",item=other["seriesKey"])["selected"]["initialSeries"], other["seriesKey"])

    def test_no_cross_study_or_ambiguous_join(self):
        files = images()
        for bad in (PACS.replace("P01","P02"), PACS.replace("2025","2024"),
                    PACS.replace(",CT,",",MR,"), PACS+PACS.splitlines()[1]):
            with self.assertRaises(ValueError):
                self.upload({"report.csv":bad,**files})
        self.upload({"report.csv":PACS.replace("40011","40111"),**files})
        data = self.read("images")
        self.assertEqual(data["total"],2)
        self.assertEqual(data["counts"]["linked"],0)
        self.assertEqual(data["counts"]["index"],1)
        self.assertEqual(data["counts"]["report"],1)

    def test_patient_history_filters_by_confirmed_identity_before_paging(self):
        self.upload({
            "his.csv":"syxh,id_card,admit_date\nV1,P1,2025-01-01\nV2,P1,2025-01-03\nV3,P2,2025-01-01\n",
            "lis.csv":"syxh,"+HEAD+"V1,R1,P1,2025-01-01,A,甲,1,g/L,1,3,\n"
                "V2,R2,P1,2025-01-03,B,乙,2,g/L,1,3,\nV3,R1,P2,2025-01-01,A,甲,3,g/L,1,3,\n",
        })
        sheets = self.read()["rows"]
        self.assertEqual(len(sheets),3)
        first = self.read(query="乙")["selected"]
        history = self.read(personId=first["person"],size=1,page=2)
        self.assertEqual(history["total"],2)
        self.assertNotEqual(history["selected"]["episode"],first["episode"])
        self.assertEqual(history["selected"]["person"],first["person"])
        self.assertEqual(self.read(fields={"labs":["localCode"]},personId=first["person"])["total"],0)
        other = next(r for r in sheets if r["person"]!=first["person"])
        with self.assertRaises(RequestError):
            self.read(personId=first["person"],id=other["id"])
