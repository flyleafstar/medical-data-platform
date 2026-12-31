"""QC-3 通过真实临时项目接口验算分母、明细、工单与旧留存。"""
from hashlib import sha256
import zlib
from unittest.mock import patch

from app.batch_evidence import encode
from app.governance import Actor, Controls
from test_incremental import VISIT, LAB
from test_intake_review import ADMIT, STAY, LABS, request
from test_project_spaces import A, OTHER, SCIENTIST, VIEW, FIELDS, ProjectCase

QC_SCOPE = {"fields":{"visits":["episodeId","primaryIcd10Code"],"labs":FIELDS}}
GROUPS = ("hits", "missed", "inapplicable", "insufficient")
FILES = {
    "admissions.csv": ADMIT + STAY,
    "diagnoses_icd.csv": "subject_id,hadm_id,seq_num,icd_code,icd_version\n101,201,1,0123,9\n",
    "labevents.csv": LABS.rstrip() + """,ref_range_lower,ref_range_upper
1,101,201,401,___,0,2160-03-04 04:00:00,mg/dL,1,2
2,101,201,401,,,2160-03-04 04:01:00,mg/dL,,
3,101,201,401,___,,2160-03-04 04:02:00,mg/dL,0,
4,101,201,402,12,12,2160-03-04 04:03:00,,7,3
""",
}


def upload_history(case):
    # Recreate pre-gate rows, including the original empty result and inverted bounds.
    with patch("app.intake_gate.lab_issue", return_value=None):
        return case.call("/ingestion/upload", request(FILES))


class Coverage(ProjectCase):
    def setUp(self):
        super().setUp()
        self.start(scope=QC_SCOPE)
        self.grant()

    def read(self, key="project-qa", actor=None, status=200, **filters):
        return self.call("/batches/evidence", dict(id=key, **filters), actor, status)

    def partition(self, report, **scope):
        rules = {r["code"]: r for r in report["rules"]}
        for code, rule in rules.items():
            self.assertEqual(sum(rule[g] for g in GROUPS), rule["inputs"], code)
            self.assertEqual(rule["checked"], rule["hits"] + rule["missed"])
            self.assertEqual(rule["events"], rule["eventsByGroup"]["hits"])
            for group in GROUPS:
                reasons = [r for r in rule["reasons"].values() if r["group"] == group]
                self.assertEqual(sum(r["count"] for r in reasons), rule[group], (code, group))
                self.assertTrue(all(r["action"] and r["label"] for r in reasons))
            if not rule["inputs"]:
                continue
            seen = set()
            for group in GROUPS:
                page = self.read(report["batch"], **scope, view="rows", rule=code, group=group, proof=report["proof"])
                keys = {r["id"] for r in page["rows"]}
                self.assertEqual(rule[group], page["total"], (code, group))
                self.assertEqual(rule["eventsByGroup"][group], len({r["ref"] for r in page["rows"]}))
                self.assertTrue(seen.isdisjoint(keys))
                seen.update(keys)
            self.assertEqual(len(seen), rule["inputs"])
        return rules

    def test_unit_context_matches_scan_and_submit(self):
        rows = LABS + """10,101,201,51237,1.3,1.3,2160-03-04 08:00:00,
11,101,201,51265,200,200,2160-03-04 08:00:00,K/uL
12,101,201,51265,201,201,2160-03-04 08:00:00,?
"""
        table = "itemid,label,fluid\n51237,INR(PT),Blood\n51265,Platelet Count,Blood\n"
        self.call("/ingestion/upload", request({"admissions.csv": ADMIT+STAY,
            "d_labitems.csv": table, "labevents.csv": rows}))
        item = next(i for i in self.call("/qc/scan")["items"] if i["code"]=="LAB-UCUM")
        self.assertEqual([item["coverage"][k] for k in GROUPS], [1, 1, 1, 0])
        trial = self.call("/qc/trial", dict(base="LAB-UCUM", local=""))
        self.assertEqual(trial["item"]["proof"], item["proof"])
        self.call("/qc/propose", dict(code="LAB-UCUM", proof=item["proof"], basis="核对单位与独立试跑范围"))

    def test_coverage_preview_advisor_and_history(self):
        batch = upload_history(self)["batchId"]
        report = self.read(batch)
        self.assertEqual(report["edition"], "QC-3")
        rules = self.partition(report)
        checks = self.call("/qc/preview")
        for row in (*checks["checks"], *checks["builtins"]):
            for key in (*GROUPS, "reasons", "inputs", "checked"):
                self.assertEqual(row[key], rules[row["ruleCode"]][key])
        for row in self.call("/qc/scan")["items"]:
            for key, val in row["coverage"].items():
                self.assertEqual(val, rules[row["code"]][key])
        self.assertEqual([rules["LAB-RANGE"][g] for g in GROUPS], [1, 1, 0, 2])
        self.assertEqual([rules["LAB-UNIT"][g] for g in GROUPS], [0, 1, 2, 1])
        self.assertEqual([rules["LAB-UCUM"][g] for g in GROUPS], [0, 1, 2, 1])
        self.assertEqual(report["totals"]["trial"], 5)
        snap = self.call("/batches/execute", dict(id=batch, proof=report["proof"]))["runId"]
        for reason in ("empty", "withheld"):
            one, = self.read(batch, runId=snap, view="rows", rule="LAB-VALUE", reason=reason)["rows"]
            self.assertEqual(one["reasons"]["LAB-VALUE"], reason)
            self.assertIsNone(one["current"])
        self.read(batch, view="rows", rule="LAB-VALUE", reason="withheld", group="missed", status=400)
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET range_low=0,range_high=1 WHERE tenant_id=?", (self.tid,))
        now = self.read(batch)
        self.assertEqual(next(r for r in now["rules"] if r["code"] == "LAB-RANGE")["checked"], 4)
        prior = self.read(batch, runId=snap)
        self.assertEqual(self.partition(prior, runId=snap), rules)
        self.assertEqual(prior["proof"], report["proof"])

    def test_lab_grant_does_not_expose_visits_or_their_codes(self):
        self.start("仅检验")
        self.grant()
        batch = upload_history(self)["batchId"]
        self.assertEqual(self.read(batch,view="rows",rule="STD-DIAG")["total"],0)
        self.assertEqual(self.read(batch,view="terms",domain="CONDITION")["total"],0)
        self.assertGreater(self.read(batch,view="rows",domain="LIS")["total"],0)
        self.assertEqual(self.read(batch)["totals"]["domains"]["HIS"],1)

    def test_icd9_source_is_verified_and_role_scoped(self):
        batch = upload_history(self)["batchId"]
        self.member(SCIENTIST, "RESEARCH")
        rule = dict(view="rows", rule="STD-DIAG", reason="icd9")
        row, = self.read(batch, **rule)["rows"]
        self.assertEqual(row["sourceIcd"], ["9", "0123"])
        self.assertEqual(self.read(batch, query="0123", **rule)["total"], 1)
        self.assertNotIn("sourceCode", row)
        for who in (SCIENTIST, VIEW):
            self.read(batch, actor=who, status=403, **rule)
            self.call("/qc/preview", actor=who, status=403)
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_visits SET id_card='different' WHERE tenant_id=?", (self.tid,))
        row, = self.read(batch, view="rows", rule="STD-DIAG")["rows"]
        self.assertNotIn("sourceIcd", row)
        self.assertEqual(row["reasons"]["STD-DIAG"], "noDiagnosisCode")

    def test_unit_specific_builtin_and_unsaved_scoped_trial(self):
        self.member(OTHER, "GOVERN")
        self.apply(VISIT, LAB, *[f"{i},LIS,UPSERT,L{i},V1,P1,2026-04-04,,JY_HBA1C,合成,{value},{unit}"
                                 for i, (value,unit) in enumerate([(30,"%"),(25,"%"),(2.5,"%"),(30,"mmol/mol"),(30,"-")], 3)])
        code = "DQD-PLAUS-029"
        current, = self.call("/qc/builtin", {"code":code})["items"]
        self.assertEqual([current["coverage"][k] for k in GROUPS], [1, 2, 2, 1])
        issues = [i for i in self.call("/qc/catalog")["qcIssues"] if i["ruleCode"] == code]
        self.assertEqual(len(issues), 1)
        self.assertIn("30.0 %", issues[0]["rawConflictSnapshot"])
        trial = self.call("/qc/trial", dict(base="LAB-UNIT", local="JY_HBA1C"))
        scope = dict(trialCode=trial["item"]["code"], qualityTrialId=trial["trialId"])
        self.read(**scope, actor=OTHER, status=409)
        self.read(**scope, actor=A, status=403)
        result = self.read(**scope)
        rules = self.partition(result, **scope)
        self.assertEqual([rules[code][k] for k in GROUPS], [1, 2, 2, 1])
        self.assertEqual(result["totals"]["formal"], 1)
        self.assertEqual(result["totals"]["allHits"], result["totals"]["trial"])
        for key, val in trial["item"]["coverage"].items():
            self.assertEqual(rules[scope["trialCode"]][key], val)
        self.assertNotIn(scope["trialCode"], [r["code"] for r in self.read()["rules"]])

    def test_local_trial_with_no_comparable_inputs_still_shows_evidence(self):
        self.apply(VISIT, LAB)
        trial = self.call("/qc/trial", dict(base="LAB-RANGE", local="S1"))
        item = trial["item"]
        self.assertEqual([item["coverage"][k] for k in GROUPS], [0, 0, 0, 1])
        scope = dict(trialCode=item["code"], qualityTrialId=trial["trialId"])
        self.assertEqual(self.read(**scope, rule=item["code"], view="rows", group="insufficient")["total"], 1)
        self.call("/qc/propose", dict(code=item["code"], trialId=trial["trialId"], proof=item["proof"], basis="后续检查已关联原码"))

    def test_baseline_rejects_swapped_denominators_at_equal_counts(self):
        upload_history(self)
        prior = self.call("/qc/effects", {})
        key = self.call("/qc/baseline", {"proof":prior["proof"]})["id"]
        with self.svc.db.session() as db:
            db.execute("""UPDATE raw_labs SET range_high=CASE WHEN range_high IS NULL THEN 2 ELSE NULL END,
                          range_low=1 WHERE tenant_id=?""", (self.tid,))
        after = self.call("/qc/effects", {"baselineId": key})
        row = next(r for r in after["rows"] if r["code"] == "LAB-RANGE")
        self.assertEqual(row["before"]["records"], row["after"]["records"])
        self.assertIsNone(row["reduction"])

    def test_qc1_receipts_keep_original_skips_and_mandatory_total(self):
        self.apply(VISIT, LAB)
        batch = next(a["id"] for a in self.board()["assets"] if a["step"] == "ingest")
        old = self.read(batch)
        old.update(edition="QC-1", cases={}, terms={}, rows=[
            dict(id="1", batch=batch, domain="HIS", ref="old", checked=["IDENTITY-SPLIT"], hits=["IDENTITY-SPLIT"])])
        old["rules"] = {r["code"]: dict(code=r["code"], kind=r["kind"], domain="HIS", inputs=1,
                        checked=int(r["kind"]=="强制"), hits=int(r["kind"]=="强制"))
                        for r in old["rules"] if r["code"] in ("IDENTITY-SPLIT", "WS445-TIME-001")}
        old["totals"] = dict(formal=1, trial=0, rows=1)
        raw = encode(old)
        digest = sha256(raw).hexdigest()
        user = Actor(*self.owner, "合成测试")
        with self.svc.db.request_transaction(user) as conn:
            ctl = Controls(self.svc.db, conn, self.tid, user)
            num = ctl.audit("GOVERNANCE_RUN", batch, dict(digest=digest, totals=old["totals"]))["auditId"]
            conn.execute("INSERT INTO governance_runs (tenant_id,batch_id,audit_id,report) VALUES (?,?,?,?)",
                         (self.tid, batch, num, zlib.compress(raw)))
        data = self.read(batch, runId=num)
        self.assertEqual((data["edition"], data["proof"], data["totals"]), ("QC-1", digest, old["totals"]))
        self.assertEqual(self.read(batch, runId=num, view="rows", group="formal")["total"], 1)
        lookup = dict(runId=num, view="rows", rule="WS445-TIME-001")
        self.assertEqual(self.read(batch, **lookup, group="skipped")["total"], 1)
        self.read(batch, **lookup, group="insufficient", status=400)
        self.assertEqual(self.read(batch)["edition"], "QC-3")
