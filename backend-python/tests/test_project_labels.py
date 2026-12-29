"""项目展示只注释已选字段，冻结行与受控导出保持原值。"""
import json
import unittest
from unittest.mock import patch

from app import mimic_loinc, project_labels
from test_project_spaces import ProjectCase, PICK, VISIT, LAB, VIEW

GLUCOSE = dict(localCode="50931", unitStd="mg/dL", loincCode="2345-7", valueAsNumber=0)
MAPPING = dict(id=7, system="LOINC", version="2.83", stdCode="2345-7", editionId=mimic_loinc.EDITION,
               sha256=mimic_loinc.TERMS, reviewHash=mimic_loinc.DECISIONS)


def display(row=GLUCOSE, mapping=MAPPING, source="batch_ML2", *, extra=None):
    data = {"rows": [row]}
    entry = {"_mappingRevisions": [7], "_selected": {source: row, **(extra or {})}}
    basis = {"batches": ["batch"], "mappings": [mapping]}
    return project_labels.page({"domain": "labs", "fields": list(row)}, data, [entry], basis)


class ProjectLabels(unittest.TestCase):
    def test_code_alone_or_unverified_mapping_never_receives_a_name(self):
        self.assertEqual(display(), {"labels": [{"localCode": "血糖（葡萄糖）"}]})
        self.assertFalse(display({"localCode": "50931"}))
        for key in MAPPING:
            with self.subTest(key=key):
                self.assertFalse(display(mapping={k: v for k, v in MAPPING.items() if k != key}))
                self.assertFalse(display(mapping={**MAPPING, key: "wrong"}))
        for change in (dict(localCode="50912"), dict(unitStd="mmol/L"), dict(loincCode="2160-0"),
                       dict(localItemName="Other"), dict(localItemName=""), dict(loincStdName="Other")):
            self.assertFalse(display({**GLUCOSE, **change}))
        for source in ("batch_L1_1", "foreign_ML2", "batch_MLx"):
            self.assertFalse(display(source=source))
        self.assertFalse(display(extra={"foreign_ML1": GLUCOSE}))
        self.assertFalse(display(extra={"batch_ML3": dict(GLUCOSE, localCode="50912")}))
        with patch.object(mimic_loinc, "read", side_effect=ValueError("核对表不符")):
            self.assertFalse(display())

    def test_same_code_same_name_requires_the_right_origin_and_page(self):
        row = dict(localCode="50931", localItemName="Glucose")
        spec = dict(domain="labs", fields=list(row))
        entries = [{"_selected": {key: row}} for key in ("batch_ML1", "batch_L1_1", "batch_ML2")]
        data = dict(rows=[row], size=1, page=2)
        self.assertFalse(project_labels.page(spec, data, entries, {"batches": ["batch"]}))
        data["page"] = 3
        self.assertEqual(project_labels.page(spec, data, entries, {"batches": ["batch"]}),
                         {"labels": [{"localItemName": "血糖（葡萄糖）"}]})
        self.assertFalse(project_labels.page(dict(spec, fields=["localCode"]), data, entries, {"batches": ["batch"]}))

    def test_translated_result_requires_the_selected_source_text(self):
        row = dict(localCode="52033", localItemName="Specimen Type", valueAsConcept="ART.")
        result = display(row)["labels"][0]
        self.assertEqual(result["valueAsConcept"], "动脉血")
        self.assertEqual(row["valueAsConcept"], "ART.")
        self.assertNotIn("valueAsConcept", display(dict(row, valueAsConcept=None))["labels"][0])
        self.assertFalse(display(row, source="batch_L1_1"))

    def test_diagnosis_requires_the_exact_selected_title(self):
        spec = dict(domain="visits", fields=["primaryIcd10Code", "primaryIcd10Name"])
        row = dict(primaryIcd10Code="TEST", primaryIcd10Name="Example")
        with patch.dict(project_labels.names.DIAGNOSES, {"Example": "示例"}):
            self.assertEqual(project_labels.page(spec, dict(rows=[row, dict(row, primaryIcd10Name="Example 2")])),
                             {"labels": [{"primaryIcd10Name": "示例"}, {}]})
            self.assertFalse(project_labels.page(dict(spec, fields=["primaryIcd10Code"]), dict(rows=[row])))

    def test_only_known_selected_image_fields_and_no_diagnosis_guess(self):
        spec = dict(domain="images", fields=["modalityCode", "bodyPartStdName"])
        data = dict(rows=[dict(modalityCode="MR", bodyPartStdName="CHEST", lateralityStd="LEFT"),
                          dict(modalityCode="?", bodyPartStdName="local")])
        self.assertEqual(project_labels.page(spec, data),
                         {"labels": [{"modalityCode": "磁共振", "bodyPartStdName": "胸部"}, {}]})
        self.assertFalse(project_labels.page(dict(domain="visits", fields=["primaryIcd10Code"]),
                                             dict(rows=[dict(primaryIcd10Code="R91.100")])))


class PreviewAndVersion(ProjectCase):
    def test_labels_cannot_be_supplied_or_exported(self):
        fields = ["localCode", "localItemName", "valueAsNumber", "unitStd", "loincCode"]
        self.start(scope={"fields": {"labs": fields}})
        self.grant()
        self.apply(VISIT, LAB.replace("S1,合成检验,0,mg/dL", "718-7,Haemoglobin,0,g/dL"))
        self.govern()
        cohort = self.act("cohort", name="检验核对", criteria={"domain": "labs"})["id"]
        spec = dict(PICK, fields=fields)
        forged = {"labels": [{"localCode": "伪造"}], "basis": {"mappings": [MAPPING]}}
        preview = self.act("preview-extract", cohortId=cohort, selection=spec, **forged)
        self.assertEqual(preview["labels"][0]["localItemName"], "血红蛋白")
        self.assertNotIn("localCode", preview["labels"][0])
        key = self.freeze(cohort, selection=spec)
        self.publish(key)
        with patch("app.snapshots.basis", side_effect=AssertionError("不能重查映射")):
            page = self.call("/projects/content", {"datasetId": key, **forged}, VIEW)
        self.assertEqual(page["labels"], preview["labels"])
        self.assertEqual(page["rows"], preview["rows"])
        self.assertEqual(page["fields"], fields)
        row, = page["rows"]
        self.assertEqual(row["localItemName"], "Haemoglobin")
        self.assertEqual(row["valueAsNumber"], 0)
        self.assertEqual(json.loads(self.call(self.approve(key), {}, VIEW)), row)
