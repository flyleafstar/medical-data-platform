"""在隔离项目核对来源、重传、关联复核、单行采用及历史证据。"""
import test_intake_review as intake
from test_intake_review import ADMIT, HIT, LABS, STAY
from test_lab_conditions import HEAD, HIS, result
from test_project_spaces import A, PICK, SCIENTIST, VIEW, ProjectCase


class Reconciliation(ProjectCase):
    add = intake.Intake.add
    propose = intake.Intake.propose
    decision = intake.Intake.decision

    def setUp(self):
        super().setUp()
        self.start()
        self.grant()

    def read(self, batch, *, actor=None, status=200, **args):
        return self.call("/batches/evidence", dict(id=batch, **args), actor, status)

    def verify(self, batch, **allocations):
        m = self.read(batch)["balance"]["labs"][batch]
        self.assertEqual((m["input"], m["difference"]), (sum(allocations.values()), 0))
        for k,n in allocations.items():
            self.assertEqual(m[k], n)
            if k!="duplicates":
                self.assertEqual(self.read(batch, view="rows", group=k, source=batch)["total"], n)

    def test_replay_and_old_execution(self):
        a,b = result(1,"09:00:00",10),result(2,"12:00:00",20)
        self.add({"stay.csv":HIS,"first.csv":HEAD+a})
        batch = self.add({"labs.csv":HEAD+a+b+b})["batchId"]
        self.verify(batch,linked=1,duplicates=2)
        m = self.read(batch)
        terms = m["balance"]["terms"]["MEASUREMENT_LIS"]
        self.assertEqual((terms["terms"],terms["records"]),(1,1))
        rid = self.call("/batches/execute",dict(id=batch,proof=m["proof"]))["runId"]
        self.assertEqual(m["balance"],self.read(batch,runId=rid)["balance"])
        self.read(batch,actor=VIEW,status=403)
        self.member(SCIENTIST,"RESEARCH")
        self.read(batch,actor=SCIENTIST,status=403)
        self.start("乙")
        self.grant()
        self.read(batch,status=404)

    def test_overlap_reopens_without_double_counting(self):
        batch = self.add({"admissions.csv":ADMIT+STAY,"labevents.csv":LABS+HIT})["batchId"]
        self.verify(batch,open=1)
        ticket = self.propose(dict(batchId=batch,kind="UNIQUE"))
        self.verify(batch,review=1)
        self.decision(ticket)
        self.verify(batch,linked=1)
        self.add({"admissions.csv":ADMIT+STAY.replace("201,","203,")})
        self.verify(batch,open=1)
        issue = self.call("/intake/issues")["groups"][0]
        ticket = self.propose(dict(batchId=batch,kind=issue["kind"]),action="EXCLUDE")
        self.decision(ticket)
        self.verify(batch,excluded=1)

    def test_unpublished_names_filtered_even_on_history(self):
        batch = self.add({"a.csv":HIS,"b.csv":HEAD+result(1,"09:00:00",10)})["batchId"]
        self.govern()
        cohort = self.act("cohort",name="入组",criteria=dict(domain="labs"))["id"]
        version = self.freeze(cohort)
        run = self.call("/batches/execute",dict(id=batch,proof=self.read(batch)["proof"]))["runId"]
        self.member(SCIENTIST,"GOVERN")
        def versions(**args):
            return self.read(batch,actor=SCIENTIST,view="rows",domain="LIS",**args)["rows"][0]["case"]["datasets"]
        self.assertEqual(versions(),[])
        self.assertEqual(versions(runId=run),[])
        summary = self.read(batch,actor=SCIENTIST)
        row = self.read(batch,actor=SCIENTIST,view="rows",domain="LIS")["rows"][0]
        self.assertEqual(self.read(batch,actor=SCIENTIST,view="usage",row=row["id"],proof=summary["proof"])["versions"],[])
        self.publish(version)
        self.assertEqual([v["id"] for v in versions()],[version])

    def test_versions_by_actual_selected_record_not_same_visit(self):
        batch = self.add({"a.csv":HIS,"b.csv":HEAD+result(1,"09:00:00",10)+result(2,"12:00:00",20)})["batchId"]
        self.govern()
        cid = self.act("cohort",name="两次",criteria=dict(domain="labs",code="S1",unit="mg/dL",minimum=15))["id"]
        direct = self.freeze(cid,selection=dict(PICK, fields=["valueAsNumber","unitStd"]))
        labs = [dict(code="S1",unit="mg/dL",key="lab",metrics=["first"])]
        plan = dict(labs=labs,firstHours=24,beforeHours=24,afterHours=24,days=30)
        table = self.freeze(cid,tag="v2",selection=dict(domain="analysis",plan=plan))
        proof = self.read(batch)["proof"]
        rows = self.read(batch,view="rows",domain="LIS")["rows"]
        self.assertEqual(len(rows),2)
        for row in rows:
            value = row["current"]["value"]
            args = dict(view="usage",row=row["id"],proof=proof)
            uses = {d["id"]:d for d in self.read(batch,**args)["versions"]}
            self.assertEqual(uses[direct]["use"],"已采用" if value==20 else "关联未直接采用")
            self.assertEqual(uses[table]["variables"],["lab_first"] if value==10 else [])
            self.read(batch,actor=VIEW,status=403,**args)
            self.read(batch,status=409,**dict(args,proof="0"*64))
        with self.svc.db.session() as c:
            c.execute("UPDATE dataset_snapshots SET content=x'00' WHERE tenant_id=? AND dataset_id=?",(self.tid,direct))
        self.assertIn("快照无法核验",str(self.read(batch,**args)))
