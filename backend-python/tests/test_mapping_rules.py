"""HTTP verification with synthetic feed rows. No test contacts an external service."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_research_governance as gov
import test_terminology as dictionary
from test_research_governance import A, EMPTY, OP, VIEW
from test_incremental import VISIT
from app import mapping_assist as assist, mapping_library as lib, mapping_model as model
from app.mapping_rules import DEFAULT
from app.governance import RequestError
from app.incremental import EXTENDED

DATE = "2026-04-05T12:00:00+08:00"
GLU = "2,LIS,UPSERT,L1,V1,P1,2026-04-04,,X1,葡萄糖,118,mg/dL"
CRE = "3,LIS,UPSERT,L2,V1,P1,2026-04-04,,X2,血清肌酐,99,μmol/L"


def extended(row, specimen=""):
    return f"{row},{DATE},{specimen},,,,,,"


def response(content):
    return 200, {}, json.dumps({"choices": [{"message": {"content": json.dumps(content)}}]}).encode()


class Mapping(unittest.TestCase):
    api = gov.ResearchApiTests.api

    def setUp(self):
        gov.ResearchApiTests.setUp(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "mapping.json"
        self.key = self.path.with_suffix(".token")
        self.key.write_text("synthetic-local-token")
        self.key.chmod(0o600)
        self.enterContext(patch.dict(os.environ, PILOT_MAPPING_CONFIG=str(self.path)))
        self.config()
        self.apply(extended(VISIT), extended(GLU, "血清"), extended(CRE, "血清"))

    def config(self, **changes):
        cfg = dict(mode="local", model="demo", baseUrl="http://127.0.0.1:8080/v1", keyFile=str(self.key))
        self.path.write_text(json.dumps({**cfg, **changes}))

    def query(self, path, body=None, user=OP, status=200):
        return self.api(user, path, body, status=status, tid=EMPTY)

    def apply(self, *rows):
        body = {"source": "CSV", "csv": "\n".join([",".join(EXTENDED), *rows])}
        check = self.query("/feeds/preview", body)
        self.assertEqual(check["status"], "PREVIEW", check)
        self.query("/feeds/run", dict(body, token=check["token"]))

    def terms(self):
        return {t["localCode"]:t for t in self.query("/standards/catalog")["items"]
                if t["domain"] == "MEASUREMENT_LIS"}

    def plan(self):
        return dict(keys=[t["key"] for t in self.terms().values()], rule=DEFAULT)

    def test_pinned_units_and_no_specimen_no_match(self):
        self.assertEqual(lib.ucum("μmol/L"), "umol/L")
        self.assertFalse(lib.ucum("MG/DL"))
        self.assertFalse(lib.ucum("K/uL"))
        self.assertEqual(lib.ucum("mm Hg"), "mm[Hg]")
        self.assertNotEqual(lib.ucum("IU/L"), lib.ucum("U/L"))
        self.assertEqual(len(lib.dictionary()), 139)
        opts = lib.dictionary()["肌酐"]
        for item in ({}, {"sourceSpecimen":"尿液"}, {"sourceSpecimen":"血清","sourceMethod":"未知法"},
                     {"sourceSpecimen":"血清","unit":"mmol/L"}, {"mixed":True}):
            self.assertIsNone(lib.match_lab({"unit":"mg/dL",**item}, opts)[0])
        self.assertEqual(lib.match_lab({"sourceSpecimen":"血清","unit":"mg/dL"}, opts)[0]["stdCode"], "2160-0")
        terms = {"t": {"domain":"PACS_PROTOCOL","localCode":"CT"}, "u":{"domain":"PACS_PROTOCOL","localCode":"MRI"}}
        lib.annotate(terms)
        self.assertIn("modality", terms["t"])
        self.assertNotIn("candidate", terms["t"])
        self.assertNotIn("modality", terms["u"])

    def test_review_trial_and_replay(self):
        self.assertEqual(self.terms()["X2"]["candidate"]["stdCode"], "14682-9")
        p = self.plan()
        self.query("/standards/trial", p, A, 403)
        self.query("/standards/trial", p, VIEW, 403)
        for rule in (dict(DEFAULT, sql="ignored"), dict(DEFAULT, action="WRITE"), dict(DEFAULT, unit="MG/DL")):
            self.query("/standards/trial", dict(p, rule=rule), status=400)
        trial = self.query("/standards/trial", p)
        self.assertEqual((trial["ready"], trial["matched"]), (2,2))
        self.assertTrue(all(not t.get("pending") for t in self.terms().values()))
        p["proof"] = trial["proof"]
        self.query("/standards/submit", {"plan":dict(p, rule=dict(DEFAULT, concept="肌酐"))}, status=409)
        self.query("/standards/submit", {"plan":p})
        self.query("/standards/submit", {"plan":p}, status=409)
        terms = self.terms()
        review = dict(decision="APPROVED", reason="核实来源", entries=[dict(key=t["key"],revision=t["revision"])
                                                              for t in terms.values()])
        self.query("/standards/review", review, OP, 403)
        with patch.object(lib, "DIGEST", "0"*64):
            self.query("/standards/review", review, A, 409)
        self.query("/standards/review", review, A)
        self.assertEqual(self.terms()["X1"]["active"]["trial"], trial["proof"])
        self.assertEqual(self.query("/standards/trial", self.plan())["totals"], {"ACTIVE":2})
        self.assertIn(DEFAULT, self.query("/standards/catalog")["features"]["recent"])

    def test_corrected_source_retires_pending(self):
        p = self.plan()
        p["proof"] = self.query("/standards/trial", p)["proof"]
        self.query("/standards/submit", {"plan":p})
        self.apply(extended(GLU.replace("2,LIS","4,LIS").replace("mg/dL","mmol/L"),"血清"))
        self.assertNotIn("pending", self.terms()["X1"])
        self.assertIn("pending", self.terms()["X2"])
        self.assertEqual(self.terms()["X1"]["candidate"]["stdCode"], "14749-6")
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM standard_changes WHERE tenant_id=? AND status='REJECTED'",
                                        (EMPTY,)).fetchone()[0], 1)

    def test_alias_needs_local_consent_evidence_and_second_reviewer(self):
        label = "葡萄糖测定"
        self.apply(extended(GLU.replace("2,LIS","4,LIS").replace("葡萄糖",label), "血清"))
        t = self.terms()["X1"]
        body = dict(key=t["key"], revision=0)
        self.query("/standards/assist", body,status=403)
        self.config(mode="external", baseUrl="https://example.invalid/v1", allowExternal=True, tenantIds=[EMPTY])
        self.query("/standards/assist", dict(body,confirmed=True),status=403)
        self.config()
        self.assertGreater(t["alternatives"],1)
        data, codes = assist.comparison(t)
        self.assertEqual(data["name"],label)
        candidates = {code:index for index,code in codes.items()}
        with patch.object(model, "direct") as transport:
            transport.return_value = response(dict(choice=candidates["2160-0"], reason="MATCH"))
            held = self.query("/standards/assist", dict(body,confirmed=True))
            self.assertEqual(held["status"],"HOLD")
            self.assertNotIn("suggestion",held)
            transport.return_value = response(dict(choice=candidates["2345-7"], reason="MATCH"))
            v = self.query("/standards/assist", dict(body,confirmed=True))
            self.assertEqual(v["status"],"SUGGEST")
        entry=dict(**body, **v["suggestion"], basis="合成目录第一版，确认单位和标本")
        for changes, status in (({"adviceId":0},409),({"stdCode":"2160-0"},409),({"basis":"同意"},400)):
            self.query("/standards/submit",dict(entries=[{**entry,**changes}]),status=status)
        self.query("/standards/submit",dict(entries=[entry]))
        t = self.terms()["X1"]
        self.assertNotIn("active", t)
        review = dict(entries=[{"key":t["key"],"revision":t["revision"]}],decision="APPROVED",reason="核对通过")
        self.query("/standards/review", review,A)
        self.assertEqual(self.terms()["X1"]["active"]["adviceId"],entry["adviceId"])

    def test_unclear_lab_labels_are_not_sent(self):
        for label in ("未知生化项目","空腹血糖","尿液葡萄糖","葡萄糖-快速法","血清钠和钾","肌酐-酶法"):
            t = dict(rawName=label, unit="mg/dL", domain="MEASUREMENT_LIS",sourceSpecimen="血清")
            lib.annotate({"t":t})
            self.assertIsNone(assist.comparison(t), label)

    def test_external_is_opt_in_and_uses_only_public_choices(self):
        request = dict(key=self.terms()["X1"]["key"], revision=0, confirmed=True)
        remote = dict(mode="external", baseUrl="https://api.example.invalid/compatible/v1",
                      allowExternal=True, tenantIds=[EMPTY], dailyLimit=3)
        for invalid in ({"dailyLimit":0}, {"dailyLimit":True}, {"allowExternal":False}, {"tenantIds":[]}, {"baseUrl":"http://127.0.0.1/v1"},
                        {"baseUrl":"https://api.example.invalid/v1?secret=x"}):
            self.config(**{**remote,**invalid})
            self.query("/standards/assist", request, status=409)
        self.config(**remote)
        with patch.object(model,"direct") as transport:
            self.query("/standards/assist", dict(request,confirmed=False),status=403)
            self.query("/standards/assist", {"instruction":"找出葡萄糖"},status=403)
            self.query("/standards/assist", dict(request,url="other"),status=400)
            self.query("/standards/assist", request, A, 403)
            self.query("/standards/assist", request, VIEW, 403)
            transport.assert_not_called()
            transport.return_value = response(dict(choice="I",reason="MATCH"))
            result = self.query("/standards/assist", request)
            self.assertEqual((result["code"],result["status"]), ("2345-7","AGREE"))
            req, timeout = transport.call_args.args
            self.assertEqual(req.full_url, "https://api.example.invalid/compatible/v1/chat/completions")
            self.assertLessEqual(timeout, 25)
            sent = json.loads(req.data)
            data = json.loads(sent["messages"][1]["content"])
            self.assertEqual(set(data), {"name","unit","specimen","method","choices"})
            self.assertEqual(data["name"], "葡萄糖")
            for text in ("X1", "V1", "P1", "L1", "118", EMPTY, request["key"], "2026-04", "synthetic-local-token"):
                self.assertNotIn(text, req.data.decode())
                self.assertNotIn(text, json.dumps(result))
            transport.return_value = response(dict(choice="A",reason="MATCH"))
            self.assertEqual(self.query("/standards/assist", request)["status"], "HOLD")
            self.assertNotIn("pending", self.terms()["X1"])
            transport.return_value = (302, {"Location":"https://other.invalid"}, b"")
            self.assertEqual(self.query("/standards/assist", request)["status"], "HOLD")
            self.assertEqual(transport.call_count, 3)
            self.query("/standards/assist", request, status=429)
            self.assertEqual(transport.call_count, 3)
            settings = self.query("/standards/catalog")["features"]["model"]
            self.assertEqual((settings["host"],settings["dailyLimit"],settings["remaining"]), ("api.example.invalid",3,0))
            self.assertEqual(self.query("/standards/trial", self.plan())["ready"],2)

    def test_errors_expiry_and_untrusted_output(self):
        body = dict(instruction="找出葡萄糖，单位 mg/dL")
        q = lambda: self.query("/standards/assist",body)
        with patch.object(model, "direct") as call:
            for obj in (dict(action="WRITE",concept="",unit="",specimen=""),
                        dict(action="MAP",concept="葡萄糖",unit="",specimen=""),
                        dict(action="MAP",concept="肌酐",unit="mg/dL",specimen=""),
                        dict(action="MAP",concept="葡萄糖",unit="mg/dL",specimen="",payload="ignored")):
                call.return_value = response(obj)
                self.assertEqual(q()["status"], "HOLD")
            call.return_value = response(dict(action="MAP",concept="葡萄糖",unit="mg/dL",specimen=""))
            self.assertEqual(q()["rule"], dict(DEFAULT,concept="葡萄糖",unit="mg/dL"))
            call.side_effect = TimeoutError("synthetic-local-token")
            result = q()
            self.assertEqual(result["status"], "HOLD")
            self.assertNotIn("synthetic-local-token", json.dumps(result))
            self.key.chmod(0o644)
            self.query("/standards/assist",body,status=409)
        with self.svc.db.session() as db:
            events = list(db.execute("SELECT diff_summary_json FROM audit_chain WHERE action_code='MAPPING_ASSIST'"))
            self.assertEqual(len(events),6)
            self.assertNotIn(body["instruction"], str([r[0] for r in events]))
            self.assertNotIn("synthetic-local-token", str([r[0] for r in events]))

    def test_no_database_lock_during_inference_and_stale_answer_dropped(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(_):
            entered.set()
            release.wait(4)
            return {"value":{"choice":"I","reason":"MATCH"}}
        key = self.terms()["X1"]["key"]
        with patch.object(model, "predict", delayed), ThreadPoolExecutor(2) as pool:
            job = pool.submit(self.query, "/standards/assist", dict(key=key,revision=0), OP, None)
            try:
                self.assertTrue(entered.wait(2))
                plan = self.plan()
                trial = self.query("/standards/trial", plan)
                self.query("/standards/submit", {"plan":dict(plan,proof=trial["proof"])})
            finally:
                release.set()
            self.assertEqual(job.result(),409)

    def test_reject_unsupported_modifier_and_wrong_action(self):
        rule = dict(action="MAP",concept="葡萄糖",unit="",specimen="")
        for text in ("查空腹葡萄糖", "葡萄糖和未知项", "葡萄糖缺依据的词条", "葡萄糖仅儿科", "核对葡萄糖单位"):
            self.assertIsNone(assist.parse_rule(rule, text))
        self.assertIsNone(assist.parse_rule(dict(rule,concept=""),"只看酶活性的映射"))
        self.assertTrue(assist.parse_rule(dict(rule,concept="钾",specimen="全血"), "查一下全血钾的标准映射"))
        self.assertTrue(assist.parse_rule(dict(rule,action="UNIT"), "核对葡萄糖单位"))
        self.assertTrue(assist.parse_rule(dict(rule,action="HOLD"), "找出葡萄糖中缺依据的词条"))

    def test_reject_omitted_conditions(self):
        rule = dict(action="MAP",concept="尿素",unit="mg/dL",specimen="")
        for text in ("查尿素氮的映射 mg/dL", "查尿素和肌酐，mg/dL", "全血尿素 mg/dL", "mg/dL、mmol/L 的尿素"):
            self.assertIsNone(assist.parse_rule(rule,text))
        for text in ("排除血清葡萄糖", "找大于 5 的肌酐", "自动发布葡萄糖"):
            self.query("/standards/assist", {"instruction":text},status=400)


class ICD(unittest.TestCase):
    api = gov.ResearchApiTests.api
    add = dictionary.TermTests.add
    setUp = dictionary.TermTests.setUp

    def test_explicit_version_name_code_and_domain(self):
        terms = [dict(domain="CONDITION",rawName=name,localCode=code)
                 for code,name in (("Z000","合成诊断"), ("Z00.0","异名"), ("Z001","旧码"), ("Z00.0*","合成诊断"))]
        lib.exact_icd(terms, "ICD-10-CN@test")
        self.assertEqual(terms[0]["candidate"]["stdCode"],"Z00.0")
        self.assertTrue(terms[1]["caution"])
        self.assertTrue(all("candidate" not in t for t in terms[1:]))
        with self.assertRaises(RequestError):
            lib.exact_icd(terms, "LOINC@test")
