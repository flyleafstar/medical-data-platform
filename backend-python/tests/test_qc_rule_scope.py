"""项目原码规则只在授权来源中展示。每例随机空库，通过临时回环接口核对。"""
import datetime as dt
from hashlib import sha256
import secrets
import unittest
from urllib.parse import quote

from app.extraction import SCHEMA
import test_qc_projection as data
from test_research_governance import A, OP, VIEW


def rule(local):
    return "STD-LAB@"+local


class RuleScope(unittest.TestCase):
    def setUp(self):
        self.p = p = data.Projection()
        p.setUp()
        self.addCleanup(p.doCleanups)
        p.begin()
        self.call = p.call

    def enable(self, *codes):
        for local in codes:
            trial = self.call("/qc/trial",dict(base="STD-LAB",local=local))
            proposal = self.call("/qc/propose",dict(code=rule(local),proof=trial["proof"],
                                 trialId=trial["trialId"],basis="独立合成数据核对"))
            self.call("/qc/review",dict(id=proposal["id"],decision="APPROVED",reason="独立复审来源"),A)

    def read(self, batch, status=200, **kw):
        return self.call("/batches/evidence",dict(id=batch,**kw),status=status)

    def save(self, batch):
        spec = dict(id=batch, proof=self.read(batch)["proof"])
        rid = self.call("/batches/execute",spec)["runId"]
        return dict(runId=rid,proof=spec["proof"])

    def test_admission_child_department_grants_and_blocked_decisions(self):
        p = self.p
        active,wrong_dept,parent,child = [data.key() for _ in range(4)]
        p.visit("OUT",0,[(0,wrong_dept,data.key())])
        p.visit("IN",-1,[(0,parent,data.key())])
        p.visit("IN",0,[(0,active,data.key()),(2,child,data.key())])
        batch = p.ingest()
        self.enable(active,wrong_dept,parent,child)
        issues = {i["ruleCode"]:i for i in self.call("/qc/catalog")["qcIssues"]}
        held = issues[rule(child)]["issueId"]
        path = "/qc/issues/"+quote(held,safe="")+"/resolve"
        self.call(path, dict(status="QUARANTINED"))
        proof = self.call("/qc/effects",{})["proof"]
        baseline = self.call("/qc/baseline",dict(proof=proof))["id"]
        saved = self.save(batch)
        p.change(fields={"labs":SCHEMA["labs"]},department="IN",start=str(p.day),end=str(p.day+dt.timedelta(days=1)))
        for user in (OP,A):
            for endpoint,body in (("/qc/catalog",None),("/qc/rules",None),("/bootstrap",None),
                                  ("/bootstrap?compact=1",None),("/qc/scan",None),("/qc/preview",None),
                                  ("/qc/effects",dict(baselineId=baseline)),("/batches/evidence",dict(id=batch)),
                                  ("/batches/evidence",dict(id=batch,**saved))):
                value = self.call(endpoint,body,user)
                self.assertIn(rule(active),str(value),endpoint)
                for hidden in (wrong_dept,parent,child):
                    self.assertNotIn(hidden,str(value),endpoint)
        self.assertEqual(self.call("/qc/effects",{})["proof"],proof)
        self.assertEqual(self.call("/qc/effects",{})["totals"]["blocked"],1)
        self.call(path,dict(status="OPEN"),status=404)
        self.call("/qc/review",dict(issueId=held,version=self.call("/release")["version"],
                  decision="APPROVED",reason="当前范围不可复核"),A,404)
        self.read(batch,400,view="rows",rule=rule(child),**saved)
        self.assertEqual(self.read(batch,view="rows",rule=rule(active),**saved)["total"],1)
        p.change(fields={"labs":SCHEMA["labs"]})
        self.assertIn(held,str(self.call("/qc/catalog")["qcIssues"]))
        self.assertEqual(self.read(batch,**saved)["proof"],saved["proof"])

    def test_same_visit_two_sources_and_inline_references(self):
        p = self.p
        first, second = data.key(), data.key()
        p.visit("IN",0,[(0,first,data.key()),(1,second,data.key())])
        delayed = p.feed.pop()
        left = p.ingest()
        p.feed.append(delayed)
        right = p.ingest()
        self.enable(first,second)
        for batch,visible,hidden in ((left,first,second),(right,second,first)):
            old = self.save(batch)
            for spec in ({},old):
                for view in ("summary","rows","terms"):
                    response = self.read(batch,view=view,**spec)
                    self.assertIn(visible,str(response))
                    self.assertNotIn(hidden,str(response))
                self.read(batch,400,view="rows",rule=rule(hidden),**spec)
            diff = self.read(batch,view="rows",rule=rule(visible),compareId=old["runId"],proof=old["proof"])
            self.assertEqual(diff["rows"][0]["priorGroup"],"hits")
            scoped = self.read("project-qa",view="rows",source=batch)
            self.assertIn(rule(visible),str(scoped))
            self.assertNotIn(hidden,str(scoped))
            self.read("project-qa",400,view="rows",rule=rule(hidden),source=batch)
            self.assertIn(rule(hidden),str(self.read("project-qa")))
        self.assertTrue(p.svc.verify_audit_chain(p.tid)["valid"])

    def test_local_field_removed_cannot_be_recovered_from_rows_or_origin(self):
        p = self.p
        code = "QCX"+str(1000+secrets.randbelow(9000))
        p.visit("IN",0,[(0,code,data.key())])
        batch = p.ingest()
        self.enable(code)
        saved = self.save(batch)
        live = self.read(batch)
        row, = self.read(batch,view="rows",domain="LIS")["rows"]
        origin = dict(view="origin",row=row["id"],proof=live["proof"])
        self.assertIn("检验原码",str(self.read(batch,**origin)))
        p.change(fields={"labs":["valueAsConcept","episodeId"]})
        self.assertNotIn("检验原码",str(self.read(batch,**origin)))
        for opts in (saved,dict(proof=live["proof"])):
            for view in ("rows","terms","summary"):
                self.assertNotIn(code,str(self.read(batch,view=view,**opts)))
            self.assertEqual(self.read(batch,view="rows",query=code,**opts)["total"],0)
            self.assertEqual(self.read(batch,view="terms",query=code,**opts)["total"],0)
            self.read(batch,400,view="rows",rule=rule(code),**opts)
        self.assertFalse(self.call("/qc/catalog")["qcIssues"])
        self.call("/qc/scan",actor=VIEW,status=403)
        p.change(fields={"labs":SCHEMA["labs"]})
        self.assertEqual(self.read(batch),live)

    def test_snapshot_evidence_follows_current_grants_and_selected_members(self):
        p = self.p
        first, second = data.key(), data.key()
        p.visit("IN",0,[(0,first,data.key())])
        p.visit("IN",0,[(0,second,data.key())])
        p.ingest()
        self.enable(first,second)
        p.govern()
        cohort = p.act("cohort",name=data.key(),criteria=dict(domain="labs",code=first))["id"]
        ds = p.freeze(cohort)
        def evidence():
            return self.call("/snapshots/evidence",dict(datasetId=ds))
        def stored():
            with p.svc.db.session() as conn:
                raw, = conn.execute("SELECT manifest FROM dataset_snapshots WHERE tenant_id=? AND dataset_id=?",
                                    (p.tid,ds)).fetchone()
                return sha256(raw).hexdigest()
        old = stored()
        initial = evidence()
        self.assertIn(rule(first),initial["rules"])
        self.assertNotIn(rule(second),initial["rules"])
        p.change(fields={"labs":["valueAsConcept"]})
        self.assertFalse(any("@" in c for c in evidence()["rules"]))
        p.change(fields={"labs":SCHEMA["labs"]})
        self.assertEqual(evidence(),initial)
        self.assertEqual(stored(),old)

    def test_unit_basis_does_not_restore_the_code_of_a_restricted_row(self):
        p = self.p
        pid, visit = data.key(), data.key()
        files = {"his":f"syxh,id_card,admit_date,dept_name\n{visit},{pid},{p.day},IN",
                 "labs":("syxh,pat_id_card,exam_date,local_code,local_name,val,unit\n"
                         f"{visit},{pid},{p.day},JY_FPG,空腹血糖,0,")}
        self.call("/ingestion/upload",dict(files=[dict(name=k+".csv",encoding="utf-8",content=v)
                                                 for k,v in files.items()]))
        self.enable("JY_FPG")
        batch = self.call("/qc/catalog")["importBatches"][0]["batchId"]
        saved = self.save(batch)
        before = self.read(batch,view="terms",**saved)
        self.assertIn("JY_FPG",before["rows"][0]["unitAssessment"]["basis"])
        p.change(fields={"labs":["valueAsConcept"]})
        for spec in (saved,{}):
            for view in ("rows","terms"):
                self.assertNotIn("JY_FPG", str(self.read(batch,view=view,**spec)))
        p.change(fields={"labs":SCHEMA["labs"]})
        self.assertEqual(self.read(batch,view="terms",**saved),before)

    def test_unit_label_is_not_a_reference_to_a_matching_short_code(self):
        from app.batch_evidence import without_local
        basis = "与本地 UCUM 表中的 10*9/L 写法一致"
        term = dict(domain="MEASUREMENT_LIS",code="1",name="白细胞计数",unitAssessment=dict(basis=basis))
        shown = without_local(term)
        self.assertEqual(shown["unitAssessment"]["basis"],basis)
        self.assertEqual(shown["code"],"")
        self.assertEqual(term["code"],"1")
