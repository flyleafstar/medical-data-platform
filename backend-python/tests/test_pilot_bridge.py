"""Cross-store provenance, all-or-nothing lab linking and missing-field handling."""
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import ResearchDatabase
from app.fusion_service import compute_tenant_multimodal_state, resolve_qc_issue_in_db, save_manual_fusion_link
from app.pilot_bridge import check_sources, import_pilot_records
from app.seed import DEFAULT_TENANT_ID, ensure_default_workspaces_and_seed


class PublishedBatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = Path(tmp.name)
        self.db = ResearchDatabase(p / 'research.sqlite3', p / 'uploads')
        ensure_default_workspaces_and_seed(self.db)
        self.tid = "DOC_LUNG_COHORT"
        self.visits = [
            dict(visitDate="2026-01-01", department="科室", patientKey="PATIENT_" + i * 32, visitKey="VISIT_" + i * 32)
            for i in ("a", "b")
        ]
        self.batch = dict(batchId=str(uuid4()), version=2, domain="VISIT", records=self.visits)

    def send(self, batch):
        return import_pilot_records(self.db, self.tid, batch, "操作员")

    def state(self):
        with self.db.session() as conn:
            return compute_tenant_multimodal_state(conn, self.tid)

    def test_no_sample_mixing_or_fabricated_demographics(self):
        with self.assertRaises(ValueError):
            import_pilot_records(self.db, DEFAULT_TENANT_ID, self.batch, "操作员")
        self.assertFalse(self.send(self.batch)["duplicate"])
        self.assertTrue(self.send(self.batch)["duplicate"])
        state = self.state()
        self.assertEqual(len(state["episodes"]), 2)
        self.assertIsNone(state["empiRecords"][0]["birthYearMasked"])
        for ep in state["episodes"]:
            self.assertEqual(ep["patientGender"], "未提供")
            self.assertEqual(ep["patientAgeBand"], "未提供")
            self.assertEqual(ep["primaryIcd10Code"], "")

    def test_labs_are_atomic_and_cannot_be_reassigned_to_another_patient(self):
        self.send(self.batch)
        lab = dict(self.visits[0], testDate="2026-01-02", value=2.0, testName="检验甲", unit="u")
        bad = dict(lab, visitKey=self.visits[1]["visitKey"])
        batch = dict(batchId=str(uuid4()), version=1, domain="LAB", records=[lab, bad])
        with self.assertRaisesRegex(ValueError, "未匹配"):
            self.send(batch)
        self.assertEqual(sum(e["lisMetricCount"] for e in self.state()["episodes"]), 0)
        self.send(dict(batch, records=[lab]))
        first, other = sorted(self.state()["episodes"], key=lambda e:e["rawSyxh"])
        self.assertEqual(first["lisDetails"][0]["valueAsNumber"], 2.0)
        with self.assertRaisesRegex(ValueError, "患者标识"):
            save_manual_fusion_link(self.db, self.tid, other["episodeId"], "LIS",
                                    first["lisDetails"][0]["measurementId"])

    def test_withdrawal_or_new_source_version_blocks_only_affected_workspace(self):
        self.send(self.batch)
        source = self.batch["batchId"]
        self.assertTrue(check_sources(self.db, self.tid, "other:1," + source + ":2"))
        self.assertFalse(check_sources(self.db, self.tid, source + ":3"))
        self.assertFalse(check_sources(self.db, self.tid, ""))
        self.assertTrue(check_sources(self.db, "MULTICENTER_SAAS_01", ""))

    def test_non_sample_diagnosis_is_not_overwritten_and_quarantine_excludes_episode(self):
        self.send(self.batch)
        with self.db.session() as conn:
            conn.execute("UPDATE raw_visits SET sex_name='男', local_diag_name='妊娠' WHERE tenant_id=? AND syxh=?",
                         (self.tid, self.visits[0]["visitKey"]))
        issue = self.state()["qcIssues"][0]
        with self.assertRaises(ValueError):
            resolve_qc_issue_in_db(self.db, self.tid, issue["issueId"], "AUTO_CLEANED")
        resolve_qc_issue_in_db(self.db, self.tid, issue["issueId"], "QUARANTINED")
        episode = next(e for e in self.state()["episodes"] if e["episodeId"] == issue["episodeId"])
        self.assertEqual(episode["localDiagName"], "妊娠")
        self.assertEqual(episode["crossModalQcStatus"], "CONFLICT_BLOCKED")
