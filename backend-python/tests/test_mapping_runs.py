import json
from unittest.mock import patch

import test_project_spaces as spaces
from app import mapping_model as model
from app.incremental import EXTENDED
from test_mapping_rules import GLU, VISIT, extended
from test_quality_advisor import CONFIG
from test_research_governance import A, B, VIEW


def match(job):
    ctx=job["context"]
    code=ctx["expected"] or ctx["supported"][0]
    return {"value":{"choice":next(k for k,v in ctx["codes"].items() if v==code),"reason":"MATCH"}}


class MappingRuns(spaces.ProjectCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.grant()
        local=patch.object(model,"config",return_value=CONFIG)
        self.cfg=local.start()
        self.addCleanup(local.stop)
        predict=patch.object(model,"predict",side_effect=match)
        self.predict=predict.start()
        self.addCleanup(predict.stop)
        def term(n, raw):
            return extended(GLU.replace("2,LIS",f"{n},LIS").replace("L1,",f"L{n},").replace("X1,",f"X{n},")
                            .replace("葡萄糖",raw),"血清","己糖激酶法")
        self.apply(extended(VISIT),term(2,"葡萄糖"),term(3,"葡萄糖测定"),term(4,"空腹葡萄糖"))
        self.keys=[t["key"] for t in self.terms()]

    def csv(self,*rows):
        return {"source":"CSV","csv":"\n".join([",".join(EXTENDED), *rows])}

    def terms(self):
        return sorted((t for t in self.call("/standards/catalog")["items"] if t["domain"]=="MEASUREMENT_LIS"),
                      key=lambda t:t["localCode"])

    def run_batch(self,aliases=True):
        return self.call("/standards/batch",dict(keys=self.keys,aliases=aliases))

    def step(self,run,actor=None,status=200):
        key=next(t["key"] for t in run["items"] if t["status"]=="WAIT")
        return self.call("/standards/batch/next",dict(id=run["id"],key=key),actor,status)

    def selected(self,run,*items):
        return {"batch":dict(id=run["id"],selected=[dict(key=self.keys[i],basis="内部目录测试第七版已确认标本与方法") for i in items])}

    def test_pause_resume_same_items_once_and_review_reports(self):
        run=self.run_batch()
        self.assertEqual([t["status"] for t in run["items"]],["WAIT","WAIT","SKIP"])
        self.call("/standards/submit",self.selected(run,0),status=409)
        self.predict.side_effect=lambda _:{"error":"模型暂未响应"}
        paused=self.step(run)
        self.assertTrue(paused["paused"])
        self.assertEqual(paused["waiting"],2)
        self.predict.side_effect=match
        first=self.step(paused)
        self.step(paused,status=409)
        saved=self.call("/standards/batch/view",{"id":run["id"]})
        self.assertEqual(saved,first)
        self.assertEqual(saved["items"][0]["status"],"AGREE")
        run=self.step(saved)
        self.assertEqual(run["items"][1]["status"],"SUGGEST")
        self.assertEqual(run["waiting"],0)
        self.assertEqual(self.predict.call_count,3)
        for invocation in self.predict.call_args_list:
            task=invocation.args[0]
            self.assertEqual(task["mode"],"local")
            text=json.dumps(task["messages"],ensure_ascii=False)
            self.assertNotIn("空腹葡萄糖",text)
            self.assertNotIn("X2",text)
            self.assertNotIn(self.tid,text)
            self.assertNotIn("118",text)
        body=self.selected(run,0,1)
        self.call("/standards/submit",self.selected(run,2),status=409)
        self.call("/standards/submit",self.selected(run,0,0),status=409)
        short=self.selected(run,0,1)
        short["batch"]["selected"][1]["basis"]="同意"
        self.call("/standards/submit",short,status=400)
        self.assertFalse(any(t.get("pending") for t in self.terms()))
        preview=self.call("/standards/preview",body)
        self.assertEqual((preview["rows"],preview["terms"]),(2,2))
        self.call("/standards/submit",dict(entries=preview["entries"]),status=400)
        self.call("/standards/submit",body)
        self.call("/standards/submit",body,status=409)
        t=self.terms()
        self.assertEqual(t[0]["pending"]["mappingRunId"],run["id"])
        self.assertEqual(t[1]["pending"]["adviceId"],run["items"][1]["comparisonId"])
        self.assertNotIn("active",t[0])
        def review(i,decision,actor,status=200):
            self.call("/standards/review",dict(entries=[dict(key=t[i]["key"],revision=t[i]["revision"])],
                      decision=decision,reason="复核原始项目"),actor,status)
        review(0,"APPROVED",self.owner,403)
        review(0,"APPROVED",A)
        review(1,"REJECTED",B)
        view=self.call("/standards/batch/view",{"id":run["id"]},A)
        self.assertEqual([i.get("review") for i in view["items"]],["APPROVED","REJECTED",None])
        self.assertEqual(self.terms()[0]["active"]["stdCode"],"2345-7")
        second=self.step(self.run_batch())
        self.assertTrue(second["items"][0]["readonly"])
        self.assertFalse(second["waiting"])
        self.call("/standards/submit",self.selected(second,0),status=409)
        self.assertTrue(self.call("/audit/verify",actor=A)["valid"])

    def test_no_implicit_alias_or_external_batch(self):
        run=self.run_batch(False)
        self.assertEqual(run["waiting"],1)
        self.assertIn("未选择",run["items"][1]["message"])
        self.cfg.return_value={**CONFIG,"mode":"external"}
        self.call("/standards/batch",dict(keys=self.keys,aliases=True),status=403)
        self.step(run,status=409)
        self.predict.assert_not_called()

    def test_hold_and_tampering_do_not_create_codes(self):
        run=self.run_batch(False)
        self.predict.side_effect=lambda _:{"value":dict(choice="HOLD",reason="AMBIGUOUS")}
        done=self.step(run)
        self.assertEqual(done["items"][0]["status"],"HOLD")
        self.call("/standards/submit",self.selected(done,0),status=409)
        payload=self.selected(done,0)
        payload["batch"]["selected"][0]["stdCode"]="2345-7"
        self.call("/standards/submit",payload,status=400)
        self.call("/standards/batch",dict(keys=self.keys*2,aliases=True),status=400)
        self.call("/standards/batch",dict(keys=self.keys,aliases="false"),status=400)
        self.call("/standards/batch",dict(keys=["bad"],aliases=False),status=409)

    def test_permissions_and_cross_project_isolation(self):
        run=self.run_batch()
        self.member(spaces.OTHER,"GOVERN")
        for user in (VIEW,A):
            self.call("/standards/batch",dict(keys=self.keys,aliases=False),user,403)
        self.step(run,spaces.OTHER,403)
        self.call("/standards/batch/view",{"id":run["id"]},VIEW,403)
        self.start("项目二")
        self.grant()
        self.call("/standards/batch/view",{"id":run["id"]},status=404)
        self.step(run,status=404)
        self.call("/standards/batch",dict(keys=self.keys,aliases=False),status=409)
        self.predict.assert_not_called()

    def test_stale_catalog_and_raw_context_force_recheck(self):
        run=self.run_batch()
        self.step(run)
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET unit=? WHERE tenant_id=? AND local_code=?",("U/L",self.tid,"X3"))
        saved=self.call("/standards/batch/view",{"id":run["id"]})
        self.assertEqual(saved["items"][1]["term"]["unit"],"mg/dL")
        self.assertEqual(saved["items"][0]["reference"]["stdCode"],"2345-7")
        self.step(saved,status=409)
        self.assertEqual(self.predict.call_count,1)
        self.apply(extended(GLU.replace("2,LIS","5,LIS").replace("L1,","L5,"),"血清","己糖激酶法"))
        self.assertTrue(self.call("/standards/batch/view",{"id":run["id"]})["stale"])

    def test_approval_rechecks_sources_after_submit(self):
        done=self.step(self.run_batch(False))
        self.call("/standards/submit",self.selected(done,0))
        t=self.terms()[0]
        review=dict(entries=[{"key":t["key"],"revision":t["revision"]}],decision="APPROVED",reason="已核实")
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET local_code='X2' WHERE tenant_id=? AND local_code='X4'",(self.tid,))
        self.call("/standards/review",review,A,409)
        self.call("/standards/review",{**review,"decision":"REJECTED"},A)

    def test_alias_advice_expires_on_supported_method_change(self):
        alias = self.terms()[1]
        body = dict(key=alias["key"], revision=alias["revision"])
        advice = self.call("/standards/assist", dict(body, confirmed=True))
        proposal = dict(**body, **advice["suggestion"], basis="本地检验目录复核过的独立依据")
        with self.svc.db.session() as conn:
            updated = conn.execute("""UPDATE feed_events SET payload=json_set(payload,'$.method',?)
                WHERE tenant_id=? AND json_extract(payload,'$.item_code')=?""",
                ("葡萄糖氧化酶法", self.tid, alias["localCode"]))
            self.assertEqual(updated.rowcount, 1)
        current = self.terms()[1]
        self.assertEqual(current["key"], alias["key"])
        self.assertNotEqual(current["conditionProof"], alias["conditionProof"])
        self.assertTrue(current["alternatives"])
        self.call("/standards/submit", dict(entries=[proposal]), status=409)
        self.assertNotIn("pending", self.terms()[1])
        fresh = self.call("/standards/assist", dict(body, confirmed=True))
        self.call("/standards/submit", dict(entries=[{**proposal, **fresh["suggestion"]}]))
