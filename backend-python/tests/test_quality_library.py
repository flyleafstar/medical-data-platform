"""通用检查与项目级启停。用真实接入、执行留存和复核接口核对各处统计。"""
import io
import unittest
from unittest.mock import patch

from PIL import Image

from app import quality_advisor
from app.batch_evidence import Evidence
from app.fusion_service import timeline_report
from app.quality_checks import CHECKS, classify, preview, supported
from app.quality_library import GENERAL
from app.quality_reasons import explanation
from test_intake_review import ADMIT, STAY, LABS, request
from test_project_spaces import A, VIEW, ProjectCase

WINDOW = dict(visitType="INPATIENT", stay=("2025-01-01", "2025-01-03"))
VOLUME = dict(hasPixels=True, modalityCode="CT", instanceSliceCount=2)
LAB = dict(measurementId="lab", valueAsNumber=0, rangeLow=None, rangeHigh=None)


class Library(unittest.TestCase):
    def test_timeline_report_needs_an_unambiguous_study(self):
        method = "STUDY_TIMELINE"
        image = dict(batchId="a", alignmentSource=method, studyInstanceUid="1", studyDateShifted="2025-01-03", hasPixels=True)
        note = dict(batchId="a", sectionStdCode="FINDINGS", docDateShifted="2025-01-03")
        self.assertIs(timeline_report("a", method, [image, image], [note]), note)
        self.assertIsNone(timeline_report("a", method, [image], [note, note]))
        self.assertIsNone(timeline_report("a", method, [image, dict(image, studyInstanceUid="2")], [note]))
        self.assertIsNone(timeline_report("a", method, [image], [dict(note, batchId="b")]))
        self.assertIsNone(timeline_report("a", "SAME_DAY_STUDY", [image], [note]))

    def test_all_checks_explain_positive_and_negative(self):
        cases = {
            "HIS-ADMIT": ({}, dict(anchorEventDate="2025-01-01")),
            "HIS-DISCHARGE": ({}, {}),
            "HIS-TYPE": (dict(visitTypeStd="未知"), dict(visitTypeStd="OUTPATIENT")),
            "HIS-DEPT": (dict(deptName="未提供"), dict(deptName="内科")),
            "HIS-DIAG-NAME": (dict(localDiagName="未提供诊断"), dict(localDiagName="感冒")),
            "LAB-CODE": ({}, dict(localCode="NA")),
            "LAB-NAME": (dict(localItemName="未命名检验项"), dict(localItemName="钠")),
            "LAB-DATE": ({}, dict(measureTimeShifted="2025-01-03")),
            "LAB-STAY": (dict(measureTimeShifted="2024-12-31"), dict(measureTimeShifted="2025-01-01")),
            "LAB-REFERENCE": (LAB, dict(LAB, rangeLow=0)),
            "LAB-NUMERIC": (dict(LAB, valueAsConcept="1"), dict(LAB, valueAsConcept="0.00")),
            "PACS-DATE": ({}, dict(studyDateShifted="2025-01-01")),
            "PACS-BODY": (dict(bodyPartStdName="未特指部位"), dict(bodyPartStdName="胸部")),
            "PACS-REPORT": ({}, dict(findings="已提供")),
            "PACS-PIXEL": (VOLUME, dict(VOLUME, pixelCopyId="verified")),
            "PACS-FRAMES": (dict(hasPixels=True), dict(hasPixels=True, instanceSliceCount=1)),
            "PACS-THICKNESS": (dict(VOLUME, sliceThicknessMm=-1), dict(VOLUME, sliceThicknessMm=2.0)),
            "EMR-DATE": ({}, dict(docDateShifted="2025-01-01")),
            "EMR-SECTION": (dict(sectionStdCode="NOTE"), dict(sectionStdCode="FINDINGS")),
            "EMR-PAGES": (dict(noteDomain="EMR_PDF"), dict(noteDomain="EMR_PDF_OCR", pdfPages=1)),
            "EMR-CONTENT": (dict(deidCleanText="[NAME_REDACTED]，___"), dict(deidCleanText="阴性")),
            "PATH-SIZE": (dict(widthPx=1, heightPx=0), dict(widthPx=1, heightPx=2)),
            "PATH-PAGE": (dict(pageNumber=0, pageCount=1), dict(pageNumber=2, pageCount=2)),
            "PATH-SCALE": (dict(tiled=True, scaled=False), dict(tiled=True, scaled=True)),
        }
        self.assertEqual(cases.keys(), GENERAL.keys())
        self.assertFalse(preview([], codes=cases))
        for code, (bad, good) in cases.items():
            self.assertFalse(supported(code + "@S1"))
            ctx = dict(WINDOW, stay=("2025-01-01", "")) if code == "HIS-DISCHARGE" else WINDOW
            for (group, reason), expected in [(classify(code, bad, ctx), "hits"), (classify(code, good, WINDOW), "missed")]:
                self.assertEqual(group, expected, code)
                self.assertTrue(all(explanation(code, reason)), code)

    def test_boundaries_and_ambiguous_records(self):
        for code, row, ctx, reason in [
            ("HIS-ADMIT", {}, {"nonVisit": True}, "nonVisit"),
            ("LAB-NAME", dict(localItemName="101", localCode="101"), {}, "nameIsCode"),
            ("LAB-STAY", {}, dict(visitType="OUTPATIENT"), "notStay"),
            ("LAB-STAY", {}, {}, "unknownStay"),
            ("LAB-STAY", {}, WINDOW, "noWindow"),
            ("LAB-STAY", dict(measureTimeShifted="2025-01-03"), WINDOW, "clear"),
            ("LAB-STAY", dict(measureTimeShifted="2025-01-04"), WINDOW, "afterStay"),
            ("LAB-REFERENCE", dict(LAB, refRange="<5"), {}, "clear"),
            ("LAB-NUMERIC", dict(LAB, valueAsConcept="<1"), {}, "nonDecimal"),
            ("LAB-NUMERIC", dict(LAB, valueAsConcept="0"), dict(noSourceText={"lab"}), "noSourceText"),
            ("PACS-REPORT", {}, dict(studyReport=True), "studyReport"),
            ("PACS-REPORT", dict(impression="[NAME_REDACTED] ___"), {}, "maskedReport"),
            ("PACS-REPORT", {}, dict(maskedReport=True), "maskedReport"),
            ("PACS-REPORT", {}, dict(otherReport=True), "otherReport"),
            ("PACS-PIXEL", {}, {}, "indexOnly"),
            ("PACS-THICKNESS", dict(VOLUME, instanceSliceCount=1), {}, "notVolume"),
            ("PACS-THICKNESS", dict(VOLUME, instanceSliceCount=0), {}, "unknownFrames"),
            ("EMR-DATE", dict(sectionStdCode="UPLOADED_TEXT", docDateShifted="2025-01-01"), {}, "borrowedDay"),
            ("EMR-PAGES", dict(noteDomain="EMR_TEXT"), {}, "notPdf"),
            ("EMR-CONTENT", dict(deidCleanText=" "), {}, "emptyNote"),
            ("PATH-SCALE", dict(tiled=False), {}, "notSlide"),
        ]:
            self.assertEqual(classify(code, row, ctx)[1], reason, code)
            self.assertTrue(all(explanation(code, reason)), code)


class ProjectLibrary(ProjectCase):
    def import_labs(self):
        self.start()
        self.grant()
        values = LABS + "1,101,201,401,0,0,2160-03-03 22:00:00,mg/dL\n2,101,201,401,1,1,2160-03-05 23:00:00,mg/dL\n"
        return self.call("/ingestion/upload", request({"admissions.csv": ADMIT+STAY, "labevents.csv": values}))["batchId"]

    def test_repeated_scan_rechecks_authorization_and_writes(self):
        self.import_labs()
        with patch.object(quality_advisor, "scan", wraps=quality_advisor.scan) as compute:
            report = self.call("/qc/scan", actor=A)
            self.assertEqual(report, self.call("/qc/scan", actor=A))
            self.assertEqual(compute.call_count, 1)
            self.assertEqual(report, self.call("/qc/scan"))
            self.assertEqual(compute.call_count, 2)
            self.member(A, "REMOVE")
            self.call("/qc/scan", actor=A, status=403)

    def test_independent_review_and_issues(self):
        batch = self.import_labs()
        def check():
            return next(r for r in self.call("/qc/scan")["items"] if r["code"] == "LAB-STAY")
        def issues():
            return [i["severity"] for i in self.call("/qc/catalog")["qcIssues"] if i["ruleCode"] == "LAB-STAY"]
        rule = next(r for r in self.call("/batches/evidence", dict(id=batch))["rules"] if r["code"] == "LAB-STAY")
        self.assertEqual((rule["hits"], rule["missed"]), (1, 1))
        self.assertEqual(check()["stats"], dict(records=2, hits=1, people=1, events=1))
        body = dict(code="LAB-STAY", proof=check()["proof"], basis="核实院前检查")
        for extra in [dict(severity="BLOCKER"), dict(trialId=1), dict(adviceId=1), dict(code="LAB-STAY@401")]:
            self.call("/qc/propose", {**body, **extra}, status=400)
        self.call("/qc/propose", body, VIEW, 403)
        self.call("/qc/rules", dict(ruleCode="LAB-STAY", enabled=True), status=403)
        for enabled in (True, False):
            proposal = {**body, "proof": check()["proof"]}
            sent = self.call("/qc/propose", proposal)
            self.call("/qc/propose", proposal, status=409)
            review = dict(**sent, decision="APPROVED", reason="已核对关联记录")
            self.call("/qc/review", review, status=403)
            self.assertNotEqual(check()["enabled"], enabled)
            self.call("/qc/review", review, A)
            self.assertEqual(check()["enabled"], enabled)
            self.assertEqual(issues(), ["WARNING"] if enabled else [])
        self.call("/qc/propose", body, status=409)
        self.assertEqual([r["enabled"] for r in check()["history"]], [False, True])

    def test_prior_runs_have_no_invented_results(self):
        batch = self.import_labs()
        with patch("app.batch_evidence.qc.templates", return_value=tuple(CHECKS)), \
                patch("app.quality_effects.templates", return_value=tuple(CHECKS)):
            old = self.call("/batches/evidence", dict(id=batch))
            run = self.call("/batches/execute", dict(id=batch, proof=old["proof"]))["runId"]
            proof = self.call("/qc/effects", {})["proof"]
            baseline = self.call("/qc/baseline", dict(proof=proof))["id"]
        with patch("app.batch_evidence.Evidence", wraps=Evidence) as compute:
            now = self.call("/batches/evidence", dict(id=batch))
            self.assertEqual(self.call("/batches/evidence", dict(id=batch, runId=run))["rules"], old["rules"])
            self.assertEqual(self.call("/batches/evidence", dict(id=batch))["proof"], now["proof"])
            self.assertEqual(compute.call_count, 1)
        rows = self.call("/batches/evidence", dict(id=batch, proof=now["proof"], view="rows", rule="LAB-STAY",
                                                   group="hits", by="records", compareId=run))
        self.assertEqual(rows["comparison"]["note"], "当次未执行此规则。")
        result = self.call("/qc/effects", dict(baselineId=baseline))
        for row in result["rows"]:
            if row["code"] in GENERAL:
                self.assertFalse(row["comparable"])
                self.assertIsNone(row["reduction"])

    def test_path_page_scope(self):
        self.start(scope={"fields": {"slides": ["episodeId", "widthPx", "pageNumber"]}})
        self.grant()
        png = io.BytesIO()
        Image.new("RGB", (20, 30)).save(png, format="PNG")
        batch = self.call("/ingestion/upload", request({"private.png": png.getvalue()}))["batchId"]
        info = self.call("/batches/evidence", dict(id=batch))
        scope = dict(id=batch, proof=info["proof"])
        row, = self.call("/batches/evidence", dict(**scope, view="rows", rule="PATH-PAGE", group="missed"))["rows"]
        args = dict(**scope, view="origin", row=row["id"])
        self.call("/batches/evidence", args, VIEW, 403)
        source = self.call("/batches/evidence", args)
        self.assertEqual([r["label"] for r in source["fields"]], ["宽度（像素）", "页码"])
        self.assertNotIn("private.png", str(source))
