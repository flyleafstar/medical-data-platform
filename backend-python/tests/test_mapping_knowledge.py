"""Verify the project-local ledger using a real incremental feed and the pinned, offline catalog."""
from unittest.mock import patch

from app import mapping_assist, mapping_model
from app.incremental import EXTENDED
from app.mapping_rules import DEFAULT
from test_project_spaces import ProjectCase
from test_research_governance import A, B, VIEW
from test_quality_advisor import CONFIG
from test_mapping_rules import extended, VISIT, GLU


class Knowledge(ProjectCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.grant()

    def csv(self, *rows):
        return {"source":"CSV","csv":"\n".join([",".join(EXTENDED), *rows])}

    def lab(self, seq, name="葡萄糖", specimen="血清", unit="mg/dL", method="己糖激酶法", target=None):
        row = GLU.replace("2,LIS",f"{seq},LIS").replace("L1,",f"L{target or seq},").replace(
            "葡萄糖",name).replace("mg/dL",unit)
        return extended(row, specimen, method)

    def terms(self):
        return {t["batchId"]: t for t in self.call("/standards/catalog")["items"] if t["domain"]=="MEASUREMENT_LIS"}

    def submit(self, batch, **entry):
        term = self.terms()[batch]
        value = dict(entry, key=term["key"], revision=term["revision"])
        self.call("/standards/submit",{"entries":[value]})

    def decide(self, batch, decision="APPROVED", status=200, actor=A):
        term = self.terms()[batch]
        self.call("/standards/review", dict(entries=[dict(key=term["key"],revision=term["revision"])],
                  decision=decision, reason="独立检查来源与标准版本"),actor,status)

    def first(self):
        bid = self.apply(extended(VISIT), self.lab(2))["batchId"]
        self.submit(bid, **self.terms()[bid]["candidate"])
        self.decide(bid)
        self.assertEqual(self.terms()[bid]["knowledge"]["state"],"VERIFIED")
        return bid

    def trial(self, batch):
        spec = dict(keys=[self.terms()[batch]["key"]], rule=dict(DEFAULT,action="REUSE"))
        response = self.call("/standards/trial",spec)
        self.assertEqual(response["ready"],1)
        return dict(spec, proof=response["proof"])

    def test_exact_batches_independent_prior_and_no_cross_project(self):
        left = self.first()
        right = self.apply(self.lab(3))["batchId"]
        src, new = self.terms()[left], self.terms()[right]
        self.assertEqual(new["prior"]["id"],src["active"]["id"])
        self.assertEqual(new["knowledge"]["state"],"READY")
        self.assertNotIn("active",new)
        self.call("/standards/catalog",actor=VIEW,status=403)
        plan = self.trial(right)
        self.call("/standards/submit",{"plan":plan})
        self.call("/standards/submit",{"plan":plan},status=409)
        self.assertNotIn("active",self.terms()[right])
        self.decide(right,actor=B)
        reused = self.terms()[right]
        self.assertEqual(reused["knowledge"]["state"], "LINKED")
        self.assertEqual(reused["active"]["priorBatch"],left)
        self.assertEqual(reused["active"]["stdCode"],"2345-7")
        self.assertEqual(reused["active"]["trial"],plan["proof"])
        self.start("同接口的另一项目")
        self.grant()
        other = self.apply(extended(VISIT),self.lab(2))["batchId"]
        self.assertNotIn("knowledge",self.terms()[other])
        self.call("/standards/submit",{"plan":plan},status=400)

    def test_unit_method_specimen_and_label_never_inherit(self):
        self.first()
        keys = []
        for i, kw in enumerate((dict(unit="mmol/L"),dict(method="酶法"),dict(specimen="尿液"),
                                dict(name="餐后葡萄糖"),dict(method="葡萄糖氧化酶法")),3):
            new = self.apply(self.lab(i, **kw))["batchId"]
            t = self.terms()[new]
            self.assertNotIn("prior",t)
            self.assertEqual(t["knowledge"]["state"],"CONFLICT")
            if kw.get("method") == "葡萄糖氧化酶法":
                self.assertEqual(t["candidate"]["stdCode"], "2345-7")
            keys.append(t["key"])
        result = self.call("/standards/trial",dict(keys=keys,rule=dict(DEFAULT,action="REUSE")))
        self.assertEqual(result["totals"],dict(HOLD=5))
        self.assertEqual(result["ready"],0)

    def test_withdrawn_changed_or_rejected_evidence_cannot_approve(self):
        first = self.first()
        second = self.apply(self.lab(3))["batchId"]
        plan = self.trial(second)
        self.call("/standards/submit",{"plan":plan})
        self.submit(first,action="CLEAR",basis="来源需重新核对")
        self.decide(second,status=409)
        self.decide(first)
        self.decide(second,status=409)
        self.decide(second,decision="REJECTED")
        self.assertNotIn("prior",self.terms()[second])
        self.assertEqual(self.terms()[first]["knowledge"]["state"],"INACTIVE")
        self.call("/standards/submit",{"plan":plan},status=409)

    def test_new_approval_after_alias_comparison_does_not_reuse_model_ticket(self):
        name = "葡萄糖测定"
        bid = self.apply(extended(VISIT),self.lab(2,name))["batchId"]
        t = self.terms()[bid]
        choices = mapping_assist.comparison(t)[1]
        choice = next(k for k,v in choices.items() if v=="2345-7")
        with patch.object(mapping_model,"config",return_value=CONFIG), patch.object(mapping_model,"predict",
                   return_value={"value":{"choice":choice,"reason":"MATCH"}}):
            a = self.call("/standards/assist", dict(key=t["key"], revision=0,confirmed=True))
        self.submit(bid, **dict(a["suggestion"],basis="独立查阅检验科对照依据"))
        self.decide(bid)
        other = self.apply(self.lab(3,name))["batchId"]
        with patch.object(mapping_model,"predict") as predict:
            self.call("/standards/submit",dict(plan=self.trial(other)))
            self.decide(other)
            predict.assert_not_called()
        active = self.terms()[other]["active"]
        self.assertIn("priorId",active)
        self.assertNotIn("adviceId",active)

    def test_corrected_source_keeps_history_outside_the_live_catalog(self):
        first = self.first()
        target = self.apply(self.lab(3))["batchId"]
        plan = self.trial(target)
        self.apply(self.lab(4, name="餐后葡萄糖", target=2))
        current = self.call("/standards/catalog")
        self.assertNotIn(first,self.terms())
        retired, = current["features"]["retired"]
        self.assertEqual(retired["batchId"],first)
        self.assertEqual(retired["history"][0]["stdCode"],"2345-7")
        self.assertEqual(retired["knowledge"]["state"],"INACTIVE")
        self.assertNotIn("prior",self.terms()[target])
        self.call("/standards/submit",{"plan":plan},status=409)
        self.call("/standards/trial",dict(keys=[retired["key"]],rule=dict(DEFAULT,action="REUSE")),status=400)

    def test_linked_record_is_retained_when_origin_clears_but_never_becomes_a_seed(self):
        first = self.first()
        second = self.apply(self.lab(3))["batchId"]
        self.call("/standards/submit",dict(plan=self.trial(second)))
        self.decide(second)
        self.submit(first,action="CLEAR",basis="更正原依据")
        self.decide(first)
        third = self.apply(self.lab(4))["batchId"]
        current = self.terms()
        self.assertEqual(current[second]["active"]["stdCode"],"2345-7")
        self.assertEqual(current[second]["knowledge"]["state"],"CONFLICT")
        self.assertNotIn("prior",current[third])

    def test_manual_code_is_a_record_not_a_trusted_dictionary_mapping(self):
        first = self.apply(extended(VISIT), self.lab(2))["batchId"]
        t = self.terms()[first]
        self.call("/standards/submit", {"entries":[dict(key=t["key"], revision=t["revision"], stdCode="2345-7",
                   stdName="人工填报", version="内部草稿", basis="独立填写")]}, status=409)
        self.assertNotIn("pending", self.terms()[first])
        c = t["candidate"]
        self.submit(first, stdCode=c["stdCode"], stdName=c["stdName"], version=c["version"], basis="独立填写")
        self.decide(first)
        second = self.apply(self.lab(3))["batchId"]
        current = self.terms()
        self.assertEqual(current[first]["knowledge"]["state"], "REFERENCE")
        self.assertNotIn("prior",current[second])
        spec = dict(keys=[current[second]["key"]],rule=dict(DEFAULT,action="REUSE"))
        self.assertEqual(self.call("/standards/trial",spec)["ready"],0)


    def learned(self, batch):
        t = self.terms()[batch]
        spec = dict(keys=[t["key"]],rule=dict(DEFAULT,action="LEARN"))
        result = self.call("/standards/trial",spec)
        self.assertEqual(result["ready"],1, result)
        return dict(spec, proof=result["proof"])

    def glossary(self):
        return self.call("/standards/catalog")["features"]["vocabulary"]

    def renamed(self, n=3, code="X9", **kw):
        return self.apply(self.lab(n,**kw).replace("X1,",code+","))["batchId"]

    def test_learn_new_code_requires_a_separate_trial_and_original_review(self):
        first = self.first()
        second = self.renamed()
        left,right = self.terms()[first],self.terms()[second]
        group, = self.glossary()
        self.assertEqual(group["ready"],[right["key"]])
        self.assertEqual(right["knowledge"]["state"],"LEARNED")
        self.assertEqual(right["prior"]["id"],left["active"]["id"])
        plan = self.learned(second)
        self.assertEqual(self.call("/standards/trial",dict(keys=plan["keys"],rule=dict(DEFAULT,action="REUSE")))["ready"],0)
        self.call("/standards/submit",dict(plan=plan))
        self.assertNotIn("active",self.terms()[second])
        self.decide(second,actor=B)
        approved = self.terms()[second]["active"]
        self.assertEqual((approved["priorCode"],approved["stdCode"]),("X1","2345-7"))
        entry, = self.glossary()
        self.assertEqual((entry["applied"],entry["approvals"]),([right["key"]],[left["active"]["id"]]))
        third = self.renamed(4,"X8")
        self.assertEqual(self.terms()[third]["prior"]["id"],left["active"]["id"])
        self.submit(first,action="CLEAR",basis="源词条需要修正")
        self.decide(first)
        self.assertFalse(self.glossary())
        self.assertNotIn("prior",self.terms()[third])
        self.assertEqual(self.terms()[second]["knowledge"]["state"],"CONFLICT")
        self.assertEqual(self.terms()[second]["active"],approved)

    def test_pause_resume_blocks_stale_plans_and_pending_reviews(self):
        self.first()
        second = self.renamed()
        def payload(paused):
            group, = self.glossary()
            return dict(key=group["key"],proof=group["proof"],paused=paused,reason="检查科室标准变更")
        url = "/standards/learning"
        version = self.board()["version"]
        plan = self.learned(second)
        pause = payload(True)
        self.call(url,pause,A,403)
        self.call(url,pause,VIEW,403)
        self.call("/standards/submit",dict(plan=plan))
        self.call(url,pause)
        self.assertNotIn("prior",self.terms()[second])
        self.decide(second,status=409)
        self.call(url,pause,status=409)
        self.call(url,payload(False))
        self.decide(second,status=409)
        self.decide(second,"REJECTED")
        self.assertEqual(self.board()["version"],version)
        again = self.renamed(4)
        self.assertNotIn("prior",self.terms()[again])
        self.assertFalse(self.glossary()[0]["ready"])
        self.start("另一个项目")
        self.grant()
        self.first()
        self.call(url,pause,status=409)
        self.call("/standards/submit",dict(plan=plan),status=400)

    def test_no_guess_for_conflicting_specimens_methods_units_names_or_codes(self):
        self.first()
        for i, data in enumerate([dict(specimen="尿液"),dict(method="酶法"),dict(unit="mmol/L"),
                                 dict(name="餐后葡萄糖")],3):
            bid = self.renamed(i,"L"+str(i),**data)
            self.assertNotIn("prior",self.terms()[bid])
        target = self.renamed(7,"X8")
        plan = self.learned(target)
        self.renamed(8,"X8",name="肌酐")
        self.assertNotIn("prior",self.terms()[target])
        self.call("/standards/submit",dict(plan=plan),status=409)

    def test_supervised_alias_learned_only_after_review(self):
        name = "血清葡萄糖测定"
        first = self.apply(extended(VISIT),self.lab(2,name))["batchId"]
        origin = self.terms()[first]
        choices = mapping_assist.comparison(origin)[1]
        code = next(k for k,v in choices.items() if v=="2345-7")
        with patch.object(mapping_model,"config",return_value=CONFIG),patch.object(mapping_model,"predict",
               return_value={"value":{"choice":code,"reason":"MATCH"}}):
            a=self.call("/standards/assist",dict(key=origin["key"],revision=0,confirmed=True))
        self.submit(first,**dict(a["suggestion"],basis="原码、名称及检验科复核底稿"))
        self.assertFalse(self.glossary())
        self.decide(first)
        target = self.renamed(name=name)
        with patch.object(mapping_model,"predict") as predict:
            self.call("/standards/submit", dict(plan=self.learned(target)))
            self.decide(target,actor=B)
            predict.assert_not_called()
        self.assertTrue(self.terms()[target]["active"]["learnProof"])


    def test_project_presets_copy_conditions_only_and_require_new_trial(self):
        self.first()
        batch = self.apply(self.lab(3))["batchId"]
        original = self.trial(batch)
        api = "/standards/presets"
        data = dict(name="同源复核",proof=original["proof"])
        self.call(api,data,A,403)
        self.call(api,dict(data,entries=[]),status=400)
        self.call(api,dict(data,proof="0"*64),status=409)
        preset, = self.call(api,data)
        self.assertEqual(set(preset),{"name","id","rule","created","author"})
        self.assertEqual(preset["rule"],original["rule"])
        self.call(api,data,status=409)
        new = dict(original,presetId=preset["id"])
        self.call("/standards/submit",dict(plan=new),status=409)
        self.call("/standards/trial",dict(new,rule=DEFAULT),status=409)
        new["proof"]=self.call("/standards/trial",new)["proof"]
        self.assertFalse(self.call(api,dict(retire=preset["id"])))
        self.call("/standards/submit",dict(plan=new),status=409)
        self.call(api,dict(retire=preset["id"]),status=409)
        self.start("无关项目")
        self.grant()
        self.first()
        self.call(api,data,status=409)
        self.call("/standards/trial",new,status=409)
        self.assertFalse(self.call("/standards/catalog")["features"]["presets"])

    def test_retired_preset_can_be_returned_but_not_approved(self):
        first = self.first()
        batch = self.renamed()
        plan = self.learned(batch)
        url = "/standards/presets"
        preset, = self.call(url, dict(name="同名换码复核", proof=plan["proof"]))
        plan["presetId"] = preset["id"]
        plan["proof"] = self.call("/standards/trial", plan)["proof"]
        self.call("/standards/submit", dict(plan=plan))
        self.assertFalse(self.terms()[batch]["pending"].get("stalePreset"))
        self.call(url, dict(retire=preset["id"]))
        self.assertTrue(self.terms()[batch]["pending"]["stalePreset"])
        self.assertEqual(self.terms()[batch]["pending"]["presetName"],preset["name"])
        self.decide(batch, status=409)
        self.decide(batch, "REJECTED")
        self.assertEqual(self.terms()[first]["knowledge"]["state"], "VERIFIED")
