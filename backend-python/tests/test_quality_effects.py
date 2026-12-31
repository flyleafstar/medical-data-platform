import json

import test_project_spaces as spaces
from test_incremental import VISIT, LAB
from test_research_governance import A, VIEW


class Effects(spaces.ProjectCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.grant()

    def effects(self, key=None, actor=None):
        return self.call("/qc/effects", {"baselineId":key} if key else {}, actor)

    def save(self, data):
        return self.call("/qc/baseline", {"proof":data["proof"]})["id"]

    def compare(self, data, code="STD-LAB"):
        return next(t for t in data["rows"] if t["code"]==code)

    def change(self,clear=False):
        t=next(r for r in self.call("/standards/catalog")["items"] if r["domain"]=="MEASUREMENT_LIS")
        self.submit_glucose(t, clear)
        pending=next(r for r in self.call("/standards/catalog")["items"] if r.get("pending"))
        self.call("/standards/review",dict(entries=[{"key":t["key"],"revision":pending["revision"]}],
                                          decision="APPROVED",reason="测试核对通过"),A)

    def test_baseline_uses_same_members_not_row_counts(self):
        self.apply(VISIT,LAB)
        self.assertNotIn("STD-DIAG", {r["code"] for r in self.effects()["rows"]})
        self.start("检验和就诊对照", scope={"fields":{"labs":spaces.FIELDS,"visits":["episodeId","primaryIcd10Code"]}})
        self.grant()
        self.apply(VISIT,LAB)
        before=self.effects()
        key=self.save(before)
        self.assertEqual(self.save(before),key)
        with self.svc.db.session() as conn:
            raw=conn.execute("SELECT diff_summary_json FROM audit_chain WHERE audit_id=?",(key,)).fetchone()[0]
            for word in ("合成检验","科室一","measurementId","episodeId","personId"):
                self.assertNotIn(word,raw)
            self.assertEqual(json.loads(raw)["stats"]["STD-LAB"]["hits"],1)
            conn.execute("UPDATE raw_labs SET lab_id='different' WHERE tenant_id=?",(self.tid,))
        report=self.effects(key,A)
        delta=self.compare(report)
        self.assertFalse(delta["comparable"])
        self.assertIsNone(delta["reduction"])
        self.assertEqual(delta["before"],delta["after"])
        self.assertTrue(self.compare(report,"STD-DIAG")["comparable"])
        self.call("/qc/baseline",{"proof":before["proof"]},status=409)

    def test_replay_has_no_side_effect_and_reports_regression_after_clear(self):
        self.apply_glucose(VISIT, LAB)
        initial=self.effects()
        key=self.save(initial)
        self.change()
        after=self.effects()
        self.assertEqual(self.compare(after)["reduction"],1)
        self.assertEqual(self.compare(self.effects(key,A))["reduction"],1)
        self.assertEqual(after["activity"]["rows"],0)
        mapped=self.save(after)
        self.change(True)
        self.assertEqual(self.compare(self.effects())["reduction"],0)
        self.assertEqual(self.compare(self.effects(mapped))["reduction"],-1)
        self.assertEqual(len(self.effects()["history"]),2)
        self.assertTrue(self.call("/audit/verify",actor=A)["valid"])

    def test_scoped_membership_changes_even_if_total_and_source_counts_match(self):
        second=LAB.replace("2,LIS","3,LIS").replace("L1,","L2,").replace("S1,","S2,")
        self.apply(VISIT,LAB,second)
        t=self.call("/qc/trial",dict(base="STD-LAB",local="S1"))
        request=dict(code="STD-LAB@S1",proof=t["item"]["proof"],trialId=t["trialId"],basis="核对同一原码")
        change=self.call("/qc/propose",request)
        self.call("/qc/review",dict(id=change["id"],decision="APPROVED",reason="通过复核"),A)
        key=self.save(self.effects())
        with self.svc.db.session() as conn:
            conn.execute("""UPDATE raw_labs SET local_code=CASE local_code WHEN 'S1' THEN 'S2' ELSE 'S1' END
                WHERE tenant_id=?""",(self.tid,))
        report=self.effects(key)
        scoped=self.compare(report,"STD-LAB@S1")
        self.assertEqual(scoped["before"],scoped["after"])
        self.assertIsNone(scoped["reduction"])
        self.assertTrue(self.compare(report)["comparable"])

    def test_different_intake_does_not_count_as_improvement(self):
        self.apply(VISIT,LAB)
        key=self.save(self.effects())
        self.apply(LAB.replace("2,LIS","3,LIS").replace("L1,","L2,"))
        row=self.compare(self.effects(key))
        self.assertEqual((row["before"]["records"],row["after"]["records"]),(1,2))
        self.assertIsNone(row["reduction"])

    def test_baselines_are_aggregate_only_private_per_project(self):
        self.call("/qc/baseline",dict(proof=self.effects()["proof"]),status=409)
        self.apply(VISIT, LAB)
        self.call("/qc/effects",{},VIEW,403)
        self.call("/qc/effects",dict(items=[]),status=400)
        self.call("/qc/baseline",dict(proof=self.effects()["proof"]),A,403)
        key=self.save(self.effects())
        self.start("项目二")
        self.grant()
        self.call("/qc/effects",dict(baselineId=key),status=404)
        self.assertFalse(self.effects()["history"])
