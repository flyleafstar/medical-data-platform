"""隔离空库、独立审批、每次重造来源。"""
import datetime as dt
import json
import secrets
import tempfile
import time
import unittest
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from app import governance, intake, journey, project_access, records, reports, server, standards, variable_sources
from app.extraction import SCHEMA, limits
from app.lab_conditions import profile
from app.mapping_rules import DEFAULT
from app.search_service import match_episodes
from app.stage_fields import project


def key():
    return "T" + secrets.token_hex(7)


def actor(role):
    return governance.Actor(key(), role, key())


class StageFields(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with patch.object(server, "ensure_default_workspaces_and_seed") as seed:
            self.service = server.ResearchPlatformService(root / "new.sqlite", root / "uploads")
            seed.assert_called_once()
        self.db = self.service.db
        self.addCleanup(self.db.close_reader)
        with self.db.session() as conn:
            for table in ("workspaces", "raw_visits", "raw_labs", "import_batches", "standard_changes"):
                self.assertIsNone(conn.execute(f"SELECT 1 FROM {table}").fetchone())
        self.owner, self.reviewer = actor("OPERATOR"), actor("REVIEWER")
        self.visit, self.patient, self.dept = key(), key(), key()
        self.start = dt.datetime.now().replace(microsecond=0) - dt.timedelta(seconds=secrets.randbelow(100000000)+500000)
        self.codes = [key() for _ in range(3)]

    @contextmanager
    def control(self, user=None, browse=False):
        user = user or self.owner
        with self.db.request_transaction(user, browse=browse) as conn:
            yield governance.Controls(self.db, conn, self.tid, user)

    def approve(self, scope):
        with self.db.request_transaction(self.owner):
            self.tid = project_access.open_project(self.service, self.owner, dict(
                title=key(), goal="新合成字段投影", scope=scope))["tenantId"]
        with self.control() as ctl:
            self.assertFalse(reports.scope_for(ctl))
            r = self.reviewer
            project_access.update(ctl, "member", dict(projectId=ctl.space["project_id"],
                revision=ctl.space["revision"], userId=r.id, duty="REVIEW"),
                {"X-Project-User": r.id, "X-Project-Name": r.name, "X-Project-Role": r.role})
        with self.control(self.reviewer) as ctl:
            project_access.update(ctl, "authorize", dict(projectId=ctl.space["project_id"],
                revision=ctl.space["revision"], decision="APPROVED", comment="核准合成范围"), {})
        with self.control() as ctl:
            self.assertEqual(reports.scope_for(ctl), limits(scope))

    def ingest(self):
        def stamp(hours):
            return str(self.start + dt.timedelta(hours=hours))

        def table(name, header, rows):
            return dict(name=name + ".csv", encoding="utf-8",
                        content=header + "\n" + "".join(",".join(r) + "\n" for r in rows))

        pid, vid, source = self.patient, self.visit, key()
        files = [
            table("visits", "visit_id,patient_id,visit_type,department,admit_date,discharge_date,local_diag_code,local_diag_name",
                  [(vid, pid, "INPATIENT", self.dept, stamp(0), stamp(65), key(), key())]),
            table("labs", "source_record_id,source_system,syxh,patient_id,exam_date,item_code,item_name,value_as_number,unit,specimen_type,method,loinc_code",
                  [(key(), source, vid, pid, stamp(h), code, "肌酐", str((secrets.randbelow(790)+120)/100),
                    "mg/dL", spec, method, loinc) for code, (h, spec, method, loinc) in zip(self.codes,
                    [(1, "血清", "酶法", ""), (26, "尿液", "比色法", ""), (54, "血清", "酶法", "2160-0")])]),
            table("research_events", "patient_id,visit_id,kind,code,event_time,value",
                  [(pid, vid, "service", self.dept, stamp(0), "START"), (pid, vid, "service", key(), stamp(26), "START"),
                   (pid, vid, "diagnosis", key(), stamp(65), "ICD10"), (pid, vid, "followup", key(), stamp(80), "1")])]
        with self.control() as ctl:
            meta = dict(mode="preview", packageName=key(), profile="general", gateMode="reject")
            preview = intake.prepare(ctl, files, meta)
            self.assertFalse(preview["gate"]["blocked"])
            result = intake.prepare(ctl, files, dict(meta, mode="commit", proof=preview["proof"]))
            self.assertEqual(result["held"], 0)

    def map_first(self):
        with self.control() as ctl:
            terms = standards.inventory(ctl)[0]
            term, = [t for t in terms.values() if t["localCode"] == self.codes[0]]
            plan = dict(keys=[term["key"]], rule=DEFAULT)
            trial = standards.handle(ctl, "POST /standards/trial", plan)
            result = standards.handle(ctl, "POST /standards/submit", dict(plan=dict(plan, proof=trial["proof"])))
            self.assertEqual(result["rows"], 1)
        with self.control(self.reviewer) as ctl:
            pending = standards.inventory(ctl)[0][term["key"]]
            self.assertTrue(pending["canReview"])
            decision = dict(entries=[dict(key=term["key"], revision=pending["revision"])],
                            decision="APPROVED", reason="独立复核检验条件")
            self.assertEqual(standards.handle(ctl, "POST /standards/review", decision)["rows"], 1)
            return pending["pending"]["stdCode"]

    def test_source_mapping_and_isolation(self):
        self.approve(dict(fields={"visits": SCHEMA["visits"], "labs": SCHEMA["labs"]}))
        self.ingest()
        mapped = self.map_first()
        with self.control(browse=True) as ctl:
            scope, episodes = reports.scope_for(ctl), ctl.clinical_state()["episodes"]
            saved = deepcopy(episodes)
            for stage in ("intake", "govern", "fusion"):
                ep, = project(ctl, episodes, scope, stage)
                self.assertTrue(ep["_hasVisit"])
                self.assertFalse(ep["_independent"])
                self.assertEqual(ep["lisMetricCount"], 3)
                first, other, native = [next(r for r in ep["lisDetails"] if r["localCode"] == c) for c in self.codes]
                self.assertEqual(first["_sourceLoinc"], "LOINC-UNMAPPED")
                self.assertEqual(first["loincCode"], "LOINC-UNMAPPED" if stage == "intake" else mapped)
                self.assertEqual("mappingRevision" in first, stage != "intake")
                self.assertEqual(other["loincCode"], "LOINC-UNMAPPED")
                self.assertEqual(native["_sourceLoinc"], native["loincCode"])
                self.assertEqual(native["loincCode"], "2160-0")
                self.assertNotIn("rawSyxh", ep)
                self.assertNotIn("lineageTrace", ep)
                self.assertNotIn(self.patient, json.dumps(ep))
                self.assertNotIn(self.visit, json.dumps(ep))
                if stage == "intake":
                    self.assertEqual(ep["primaryIcd10Code"], saved[0]["localDiagCode"])
                first["method"] = key()
                ep["modalitiesBitmap"].clear()
            self.assertEqual(saved, ctl.clinical_state()["episodes"])

    def test_restricted_approval_search_and_reports(self):
        self.approve(dict(fields={"labs": ["localCode", "valueAsConcept", "loincStdName"]}, department=self.dept))
        self.ingest()
        self.map_first()
        with self.control(browse=True) as ctl:
            scope = reports.scope_for(ctl)
            ep, = deepcopy(ctl.clinical_state()["episodes"])
            hidden = key()
            ep.update(primaryIcd10Name=hidden, conflictDetail=hidden, hba1cValue=12345,
                      emrNotes=[dict(noteChunkId=key(), noteDomain="EMR_NOTE", deidCleanText=hidden)])
            for r in ep["lisDetails"]:
                r.update(localItemName=hidden, loincStdName=hidden, method=hidden, specimen=hidden,
                         displayName=hidden, displayValue=hidden, abnormalFlag="HIGH", labSource=hidden)
            with patch("app.stage_fields._source", side_effect=AssertionError("未授权查询来源码")):
                for stage in ("intake", "govern", "fusion"):
                    result, = project(ctl, [ep], scope, stage)
                    self.assertEqual(result["modalitiesBitmap"], ["LIS"])
                    self.assertFalse(result["_hasVisit"])
                    self.assertEqual(result["deptName"], "")
                    for lab in result["lisDetails"]:
                        self.assertIsNone(lab["valueAsNumber"])
                        self.assertIsNone(lab["valueAsConcept"])
                        self.assertFalse(lab["loincCode"])
                        self.assertFalse({"mappingRevision", "standardEdition", "standardVersion",
                                          "_sourceLoinc", "displayName", "labSource"}.intersection(lab))
                    detail = list(reports.lab_sheets(ctl, result, scope, {}))
                    self.assertEqual(len(detail), 3)
                    for out in (result, records.evidence(result, ""), records.summary(result), detail):
                        self.assertNotIn(hidden, json.dumps(out))
                    for req in (dict(query=hidden), dict(mappedOnly=True), dict(abnormalOnly=True),
                                dict(minHba1c=1), dict(deptName=self.dept), dict(requireModalities=["EMR"])):
                        self.assertFalse(match_episodes([result], dict(req, includeBlocked=True), time.perf_counter())["total"])
                    self.assertEqual(match_episodes([result], dict(query=self.codes[0], includeBlocked=True),
                                                    time.perf_counter())["total"], 1)
            self.assertEqual(project(ctl, [dict(ep, deptName=key())], scope, "govern"), [])
            self.assertEqual(project(ctl, [ep], {}, "govern"), [])
            with self.assertRaises(ValueError):
                project(ctl, [ep], scope, "other")

    def test_domain_clock_and_independent(self):
        self.approve(dict(fields={k: SCHEMA[k] for k in ("labs", "visits", "notes", "images", "slides")}))
        self.ingest()
        with self.control(browse=True) as ctl:
            ep, = deepcopy(ctl.clinical_state()["episodes"])
            day = sorted(lab["measureTimeShifted"] for lab in ep["lisDetails"])[1]
            scope = dict(reports.scope_for(ctl), start=day, end=day)
            hidden = key()
            ep["emrNotes"] = [dict(batchId=ep["batchId"], noteChunkId=key(), noteDomain="EMR_NOTE",
                docDateShifted=d, sectionStdCode=hidden, deidCleanText=key()) for d in (day, "", ep["anchorEventDate"])]
            ep["pacsSeriesList"] = [dict(batchId=ep["batchId"], imageOccurrenceId=key(), modalityCode="CT",
                studyDateShifted=d, studyInstanceUid=hidden, dicomwebWadoUri=hidden, findings=hidden,
                rawSeriesDesc=hidden, instanceSliceCount=secrets.randbelow(30)+1) for d in (day, "", ep["anchorEventDate"])]
            ep["sourceImages"] = [dict(slideId=key(), storageRelPath=hidden)]
            ep["lisDetails"].append(dict(ep["lisDetails"][0], measureTimeShifted="", localCode=hidden))
            result, = project(ctl, [ep], scope, "govern")
            self.assertEqual(result["modalitiesBitmap"], ["LIS", "EMR", "PACS"])
            self.assertFalse(result["_hasVisit"])
            self.assertFalse(result["anchorEventDate"])
            for name in ("lisDetails", "emrNotes", "pacsSeriesList"):
                self.assertEqual(len(result[name]), 1)
            self.assertEqual(result["lisDetails"][0]["measureTimeShifted"], day)
            self.assertEqual(len(list(reports.image_sheets(ctl, result, scope))), 1)
            self.assertNotIn(hidden, json.dumps(result))
            self.assertFalse(project(ctl, [ep], dict(scope, fields={"visits": ["deptName"]}), "intake"))
            self.assertFalse(project(ctl, [ep], dict(scope, fields={"slides": ["widthPx"]}), "govern"))
            slides, = project(ctl, [ep], limits(dict(fields={"slides": ["widthPx"]})), "govern")
            self.assertEqual(slides["pathologySlideCount"], 1)
            self.assertNotIn(hidden, json.dumps(slides))
            asset = dict(ep, visitTypeStd="独立资料")
            self.assertTrue(project(ctl, [asset], scope, "intake")[0]["_independent"])
            self.assertFalse(project(ctl, [asset, dict(ep, identityPending=True),
                                          dict(ep, crossModalQcStatus="CONFLICT_BLOCKED")], scope, "fusion"))

    def test_course_grants_and_conditions(self):
        self.approve(dict(fields={"labs": SCHEMA["labs"], "visits": ["anchorEventDate"]},
                          variables=["service", "followup"]))
        self.ingest()
        with self.control(browse=True) as ctl:
            scope = reports.scope_for(ctl)
            ep, = ctl.clinical_state()["episodes"]
            prepared = variable_sources.with_course(ctl, ep, scope)
            masked = key()
            prepared["course"]["events"].append(dict(kind="diagnosis", code=masked, seconds=0))
            for event in prepared["course"]["events"]:
                event.update(source=masked, path=masked, event_time=str(self.start), patient=self.patient)
            for row in prepared["lisDetails"]:
                row["localCode"] = self.codes[0]
            saved = deepcopy(prepared)
            for stage in ("intake", "govern"):
                out, = project(ctl, [prepared], scope, stage)
                self.assertNotIn("course", out)
                self.assertFalse(any("service" in r or "sampleSeconds" in r for r in out["lisDetails"]))
            out, = project(ctl, [prepared], scope, "fusion")
            course = out["course"]
            self.assertEqual([e["kind"] for e in course["events"]], ["service", "service", "followup"])
            self.assertTrue(all(e["batch"] == ep["batchId"] and e["line"] >= 2 for e in course["events"]))
            self.assertEqual([s["count"] for s in course["segments"]], [1, 2])
            self.assertNotIn(masked, json.dumps(out))
            self.assertNotIn(str(self.start), json.dumps(out))
            first, second, *_ = sorted(out["lisDetails"], key=lambda row: row["sampleSeconds"])
            self.assertEqual(first["localCode"], second["localCode"])
            self.assertEqual(first["localItemName"], second["localItemName"])
            self.assertNotEqual(first["method"], second["method"])
            self.assertNotEqual(first["specimen"], second["specimen"])
            self.assertNotEqual(profile(first), profile(second))
            self.assertEqual(second["service"], course["segments"][1]["code"])
            detail = journey.course(ctl, [out], {"episodeId": out["episodeId"]})["details"]
            self.assertEqual(detail["course"]["events"], course["events"])
            self.assertNotIn(masked, json.dumps(detail))
            only, = project(ctl, [prepared], dict(scope, variables=["followup"]), "fusion")
            self.assertNotIn("segments", only["course"])
            self.assertNotIn("service", json.dumps(only))
            self.assertNotIn("course", project(ctl, [prepared], dict(scope, variables=[]), "fusion")[0])
            course["events"].clear()
            course["segments"][0]["count"] = -1
            self.assertEqual(prepared, saved)

    def test_frozen_evidence_and_wrong_tenant(self):
        scope = dict(fields={"labs": ["loincCode", "localCode"]})
        self.approve(scope)
        self.ingest()
        with self.control() as ctl:
            ep, = deepcopy(ctl.clinical_state()["episodes"])
            frozen, = project(ctl, [ep], reports.scope_for(ctl), "govern")
            self.assertIn("2160-0", {r["_sourceLoinc"] for r in frozen["lisDetails"]})
            ctl.conn.execute("UPDATE raw_labs SET loinc_code='' WHERE tenant_id=?", (ctl.tid,))
            queries = []
            ctl.conn.set_trace_callback(queries.append)
            try:
                reread, = project(ctl, [frozen], reports.scope_for(ctl), "govern")
                self.assertEqual(reread, frozen)
                old = deepcopy(frozen)
                for row in old["lisDetails"]:
                    del row["_sourceLoinc"]
                historical, = project(ctl, [old], reports.scope_for(ctl), "govern")
                self.assertTrue(all(r["_sourceLoinc"] is None for r in historical["lisDetails"]))
            finally:
                ctl.conn.set_trace_callback(None)
            self.assertFalse(any("raw_labs" in q for q in queries))
            changed, = project(ctl, [ep], reports.scope_for(ctl), "intake")
            self.assertEqual({r["_sourceLoinc"] for r in changed["lisDetails"]}, {""})
            for row in ep["lisDetails"]:
                row["batchId"] = key()
            wrong_batch, = project(ctl, [ep], reports.scope_for(ctl), "intake")
            self.assertTrue(all(r["_sourceLoinc"] is None for r in wrong_batch["lisDetails"]))
            for row in ep["lisDetails"]:
                row["batchId"] = ep["batchId"]
        self.approve(scope)
        with self.control() as ctl:
            other, = project(ctl, [ep], reports.scope_for(ctl), "intake")
            self.assertTrue(all(r["_sourceLoinc"] is None and not r["loincCode"] for r in other["lisDetails"]))

    def test_hidden_conditions_cannot_create_trend(self):
        fields = ["localItemName", "localCode", "unitStd", "valueAsNumber", "measureTimeShifted"]
        self.approve(dict(fields={"labs": fields}))
        self.ingest()
        with self.control(browse=True) as ctl:
            ep, = deepcopy(ctl.clinical_state()["episodes"])
            ep["lisDetails"] = ep["lisDetails"][:2]
            for row in ep["lisDetails"]:
                row["localCode"] = self.codes[0]
            self.assertNotEqual(*[r["method"] for r in ep["lisDetails"]])
            projected = project(ctl, [ep], reports.scope_for(ctl), "govern")
            self.assertEqual(journey.trends(projected, "", "")[:2], ([], []))
            for row in projected[0]["lisDetails"]:
                self.assertFalse(row.get("method") or row.get("specimen"))

    def test_course_narrow_window(self):
        self.approve(dict(fields={"labs": SCHEMA["labs"], "visits": ["anchorEventDate"]},
                          variables=["service", "diagnosis", "followup"]))
        self.ingest()
        with self.control(browse=True) as ctl:
            scope = reports.scope_for(ctl)
            ep, = ctl.clinical_state()["episodes"]
            prepared = variable_sources.with_course(ctl, ep, scope)
            narrow = dict(scope, end=ep["anchorEventDate"])
            projected, = project(ctl, [prepared], narrow, "fusion")
            course = projected["course"]
            self.assertNotIn("duration", course)
            self.assertFalse(any(e["seconds"] >= 86400 for e in course["events"]))
            self.assertFalse(any(s["end"] >= 86400 for s in course.get("segments", [])))

    def test_individual_fields_and_empty_domains(self):
        domains = {"visits": None, "labs": "lisDetails", "notes": "emrNotes",
                   "images": "pacsSeriesList", "slides": "sourceImages"}
        self.approve(dict(fields={k: SCHEMA[k] for k in domains}))
        self.ingest()
        with self.control(browse=True) as ctl:
            ep, = deepcopy(ctl.clinical_state()["episodes"])
            day = ep["anchorEventDate"]
            ep["emrNotes"] = [dict(noteChunkId=key(), noteDomain="EMR_NOTE", deidCleanText=key(), docDateShifted=day)]
            ep["pacsSeriesList"] = [dict(imageOccurrenceId=key(), studyDateShifted=day, modalityCode="CT",
                bodyPartStdName=key(), instanceSliceCount=1+secrets.randbelow(100), pixelCopyId=key())]
            ep["sourceImages"] = [dict(slideId=key(), widthPx=1+secrets.randbelow(300), pageNumber=1)]
            ep["lisDetails"][0].update(valueAsNumber=None, valueAsConcept="阳性")
            for domain, group in domains.items():
                for field in SCHEMA[domain]:
                    with self.subTest(domain=domain, field=field):
                        scope = limits(dict(fields={domain: [field]}))
                        item, = project(ctl, [ep], scope, "govern")
                        self.assertEqual(item["_hasVisit"], domain == "visits")
                        for other in filter(None, domains.values()):
                            self.assertEqual(bool(item[other]), other == group)
                        row = item[group][0] if group else item
                        for column in set(SCHEMA[domain]) - {"personId", "episodeId", field}:
                            if column == "anchorEventDate":
                                self.assertFalse(item["anchorEventDate"] or row.get("docDateShifted"))
                            else:
                                self.assertIn(row.get(column), ("", None))
                        if field == "valueAsConcept":
                            self.assertEqual(row[field], "阳性")
                        if field == "loincCode":
                            self.assertIn("_sourceLoinc", row)
                        else:
                            self.assertNotIn("_sourceLoinc", row)
            self.assertFalse(project(ctl, [ep], limits(dict(fields={"study": ["personId"]})), "govern"))
            thin = dict(ep, lisDetails=[dict(measurementId=key(), localCode=key(), batchId=key())])
            item, = project(ctl, [thin], limits(dict(fields={"labs": ["localCode"]})), "intake")
            self.assertIsNone(item["lisDetails"][0]["valueAsNumber"])
            self.assertEqual(item["batchId"], "")
