"""按来源、项目、单位核对，演示输入均为合成词条。"""
import unittest

from app import lab_units, mapping_library, quality_checks
from app.clinical_labels import MIMIC


def lab(item, unit="", **fields):
    return dict(localCode=item, localItemName=MIMIC[item][0], unitStd=unit, mimic=True, **fields)


class LabUnits(unittest.TestCase):
    def check(self, row, state, code=""):
        original = dict(row)
        result = lab_units.assess(row)
        self.assertEqual(row, original)
        self.assertEqual((result["state"], result["code"]), (state, code), row)
        self.assertTrue(result["basis"].strip())

    def test_common_codes_and_aliases(self):
        self.assertIs(mapping_library.UNITS, lab_units.UNITS)
        for raw, code in lab_units.UNITS.items():
            self.assertEqual(mapping_library.ucum(raw), code)
            self.assertEqual(mapping_library.ucum(code), code)
            self.check(dict(unitStd=raw), "exact" if raw == code else "alias", code)
        for raw, code in [(" µg/dL ", "ug/dL"), ("μIU/mL", "u[IU]/mL"), ("mIU/mL", "m[IU]/mL"),
                          ("mm/hr", "mm/h"), ("mOsm/kg", "mosm/kg"), ("#/hpf", "/[HPF]"),
                          ("#/lpf", "/[LPF]"), ("#/μL", "/uL"), ("10^3/µL", "10*3/uL")]:
            self.check(dict(unitStd=raw, valueAsNumber=0), "alias", code)
        for raw in ["MG/DL", "mG/dL", "mg /dL", "units", "K/uL", "m/uL", "M/uL", "Ratio", "GPL"]:
            self.assertEqual(mapping_library.ucum(raw), "")
            self.check(dict(unitStd=raw), "unmapped")
        self.assertNotEqual(mapping_library.ucum("IU/L"), mapping_library.ucum("U/L"))

    def test_empty_units_need_item_identity(self):
        for blank in (None, "", " ", "-", "—", "N/A", "unknown", "未提供"):
            for item in ("51237", "51498", "51626"):
                row = lab(item, blank, valueAsNumber=0, measurementId="BATCH_EXAMPLE_ML1")
                self.check(row, "dimensionless", "1")
                for diff in (dict(mimic=False), dict(mimic="true"), dict(mixed=True), dict(localCode="X"),
                             dict(localItemName="INR"), dict(localItemName=row["localItemName"] + " test")):
                    self.check({**row, **diff}, "uncertain")
            for item in ("50825", "50819", "50826"):
                self.check(lab(item, blank), "missing")
            for item in ("50934", "50947", "51678", "50823"):
                self.check(lab(item, blank), "uncertain")
        self.check({}, "uncertain")
        self.check(dict(localCode="51237", localItemName="INR(PT)", loincCode="6301-6"), "uncertain")
        self.check(lab("51237", "1"), "exact", "1")
        self.check(lab("50825", "℃"), "alias", "Cel")
        self.check(lab("51498", "unknown-unit"), "unmapped")
        self.check(dict(localCode="JY_FPG", localItemName="空腹血糖"), "missing")
        self.check(dict(localCode="JY_HBA1C", localItemName="其他"), "uncertain")

    def test_source_aliases_do_not_cross_items_or_become_approvals(self):
        for (item, name, unit), (code, _) in lab_units.ALIASES.items():
            row = lab(item, unit, valueAsNumber=None)
            self.assertEqual(row["localItemName"], name)
            self.check(row, "alias", code)
            for diff in (dict(mimic=False), dict(mixed=True), dict(localCode="X"), dict(localItemName="test")):
                self.check({**row, **diff}, "unmapped")
        self.check(lab("51265", "K/uL"), "alias", "10*3/uL")
        self.check(lab("50820", "units"), "alias", "[pH]")
        self.check(lab("50915", "ng/mL FEU"), "alias", "ng{FEU}/mL")
        for item, unit in [("51279", "m/uL"), ("51282", "m/uL"), ("51265", "m/uL"), ("50820", "K/uL"),
                           ("51099", "Ratio"), ("50892", "U/mL"), ("50934", "U"), ("50947", "U"), ("51678", "U")]:
            self.check(lab(item, unit, valueAsNumber=1.0), "unmapped")

    def test_unit_rule_reuse_keeps_source_item_and_result_separate(self):
        row = dict(localCode="51265", localItemName="Platelet Count", unitStd="K/uL",
                   measurementId="m", valueAsNumber=0)
        context = {"mimicLabs": {"m": True}}
        check = quality_checks.classify
        self.assertEqual(check("LAB-UCUM", row, context), ("missed", "alias"))
        for change in (dict(measurementId="local"), dict(mixed=True), dict(localItemName="other"),
                       dict(localCode="X"), dict(unitStd="m/uL")):
            self.assertEqual(check("LAB-UCUM", dict(row, **change), context), ("hits", "unmapped"))
        self.assertEqual(check("LAB-UCUM", dict(row, valueAsNumber=None), context), ("inapplicable", "empty"))
        self.assertEqual(check("LAB-UCUM", row, context), ("missed", "alias"))

    def test_terms_keep_raw_units_and_reviewed_mappings(self):
        terms = {item: dict(domain="MEASUREMENT_LIS", localCode=item, rawName=MIMIC[item][0], unit=unit,
                            mimic=True, active=dict(stdCode="existing"), history=[{"id": 12}])
                 for item, unit in (("51237", ""), ("51279", "m/uL"), ("51265", "K/uL"), ("50820", "units"))}
        raw = {i: t["unit"] for i, t in terms.items()}
        mapping_library.annotate(terms)
        self.assertEqual([t["ucum"] for t in terms.values()], ["", "", "10*3/uL", "[pH]"])
        for item, t in terms.items():
            self.assertEqual(t["unit"], raw[item])
            self.assertEqual(t["unitAssessment"], lab_units.assess(lab(item, raw[item])))
            self.assertEqual(t["active"], {"stdCode": "existing"})
            self.assertEqual(t["history"], [{"id": 12}])
            self.assertNotIn("candidate", t)
