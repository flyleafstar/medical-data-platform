"""同一次就诊分批补充资料，词条列表、旧链接与侧栏均仅核对来源批次。"""
from datetime import date, timedelta
import json
import secrets

from app.crypto_utils import compute_patient_empi
from app.extraction import SCHEMA
from app.identity import episode_id
from test_project_spaces import A, OP, VIEW
from test_s2_course import EmptyCourseCase


def token():
    return "T" + secrets.token_hex(7)


VIEWS = {"CONDITION": "events", "PROCEDURE": "events", "MEASUREMENT_LIS": "labs", "PACS_PROTOCOL": "series"}


class LegacyTermScope(EmptyCourseCase):
    def prepare_sources(self, project=False, fields=None):
        self.dept, self.diag, self.proc, self.lab, self.image = [token() for _ in range(5)]
        day = date(2032, 1, 1) + timedelta(days=secrets.randbelow(800))
        if project:
            scope = dict(department=self.dept, start=str(day), end=str(day + timedelta(days=2)),
                         fields=fields or {k: SCHEMA[k] for k in ("visits", "labs", "images", "notes")})
            self.start(token(), scope=scope)
            self.grant()
        else:
            self.owner = OP
            self.tid = self.svc.create_workspace(dict(name=token(), withSampleCases=False))["tenantId"]
        vid, pid = token(), token()
        self.eid = episode_id(self.tid, vid)
        admission = day - timedelta(days=compute_patient_empi(pid, self.tid)[2])
        self.markers = [token() for _ in range(2)]
        self.batches = []
        for i, marker in enumerate(self.markers):
            stamp = admission + timedelta(days=i)
            files = {
                "labs.csv": ("syxh,pat_id_card,exam_date,local_code,local_name,val,unit,source_record_id\n"
                             f"{vid},{pid},{stamp},{self.lab},同名检验,{-7*i},mg/L,{token()}\n"
                             f"{vid},{pid},{stamp},{self.lab},同名检验,42,g/L,{token()}\n"),
                "pacs.csv": ("syxh,pat_id_card,study_date,modality,raw_series_desc,slice_count\n"
                             f"{vid},{pid},{stamp},CT,{self.image},{11+i}\n"
                             f"{vid},{pid},{stamp},MR,{marker},{21+i}\n"),
                "notes.csv": ("syxh,pat_id_card,doc_date,raw_text\n"
                              f"{vid},{pid},{stamp},合成随记{marker}\n"),
            }
            if not i:
                files["his.csv"] = ("syxh,id_card,admit_date,discharge_date,dept_name,local_diag_code,"
                                    "local_diag_name,local_proc_code,local_proc_name\n"
                                    f"{vid},{pid},{admission},{admission+timedelta(days=4)},{self.dept},"
                                    f"{self.diag},诊断{self.diag},{self.proc},手术{self.proc}\n")
            out = self.call("/ingestion/upload", dict(files=[
                dict(name=k, encoding="utf-8", content=v) for k, v in files.items()]))
            self.batches.append(out["batchId"])
        self.assertNotEqual(*self.batches)
        self.terms = {(self.batches.index(t["batchId"]), t["domain"]): t
                      for t in self.call("/standards/catalog")["items"]
                      if t["unit"] != "g/L" and t["localCode"] != "MR"}

    def check_terms(self):
        self.assertEqual(len(self.terms), 6)
        version = self.call("/release")["version"]
        before = self.call("/records/episode", dict(episodeId=self.eid, evidence=True))
        self.assertEqual((len(before["lisDetails"]), len(before["pacsSeriesList"]), len(before["emrNotes"])), (4, 4, 2))
        for (i, domain), term in self.terms.items():
            params = dict(termKey=term["key"], version=version, batchId=self.batches[i])
            n_labs = 1 if domain == "MEASUREMENT_LIS" else 2
            n_series = 1 if domain == "PACS_PROTOCOL" else 2
            for view in dict.fromkeys((VIEWS[domain], "events")):
                with self.subTest(domain=domain, batch=i, view=view):
                    args = dict(params, view=view, includeBlocked=True)
                    page = self.call("/records", args)
                    self.assertEqual((page["total"], page["term"]["count"]), (1, 1))
                    row, = page["rows"]
                    self.assertEqual(row["episodeId"], self.eid)
                    self.assertEqual((page["term"]["batchId"], row["batchId"]), (self.batches[i],)*2)
                    self.assertEqual((row["lisMetricCount"], row["seriesCount"], row["emrDocumentCount"]),
                                     (n_labs, n_series, 1))
                    if view == "events":
                        self.assertEqual(page["frames"], 11+i if n_series == 1 else 32+2*i)
                    self.assertNotIn(self.batches[1-i], str(page))
                    self.assertNotIn(self.markers[1-i], str(page))
                    if i:
                        self.assertNotIn(self.diag, str(page))
                        self.assertNotIn("HIS", row["modalitiesBitmap"])
                    old = self.call("/records", dict(termKey=term["key"], includeBlocked=True))
                    self.assertEqual(old["term"], page["term"])
                    self.assertEqual(old["rows"][0]["lisMetricCount"], n_labs)
                    self.assertNotIn(self.batches[1-i], str(old))
                    hidden = self.call("/records", dict(args, view="events", query=self.markers[1-i]))
                    self.assertEqual(hidden["total"], 0)
            for evidence in (False, True):
                with self.subTest(domain=domain, batch=i, evidence=evidence):
                    detail = self.call("/records/episode", dict(params, episodeId=self.eid, evidence=evidence), A)
                    self.assertEqual((detail["episodeId"], detail["batchId"], detail["lisMetricCount"]),
                                     (self.eid, self.batches[i], n_labs))
                    self.assertEqual(detail["emrDocumentCount"], 1)
                    for field, count in (("lisDetails", n_labs), ("pacsSeriesList", n_series), ("emrNotes", 1)):
                        self.assertEqual(len(detail[field]), count)
                        self.assertEqual({r["batchId"] for r in detail[field]}, {self.batches[i]})
                    self.assertNotIn(self.batches[1-i], str(detail))
                    self.assertNotIn(self.markers[1-i], str(detail))
                    self.assertEqual(detail["crossModalQcStatus"], before["crossModalQcStatus"])
                    self.assertFalse(detail.get("lineageTrace") or detail.get("course"))
                    if i:
                        for marker in (self.diag, self.proc, self.dept):
                            self.assertNotIn(marker, json.dumps(detail))
                        for name in ("visitOccurrenceId", "anchorEventDate", "primaryIcd10Code", "primaryIcd10Name",
                                     "primaryProcIcd9", "primaryProcName", "localDiagCode", "localDiagName",
                                     "localProcCode", "localProcName", "diagnosisRevision", "procedureRevision"):
                            self.assertFalse(detail.get(name), name)
                    if n_labs == 1:
                        self.assertEqual(detail["lisDetails"][0]["valueAsNumber"], -7*i)
                    if n_series == 1:
                        self.assertEqual(detail["pacsSeriesList"][0]["instanceSliceCount"], 11+i)
        self.assertEqual(self.call("/records/episode", dict(episodeId=self.eid, evidence=True)), before)

    def test_ordinary_source_and_drawer(self):
        self.prepare_sources()
        self.check_terms()

    def test_project_source_and_drawer(self):
        self.prepare_sources(project=True)
        self.check_terms()

    def test_old_links_and_invalid_context(self):
        self.prepare_sources()
        t = self.terms[1, "MEASUREMENT_LIS"]
        for url, body in (("/records", dict(view="labs")), ("/records/episode", dict(episodeId=self.eid))):
            args = dict(body, termKey=t["key"])
            self.call(url, dict(args, version=0), status=409)
            self.call(url, dict(args, batchId=self.batches[0]), status=404)
            self.call(url, dict(args, datasetId=token()), status=403)
            self.call(url, args, VIEW, 403)
            self.call(url, dict(args, view="series"), status=400)
        self.call("/records/episode", dict(termKey=t["key"], episodeId=token()), status=404)

    def test_project_minimum_grant(self):
        self.prepare_sources(project=True, fields={"labs": ["localCode", "localItemName", "unitStd"]})
        self.assertEqual(set(self.terms), {(0, "MEASUREMENT_LIS"), (1, "MEASUREMENT_LIS")})
        for (i, domain), t in self.terms.items():
            self.assertEqual(domain, "MEASUREMENT_LIS")
            detail = self.call("/records/episode", dict(termKey=t["key"], episodeId=self.eid))
            self.assertEqual(detail["modalitiesBitmap"], ["LIS"])
            row, = detail["lisDetails"]
            self.assertEqual(row["batchId"], self.batches[i])
            self.assertIsNone(row["valueAsNumber"])
            self.assertNotIn(self.dept, str(detail))
            self.assertNotIn(self.batches[1-i], str(detail))
