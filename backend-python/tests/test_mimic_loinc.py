"""Offline lookup integrity and the existing HTTP review boundary, using synthetic rows."""
import csv
import hashlib
import io
import unittest
from unittest.mock import patch

import test_research_governance as gov
from app import mimic_loinc as profile
from app.lab_reference import valid_loinc
from test_research_governance import A, ADMIN, OP, VIEW


class MimicReview(unittest.TestCase):
    api = gov.ResearchApiTests.api

    def setUp(self):
        gov.ResearchApiTests.setUp(self)
        with self.svc.db.session() as conn:
            for ident, unit in (("LAB_001", "g/dL"), ("LAB_005", "%")):
                conn.execute("""UPDATE raw_labs SET local_code='51249',local_name='MCHC',unit=?,
                    source_record_id='MIMIC_IV:'||lab_id,loinc_code='',loinc_std_name='' WHERE lab_id=?""", (unit, ident))
        store = self.svc.db.upload_store
        self.folder = store.root / gov.DEFAULT_TENANT_ID / "BATCH_SEED_001"
        self.folder.mkdir(parents=True, exist_ok=True)
        pins = {}
        for filename in profile.ORIGINALS:
            raw = filename.encode()
            store.write(self.folder / filename, raw)
            pins[filename] = hashlib.sha256(raw).hexdigest()
        self.enterContext(patch.object(profile, "ORIGINALS", pins))
        read = profile.read

        def synthetic(name, digest):
            for row in read(name, digest):
                if row.get("itemid") == "51249":
                    row["count"] = "1"
                yield row

        self.enterContext(patch.object(profile, "read", synthetic))

    def terms(self):
        return {t["unit"]: t for t in self.api(OP, "/standards/catalog")["items"] if t["localCode"] == "51249"}

    def test_prepared_csv_requires_verified_pair_and_attested_files(self):
        terms = self.terms()
        ready, held = terms["g/dL"], terms["%"]
        self.assertEqual(ready["candidate"]["stdCode"], "28540-3")
        self.assertNotIn("candidate", held)
        self.assertIn("不能直接", held["assessment"]["reason"])
        payload = {"prepared": True, "keys": [ready["key"]]}
        sheet = self.api(OP, "/standards/template", payload)
        self.assertEqual(self.api(OP, "/standards/preview", {"csv": sheet["text"]})["rows"], 1)
        self.api(OP, "/standards/template", {**payload, "keys":[held["key"]]}, status=409)
        self.api(VIEW, "/standards/template", payload, status=403)
        self.api(OP, "/standards/preview", {"csv": sheet["text"].replace("28540-3", "786-4")}, status=409)
        (self.folder / "labevents.csv.gz").write_bytes(b"incomplete")
        self.assertFalse(any("assessment" in t for t in self.terms().values()))
        self.api(OP, "/standards/submit", {"csv": sheet["text"]}, status=409)

    def test_recheck_at_approval_preserves_user_basis(self):
        r = self.terms()["g/dL"]
        value = dict(r["candidate"], key=r["key"], revision=0, basis="另附核对意见")
        for field in ("stdName", "version", "sha256", "reviewHash"):
            self.api(OP, "/standards/submit", {"entries":[{**value, field:"changed"}]}, status=409)
        self.api(ADMIN, "/standards/submit", {"entries":[value]})
        entry = self.terms()["g/dL"]
        self.assertEqual(entry["pending"]["basis"], value["basis"])
        decision = dict(entries=[dict(key=entry["key"], revision=entry["revision"])], decision="APPROVED", reason="已核对")
        self.api(ADMIN, "/standards/review", decision, status=403)
        with patch.object(profile, "DECISIONS", "changed"):
            self.api(A, "/standards/review", decision, status=409)
            self.assertNotIn("active", self.terms()["g/dL"])
        self.api(A, "/standards/review", decision)
        self.api(A, "/standards/review", decision, status=409)
        report = self.api(OP, "/standards/report", {"keys":[t["key"] for t in self.terms().values()]})
        result = {r["单位"]: r for r in csv.DictReader(io.StringIO(report["text"]))}
        self.assertEqual(result["g/dL"]["标准码"],"28540-3")
        self.assertEqual(result["%"]["拟用 LOINC"],"")
        self.assertEqual(result["%"]["核对结论"],"待复核")

    def test_cannot_extend_checked_code_to_a_different_unit(self):
        terms = self.terms()
        ready, held = terms["g/dL"], terms["%"]
        entries = [dict(ready["candidate"], key=t["key"], revision=0) for t in (ready, held)]
        self.api(OP, "/standards/submit", {"entries": entries}, status=409)
        self.assertFalse(any(t["history"] for t in self.terms().values()))
        self.api(OP, "/standards/submit", {"entries": entries[:1]})
        self.api(OP, "/standards/submit", {"entries": entries[:1]}, status=409)
        item = self.terms()["g/dL"]
        with patch.object(profile, "TERMS", "changed"):
            review = {"entries": [{"key": item["key"], "revision": item["revision"]}],
                      "decision": "APPROVED", "reason": "核对原件"}
            self.api(A, "/standards/review", review, status=409)
            self.api(A, "/standards/review", {**review, "decision": "REJECTED"})
        self.api(OP, "/standards/template", {"prepared": True, "keys": [item["key"]]}, status=409)

    def test_same_label_from_another_channel_has_no_profile(self):
        r = self.terms()["g/dL"]
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET source_record_id='HIS:OTHER' WHERE lab_id='LAB_001'")
        self.assertNotIn("assessment", self.terms()["g/dL"])
        self.api(OP, "/standards/submit", {"entries":[dict(r["candidate"], key=r["key"], revision=0)]}, status=409)


class ReviewData(unittest.TestCase):
    def test_reference_and_target_are_distinct(self):
        source = list(profile.read("mimic_loinc.csv", profile.DECISIONS))
        refs = {r["LOINC_NUM"]:r for r in profile.read("loinc_2_83.csv", profile.TERMS)}
        self.assertEqual(len({(r["itemid"],r["unit"]) for r in source}), 50)
        self.assertEqual(sum(int(r["count"]) for r in source), 65978)
        self.assertTrue(all(valid_loinc(c) for c in refs))
        used = [r for r in source if r["target"]]
        self.assertEqual((len(used),sum(int(r["count"]) for r in used)),(36,49843))
        for r in source:
            self.assertTrue(r["reason"])
            if r["reference"]:
                self.assertIn(r["reference"], refs)
            if r["target"]:
                self.assertEqual(refs[r["target"]]["STATUS"], "ACTIVE")
        # A less specific count code can remove only the unsupported method.
        broad = [r for r in used if r["target"] != r["reference"] and r["itemid"] != "52172"]
        self.assertEqual(len(broad), 11)
        for row in broad:
            old, new = refs[row["reference"]], refs[row["target"]]
            for field in ("COMPONENT", "PROPERTY", "TIME_ASPCT", "SYSTEM", "SCALE_TYP", "EXAMPLE_UCUM_UNITS"):
                self.assertEqual(old[field], new[field], row["itemid"])
            self.assertEqual((old["METHOD_TYP"], new["METHOD_TYP"]), ("Automated count", ""))
        by_code = {r["itemid"]: r for r in source}
        self.assertEqual(by_code["52172"]["target"], "115742-9")
        self.assertEqual(refs[by_code["52172"]["reference"]]["STATUS"],"DEPRECATED")
        self.assertFalse(by_code["50954"]["target"])
        self.assertEqual(refs[by_code["50954"]["reference"]]["STATUS"],"DISCOURAGED")
        self.assertNotEqual(by_code["50971"]["target"], by_code["50822"]["target"])
        self.assertNotEqual(by_code["50893"]["target"], by_code["50808"]["target"])
