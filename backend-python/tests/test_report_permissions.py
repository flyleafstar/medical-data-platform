"""Fresh project reports, independent numeric and qualitative permissions."""
import json
import secrets
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, timedelta
from unittest.mock import patch

from app import stage_versions
from app.extraction import limits
from app.patient_labs import project_results
from app.stage_fields import project_labs
import test_intake_review as intake
from test_project_spaces import A, B, OP, SCIENTIST, VIEW
from test_s2_course import EmptyCourseCase, fresh

NUMBER, CONCEPT = "valueAsNumber", "valueAsConcept"


def scope(*fields):
    return dict(fields={"labs": ["episodeId", "localCode", "unitStd", *fields]})


@contextmanager
def legacy_results(case):
    """用新空库生成旧格式的真实留存版本，读取不得改写留存字节。"""
    save = stage_versions.save
    stored = {}
    sql = "SELECT payload,payload_hash FROM stage_versions WHERE version_id=?"

    def capture(ctl, stage, batch, name, data):
        payload = deepcopy(data)
        changed = False
        for ep in payload["episodes"]:
            for lab in ep["lisDetails"]:
                if lab.get("localCode") == "LIMIT":
                    lab[CONCEPT] = "<0.25"
                    changed = True
        for row in payload.get("patientLabs", []):
            if row.get("code") == "800":
                row["concept"] = case.limit
                changed = True
        version = save(ctl, stage, batch, name, payload)
        if changed:
            stored[version] = tuple(ctl.conn.execute(sql, (version,)).fetchone())
        return version

    with patch.object(stage_versions, "save", capture):
        yield
    case.assertTrue(stored)
    with case.svc.db.session() as db:
        for version, expected in stored.items():
            case.assertEqual(tuple(db.execute(sql, (version,)).fetchone()), expected)


class ReportPermissions(EmptyCourseCase):
    def prepare_labs(self, *fields):
        self.start(fresh(), scope=scope(*fields))
        self.grant()
        self.member(SCIENTIST, "RESEARCH")
        visit, patient, report = fresh(), fresh(), fresh()
        day = date(2040, 1, 1) + timedelta(days=secrets.randbelow(3000))
        self.negative = -secrets.randbelow(10000) - 10000.25
        self.hidden_text = "未经核定" + fresh()
        rows = {"ZERO": 0, "NEG": self.negative, "QUAL": "弱阳性", "RAW": self.hidden_text, "LIMIT": "<0.25"}
        files = {
            "his.csv": ("syxh,id_card,visit_type,admit_date,discharge_date,dept_name\n"
                        f"{visit},{patient},INPATIENT,{day},{day},CARD\n"),
            "lis.csv": ("source_record_id,report_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit\n" +
                        "".join(f"{fresh()},{report},{visit},{patient},{day},{k},项目{k},{v},mg/L\n"
                                for k, v in rows.items()))
        }
        batch = self.call("/ingestion/upload", intake.request(files))
        self.assertEqual(batch["held"], 0)
        self.batch = batch["batchId"]
        self.govern()
        self.version = self.board()["version"]

    def ranges(self):
        yield {"version": self.version}
        for stage in ("intake", "govern", "fusion"):
            params = dict(stage=stage, stageBatch=self.batch if stage=="intake" else "")
            d = self.call("/dashboard", params)
            saved, = d["dataScope"]["versions"]
            for version in ("", saved["id"]):
                if version:
                    d = self.call("/dashboard", dict(params, stageVersion=version))
                s = d["dataScope"]
                self.assertTrue(s["available"])
                yield dict(stage=stage, stageBatch=s["stageBatch"], stageVersion=version,
                           scopeDigest=s["digest"], version=d["version"])

    def check_results(self, rows, fields):
        labs = {r["localCode"]: r for r in rows}
        self.assertEqual(set(labs), {"ZERO", "NEG", "QUAL", "RAW", "LIMIT"})
        self.assertNotIn(self.hidden_text, str(rows))
        for code, number in (("ZERO", 0), ("NEG", self.negative)):
            row = labs[code]
            self.assertEqual(row.get(NUMBER), number if NUMBER in fields else None)
            if NUMBER not in fields or CONCEPT not in fields:
                self.assertIsNone(row.get(CONCEPT))
            self.assertFalse(row.get("displayValue"))
        self.assertEqual(labs["QUAL"].get(CONCEPT), "弱阳性" if CONCEPT in fields else None)
        self.assertIsNone(labs["RAW"].get(CONCEPT))
        self.assertEqual(labs["LIMIT"].get(CONCEPT), "<0.25" if {NUMBER, CONCEPT} <= fields else None)

    def check_grant(self, *fields):
        self.prepare_labs(*fields)
        for opts in self.ranges():
            with self.subTest(stage=opts.get("stage"), frozen=bool(opts.get("stageVersion"))):
                body = dict(opts, domain="labs")
                reports = self.call("/records/reports", body)
                self.assertEqual(reports["records"], 5)
                sheet = reports["selected"]
                self.check_results(sheet["labs"], set(fields))
                self.assertEqual(self.call("/records/reports", dict(body, id=sheet["id"]), A)["selected"], sheet)
                item = next(r["item"] for r in sheet["labs"] if r["localCode"] == "NEG")
                self.assertEqual(self.call("/records/reports", dict(body, item=item))["selected"], sheet)
                page = self.call("/records", dict(opts, view="labs", includeBlocked=True))
                self.check_results([r["detail"] for r in page["rows"]], set(fields))
                ep = self.call("/records/episode", dict(opts, episodeId=sheet["episode"], evidence=True))
                self.check_results(ep["lisDetails"], set(fields))
                for query, field in ((str(self.negative), NUMBER), ("弱阳性", CONCEPT)):
                    hit = self.call("/records/reports", dict(body, query=query))
                    self.assertEqual(hit["total"], int(field in fields))
                    if hit["total"]:
                        self.assertEqual(hit["selected"], sheet)
                match = dict(opts, labItem="NEG", labUnit="mg/L", minValue=self.negative, maxValue=self.negative)
                self.assertEqual(self.call("/records", match)["total"], int(NUMBER in fields))
                result = self.call("/records", dict(opts, view="labs", query="弱阳性"))
                self.assertEqual(result["total"], int(CONCEPT in fields))
                if NUMBER not in fields:
                    hidden = self.call("/records", dict(opts, view="labs", query=str(self.negative)))
                    self.assertEqual(hidden["total"], 0)
                for role in (VIEW, SCIENTIST):
                    self.call("/records/reports", body, role, 403)

    def test_concept_only(self):
        self.check_grant(CONCEPT)

    def test_legacy_stage_comparison(self):
        with legacy_results(self):
            self.check_grant(CONCEPT)

    def test_number_only(self):
        self.check_grant(NUMBER)

    def test_mixed(self):
        self.check_grant(NUMBER, CONCEPT)

    def test_no_result_fields(self):
        self.check_grant()

    def test_narrowed_scope(self):
        self.prepare_labs(NUMBER, CONCEPT)
        body = dict(version=self.version, domain="labs")
        old = list(self.ranges())[1:]
        sheet = self.call("/records/reports", body)["selected"]
        self.check_results(sheet["labs"], {NUMBER, CONCEPT})
        with self.svc.db.session() as db:
            db.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                       (json.dumps(limits(scope(CONCEPT))), self.tid))
        result = self.call("/records/reports", dict(body, id=sheet["id"]))
        self.check_results(result["selected"]["labs"], {CONCEPT})
        self.assertEqual(self.call("/records/reports", dict(body, query=str(self.negative)))["total"], 0)
        for opts in old:
            self.call("/records/reports", dict(opts, domain="labs"), status=404 if opts["stageVersion"] else 409)

    def test_mixed_and_thin_rows(self):
        rows = [dict(measurementId=fresh(), valueAsConcept=v, valueAsNumber=0)
                for v in ("阳性", "0", "<=1", "+")]
        rows.extend(dict(measurementId=fresh(), valueAsConcept=v) for v in ("≥ 0.1", "-2.5", "1e3", "-"))
        projected = list(project_labs(rows, {CONCEPT}, {}, "govern", False))
        self.assertEqual([r[CONCEPT] for r in projected], ["阳性", None, None, "+", None, None, None, "-"])
        self.assertTrue(all(r[NUMBER] is None for r in projected))

    def check_research(self, *fields):
        self.prepare_labs(*fields)
        for term, permitted in ((str(self.negative), NUMBER in fields),
                                ("<0.25", NUMBER in fields and CONCEPT in fields),
                                ("弱阳性", CONCEPT in fields), (self.hidden_text, False)):
            with self.subTest(query=term):
                hit = self.act("preview-cohort", criteria=dict(domain="labs", query=term),
                               status=200 if permitted else 400)
                if permitted:
                    self.assertEqual(hit["hits"], 1)
        zero = dict(domain="labs", code="ZERO", unit="mg/L", minimum=0, maximum=0)
        self.act("preview-cohort", criteria=zero, status=200 if NUMBER in fields else 400)
        cohort = self.act("cohort", criteria=dict(domain="labs"), name=fresh())["id"]
        selection = dict(domain="labs", fields=["localCode", *fields], rows="hit", period="event", start="", end="")
        for denied in {NUMBER, CONCEPT} - set(fields):
            self.act("preview-extract", cohortId=cohort, selection=dict(selection, fields=[denied]), status=400)
        req = dict(cohortId=cohort, selection=selection)
        pre = self.act("preview-extract", SCIENTIST, **req)
        self.assertEqual(pre["total"], 5)
        with self.subTest(step="preview"):
            self.check_results(pre["rows"], set(fields))
            if NUMBER not in fields:
                self.assertEqual(pre["delivery"]["numeric"], 0)
        frozen = self.act("freeze", SCIENTIST, **req, preview=pre["proof"], confirm=True,
                          name=fresh(), versionTag="v1")["datasetId"]
        link = dict(datasetId=frozen)
        before = self.call("/projects/content", link, SCIENTIST)["rows"]
        self.assertEqual(before, pre["rows"])
        self.call("/projects/content", link, VIEW, 404)
        self.publish(frozen, who=OP, status=403)
        self.publish(frozen)
        with self.subTest(step="published"):
            self.check_results(self.call("/projects/content", link, VIEW)["rows"], set(fields))
        sha = self.call("/datasets")[0]["sha256"]
        export = "/exports/" + self.request(frozen)["id"]
        auth = dict(decision="APPROVE", comment="核对投影字段")
        self.call(export+"/review", auth, A)
        self.call(export+"/review", auth, A, 403)
        self.call(export+"/review", auth, B)
        # 追加无关事件，旧版应可按原签名读回，审批也不可被新事件替换。
        day = date(2050, 1, 1) + timedelta(days=secrets.randbelow(1200))
        intake.Intake.add(self, {"his.csv": "syxh,id_card,visit_type,admit_date,discharge_date,dept_name\n"
                          f"{fresh()},{fresh()},INPATIENT,{day},{day},CARD\n"})
        self.assertEqual(self.call("/datasets")[0]["sha256"], sha)
        self.assertEqual(self.call("/projects/content", link, VIEW)["rows"], before)
        downloaded = [json.loads(line) for line in self.call(export+"/download", {}, VIEW).splitlines()]
        self.assertEqual(downloaded, before)
        self.check_results(downloaded, set(fields))

    def test_research_concept_only(self):
        self.check_research(CONCEPT)

    def test_research_number_only(self):
        self.check_research(NUMBER)

    def test_research_mixed(self):
        self.check_research(NUMBER, CONCEPT)

    def test_research_narrowed_after_publication(self):
        self.prepare_labs(NUMBER, CONCEPT)
        cohort = self.act("cohort", name=fresh(), criteria=dict(domain="labs"))["id"]
        ds = self.freeze(cohort)
        self.publish(ds)
        link = dict(datasetId=ds)
        self.assertIn(str(self.negative), str(self.call("/projects/content", link, VIEW)["rows"]))
        def snapshot(db):
            return tuple(db.execute("SELECT meta,manifest,content FROM dataset_snapshots "
                                    "WHERE tenant_id=? AND dataset_id=?", (self.tid, ds)).fetchone())
        with self.svc.db.session() as db:
            saved = snapshot(db)
            db.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                       (json.dumps(limits(scope(CONCEPT))), self.tid))
        self.call("/projects/content", link, VIEW, 409)
        self.request(ds, status=409)
        with self.svc.db.session() as db:
            self.assertEqual(snapshot(db), saved)


class PatientResults(EmptyCourseCase):
    def test_legacy_patient_snapshot_projection(self):
        person = fresh()
        raw = [dict(personId=person, concept=v, value=0) for v in ("<0.5", "0.0", "NEG")]
        saved = json.dumps(raw)
        self.assertEqual(project_results(raw, {CONCEPT}), [])
        terms = project_results(raw, {"personId", CONCEPT})
        self.assertEqual([r.get("concept") for r in terms], [None, None, "NEG"])
        self.assertTrue(all("value" not in r for r in terms))
        numbers = project_results(raw, {"personId", NUMBER})
        self.assertEqual(numbers, [dict(personId=person, value=0)] * 3)
        self.assertEqual(json.dumps(raw), saved)

    def load(self, fields):
        self.start(fresh(), scope=dict(fields=dict(labs=fields)))
        self.grant()
        person, visit = (secrets.randbelow(9000000) + 1000000 for _ in range(2))
        day = date(2070, 1, 1) + timedelta(days=secrets.randbelow(2000))
        self.negative = -secrets.randbelow(5000) - 2000.25
        self.limit = ">" + str(secrets.randbelow(5000) + 8000.5)
        items = [(self.limit, ""), ("NEG", ""), ("0", 0), (self.negative, self.negative), ("POS", 1)]
        labs = "labevent_id,subject_id,hadm_id,itemid,value,valuenum,charttime,valueuom\n"
        start = secrets.randbelow(1000000) + 1
        for i, (value, number) in enumerate(items):
            labs += f"{start+i},{person},,{800+i},{value},{number},{day+timedelta(days=5)} 08:10:00,mg/L\n"
        imported = intake.Intake.add(self, {
            "admissions.csv": "subject_id,hadm_id,admittime,dischtime\n"
                              f"{person},{visit},{day} 10:00:00,{day+timedelta(days=1)} 15:00:00\n",
            "labevents.csv": labs})
        return dict(batchId=imported["batchId"], kind="OUTSIDE")

    def check_patient(self, *fields):
        group = self.load(["personId", "localCode", *fields])
        def check(rows):
            self.assertEqual(len(rows), 5)
            self.assertTrue(all("episodeId" not in r for r in rows))
            by_code = {r["code"]: r for r in rows}
            for i, (value, concept) in enumerate(((None, self.limit if NUMBER in fields else None),
                                                   (None, "NEG"), (0, None), (self.negative, None), (1, "POS"))):
                row = by_code[str(800+i)]
                self.assertEqual(row.get("value"), value if NUMBER in fields else None)
                self.assertEqual(row.get("concept"), concept if CONCEPT in fields else None)
        page = self.call("/intake/inspect", group)
        self.assertTrue(page["canPatientOnly"])
        self.assertFalse(page["canLink"])
        with self.subTest(step="pending"):
            check(page["rows"])
        decision = intake.Intake.propose(self, group, "PATIENT_ONLY")
        self.call("/intake/review", dict(decisionId=decision, decision="APPROVE", comment="不得自审"), status=403)
        patients = dict(view="patientLabs")
        self.assertEqual(self.call("/intake/inspect", patients)["total"], 0)
        self.assertEqual(intake.Intake.decision(self, decision)["status"], "PATIENT_ONLY")
        self.call("/intake/inspect", patients, VIEW, 403)
        self.govern()
        versions = [patients]
        for stage in ("intake", "govern"):
            args = dict(stage=stage, stageBatch=group["batchId"] if stage=="intake" else "", view="patientLabs")
            d = self.call("/dashboard", args)
            for vid in ("", d["dataScope"]["versions"][0]["id"]):
                view = self.call("/dashboard", dict(args, stageVersion=vid))
                s = view["dataScope"]
                versions.append(dict(args, stageBatch=s["stageBatch"], stageVersion=vid, scopeDigest=s["digest"]))
                if NUMBER not in fields:
                    self.assertNotIn(self.limit, str(view["table"]))
        for params in versions:
            with self.subTest(stage=params.get("stage"), history=bool(params.get("stageVersion"))):
                check(self.call("/intake/inspect", params, A)["rows"])
                for query, ok in ((self.limit, len(fields)==2), ("NEG", CONCEPT in fields),
                                  (str(self.negative), NUMBER in fields)):
                    hit = self.call("/intake/inspect", dict(params, query=query))
                    self.assertEqual(hit["total"], int(ok))
        self.assertNotIn("patientLabs", self.call("/dashboard", dict(stage="fusion"))["counts"])
        self.act("preview-cohort", criteria=dict(domain="labs"), status=400)

    def test_patient_concept_only(self):
        self.check_patient(CONCEPT)

    def test_legacy_patient_comparison(self):
        with legacy_results(self):
            self.check_patient(CONCEPT)

    def test_patient_number_only(self):
        self.check_patient(NUMBER)

    def test_patient_mixed(self):
        self.check_patient(CONCEPT, NUMBER)

    def test_pending_without_patient_id(self):
        group = self.load([CONCEPT])
        preview = self.call("/intake/inspect", group)
        self.assertFalse(preview["canPatientOnly"])
        self.assertNotIn(self.limit, str(preview))
        self.assertNotIn(str(self.negative), str(preview))
        self.assertNotIn("personId", str(preview))
        self.assertIn("NEG", str(preview))
