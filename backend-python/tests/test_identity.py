"""患者归属、复核角色和旧版数据集的交叉检查。"""
import unittest

import test_research_governance as gov
from test_research_governance import ADMIN, A, B, OP, VIEW, EMPTY


class IdentityTests(unittest.TestCase):
    setUp = gov.ResearchApiTests.setUp
    api = gov.ResearchApiTests.api

    def setup_visits(self):
        self.api(OP, "/ingestion/upload", {"files": [{"name": "visits.csv", "encoding": "utf-8",
            "content": "syxh,admit_date,id_card,pat_name\nV1,2025-01-02,T1,合成甲\nV2,2025-01-20,T1,合成甲\nV3,2025-01-21,T2,合成乙"}]}, tid=EMPTY)
        return self.state()

    def state(self):
        rows = self.api(OP, "/bootstrap", tid=EMPTY)["episodes"]
        return {r["rawSyxh"]: (r["episodeId"], r["personId"], r["anchorEventDate"]) for r in rows}

    def post(self, action, data, actor=OP, status=200):
        return self.api(actor, "/identity/" + action, data, status=status, tid=EMPTY)

    def submit(self, proposal, actor=OP):
        preview = self.post("preview", proposal, actor)
        body = {**proposal, "token": preview["token"], "reason": "合成样本归属核对"}
        result = self.post("submit", body, actor)
        return {"id": result["id"], "decision": "APPROVED", "comment": "经病案人员核对", "acknowledged": True}

    def test_merge_undo_split_stale_and_independent_review(self):
        before = self.setup_visits()
        source, target = before["V1"][1], before["V3"][1]
        ds = self.api(OP, "/datasets", {"name": "以前的队列"}, tid=EMPTY)
        proposal = {"action": "MERGE", "source": source, "target": target}
        self.post("preview", proposal, VIEW, 403)
        self.post("preview", {**proposal, "target": source}, status=400)
        self.post("submit", {**proposal, "token": "forged", "reason": "模拟变更"}, status=409)
        review = self.submit(proposal, ADMIN)
        self.assertEqual(before, self.state())
        self.post("review", review, ADMIN, 403)
        self.post("preview", proposal, status=409)
        self.post("review", review, A)
        self.post("review", review, B, 409)
        merged = self.state()
        self.assertEqual({r[1] for r in merged.values()}, {target})
        self.assertEqual(merged["V3"], before["V3"])
        self.api(OP, "/records", {"datasetId": ds["datasetId"]}, tid=EMPTY, status=409)
        self.assertFalse(self.api(A, "/release", tid=EMPTY)["canPublish"])
        undo = self.submit({"action": "UNDO", "changeId": review["id"]})
        self.post("review", undo, A)
        self.assertEqual(self.state(), before)
        self.post("preview", {"action": "UNDO", "changeId": review["id"]}, status=409)
        split = {"action": "SPLIT", "source": source, "episodeIds": [before["V1"][0]]}
        self.post("preview", {**split, "episodeIds": [before["V3"][0]]}, status=400)
        review = self.submit(split)
        self.api(OP, "/datasets", {"name": "同时修改"}, tid=EMPTY)
        self.post("review", review, A, 409)
        self.post("review", {**review, "decision": "REJECTED"}, B)
        self.assertEqual(before, self.state())
        review = self.submit(split)
        self.post("review", review, B)
        after = self.state()
        self.assertEqual(len(set(r[1] for r in after.values())), 3)
        self.assertEqual(before["V2"], after["V2"])
        self.post("review", self.submit({"action": "UNDO", "changeId": review["id"]}), B)
        self.assertEqual(before, self.state())
        self.api(VIEW, "/identity", tid=EMPTY, status=403)
        history = self.api(A, "/identity", tid=EMPTY)
        self.assertEqual(len(history), 5)
        self.assertNotIn("合成甲", str(history))
        self.assertNotIn("id_card", str(history))
        with self.svc.db.session() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM raw_visits WHERE tenant_id=? AND id_card='T1'", (EMPTY,)).fetchone()[0], 2)

    def test_split_disables_patient_only_automatic_link(self):
        original = self.setup_visits()
        with self.svc.db.session() as conn:
            conn.execute("""INSERT INTO raw_labs(lab_id,tenant_id,pat_id_card,exam_date,local_name,created_at)
                            VALUES('ambiguous',?,'T1','2025-01-02','合成记录','2025-01-02')""", (EMPTY,))
        link = {"episodeId": original["V1"][0], "recordId": "ambiguous", "modality": "LIS", "action": "LINK"}
        result = self.api(OP, "/fusion/links", dict(link,basis="来源系统已确认归属"), tid=EMPTY)
        self.assertEqual(result["status"], "PENDING")
        self.assertEqual(sum(e["lisMetricCount"] for e in self.api(OP,"/bootstrap",tid=EMPTY)["episodes"]),0)
        pending, = self.api(A,"/fusion/links",tid=EMPTY)["pending"]
        self.api(A,"/fusion/links",dict(action="APPROVE",id=pending["id"],proof=pending["proof"]),tid=EMPTY)
        first = self.api(OP, "/bootstrap", tid=EMPTY)
        self.assertEqual(sum(e["lisMetricCount"] for e in first["episodes"]), 1)
        approval = self.submit({"action": "SPLIT", "source": original["V1"][1], "episodeIds": [original["V2"][0]]})
        self.post("review", approval, A)
        next_state = self.api(OP, "/bootstrap", tid=EMPTY)
        self.assertEqual(sum(e["lisMetricCount"] for e in next_state["episodes"]), 0)
        self.assertEqual(next_state["orphanRecords"][0]["candidateEpisodeIds"], [])
        self.api(OP, "/fusion/links", dict(link,basis="来源系统已确认归属"), tid=EMPTY, status=400)

    def test_nested_undo_and_new_visits(self):
        before = self.setup_visits()
        source, target = before["V1"][1], before["V3"][1]
        merge = self.submit({"action": "MERGE", "source": source, "target": target})
        self.post("review", merge, A)
        split = self.submit({"action": "SPLIT", "source": target, "episodeIds": [before["V1"][0]]})
        self.post("review", split, A)
        undo = {"action": "UNDO", "changeId": merge["id"]}
        self.post("preview", undo, status=409)
        self.post("review", self.submit({"action": "UNDO", "changeId": split["id"]}), A)
        self.post("review", self.submit(undo), A)
        self.assertEqual(before, self.state())
        self.post("review", self.submit({"action": "MERGE", "source": source, "target": target}), A)
        self.add_visit("V4")
        self.assertEqual(self.state()["V4"][1], target)
        self.post("review", self.submit({"action": "SPLIT", "source": target, "episodeIds": [before["V1"][0]]}), A)
        self.add_visit("V5")
        state = self.api(OP, "/bootstrap", tid=EMPTY)
        patient = next(e for e in state["episodes"] if e["rawSyxh"] == "V5")
        self.assertTrue(patient["identityPending"])
        self.assertNotEqual(patient["crossModalQcStatus"], "PASS")
        self.assertIn("IDENTITY-SPLIT", [q["ruleCode"] for q in state["qcIssues"]])
        self.post("review", self.submit({"action": "MERGE", "source": patient["personId"], "target": target}), A)
        state = self.api(OP, "/bootstrap", tid=EMPTY)
        self.assertNotIn("IDENTITY-SPLIT", [q["ruleCode"] for q in state["qcIssues"]])
        self.assertEqual(self.state()["V5"][1], target)

    def add_visit(self, key):
        self.api(OP, "/ingestion/upload", {"files": [{"name": "visits.csv", "encoding": "utf-8",
            "content": f"syxh,admit_date,id_card,pat_name\n{key},2025-02-02,T1,合成甲"}]}, tid=EMPTY)

    def test_candidates_are_not_auto_merges_and_confirmations_are_revocable(self):
        before = self.setup_visits()
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_visits SET pat_name='合成同名',birth_date='1980-01-01' WHERE tenant_id=?", (EMPTY,))
        self.assertEqual(self.state(), before)
        def candidates():
            return self.api(OP, "/identity/alerts", tid=EMPTY)
        case, = candidates()
        self.assertEqual(len(case["people"]), 2)
        self.assertNotIn("合成同名", str(case))
        self.assertNotIn("1980", str(case))
        version = self.api(OP, "/release", tid=EMPTY)["version"]
        decision = self.submit({"action": "KEEP", "case": case["key"]})
        self.post("review", decision, A)
        self.assertEqual(candidates(), [])
        self.assertEqual(self.api(OP, "/release", tid=EMPTY)["version"], version)
        self.assertEqual(self.state(), before)
        self.post("review", self.submit({"action": "UNDO", "changeId": decision["id"]}), B)
        self.assertEqual(candidates(), [case])
