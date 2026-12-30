"""HTTP verification with synthetic feed rows. No test contacts an external service."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_research_governance as gov
import test_project_spaces as spaces
import test_terminology as dictionary
from test_research_governance import A, EMPTY, OP, VIEW
from test_incremental import VISIT
from app import mapping_assist as assist, mapping_library as lib, mapping_model as model
from app.mapping_rules import DEFAULT
from app.governance import RequestError
from app.crypto_utils import compute_patient_empi
from app.incremental import EXTENDED

DATE = "2026-04-05T12:00:00+08:00"
GLU = "2,LIS,UPSERT,L1,V1,P1,2026-04-04,,X1,葡萄糖,118,mg/dL"
CRE = "3,LIS,UPSERT,L2,V1,P1,2026-04-04,,X2,血清肌酐,0.99,mg/dL"


def extended(row, specimen="", method=""):
    return f"{row},{DATE},{specimen},{method},,,,,"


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
        self.apply(extended(VISIT), extended(GLU, "血清", "己糖激酶法"), extended(CRE, "血清", "酶法"))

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
        self.assertIn("14682-9", {r["code"] for r in opts if not r.get("definition")})
        term = dict(localCode="X2", rawName="肌酐", sourceSpecimen="血清", sourceMethod="酶法", unit="mg/dL")
        for item in ({"sourceSpecimen":""}, {"sourceSpecimen":"尿液"}, {"sourceMethod":"未知法"},
                     {"sourceMethod":""}, {"localCode":""}, {"rawName":""}, {"unit":"mmol/L"},
                     {"unit":"μmol/L"}, {"mixed":True}):
            self.assertIsNone(lib.match_lab({**term, **item}, opts)[0], item)
        self.assertEqual(lib.match_lab(term, opts)[0]["stdCode"], "2160-0")
        terms = {"t": {"domain":"PACS_PROTOCOL","localCode":"CT"}, "u":{"domain":"PACS_PROTOCOL","localCode":"MRI"}}
        lib.annotate(terms)
        self.assertIn("modality", terms["t"])
        self.assertNotIn("candidate", terms["t"])
        self.assertNotIn("modality", terms["u"])

    def test_review_trial_and_replay(self):
        self.assertEqual(self.terms()["X2"]["candidate"]["stdCode"], "2160-0")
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
        self.apply(extended(GLU.replace("2,LIS","4,LIS").replace("mg/dL","mmol/L"),"血清","己糖激酶法"))
        self.assertNotIn("pending", self.terms()["X1"])
        self.assertIn("pending", self.terms()["X2"])
        # 别名表有该单位，但固定词表未提供对应定义。更正后须重新试跑。
        self.assertIn("14749-6", self.terms()["X1"]["options"])
        self.assertNotIn("candidate", self.terms()["X1"])
        self.assertEqual(self.query("/standards/trial", self.plan())["totals"], {"HOLD":1,"PENDING":1})
        self.query("/standards/submit", {"plan":p}, status=400)
        self.apply(extended(GLU.replace("2,LIS","5,LIS"),"血清","己糖激酶法"))
        self.assertEqual(self.terms()["X1"]["candidate"]["stdCode"], "2345-7")
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM standard_changes WHERE tenant_id=? AND status='REJECTED'",
                                        (EMPTY,)).fetchone()[0], 1)

    def test_alias_needs_local_consent_evidence_and_second_reviewer(self):
        label = "葡萄糖测定"
        self.apply(extended(GLU.replace("2,LIS","4,LIS").replace("葡萄糖",label), "血清", "己糖激酶法"))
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
        for label in ("未知生化项目","空腹血糖","尿液葡萄糖","葡萄糖-快速法","血清钠和钾","肌酐-酶法",
                      "血浆葡萄糖测定","葡萄糖 血浆","Glucose (plasma)"):
            t = dict(rawName=label, localCode="X1", unit="mg/dL", domain="MEASUREMENT_LIS",
                     sourceSpecimen="血清", sourceMethod="己糖激酶法")
            lib.annotate({"t":t})
            self.assertIsNone(assist.comparison(t), label)

    def test_missing_or_unsupported_method_holds_before_assistance(self):
        with patch.object(model, "predict") as predict:
            for seq, (name, method) in enumerate((("葡萄糖", ""), ("葡萄糖测定", ""),
                                                   ("葡萄糖测定", "酶法"), ("葡萄糖测定", "未知法")), 4):
                self.apply(extended(GLU.replace("2,LIS", f"{seq},LIS").replace("葡萄糖", name), "血清", method))
                term = self.terms()["X1"]
                self.assertFalse(term.get("candidate") or term.get("alternatives"))
                plan = dict(keys=[term["key"]], rule=DEFAULT)
                trial = self.query("/standards/trial", plan)
                self.assertEqual(trial["totals"], {"HOLD": 1})
                self.query("/standards/submit", {"plan": dict(plan, proof=trial["proof"])}, status=409)
                body = dict(key=term["key"], revision=term["revision"], confirmed=True)
                self.query("/standards/assist", body, VIEW, 403)
                held = self.query("/standards/assist", body)
                self.assertEqual((held["status"], held["called"]), ("HOLD", False))
            predict.assert_not_called()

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


class ScopedMapping(spaces.ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()

    def key(self):
        return "X" + secrets.token_hex(6)

    def upload(self, *groups, rows=None):
        rows = rows or [",".join(EXTENDED)]
        now = dt.datetime.now(dt.timezone.utc)
        day = now.date() - dt.timedelta(days=secrets.randbelow(300) + 1)
        for dept, diag, codes in groups:
            visit, patient = self.key(), self.key()
            rows.append(f"{len(rows)},HIS,UPSERT,{visit},{visit},{patient},{day},{dept},{diag},{diag},,,{now.isoformat()},,,,,,,")
            for code in codes:
                value = 70 + secrets.randbelow(90)
                rows.append(f"{len(rows)},LIS,UPSERT,{self.key()},{visit},{patient},{day},,{code},葡萄糖,{value},mg/dL,{now.isoformat()},血浆,己糖激酶法,,,,,")
        self.apply_feed({"source": "CSV", "csv": "\n".join(rows)})
        return rows

    def move_first(self, rows, dept):
        visit = rows[1].split(",")
        visit[0], visit[7], visit[12] = str(len(rows)), dept, dt.datetime.now(dt.timezone.utc).isoformat()
        rows.append(",".join(visit))
        self.apply_feed({"source": "CSV", "csv": "\n".join(rows)})

    def test_type_only_grant_keeps_lab_evidence_without_fusion(self):
        from app.standards import term_key

        self.start(self.key(), scope={"fields": {"labs": ["valueAsConcept"]}})
        self.grant()
        diag, lab = self.key(), self.key()
        self.upload(("NEURO", diag, [lab, lab]))
        with patch("app.governance.Controls.clinical_state", side_effect=AssertionError("无限定项目不应启动融合")):
            catalog = self.call("/standards/catalog")
            self.assertIn("葡萄糖", catalog["features"]["concepts"])
            self.assertNotIn(diag, json.dumps(catalog))
            term, = catalog["items"]
            self.assertEqual([term[k] for k in ("localCode", "unit", "sourceSpecimen", "sourceMethod", "count")],
                             [lab, "mg/dL", "血浆", "己糖激酶法", 2])
            hidden = term_key(self.tid, "CONDITION", term["batchId"], diag, diag)
            self.call("/standards/trial", dict(keys=[hidden], rule=DEFAULT), status=400)
            self.call("/standards/report", dict(keys=[hidden]), status=400)
            self.call("/standards/template", dict(keys=[hidden]), status=400)
            entry = dict(key=hidden, revision=0, stdCode="Z00.0", stdName="合成核对", version="TEST", basis="合成核实")
            for action in ("preview", "submit"):
                self.call("/standards/" + action, dict(entries=[entry]), status=409)
            self.assertEqual(self.call("/standards/trial", dict(keys=[term["key"]], rule=DEFAULT))["ready"], 1)

    def test_type_only_grant_separates_visit_terms_from_image_protocols(self):
        for kind in ("visits", "images", "labs"):
            with self.subTest(kind=kind):
                self.start(self.key(), scope={"fields": {kind: ["episodeId"]}})
                self.grant()
                vid, pid, diag, proc, series = (self.key() for _ in range(5))
                day = dt.date.today() - dt.timedelta(days=secrets.randbelow(360) + 1)
                files = [dict(name="his.csv", encoding="utf-8", content=(
                    "visit_id,patient_id,department,admit_date,local_diag_code,local_diag_name,local_proc_code,local_proc_name\n"
                    f"{vid},{pid},NEURO,{day},{diag},{diag},{proc},{proc}\n")),
                    dict(name="pacs.csv", encoding="utf-8", content=(
                        "pacs_id,syxh,patient_id,study_date,modality,raw_series_desc\n"
                        f"{self.key()},{vid},{pid},{day},CT,{series}\n"))]
                data = dict(packageName=self.key(), files=files, profile="general", gateMode="reject")
                pre = self.call("/ingestion/prepare", dict(data, mode="preview"))
                self.call("/ingestion/prepare", dict(data, mode="commit", proof=pre["proof"]))
                expected = {"visits": {"CONDITION": diag, "PROCEDURE": proc},
                            "images": {"PACS_PROTOCOL": series}, "labs": {}}[kind]
                catalog = self.call("/standards/catalog")
                self.assertEqual({t["domain"]: t["rawName"] for t in catalog["items"]}, expected)
                for name in {diag, proc, series} - set(expected.values()):
                    self.assertNotIn(name, json.dumps(catalog))

    def test_type_only_grant_filters_previous_decisions_and_runs(self):
        from app.project_access import membership

        fields = {"labs": ["valueAsConcept"], "visits": ["episodeId"]}
        self.start(self.key(), scope={"fields": fields})
        self.grant()
        old, pending, lab = self.key(), self.key(), self.key()
        rows = self.upload(("NEURO", old, [lab]), ("NEURO", pending, []))

        def terms():
            return {t["localCode"]: t for t in self.call("/standards/catalog")["items"]}

        def decision(t):
            return dict(entries=[dict(key=t["key"], revision=t["revision"])], decision="APPROVED", reason="合成独立复核")

        initial = terms()
        entries = [dict(key=initial[code]["key"], revision=0, stdCode="Z00.0", stdName="合成核对",
                        version="TEST", basis="合成核实") for code in (old, pending)]
        self.call("/standards/submit", dict(entries=entries))
        self.call("/standards/review", decision(terms()[old]), A)
        self.move_first(rows, "CARD")
        cfg = dict(mode="local", model=self.key(), base="http://127.0.0.1:1", key=self.key())
        with patch.object(model, "config", return_value=cfg):
            run = self.call("/standards/batch", dict(keys=[initial[lab]["key"]], aliases=False))
        self.submit_glucose(terms()[lab])
        self.call("/standards/review", decision(terms()[lab]), A)
        before = self.call("/standards/catalog", actor=A)
        self.assertEqual(before["features"]["retired"][0]["history"][0]["status"], "APPROVED")
        review = decision(terms()[pending])

        # 只收窄本次请求的获批类型，模拟旧版本在更宽范围内留下的审批和比对。
        def narrowed(domain):
            def select(conn, tid, actor):
                member = membership(conn, tid, actor)
                return dict(member, scope=json.dumps({"fields": {domain: fields[domain]}}))
            return patch("app.project_access.membership", select)

        with narrowed("labs"):
            catalog = self.call("/standards/catalog", actor=A)
            self.assertNotIn(old, json.dumps(catalog))
            self.assertNotIn(pending, json.dumps(catalog))
            self.assertEqual(catalog["items"][0]["active"]["stdCode"], "2345-7")
            self.assertEqual(self.call("/standards/batch/view", dict(id=run["id"]))["id"], run["id"])
            self.call("/standards/review", review, A, 409)
        with narrowed("visits"):
            catalog = self.call("/standards/catalog", actor=A)
            self.assertNotIn(lab, json.dumps(catalog))
            self.assertEqual(catalog["features"]["retired"], before["features"]["retired"])
            self.assertTrue(terms()[pending]["pending"])
            self.assertFalse(catalog["features"]["runs"])
            self.call("/standards/batch/view", dict(id=run["id"]), status=404)
        self.assertEqual(self.call("/standards/catalog", actor=A), before)

    def test_department_hides_source_not_dictionary(self):
        self.start(self.key(), scope=dict(spaces.SCOPE, department="NEURO"))
        self.grant()
        before = self.call("/standards/catalog")["features"]["concepts"]
        self.assertIn("葡萄糖", before)
        code, diag = self.key(), self.key()
        self.upload(("CARD", diag, [code]))
        catalog = self.call("/standards/catalog")
        self.assertEqual(before, catalog["features"]["concepts"])
        self.assertNotIn(code, json.dumps(catalog))
        self.assertNotIn(diag, json.dumps(catalog))
        self.assertEqual([], catalog["items"])
        self.assertEqual([], self.call("/standards/catalog", actor=A)["items"])

    def test_lab_only_grant_requires_shifted_admission_and_sample(self):
        from app.incremental import FILE, _key

        start = dt.date.today() - dt.timedelta(days=200 + secrets.randbelow(300))
        end = start + dt.timedelta(days=1)
        self.start(self.key(), scope=dict(spaces.SCOPE, department="NEURO", start=str(start), end=str(end)))
        self.grant()
        rows = [",".join(EXTENDED)]
        stamp = dt.datetime.now(dt.timezone.utc).isoformat()
        visible, hidden = set(), set()
        for dept, admit, sample, allowed in (("NEURO", -1, 0, False), ("NEURO", 0, 2, False),
                                             ("CARD", 0, 1, False), ("NEURO", 0, 1, True), ("NEURO", 1, 1, True)):
            visit, patient, diag, code = (self.key() for _ in range(4))
            offset = compute_patient_empi(_key(self.tid, FILE, "PERSON", patient), self.tid)[2]
            admission = start + dt.timedelta(days=admit - offset)
            event = start + dt.timedelta(days=sample - offset)
            rows.append(f"{len(rows)},HIS,UPSERT,{visit},{visit},{patient},{admission},{dept},{diag},{diag},,,{stamp},,,,,,,")
            rows.append(f"{len(rows)},LIS,UPSERT,{self.key()},{visit},{patient},{event},,{code},葡萄糖,{80 + secrets.randbelow(80)},mg/dL,{stamp},血浆,己糖激酶法,,,,,")
            hidden.add(diag)
            (visible if allowed else hidden).add(code)
        self.apply_feed({"source": "CSV", "csv": "\n".join(rows)})
        for actor in (OP, A):
            catalog = self.call("/standards/catalog", actor=actor)
            self.assertEqual({t["localCode"]: t["count"] for t in catalog["items"]}, dict.fromkeys(visible, 1))
            self.assertFalse(any(code in json.dumps(catalog) for code in hidden))
            self.assertEqual([t["candidate"]["stdCode"] for t in catalog["items"]], ["2345-7"] * 2)

    def test_shared_code_counts_and_review(self):
        self.start(self.key(), scope=dict(spaces.SCOPE, department="NEURO"))
        self.grant()
        shared, visible, hidden = self.key(), self.key(), self.key()
        self.upload(("CARD", self.key(), [shared, hidden]), ("NEURO", self.key(), [shared, visible]))
        catalog = self.call("/standards/catalog")
        self.assertNotIn(hidden, json.dumps(catalog))
        terms = {t["localCode"]: t for t in catalog["items"] if t["domain"] == "MEASUREMENT_LIS"}
        self.assertEqual(set(terms), {shared, visible})
        partial = terms[shared]
        self.assertEqual(partial["count"], 1)
        self.assertTrue(partial["warning"])
        self.assertNotIn("candidate", partial)
        entry = dict(terms[visible]["candidate"], key=partial["key"], revision=0, basis="核对来源条件")
        self.call("/standards/submit", {"entries": [entry]}, status=409)
        self.submit_glucose(terms[visible])
        term = next(t for t in self.call("/standards/catalog", actor=A)["items"] if t["localCode"] == visible)
        self.assertTrue(term["canReview"])
        review = dict(entries=[dict(key=term["key"], revision=term["revision"])], decision="APPROVED", reason="独立核对")
        self.call("/standards/review", review, OP, 403)
        self.call("/standards/review", review, A)
        term = next(t for t in self.call("/standards/catalog")["items"] if t["localCode"] == visible)
        self.assertEqual(term["active"]["stdCode"], "2345-7")

    def test_department_change_hides_history_without_retiring_pending(self):
        self.start(self.key(), scope=dict(spaces.SCOPE, department="NEURO"))
        self.grant()
        moving, other = self.key(), self.key()
        rows = self.upload(("NEURO", self.key(), [moving]), ("NEURO", self.key(), [other]))
        terms = {t["localCode"]: t for t in self.call("/standards/catalog")["items"]}
        term = terms[moving]
        cfg = dict(mode="local", model=self.key(), base="http://127.0.0.1:1", key=self.key())
        with patch.object(model, "config", return_value=cfg):
            run = self.call("/standards/batch", dict(keys=[terms[other]["key"], term["key"]], aliases=False))
            self.assertEqual(len(self.call("/standards/batch/view", dict(id=run["id"]))["items"]), 2)
        self.submit_glucose(term)
        pending = next(t for t in self.call("/standards/catalog")["items"] if t["key"] == term["key"])
        for dept in ("CARD", "NEURO"):
            self.move_first(rows, dept)
            catalog = self.call("/standards/catalog", actor=A)
            if dept == "CARD":
                self.assertNotIn(moving, json.dumps(catalog))
                self.assertEqual([other], [t["localCode"] for t in catalog["items"]])
                self.assertFalse(catalog["features"]["runs"])
                self.call("/standards/batch/view", dict(id=run["id"]), status=404)
                with patch.object(model, "config", return_value=cfg), patch.object(model, "predict") as predict:
                    self.call("/standards/batch/next", dict(id=run["id"], key=terms[other]["key"]), status=409)
                    predict.assert_not_called()
                self.call("/standards/report", dict(keys=[term["key"]]), status=400)
                self.call("/standards/review", dict(entries=[dict(key=term["key"], revision=pending["revision"])],
                          decision="APPROVED", reason="独立核对"), A, 409)
            else:
                restored = next(t for t in catalog["items"] if t["key"] == term["key"])
                self.assertEqual(restored["pending"]["id"], pending["pending"]["id"])
                self.assertTrue(restored["canReview"])
                self.assertEqual([run["id"]], [r["id"] for r in catalog["features"]["runs"]])

    def test_renamed_source_outside_scope_cannot_leak_through_history(self):
        self.start(self.key(), scope=dict(spaces.SCOPE, department="NEURO"))
        self.grant()
        source, target = self.key(), self.key()
        rows = self.upload(("NEURO", self.key(), [source]))

        def term(code):
            return next(t for t in self.call("/standards/catalog")["items"] if t["localCode"] == code)

        def review(code, status):
            t = term(code)
            request = dict(entries=[dict(key=t["key"], revision=t["revision"])], decision="APPROVED", reason="独立核对")
            self.call("/standards/review", request, A, status)

        self.submit_glucose(term(source))
        review(source, 200)
        self.upload(("NEURO", self.key(), [target]), rows=rows)
        plan = dict(keys=[term(target)["key"]], rule=dict(DEFAULT, action="LEARN"))
        proof = self.call("/standards/trial", plan)["proof"]
        self.call("/standards/submit", dict(plan=dict(plan, proof=proof)))
        self.assertEqual(term(target)["pending"]["priorCode"], source)
        self.move_first(rows, "CARD")
        self.assertNotIn(source, json.dumps(self.call("/standards/catalog", actor=A)))
        self.assertEqual(term(target)["knowledge"]["state"], "CONFLICT")
        review(target, 409)
        self.move_first(rows, "NEURO")
        self.assertEqual(term(target)["pending"]["priorCode"], source)
        review(target, 200)


class ICD(dictionary.CatalogCase):

    def test_explicit_version_name_code_and_domain(self):
        terms = [dict(domain="CONDITION",rawName=name,localCode=code)
                 for code,name in (("Z000","合成诊断"), ("Z00.0","异名"), ("Z001","旧码"), ("Z00.0*","合成诊断"))]
        lib.exact_icd(terms, "ICD-10-CN@test")
        self.assertEqual(terms[0]["candidate"]["stdCode"],"Z00.0")
        partial = dict(terms[0], scopePartial=True)
        partial.pop("candidate")
        lib.exact_icd([partial], "ICD-10-CN@test")
        self.assertNotIn("candidate", partial)
        self.assertTrue(terms[1]["caution"])
        self.assertTrue(all("candidate" not in t for t in terms[1:]))
        with self.assertRaises(RequestError):
            lib.exact_icd(terms, "LOINC@test")
