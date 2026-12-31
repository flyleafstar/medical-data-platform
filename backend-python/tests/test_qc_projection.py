"""质控审批以全项目为准，明细每次重新核对获批范围。"""
import datetime as dt
import json
import secrets
from unittest.mock import patch

from app.crypto_utils import compute_patient_empi
from app.extraction import SCHEMA, limits
from app.incremental import EXTENDED, FILE, _key
from test_project_spaces import ProjectCase
from test_research_governance import OP, A, VIEW

RULE = "STD-LAB"


def key():
    return "Q"+secrets.token_hex(7)


class Projection(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        self.day = dt.date.today()-dt.timedelta(days=200+secrets.randbelow(200))
        self.feed = [",".join(EXTENDED)]

    def begin(self, **scope):
        self.start(key(),scope=dict(fields={"labs":SCHEMA["labs"]}, **scope))
        self.grant()

    def visit(self, department, admission, labs):
        visit, pid, diag = key(), key(), key()
        offset = compute_patient_empi(_key(self.tid, FILE, "PERSON", pid), self.tid)[2]
        day = self.day-dt.timedelta(days=offset)
        stamp = dt.datetime.now(dt.timezone.utc).isoformat()
        admit = day+dt.timedelta(days=admission)
        self.feed.append(f"{len(self.feed)},HIS,UPSERT,{visit},{visit},{pid},{admit},{department},{diag},{key()},,,{stamp},,,,,,,")
        for delta, code, name in labs:
            date = day+dt.timedelta(days=delta)
            self.feed.append(f"{len(self.feed)},LIS,UPSERT,{key()},{visit},{pid},{date},,{code},{name},43,%,{stamp},,,,,,,")
        return diag

    def ingest(self):
        return self.apply_feed({"source":FILE,"csv":"\n".join(self.feed)})["batchId"]

    def change(self, **scope):
        # 在本次新库模拟授权收窄，临床数据、审批历史和版本均不改动。
        with self.svc.db.session() as db:
            db.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?", (json.dumps(limits(scope)), self.tid))

    def item(self, code=RULE, actor=OP):
        return next(r for r in self.call("/qc/scan",actor=actor)["items"] if r["code"]==code)

    def terms(self, row, actor=OP, status=200):
        return self.call("/qc/terms",dict(code=row["code"],proof=row["proof"]),actor,status)

    def test_window_and_department_before_ranking_and_counting(self):
        self.begin(department="IN",start=str(self.day),end=str(self.day+dt.timedelta(days=1)))
        hidden, shared, label = key(), key(), key()
        for _ in range(6):
            self.visit("OUT",0,[(0,hidden,key()) for _ in range(3)])
        outside = self.ingest()
        self.visit("IN",-1,[(0,hidden,key())])
        self.visit("IN",0,[(2,hidden,key()), (0,shared,label), (2,shared,label)])
        self.visit("OUT",0,[(1,shared,label)])
        names = {key() for _ in range(6)}
        self.visit("IN",1,[(1,k,k) for k in names])
        inside = self.ingest()
        for actor in (OP,A):
            row = self.item(actor=actor)
            self.assertEqual(row["stats"]["hits"],29)
            self.assertEqual(row["batches"],{inside:7})
            self.assertEqual([s["hits"] for s in row["samples"]],[6,1])
            terms = self.terms(row,actor)
            self.assertEqual(row["termCount"],7)
            self.assertEqual(terms[:5],row["top"])
            self.assertEqual({t["local"]:t["hits"] for t in terms},dict.fromkeys(names|{shared},1))
            for secret in (hidden,outside):
                self.assertNotIn(secret,str((row,terms)))
        self.call("/qc/trial",dict(base=RULE,local=hidden),status=400)
        self.call("/qc/draft",dict(instruction=f"原码 {hidden} 检验缺少 LOINC 编码"),status=400)
        trial = self.call("/qc/trial",dict(base=RULE,local=shared))
        self.assertEqual(trial["item"]["stats"]["hits"],3)
        self.assertEqual(trial["item"]["batches"],{inside:1})
        self.assertEqual(trial["item"]["samples"],row["samples"][1:])
        self.assertEqual(trial["item"]["top"][0]["hits"],1)

    def test_hidden_domains_fields_and_trial_replay_never_change_proof(self):
        self.begin()
        code, name = key(),key()
        self.visit("IN",0,[(0,code,name),(1,"JY_HBA1C",key())])
        self.ingest()
        trial = self.call("/qc/trial",dict(base=RULE))
        query = dict(code=RULE, trialId=trial["trialId"])
        full = self.item()
        self.assertEqual(full, trial["item"])
        self.assertEqual(len(full["samples"]),1)
        self.assertEqual(len(self.terms(full)),2)
        self.member(A,"REMOVE")
        self.call("/qc/scan",actor=A,status=403)
        self.terms(full,A,403)
        self.member(A,"REVIEW")
        self.change(fields={"visits":SCHEMA["visits"]})
        for actor in (A,OP):
            self.assertEqual(self.terms(full,actor),[])
            for row in (self.item(actor=actor),self.call("/qc/builtin",dict(code="DQD-PLAUS-029"),actor)["items"][0]):
                self.assertFalse(any(row[k] for k in ("top","termCount","samples","batches","blockingEvents")))
        self.assertEqual(self.item(),self.call("/qc/trial",query)["item"])
        self.change(fields={"labs":["localItemName"]})
        partial = self.call("/qc/trial",query)["item"]
        self.assertFalse(partial["samples"])
        self.assertIn(name,str(partial["top"]))
        self.assertNotIn(code,str(partial))
        self.assertTrue(all(not t["local"] and not t["unit"] for t in self.terms(partial)))
        self.change(fields={"labs":["episodeId","localCode"]})
        projected = self.item()
        self.assertEqual(projected["samples"],full["samples"])
        self.assertNotIn(name,str((projected,self.terms(full))))
        self.change(fields={"labs":["valueAsConcept"]})
        narrow = self.item()
        self.assertFalse(any(narrow[k] for k in ("top","termCount","samples","batches")))
        for k in ("stats","proof","coverage","overlap"):
            self.assertEqual(narrow[k],full[k])
        self.change(fields={"labs":SCHEMA["labs"]})
        self.assertEqual(self.item(),full)
        self.call("/qc/scan",actor=VIEW,status=403)

    def test_custom_history_and_origin_do_not_restore_an_out_of_scope_code(self):
        self.begin()
        source, target = key(), key()
        self.visit("OUT",0,[(0,source,key())])
        self.visit("IN",0,[(0,target,key())])
        self.ingest()

        def approve(local, **options):
            trial = self.call("/qc/trial", dict(base=RULE,local=local,**options))
            row = trial["item"]
            proposal = self.call("/qc/propose",dict(code=row["code"],proof=row["proof"],basis="核验原码范围",
                                                     trialId=trial["trialId"]))
            self.call("/qc/review",dict(id=proposal["id"],decision="APPROVED",reason="合成项目复核"),A)

        approve(source)
        origin, = self.call("/qc/scan")["reusable"]
        approve(target,origin=origin)
        original = self.call("/qc/scan")
        prior = self.item(RULE+"@"+source)
        self.change(fields={"labs":SCHEMA["labs"]},department="IN")
        limited = self.call("/qc/scan")
        self.assertFalse(limited["reusable"])
        self.assertNotIn(source,str(limited))
        self.assertTrue(self.item()["conflict"])
        self.assertEqual(self.item(RULE+"@"+target)["history"][0]["status"],"APPROVED")
        self.terms(prior,status=409)
        self.change(fields={"labs":SCHEMA["labs"]})
        self.assertEqual(self.call("/qc/scan"),original)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_proof_uses_full_pre_projection_identity_terms_and_samples(self):
        from app.batch_index import fingerprint
        from app.governance import Actor, Controls
        from app.quality_checks import EDITION
        from app.standards import term_key

        self.begin(department="IN")
        code, name = key(),key()
        self.visit("OUT",0,[(0,code,name)])
        batch = self.ingest()
        row = self.item()
        self.assertEqual(row["stats"]["hits"],1)
        self.assertFalse(row["top"] or row["samples"] or row["batches"])
        with self.svc.db.session() as db:
            ctl = Controls(self.svc.db,db,self.tid,Actor(*OP,"合成治理"))
            ep, = ctl.clinical_state()["episodes"]
            lab, = ep["lisDetails"]
        ref, record = ep["episodeId"],lab["measurementId"]
        group = ("MEASUREMENT_LIS",batch,code,name,"%")
        raw = dict(stats=row["stats"],coverage=row["coverage"],overlap=[],batches={batch:1},
                   samples=[dict(episodeId=ref,recordId=record,hits=1)],
                   top=[dict(key=term_key(self.tid,*group),name=name,batchId=batch,local=code,unit="%",hits=1)])
        digest = fingerprint([[(ref,ep["personId"],1,[record])],[(group,1)]])
        prior = fingerprint([EDITION,self.tid,RULE,row["enabled"],row["severity"],raw,digest,[],0,0])
        self.assertEqual(row["proof"],prior)
        proposal = self.call("/qc/propose",dict(code=RULE,proof=prior,severity="BLOCKER",basis="核验完整项目范围"))
        self.call("/qc/review",dict(id=proposal["id"],decision="APPROVED",reason="核对完整试跑证明"),A)
        self.assertEqual(self.item()["history"][0]["proof"],prior)
        self.assertEqual(self.call("/qc/effects",{})["totals"]["blocked"],1)
        self.assertEqual(self.item()["blockingEvents"],0)

    def test_diagnosis_code_and_name_grants_are_independent(self):
        self.begin()
        diag = self.visit("IN",0,[(0,key(),key())])
        self.ingest()
        self.assertFalse(self.item("STD-DIAG")["top"])
        self.change(fields={"visits":["primaryIcd10Name"]})
        row = self.item("STD-DIAG")
        self.assertFalse(row["samples"])
        term, = self.terms(row)
        self.assertTrue(term["name"])
        self.assertEqual(term["local"],"")
        self.assertNotIn(diag,str(row))
        self.change(fields={"visits":["primaryIcd10Code","episodeId"]})
        visible = self.item("STD-DIAG")
        self.assertEqual(visible["proof"],row["proof"])
        self.assertEqual(len(visible["samples"]),1)
        self.assertEqual(visible["top"][0]["local"],diag)
        self.assertNotIn(term["name"],str(visible))
