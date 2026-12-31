import csv
import io
import hashlib
from argparse import Namespace
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_research_governance as gov
from test_research_governance import A, OP, VIEW
from app import terminology

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from terminology_data import SCHEMA, approved_file, build, clinical, install


class DictionaryCase(unittest.TestCase):
    api = gov.ResearchApiTests.api
    setUp = gov.ResearchApiTests.setUp

    def lab_book(self, rows):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "dictionary.db"
        self.enterContext(patch.object(terminology, "DATABASE", self.file))
        self.assertEqual(self.api(OP, "/standards/editions"), [])
        db = sqlite3.connect(self.file)
        self.addCleanup(db.close)
        with db:
            db.executescript(SCHEMA)
            self.digest = self.add(db, "LOINC", "MEASUREMENT_LIS",
                                   "LOINC_NUM,LONG_COMMON_NAME,STATUS,SYSTEM,EXAMPLE_UCUM_UNITS,METHOD_TYP\n" + rows)
        self.db = db

    def add(self, db, system, domain, data):
        raw = data.encode()
        digest = hashlib.sha256(raw).hexdigest()
        install(db, system, "test", "合成词表", domain, "test", digest, approved_file(raw, system))
        return digest

    def source(self, code, name):
        # 临时夹具只为指定原码提供无来源声明、可追溯的原始检测条件。
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET loinc_code='',loinc_std_name='',local_name=? WHERE local_code=?",
                       (name, code))
            db.execute("""INSERT INTO intake_lab_rows(tenant_id,lab_id,batch_id,source_row,digest,context,source_table)
                       SELECT tenant_id,lab_id,batch_id,rowid,lab_id,'{"specimen_type":"血清","method":"酶法"}',1
                       FROM raw_labs WHERE local_code=?""", (code,))


class CatalogCase(DictionaryCase):
    def setUp(self):
        super().setUp()
        self.lab_book("2345-7,合成检验,ACTIVE,血清,mg/dL,酶法\n"
                      "12345-5,不同检验,ACTIVE,血清,mg/dL,酶法\n"
                      "1111-4,合成检验,ACTIVE,血清,mmol/L,酶法\n"
                      "2039-6,合成检验,ACTIVE,血浆,mg/dL,酶法\n"
                      "1558-6,合成检验,ACTIVE,血清,mg/dL,比色法")
        with self.db:
            self.add(self.db, "ICD-10-CN", "CONDITION", "code,name,status\nZ00.0,合成诊断,ACTIVE\nZ00.1,旧码,RETIRED")
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET local_code='TEST_LAB' WHERE lab_id='LAB_007'")
        self.source("TEST_LAB", "合成检验")


class TermTests(CatalogCase):
    def lab(self):
        return next(t for t in self.api(OP, "/standards/catalog")["items"] if t["localCode"] == "TEST_LAB")

    def term(self, domain):
        return next(t for t in self.api(OP, "/standards/catalog")["items"] if t["domain"] == domain)

    def test_local_file_atomic_install(self):
        path = self.file.with_name("item.csv")
        cfg = Namespace(file=path, clinical=False, issuer="合成测试", system="ICD-9-CM-3-CN", version="local",
                        valid_from=None, valid_until=None)
        head = "code,name,status,replaced_by\n"
        valid = head + "00.11,合成术式,ACTIVE,\n00.22,旧术式,RETIRED,00.11\n"

        def load(data, sha=None):
            path.write_text(data)
            cfg.sha256 = sha or hashlib.sha256(data.encode()).hexdigest()
            build(cfg, self.file)

        with self.assertRaises(ValueError):
            load(valid, "0" * 64)
        with self.assertRaises(ValueError):
            load(valid.replace("RETIRED,00.11", "RETIRED,00.55"))
        with self.assertRaises(sqlite3.IntegrityError):
            load(valid + "0011,合成重复,ACTIVE,\n")
        self.assertEqual(len(terminology.editions()), 2)
        load(valid)
        load(valid)
        with self.assertRaises(ValueError):
            load(valid.replace("合成术式", "更改"))
        result = terminology.search({"editionId": "ICD-9-CM-3-CN@local", "query": "0011"})
        self.assertEqual(result["items"][0]["name"], "合成术式")

    def test_combination_supplement_and_historical_terms_are_lookup_only(self):
        import openpyxl
        book = openpyxl.Workbook()
        ws = book.active
        ws.title = "2.0"
        ws.append(["主要编码", "附加编码", "疾病名称"])
        ws.append(["A00.001", "", "合成主码"])
        ws.append(["T01.004†", "T02.0*", "合成组合"])
        ws.append(["", "M99999/1", "合成附加"])
        retired = book.create_sheet("停用")
        retired.append(["主码", "附加码", "名称", "说明", "替代"])
        retired.append(["A00.002", "", "合成旧码", "停用并入", "A00.001"])
        buf = io.BytesIO()
        book.save(buf)
        book.close()
        raw = buf.getvalue()
        digest = hashlib.sha256(raw).hexdigest()
        with self.db:
            install(self.db, "ICD-10-CN", "paired", "合成词表", "CONDITION", "test", digest, clinical(raw, "2.0"), 4)
        key = "ICD-10-CN@paired"
        def find(query):
            return terminology.search({"editionId": key, "query": query})["items"][0]
        self.assertEqual(find("t020")["additional"], "T02.0*")
        self.assertEqual(find("T01004")["status"], "PAIRED")
        self.assertEqual(find("A00002")["replacedBy"], "A00.001")
        entry = dict(key=self.term("CONDITION")["key"], revision=0, editionId=key, sha256=digest, basis="模拟")
        for code in ("T01.004", "T01.004†", "M99999/1", "A00.002", "A00.001*"):
            self.api(OP, "/standards/submit", {"entries": [{**entry, "stdCode": code}]}, status=400)
        self.api(OP, "/standards/submit", {"entries": [{**entry, "stdCode": "A00001"}]})
        self.assertEqual(self.term("CONDITION")["pending"]["stdName"], "合成主码")

    def test_pinned_review(self):
        self.api(VIEW, "/standards/editions", status=403)
        key = "ICD-10-CN@test"
        result = self.api(A, "/standards/search", {"editionId": key, "query": "z000"})
        self.assertEqual(result["items"][0]["code"], "Z00.0")
        self.assertEqual(self.api(OP, "/standards/search", {"editionId": key, "query": "合成"})["total"], 1)
        term = self.term("CONDITION")
        entry = dict(key=term["key"], revision=0, stdCode="Z000", stdName="伪造名称", editionId=key,
                     basis="模拟检查", sha256=result["edition"]["sha256"])
        for change in (dict(sha256="fake"), dict(stdCode="Z001"), dict(stdCode="X00"),
                       dict(key=self.lab()["key"])):
            status = 409 if "sha256" in change else 400
            self.api(OP, "/standards/submit", {"entries": [{**entry, **change}]}, status=status)
        self.api(OP, "/standards/submit", {"entries": [entry]})
        pending = self.term("CONDITION")["pending"]
        self.assertEqual(pending["stdName"], "合成诊断")
        review = dict(entries=[dict(key=term["key"], revision=pending["id"])], reason="测试核对", decision="APPROVED")
        with self.db:
            self.db.execute("UPDATE terms SET name='changed' WHERE normalized='Z000'")
        self.api(A, "/standards/review", review, status=409)
        self.api(A, "/standards/review", {**review, "decision": "REJECTED"})
        with self.assertRaises(ValueError):
            self.add(self.db, "ICD-10-CN", "CONDITION", "code,name,status\nZ00.0,改名,ACTIVE")

    def test_lab_context(self):
        term = self.lab()
        key = "LOINC@test"
        result = self.api(OP, "/standards/search", {"editionId": key, "query": "2345-7"})
        self.assertEqual(result["items"][0]["unit"], "mg/dL")
        entry = dict(key=term["key"], revision=0, stdCode="2345-7", editionId=key,
                     basis="合成对照项", sha256=result["edition"]["sha256"])
        self.api(OP, "/standards/submit", {"entries": [entry]})
        pending = self.lab()["pending"]
        self.assertEqual(pending["conditionProof"], term["conditionProof"])
        self.api(A, "/standards/review", dict(entries=[dict(key=term["key"], revision=pending["id"])],
                                             reason="测试核对", decision="APPROVED"))
        active = self.lab()["active"]
        report = self.api(A, "/standards/report", {"keys": [term["key"]]})["text"]
        self.assertIn("已核实", report)
        self.assertIn(key, report)
        self.api(VIEW, "/standards/report", {"keys": [term["key"]]}, status=403)
        self.assertEqual((active["standardUnit"], active["specimen"], active["method"]), ("mg/dL", "血清", "酶法"))

    def test_lab_code_requires_exact_loinc_syntax(self):
        term = self.lab()
        for code in ("2345-6", "234.5-7"):
            entry = dict(key=term["key"], revision=0, stdCode=code, editionId="LOINC@test",
                         basis="异常编码", sha256=self.digest)
            self.api(OP, "/standards/submit", {"entries": [entry]}, status=400)

    def test_lab_rejects_conflicting_or_changed_conditions(self):
        term = self.lab()
        entry = dict(key=term["key"], revision=0, stdCode="2345-7", editionId="LOINC@test",
                     basis="条件核对", sha256=self.digest)
        for field, code, status in (("名称", "12345-5", 409), ("单位", "1111-4", 409),
                                    ("标本", "2039-6", 400), ("方法", "1558-6", 400)):
            with self.subTest(field=field):
                self.api(OP, "/standards/submit", {"entries": [{**entry, "stdCode": code}]}, status=status)
        self.api(OP, "/standards/submit", {"entries": [entry]})
        with self.svc.db.session() as db:
            db.execute("""UPDATE intake_lab_rows SET context=json_set(context,'$.method','比色法')
                          WHERE lab_id='LAB_007'""")
        changed = self.lab()
        self.assertNotEqual(changed["conditionProof"], changed["pending"]["conditionProof"])
        review = dict(entries=[dict(key=term["key"], revision=changed["revision"])], reason="重新核对", decision="APPROVED")
        self.api(A, "/standards/review", review, status=409)
        self.api(A, "/standards/review", {**review, "decision": "REJECTED"})

    def test_expired_reference_and_successor(self):
        key = "ICD-10-CN@test"
        with self.db:
            self.db.execute("UPDATE editions SET validUntil='2000-01-01' WHERE id=?", (key,))
            self.db.execute("UPDATE terms SET replacedBy='Z00.0' WHERE normalized='Z001'")
        result = self.api(A, "/standards/search", {"editionId": key, "query": "Z001"})
        self.assertEqual(result["items"][0]["replacedBy"], "Z00.0")
        self.assertFalse(result["edition"]["available"])
        entry = dict(key=self.term("CONDITION")["key"], revision=0, stdCode="Z00.0", editionId=key,
                     basis="禁止过期项", sha256=result["edition"]["sha256"])
        self.api(OP, "/standards/submit", {"entries": [entry]}, status=400)

    def test_repeat_batch_is_only_a_suggestion(self):
        from app.standards import suggest
        term = {"domain": "CONDITION", "rawName": "模拟测试", "localCode": "TEST", "unit": ""}
        approved = {**term, "active": {"editionId": "A", "stdCode": "1", "stdName": "N", "version": "V1", "id": 3}}
        later = {**term, "batchId": "B2"}
        different = {**later, "unit": "test"}
        suggest({"1": approved, "2": later, "3": different})
        self.assertEqual(later["prior"]["id"], 3)
        self.assertNotIn("active", later)
        self.assertNotIn("prior", different)

    def test_csv_pins_the_actual_term(self):
        term = self.term("CONDITION")
        template = self.api(OP, "/standards/template", {"keys": [term["key"]]})["text"]
        rows = list(csv.reader(io.StringIO(template)))
        rows[1][-4:] = ["Z000", "", "ICD-10-CN@test", "核对来源"]

        def check(status):
            data = io.StringIO()
            csv.writer(data).writerows(rows)
            return self.api(OP, "/standards/preview", {"csv": data.getvalue()}, status=status)

        proposal = check(200)["entries"][0]
        self.assertEqual(proposal["stdName"], "合成诊断")
        self.assertEqual(len(proposal["sha256"]), 64)
        rows[1][-3] = "伪造名称"
        check(400)
        rows[1][-2] = "ICD-10-CN@unknown"
        check(400)
        self.api(OP, "/standards/submit", {"entries": [proposal]})
        self.assertEqual(self.term("CONDITION")["pending"]["stdCode"], "Z00.0")
