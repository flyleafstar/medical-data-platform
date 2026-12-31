"""Exercise the governance console through the production routes and request transactions."""
import zlib

from test_incremental import VISIT, LAB
from test_project_spaces import ProjectCase, A, VIEW, SCIENTIST
from test_quality_coverage import QC_SCOPE


class BatchEvidence(ProjectCase):
    def batch(self):
        self.start(scope=QC_SCOPE)
        self.grant()
        self.apply(VISIT, LAB.replace("S1", "JY_FPG"),
                   LAB.replace("2,LIS", "3,LIS").replace("L1,", "L2,").replace("S1", "S2"))
        return next(a["id"] for a in self.board()["assets"] if a["step"] == "ingest")

    def read(self, key, *, actor=None, status=200, **kw):
        return self.call("/batches/evidence", dict(id=key, **kw), actor, status)

    def save(self, key, proof, actor=None, status=200):
        return self.call("/batches/execute", dict(id=key, proof=proof), actor, status)

    def test_advisor_covers_project_and_missed_excludes_skipped(self):
        self.batch()
        key = "project-qa"
        view = self.read(key)
        self.assertEqual(view["step"], "project")
        self.read(key, actor=VIEW, status=403)
        self.save(key, view["proof"], status=404)
        test = dict(rule="LOINC-UNIT-008", view="rows")
        self.assertEqual(self.read(key, group="checked", **test)["total"], 1)
        self.assertEqual(self.read(key, group="missed", **test)["total"], 0)
        self.assertEqual(self.read(key, group="skipped", **test)["total"], 1)
        self.read(key, view="rows", group="missed", status=400)

    def test_coverage_and_drill_down(self):
        key = self.batch()
        report = self.read(key)
        self.assertFalse(report["history"])
        self.assertEqual(report["totals"]["domains"], {"HIS": 1, "LIS": 2})
        rules = {q["code"]:q for q in report["rules"]}
        self.assertEqual(rules["STD-LAB"]["kind"], "试跑")
        self.assertEqual(rules["STD-LAB"]["events"], 1)
        for code, rule in rules.items():
            for mode, count in (("hits", rule["hits"]), ("missed", rule["checked"] - rule["hits"]),
                                ("checked", rule["checked"]),
                                ("skipped", rule["inputs"]-rule["checked"])):
                reply = self.read(key, view="rows", rule=code, group=mode, size=1)
                self.assertEqual(count, reply["total"], (code, mode))
        terms = self.read(key, view="terms", domain="MEASUREMENT_LIS")
        self.assertEqual(terms["totalRows"], 2)
        self.assertEqual(terms["mappedRows"], 0)
        for term in terms["rows"]:
            page = self.read(key, view="rows", term=term["key"])
            self.assertEqual(term["count"], page["total"])
            self.assertEqual(page["rows"][0]["current"]["value"], 0)
        self.assertEqual(self.read(key, view="rows", query="JY_FPG")["total"], 1)
        self.assertEqual(self.read(key, view="rows", query="不存在")["total"], 0)

    def test_narrowing_scope_keeps_full_receipt_but_rechecks_rows_before_paging(self):
        import json
        from app.extraction import limits
        from test_intake_review import request
        from test_lab_conditions import HEAD, HIS, result
        scope = dict(fields={"visits":["episodeId","deptName"],"labs":["localCode","valueAsNumber"]})
        self.start(scope=scope)
        self.grant()
        his = HIS+"V2,P2,住院,2025-01-03,2025-01-04,外科\n"
        outside = result(2,"11:22:00",489621).replace("V1,P1","V2,P2").replace(",S1,",",PRIVATE,")
        held = result(3,"10:12:00",798654).replace("V1,P1","V2,P1")
        key = self.call("/ingestion/upload",request({"his.csv":his,"lis.csv":HEAD+result(1,"09:00:00",0)+outside+held}))["batchId"]
        report = self.read(key)
        saved = self.save(key, report["proof"])["runId"]
        old = self.read(key, view="rows",domain="LIS")["rows"]
        hidden, = [r for r in old if r["current"]["value"]==489621]
        self.assertEqual(len(old),2)
        for guard,count in (({"department":"内科"},1),({"start":"2070-02-01"},0)):
            with self.svc.db.session() as db:
                db.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(limits(dict(scope,**guard))),self.tid))
            for params in ({},{"runId":saved}):
                summary = self.read(key, **params)
                self.assertEqual(summary["totals"]["events"],2)
                rows = self.read(key,view="rows",domain="LIS",size=1,**params)
                self.assertEqual(rows["total"],count)
                self.assertNotIn(hidden["ref"],str(self.read(key,view="rows",**params)))
                self.assertEqual(self.read(key,view="rows",query=hidden["ref"],**params)["total"],0)
                self.assertEqual(self.read(key,view="rows",domain="HOLD",**params)["total"],0)
                self.assertNotIn("PRIVATE",str(self.read(key,view="terms",**params)))
                if count:
                    current = rows["rows"][0]["current"]
                    if params:
                        self.assertIsNone(current)
                    else:
                        self.assertEqual(current["value"],0)
                        self.assertNotIn("date",current)
                self.read(key,view="origin",row=hidden["id"],proof=summary["proof"],status=409,**params)
        with self.svc.db.session() as db:
            db.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(limits(dict(fields={"labs":["localCode"]}))),self.tid))
        for row in self.read(key,view="rows",domain="LIS")["rows"]:
            self.assertTrue({"value","date","alignment"}.isdisjoint(row["current"]))
        self.assertEqual(self.read(key,runId=saved)["proof"],report["proof"])

    def test_revoked_domain_cannot_open_live_or_retained_lab_details(self):
        import json
        from app.extraction import limits
        key = self.batch()
        proof = self.read(key)["proof"]
        run = self.save(key,proof)["runId"]
        row = self.read(key,view="rows",domain="LIS")["rows"][0]
        with self.svc.db.session() as db:
            scope = limits({"fields":{"visits":["episodeId"]}})
            db.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(scope),self.tid))
        for params in ({},{"runId":run}):
            self.assertEqual(self.read(key,domain="LIS",view="rows",**params)["total"],0)
            self.assertEqual(self.read(key,domain="MEASUREMENT_LIS",view="terms",**params)["total"],0)
            rule = next(r for r in self.read(key,**params)["rules"] if r["code"]=="STD-LAB")
            self.assertTrue(rule["restricted"])
            self.assertFalse(rule["inputs"] or rule["hits"] or rule["reasons"])
            self.assertEqual(self.read(key,domain="HIS",view="rows",**params)["total"],1)
        self.read(key,view="usage",row=row["id"],proof=self.read(key)["proof"],status=409)
        self.assertEqual(self.read(key,runId=run)["proof"],proof)

    def test_scope_excludes_other_batches_in_the_same_visit(self):
        key = self.batch()
        self.apply(LAB.replace("2,LIS", "4,LIS").replace("L1,", "L3,").replace("S1", "S3"))
        other = next(a["id"] for a in self.board()["assets"] if a["step"] == "ingest" and a["id"] != key)
        self.assertEqual(self.read(other)["totals"]["domains"], {"LIS": 1})
        self.assertEqual(self.read(other, view="rows", rule="STD-LAB")["total"], 1)
        self.assertEqual(self.read(key, view="rows", rule="STD-LAB")["total"], 2)
        self.assertEqual(self.read(key, view="terms", query="S3")["total"], 0)
        self.read(key, source=other, view="rows", status=400)
        self.read(other, rule="STD-LAB", view="rows", group="mapped", status=400)
        self.read(key, view="rows", size=101, status=400)

    def test_builtin_requires_independent_review_and_preserves_receipt(self):
        key = self.batch()
        code = "LOINC-UNIT-008"
        self.call("/qc/rules", dict(ruleCode=code, enabled=False), status=403)
        item, = self.call("/qc/builtin", dict(code=code))["items"]
        self.assertEqual(item["stats"], dict(records=1, hits=1, events=1, people=1))
        self.assertTrue(item["enabled"])
        before = self.read(key)
        first = self.save(key, before["proof"])["runId"]
        self.assertEqual(self.read(key)["proof"], before["proof"])
        change = self.call("/qc/propose", dict(code=code, proof=item["proof"], severity="WARNING", basis="复核原单位换算"))
        review = dict(id=change["id"], decision="APPROVED", reason="保留研究原单位")
        self.call("/qc/review", review, status=403)
        self.save(key, before["proof"], status=409)
        self.call("/qc/review", review, A)
        after = self.read(key, actor=A)
        self.assertEqual(next(r for r in after["rules"] if r["code"] == code)["kind"], "试跑")
        self.assertEqual(self.read(key, runId=first)["totals"]["formal"], 1)
        self.assertEqual(after["totals"]["formal"], 0)
        self.read(key, view="rows", proof=before["proof"], status=409)
        row, = self.read(key, runId=first, view="rows", rule=code)["rows"]
        self.assertIsNone(row["current"])
        self.assertIn(code, row["issues"])
        self.assertEqual(self.read(key, runId=first)["proof"], before["proof"])
        self.assertIsNone(self.read(key, view="rows", rule=code)["rows"][0].get("issues"))

    def test_multirow_issue_includes_all_rows(self):
        key = self.batch()
        trial = next(i for i in self.call("/qc/scan")["items"] if i["code"] == "STD-LAB")
        request = self.call("/qc/propose", {"code":"STD-LAB", "proof":trial["proof"], "basis":"缺少检验编码"})
        self.call("/qc/review", dict(id=request["id"], decision="APPROVED", reason="测试核对"), A)
        rows = self.read(key, view="rows", rule="STD-LAB")["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["id"] for row in rows}), 2)
        self.assertTrue(all(r["issues"]["STD-LAB"]["status"]=="OPEN" for r in rows))
        self.assertEqual(self.read(key)["totals"]["formal"], 2)

    def test_disable_restore_builtin_preserves_grade_and_active_state_until_review(self):
        key = self.batch()
        code = "WS445-TIME-001"
        for active in (True, False):
            item, = self.call("/qc/builtin", {"code": code})["items"]
            self.assertEqual((item["enabled"], item["severity"]), (active, "CRITICAL"))
            change = dict(code=code, proof=item["proof"], severity="CRITICAL", basis="保留原级别核对当前批次")
            self.call("/qc/propose", {**change, "severity": "WARNING"}, status=400)
            request = self.call("/qc/propose", change)
            self.call("/qc/propose", change, status=409)
            rule = next(r for r in self.read(key)["rules"] if r["code"] == code)
            self.assertEqual((rule["pending"], rule["kind"], rule["configured"]),
                             (True, "正式" if active else "试跑", True))
            self.assertEqual(rule["history"][0]["enabled"], not active)
            self.call("/qc/review", dict(id=request["id"], decision="APPROVED", reason="已复核影响"), A)
        current, = self.call("/qc/builtin", {"code": code})["items"]
        self.assertEqual((current["enabled"], current["severity"], current["pending"]), (True, "CRITICAL", None))
        self.assertEqual([r["enabled"] for r in current["history"]], [True, False])

    def test_mandatory_rules_cannot_be_proposed_or_drafted(self):
        key = self.batch()
        locked = {r["code"] for r in self.read(key)["rules"] if r["kind"] == "强制"}
        self.assertEqual(locked, {"IDENTITY-SPLIT", "EMR-OCR-REVIEW"})
        for code in locked:
            self.call("/qc/builtin", dict(code=code), status=400)
            self.call("/qc/trial", dict(base=code), status=400)
            self.call("/qc/propose", dict(code=code, basis="测试强制检查", proof="invalid"), status=400)

    def test_quarantined_rows_prevent_disabling_their_rule(self):
        key = self.batch()
        code = "LOINC-UNIT-008"
        issue = next(i for i in self.call("/qc/catalog")["qcIssues"] if i["ruleCode"] == code)
        self.call("/qc/issues/"+issue["issueId"]+"/resolve", {"status":"QUARANTINED"})
        item, = self.call("/qc/builtin", dict(code=code))["items"]
        self.assertEqual(item["quarantined"], 1)
        self.assertEqual(item["blockingEvents"], 1)
        def blocks(batch):
            return next(r["blockingEvents"] for r in self.read(batch)["rules"] if r["code"] == code)
        self.assertEqual(blocks(key), 1)
        self.call("/qc/propose", dict(code=code, proof=item["proof"], basis="隔离期间禁止停用"), status=409)
        self.apply(LAB.replace("2,LIS", "4,LIS").replace("L1,", "L3,").replace("S1", "S3"))
        other = next(a["id"] for a in self.board()["assets"] if a["step"] == "ingest" and a["id"] != key)
        self.assertEqual((blocks(other), blocks(key)), (0, 1))
        for path in ("/qc/catalog", "/bootstrap"):
            held, = [i for i in self.call(path)["qcIssues"] if i["ruleCode"] == code]
            self.assertEqual(held["batchId"], key)

    def test_history_bound_to_actor_scope_and_batch(self):
        key = self.batch()
        self.member(SCIENTIST, "RESEARCH")
        snap = self.read(key)
        self.save(key, snap["proof"], actor=A, status=403)
        num = self.save(key, snap["proof"])["runId"]
        self.read(key, actor=VIEW, status=403)
        self.read(key, actor=SCIENTIST, runId=num, status=403)
        gov = next(a["id"] for a in self.board()["assets"] if a["step"] == "govern")
        self.read(gov, runId=num, status=404)
        with self.svc.db.session() as db:
            raw, = db.execute("SELECT report FROM governance_runs WHERE audit_id=?", (num,)).fetchone()
            receipt = zlib.decompress(raw).decode()
            self.assertNotIn("rawSyxh", receipt)
            self.assertNotIn("valueAsNumber", receipt)
            self.assertNotIn("patientGender", receipt)
            db.execute("UPDATE governance_runs SET report=? WHERE audit_id=?", (zlib.compress(b"{}"),num))
        self.read(key, runId=num, status=409)
        self.start("乙")
        self.grant()
        self.read(key, runId=num, status=404)

    def test_workflow_records_execution_and_independent_approval(self):
        self.prepare(scope=QC_SCOPE)
        gid = self.board()["projects"][0]["governanceId"]
        history = self.read(gid)["history"]
        self.assertEqual([r["action"] for r in history], ["复核通过","完成治理，进入融合"])
        self.assertEqual(history[0]["digest"], history[1]["digest"])
        for run in history:
            self.assertEqual(self.read(gid, runId=run["id"], view="rows")["total"], 3)


    def test_missing_conditions_cannot_be_mapped_by_code_alone(self):
        key = self.batch()
        term = self.read(key, view="terms", domain="MEASUREMENT_LIS")["rows"][0]
        entry = dict(key=term["key"], revision=0, basis="仅凭项目编码", stdCode="2345-7",
                     stdName="合成检验", version="测试版")
        self.call("/standards/submit", {"entries":[entry]}, status=409)
        self.assertEqual(self.read(key, view="terms", group="pending")["total"], 0)

    def test_trial_approval_and_clear_keep_the_original_record(self):
        self.start()
        self.grant()
        second = LAB.replace("2,LIS", "3,LIS").replace("L1,", "L2,").replace("S1", "S2")
        key = self.apply_glucose(VISIT, LAB, second)["batchId"]
        terms = self.read(key, view="terms", domain="MEASUREMENT_LIS")
        term = terms["rows"][0]["key"]
        rule = dict(action="MAP", concept="", unit="", specimen="", editionId="")
        self.call("/standards/trial", dict(rule=rule, keys=[term]))
        trial, = self.read(key)["trials"]
        self.assertEqual((trial["matched"], trial["rows"]), (1, 1))
        match, = self.read(key, view="terms", trialId=trial["id"])["rows"]
        self.assertEqual((match["key"], match["trialRows"]), (term, 1))
        self.read(key, view="terms", trialId=trial["id"]+1, status=404)

        def submit(clear=False):
            item = next(t for t in self.call("/standards/catalog")["items"] if t["key"] == term)
            self.submit_glucose(item, clear)
            pending, = self.read(key, view="terms", group="pending")["rows"]
            self.assertEqual(pending["key"], term)
            self.call("/standards/review", dict(entries=[dict(key=term, revision=pending["history"][-1]["id"])],
                        decision="APPROVED", reason="复核合成资料"), A)

        submit()
        now = self.read(key)
        applied, = now["applied"]
        self.assertEqual((applied["terms"], applied["rows"]), (1, 1))
        self.assertEqual(self.read(key, view="terms", appliedBy=applied["name"])["keys"], [term])
        self.read(key, view="terms", appliedBy="无关词库", status=400)
        check = next(r for r in now["rules"] if r["code"] == "STD-LAB")
        self.assertEqual((check["beforeHits"], check["hits"], check["resolved"], check["introduced"]), (2, 1, 1, 0))
        row, = self.read(key, view="rows", rule="STD-LAB", group="resolved")["rows"]
        self.assertEqual(row["mapping"]["target"], "2345-7")
        self.assertEqual(self.read(key, view="rows", rule="STD-LAB", group="before")["total"], 2)
        self.read(key, view="rows", rule="LAB-UNIT", group="before", status=400)
        num = self.save(key, now["proof"])["runId"]
        submit(clear=True)
        self.assertEqual(self.read(key, view="rows", group="mapped")["total"], 0)
        old, = self.read(key, runId=num, view="rows", group="mapped")["rows"]
        self.assertEqual(old["id"], row["id"])
        self.assertEqual(old["mapping"]["target"], "2345-7")
        self.assertIsNone(old["current"])
