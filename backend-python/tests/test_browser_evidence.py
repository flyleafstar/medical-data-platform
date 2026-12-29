"""Display and search must preserve the original record boundary."""
import json
import sqlite3
import unittest
import zlib
from contextlib import closing
from types import SimpleNamespace
from app.imaging import study_groups
from app.visit_evidence import visit_proof
from unittest.mock import patch
from test_reports import CBC
import test_reports


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_reports.Reports()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_short_keyword_is_not_a_fragment_of_the_hash(self):
        self.fixture.upload({"lis.csv":CBC}, "lis")
        token = "0123cbc789abcdef0123"
        with patch("app.reports.fingerprint",return_value=token):
            found = self.fixture.read(query="CBC", fields={"labs":["localCode"]})
            self.assertEqual(found["total"],0)
            self.assertTrue(self.fixture.read(query=token, fields={"labs":["localCode"]})["total"])

    def test_stage_requires_same_patient_study_and_phase(self):
        events = {"mr":[["T1","x"],["T1","second"],["T2","y"],["NA","z"]],
                  "diameter":[["T1",0],["T1",None],["T1",14],["T2",77],["NA",100]]}
        scans = [{"ref":"a","exam":exam,"phase":phase,"seriesKey":exam}
                 for exam,phase in (("x","T1"),("y","T3"),("z","NA"),("other","T2"))]
        scans.append({"ref":"b","exam":"x","phase":"T1","seriesKey":"missing"})
        with closing(sqlite3.connect(":memory:")) as conn, patch("app.imaging.imaging_series",return_value=scans):
            conn.execute("CREATE TABLE oncology_patients (tenant_id,ref,payload)")
            conn.execute("INSERT INTO oncology_patients VALUES (?,?,?)",("t","a",zlib.compress(json.dumps({"events":events}).encode())))
            groups = study_groups(conn,"t")
            self.assertEqual([e["stage"] for e in groups if "stage" in e],[{"exams":2,"values":[0,14]}])
            self.assertEqual(len(groups),5)

    def test_visit_never_reads_legacy_files_for_projects_and_viewers(self):
        for role, space in (("VIEWER",None),("OPERATOR",{"duty":"OWNER"})):
            ctl = SimpleNamespace(actor=SimpleNamespace(role=role),space=space)
            self.assertEqual(visit_proof(ctl,{"batchId":"b","rawSyxh":"x"}),{})

    def test_incomplete_demo_source_cannot_supply_supplementary_diagnoses(self):
        ep = {"rawSyxh":"MIMIC_H_unknown","batchId":"b","localDiagCode":"ABC"}
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("CREATE TABLE raw_visits (tenant_id,batch_id,syxh,channel,id_card,admit_date,discharge_date)")
            conn.execute("INSERT INTO raw_visits VALUES ('t','b','MIMIC_H_unknown','MIMIC_IV','private','','')")
            ctl=SimpleNamespace(actor=SimpleNamespace(role="OPERATOR"),space=None,conn=conn,tid="t")
            with patch("app.lab_timing.originals", return_value=[("b","admissions",{},b"changed")]):
                self.assertEqual(visit_proof(ctl,ep),{"batchId":"b","localDiagCode":"ABC","stay":None})
