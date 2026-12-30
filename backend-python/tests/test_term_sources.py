"""项目词条下钻，随机环回服务、空库和每次新生成的来源行。"""
from datetime import date, timedelta
import json
import secrets
from unittest.mock import patch

from app.crypto_utils import compute_patient_empi
from app.extraction import SCHEMA
from app.identity import episode_id
from app.standards import term_key
from test_project_spaces import ProjectCase
from test_research_governance import A, OP, VIEW


def key():
    return "T" + secrets.token_hex(8)


VIEWS = {"CONDITION": "events", "PROCEDURE": "events", "PACS_PROTOCOL": "series", "MEASUREMENT_LIS": "labs"}


class TermSources(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        self.dept, self.diag, self.proc, self.series, self.lab = (key() for _ in range(5))
        self.day = date.today() - timedelta(days=200 + secrets.randbelow(400))

    def project(self, fields=None, limited=False):
        scope = dict(fields=fields or {k: SCHEMA[k] for k in ("visits", "images", "labs")})
        if limited:
            scope.update(department=self.dept, start=str(self.day), end=str(self.day + timedelta(days=2)))
        self.start(key(), scope=scope)
        self.grant()

    def upload(self, cases=None, extra_labs=0, legacy=False):
        visits = ["syxh,id_card,admit_date,discharge_date,dept_name,local_diag_code,local_diag_name,local_proc_code,local_proc_name"]
        images = ["syxh,pat_id_card,study_date,modality,raw_series_desc,slice_count"]
        labs = ["syxh,pat_id_card,exam_date,local_code,local_name,val,unit,source_record_id"]
        ids = []
        self.visits = []
        for dept, admission, event in cases or [(self.dept, 0, 0)]:
            vid, pid = key(), key()
            ids.append(episode_id(self.tid, vid))
            base = self.day - timedelta(days=compute_patient_empi(pid, self.tid)[2])
            when = base + timedelta(days=event)
            self.visits.append((vid, pid, when))
            visits.append(f"{vid},{pid},{base + timedelta(days=admission)},{base + timedelta(days=4)},{dept},"
                          f"{self.diag},诊断{self.diag},{self.proc},手术{self.proc}")
            images.append(f"{vid},{pid},{when},CT,{self.series},31")
            images.append(f"{vid},{pid},{when},CT,{key()},99")
            labs.append(f"{vid},{pid},{when},{self.lab},检验{self.lab},0,mg/dL,{key()}")
            labs.append(f"{vid},{pid},{when},{self.lab},检验{self.lab},-2,mmol/L,{key()}")
            for value in range(1, extra_labs + 1):
                labs.append(f"{vid},{pid},{when},{self.lab},检验{self.lab},{value},mg/dL,{key()}")
        files = [dict(name=name+".csv", encoding="utf-8", content="\n".join(table))
                 for name, table in (("his", visits), ("pacs", images), ("labs", labs))]
        if legacy:
            self.call("/ingestion/upload", dict(files=files))
            return ids
        body = dict(packageName=key(), files=files, profile="general", gateMode="reject")
        preview = self.call("/ingestion/prepare", dict(body, mode="preview"))
        self.call("/ingestion/prepare", dict(body, mode="commit", proof=preview["proof"]))
        return ids

    def terms(self):
        return {t["domain"]: t for t in self.call("/standards/catalog")["items"]
                if t["rawName"] in (self.series, "诊断"+self.diag, "手术"+self.proc, "检验"+self.lab)
                and t["unit"] != "mmol/L"}

    def link(self, term, **extra):
        return dict(view=VIEWS[term["domain"]], termKey=term["key"], includeBlocked=True, **extra)

    def test_approved_source_matches_original_and_returns_projected_values(self):
        self.project()
        eid, = self.upload()
        terms = self.terms()
        self.assertEqual(set(terms), set(VIEWS))
        old = self.call("/release")["version"]
        mapped = {"CONDITION": "Z00.0", "PROCEDURE": "45.13", "PACS_PROTOCOL": "CT_TEST"}
        entries = [dict(key=terms[d]["key"], revision=0, stdCode=code, stdName="核定"+code,
                        version="TEST", basis="合成来源独立核对") for d, code in mapped.items()]
        self.call("/standards/submit", dict(entries=entries))
        pending = self.terms()
        review = [dict(key=pending[d]["key"], revision=pending[d]["revision"]) for d in mapped]
        self.call("/standards/review", dict(entries=review, decision="APPROVED", reason="独立复核"), A)
        current = self.call("/release")["version"]
        self.assertNotEqual(old, current)
        for domain, t in terms.items():
            with self.subTest(domain=domain):
                self.call("/records", self.link(t, version=old), status=409)
                page = self.call("/records", self.link(t, version=current), A)
                self.assertEqual((page["total"], page["term"]["count"]), (1, 1))
                row, = page["rows"]
                self.assertEqual(row["episodeId"], eid)
                self.assertEqual(row["primaryIcd10Code"], mapped["CONDITION"])
                self.assertEqual(row["primaryProcIcd9"], mapped["PROCEDURE"])
                for marker in (self.diag, self.proc, self.series, "rawSeriesDesc", "localDiagCode", "localProcName"):
                    self.assertNotIn(marker, json.dumps(page))
                if domain == "PACS_PROTOCOL":
                    self.assertEqual(row["detail"]["instanceSliceCount"], 31)
                if domain == "MEASUREMENT_LIS":
                    self.assertEqual(row["detail"]["valueAsNumber"], 0)

    def test_department_both_dates_and_exact_child(self):
        self.project(limited=True)
        ids = self.upload([(self.dept, 0, 0), (self.dept, 2, 2), (key(), 0, 0),
                           (self.dept, -1, 0), (self.dept, 0, 3)])
        terms = self.terms()
        self.assertEqual(set(terms), set(VIEWS))
        for domain, t in terms.items():
            with self.subTest(domain=domain):
                expected = [*ids[:2], ids[4]] if VIEWS[domain] == "events" else ids[:2]
                page = self.call("/records", self.link(t))
                self.assertCountEqual([r["episodeId"] for r in page["rows"]], expected)
                self.assertEqual(page["term"]["count"], len(expected))
                events = self.call("/records", dict(self.link(t), view="events"))
                self.assertCountEqual([r["episodeId"] for r in events["rows"]], expected)
                self.assertEqual(events["term"], page["term"])
                for blocked in (ids[2], ids[3]):
                    self.assertNotIn(blocked, json.dumps(page))
                if VIEWS[domain] != "events":
                    self.call("/records/episode", dict(episodeId=ids[4], termKey=t["key"]), status=404)

    def test_same_label_different_batch_and_tenant(self):
        self.project()
        eid, = self.upload()
        original = self.terms()
        self.upload()
        for domain, t in original.items():
            with self.subTest(domain=domain):
                page = self.call("/records", self.link(t))
                self.assertEqual([r["episodeId"] for r in page["rows"]], [eid])
                self.call("/records", self.link(t, batchId=key()), status=404)
                self.call("/records", self.link(t), VIEW, 403)
        self.project()
        self.upload()
        for t in original.values():
            self.call("/records", self.link(t), status=404)

    def test_aggregate_permission_does_not_grant_patient_link(self):
        self.project({"visits": ["episodeId"], "images": ["studyDateShifted"], "labs": ["valueAsConcept"]})
        eid, = self.upload()
        terms = self.terms()
        self.assertEqual(set(terms), set(VIEWS))
        for t in terms.values():
            self.call("/records", self.link(t), status=404)
            self.call("/records/episode", dict(termKey=t["key"], episodeId=eid), status=404)

    def test_only_labs_old_link_and_scope_guards(self):
        self.project({"labs": ["localCode", "localItemName", "unitStd", "valueAsNumber"]})
        eid, = self.upload()
        lab, = self.terms().values()
        self.assertEqual(lab["domain"], "MEASUREMENT_LIS")
        link = self.link(lab)
        row, = self.call("/records", link)["rows"]
        self.assertEqual((row["episodeId"], row["detail"]["valueAsNumber"]), (eid, 0))
        self.assertEqual(row["modalitiesBitmap"], ["LIS"])
        hidden = term_key(self.tid, "CONDITION", lab["batchId"], self.diag, "诊断"+self.diag)
        self.call("/records", dict(link, termKey=hidden, view="events"), status=404)
        self.call("/records/episode", dict(episodeId=eid, termKey=hidden), status=404)
        event, = self.call("/records", dict(link, view="events"))["rows"]
        self.assertEqual(event["episodeId"], eid)
        self.assertNotIn(self.diag, json.dumps(event))
        self.call("/records", dict(link, view="series"), status=400)
        self.call("/records", dict(link, datasetId=key()), status=403)
        self.call("/records", dict(link, stage="intake"), status=400)
        self.call("/records", dict(link, termKey=[]), status=400)
        self.call("/records", dict(link, version=float(self.call("/release")["version"])), status=409)
        self.call("/records", dict(link, version=True), status=409)
        self.call("/records/episode", dict(episodeId=eid, termKey=lab["key"], batchId=key()), status=404)

    def test_paged_labs_keep_last_match_and_unit(self):
        self.project({"labs": ["localCode", "localItemName", "unitStd", "valueAsNumber"]})
        eid, = self.upload(extra_labs=1000)
        lab = self.terms()["MEASUREMENT_LIS"]
        result = self.call("/records", self.link(lab, page=11, size=100))
        self.assertEqual((result["term"]["count"], result["total"]), (1001, 1001))
        row, = result["rows"]
        self.assertEqual((row["episodeId"], row["detail"]["unitStd"]), (eid, "mg/dL"))
        self.assertNotEqual(row["detail"]["valueAsNumber"], -2)

    def test_ordinary_workspace_legacy_links(self):
        self.owner = OP
        self.tid = self.svc.create_workspace(dict(name=key(), withSampleCases=False))["tenantId"]
        eid, = self.upload(legacy=True)
        terms = self.terms()
        self.assertEqual(set(terms), set(VIEWS))
        for t in terms.values():
            page = self.call("/records", self.link(t))
            self.assertEqual([r["episodeId"] for r in page["rows"]], [eid])
            self.assertEqual(page["term"]["rawName"], t["rawName"])

    def test_later_lab_batch_does_not_expand_earlier_source_link(self):
        self.project()
        eid, = self.upload()
        diag = self.terms()["CONDITION"]
        vid, pid, when = self.visits[0]
        code = key()
        files = [dict(name="labs.csv", encoding="utf-8", content=(
            "syxh,pat_id_card,exam_date,local_code,local_name,val,unit,source_record_id\n"
            f"{vid},{pid},{when},{code},补充检验,-3,mg/dL,{key()}\n"))]
        body = dict(packageName=key(), files=files, profile="general", gateMode="reject")
        pre = self.call("/ingestion/prepare", dict(body, mode="preview"))
        self.call("/ingestion/prepare", dict(body, mode="commit", proof=pre["proof"]))
        lab = next(t for t in self.call("/standards/catalog")["items"] if t["localCode"] == code)
        self.assertNotEqual(lab["batchId"], diag["batchId"])
        original = self.call("/records/episode", dict(episodeId=eid, termKey=diag["key"], evidence=True))
        self.assertNotIn(code, json.dumps(original))
        row, = self.call("/records", self.link(lab))["rows"]
        self.assertEqual((row["episodeId"], row["detail"]["valueAsNumber"]), (eid, -3))
        self.assertNotIn(diag["batchId"], json.dumps(row))
        self.assertEqual(len(self.call("/records/episode", dict(episodeId=eid))["lisDetails"]), 3)

    def test_narrow_grant_does_not_add_fields(self):
        self.project({"visits": ["primaryIcd10Name", "primaryIcd10Code"], "images": ["modalityCode"],
                      "labs": ["localCode", "localItemName", "unitStd"]})
        eid, = self.upload()
        terms = self.terms()
        self.call("/records", self.link(terms["PROCEDURE"]), status=404)
        for domain in ("CONDITION", "PACS_PROTOCOL", "MEASUREMENT_LIS"):
            with self.subTest(domain=domain):
                t = terms[domain]
                page = self.call("/records", self.link(t))
                self.assertEqual([r["episodeId"] for r in page["rows"]], [eid])
                events = self.call("/records", dict(self.link(t), view="events"))
                self.assertEqual([r["episodeId"] for r in events["rows"]], [eid])
                episode = self.call("/records/episode", dict(termKey=t["key"], episodeId=eid))
                for marker in (self.proc, self.dept, self.series, "rawSyxh", "rawSeriesDesc", "lineageTrace"):
                    self.assertNotIn(marker, json.dumps([page, events, episode]))
                for row in episode["lisDetails"]:
                    self.assertIsNone(row.get("valueAsNumber"))
                for row in episode["pacsSeriesList"]:
                    self.assertIsNone(row.get("instanceSliceCount"))
                self.assertEqual(self.call("/records", self.link(t, query=self.series))["total"], 0)
