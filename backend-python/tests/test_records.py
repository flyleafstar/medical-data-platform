"""真实 HTTP 接口，使用临时库中的合成病例。"""
import csv
import io
import json
import secrets
from datetime import date, timedelta
from unittest.mock import patch

import test_research_governance as gov
from test_project_spaces import ProjectCase
from test_research_governance import A, ADMIN, B, EMPTY, OP, VIEW
from test_terminology import DictionaryCase


class RestrictedProject(ProjectCase):
    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()

    def fields_only(self, fields, *, variants=False):
        from app.identity import episode_id
        def key():
            return "".join(secrets.choice("abcdefghijklmnpqrstuvwxyz") for _ in range(12))
        self.start(key(), scope=dict(fields=fields))
        self.grant()
        patient, visit, self.code = key(), key(), key()
        self.hidden = [patient, visit, key(), key(), key(), key(), key(), key()]
        _, _, diag, note, report, source, item, dept = self.hidden
        day = date(2042, 1, 1) + timedelta(days=secrets.randbelow(600))
        his = f"syxh,id_card,admit_date,dept_name,local_diag_name\n{visit},{patient},{day},{dept},{diag}"
        lis = ["syxh,pat_id_card,exam_date,local_code,local_name,val,unit,source_record_id,source_system,specimen_type,method"]
        self.groups = []
        profiles = [(source,"血清","酶法","mg/dL"), (source,"血清","比色法","mg/dL")]
        if variants:
            second = key()
            self.hidden.append(second)
            profiles.extend([(second,"血清","酶法","mg/dL"), (source,"血浆","酶法","mg/dL"),
                             (source,"血清","酶法","mmol/L")])
        for i, (origin, specimen, method, unit) in enumerate(profiles):
            group = [secrets.randbelow(50)+100*(i+1)+10*j for j in range(2+i)]
            self.groups.append(group)
            for j,value in enumerate(group):
                lis.append(f"{visit},{patient},{day} 0{j+1}:12:00,{self.code},{item},{value},{unit},{key()},{origin},{specimen},{method}")
        notes = f"syxh,pat_id_card,doc_date,raw_text\n{visit},{patient},{day},合成{note}"
        pacs = ("visit_no,patient_id,study_date,study_uid,modality,findings\n"
                f"{visit},{patient},{day},2.25.{secrets.randbits(110)},CT,合成{report}")
        self.call("/ingestion/upload", {"files":[dict(name=name,encoding="utf-8",content=text)
            for name,text in (("his.csv",his),("labs.csv","\n".join(lis)),("notes.csv",notes),("pacs.csv",pacs))]})
        return dict(episodeId=episode_id(self.tid, visit))

    def load_scope(self, *, large=0, fields=None):
        from app.crypto_utils import compute_patient_empi
        from app.extraction import SCHEMA
        from app.identity import episode_id
        def key():
            return "".join(secrets.choice("abcdefghijklmnpqrstuvwxyz") for _ in range(12))
        start = date(2042, 1, 1) + timedelta(days=secrets.randbelow(600))
        dept, patient, code = key(), key(), key()
        self.start(key(), scope=dict(department=dept, start=str(start), end=str(start+timedelta(days=2)),
                                     fields=fields or {"visits":["episodeId"], "labs":SCHEMA["labs"],
                                                       "notes":["deidCleanText"]}))
        self.grant()
        day = start - timedelta(days=compute_patient_empi(patient, self.tid)[2])
        self.ids, self.markers, self.values = [], [], []
        his = ["syxh,id_card,admit_date,dept_name"]
        labs = ["syxh,pat_id_card,exam_date,local_code,local_name,val,unit,source_record_id,specimen_type,method"]
        notes = ["syxh,pat_id_card,doc_date,raw_text"]
        for i, delta in enumerate((0,2,1,-1,3)):
            visit, marker = key(), key()
            when = day + timedelta(days=delta)
            self.ids.append(episode_id(self.tid, visit))
            self.markers.append(marker)
            self.values.append(100*i + secrets.randbelow(90))
            his.append(f"{visit},{patient},{when},{key() if i == 2 else dept}")
            notes.append(f"{visit},{patient},{when},核对{marker}")
            def sample(at, value):
                labs.append(f"{visit},{patient},{at},{code},合成检验,{value},mg/dL,{key()},血清,酶法")
            sample(when, self.values[-1])
            if i == 0:
                sample(day-timedelta(days=1), 900)
            if i == 3:
                sample(day, 901)
            if i == 2:
                for n in range(large):
                    sample(when, 1000+n)
        self.call("/ingestion/upload", {"files":[dict(name=name,encoding="utf-8",content="\n".join(rows))
            for name,rows in (("his.csv",his),("labs.csv",labs),("notes.csv",notes))]})


class RestrictedRecords(RestrictedProject):
    def test_only_lab_code_hides_other_domains_without_date_filters(self):
        body = self.fields_only({"labs":["localCode"]})
        for path, params in (("/records/episode",body),("/records/episode",dict(body,evidence=True)),
                             ("/records",{}),("/records",dict(view="labs")),("/catalog",None),
                             ("/records/journey",body),("/cdr/multimodal-search",dict(query=self.code))):
            with self.subTest(path=path,params=params):
                result = self.call(path,params)
                for value in [*self.hidden,"mg/dL","血清","酶法","比色法","lineageTrace","rawSyxh","studyInstanceUid"]:
                    self.assertNotIn(value,str(result))
        ep = self.call("/records/episode",body)
        self.assertEqual(ep["modalitiesBitmap"],["LIS"])
        self.assertFalse(ep["pacsSeriesList"] or ep["emrNotes"] or ep["primaryIcd10Name"])
        self.assertEqual(len(ep["lisDetails"]),5)
        for lab in ep["lisDetails"]:
            self.assertEqual(lab["localCode"],self.code)
            self.assertIsNone(lab.get("valueAsNumber"))
            self.assertIsNone(lab.get("valueAsConcept"))
        for view in ("notes","series","slides"):
            self.assertEqual(self.call("/records",dict(view=view))["total"],0)
        for path in ("/records","/cdr/multimodal-search"):
            for query in self.hidden:
                self.assertEqual(self.call(path,dict(query=query,mode="LEXICAL_ONLY"))["total"],0)

    def test_granted_image_report_survives_projection(self):
        body = self.fields_only({"images":["episodeId","modalityCode","instanceSliceCount"],
                                 "notes":["deidCleanText"]})
        ep = self.call("/records/episode",dict(body,evidence=True))
        row, = ep["pacsSeriesList"]
        self.assertEqual(row["modalityCode"],"CT")
        self.assertTrue(row["reportAvailable"])
        self.assertIn(self.hidden[4],row["findings"])
        self.assertNotIn("studyInstanceUid",row)
        self.assertIn(self.hidden[3],ep["emrNotes"][0]["deidCleanText"])
        self.assertFalse(ep["lisDetails"])

    def test_scope_precedes_counts_search_and_detail(self):
        self.load_scope()
        for route, body, key in (("/catalog",None,"episodes"), ("/records",{"includeBlocked":True},"rows"),
                                 ("/cdr/multimodal-search",{},"items")):
            with self.subTest(route=route):
                result = self.call(route,body)
                self.assertCountEqual([r["episodeId"] for r in result[key]],self.ids[:2])
                for ep in result[key]:
                    self.assertEqual(ep["lisMetricCount"],1)
                    self.assertFalse(ep["deptName"])
                    self.assertNotIn("_hasVisit",ep)
                    self.assertNotIn("_sourceLoinc",str(ep))
        for route in ("/records","/cdr/multimodal-search"):
            for i, marker in enumerate(self.markers):
                with self.subTest(route=route, index=i):
                    hit = self.call(route,dict(query=marker,mode="LEXICAL_ONLY"))
                    self.assertEqual(hit["total"],int(i < 2))
        for i, eid in enumerate(self.ids):
            with self.subTest(index=i):
                ep = self.call("/records/episode",dict(episodeId=eid,evidence=True),B,200 if i<2 else 404)
                if i < 2:
                    self.assertEqual([r["valueAsNumber"] for r in ep["lisDetails"]],[self.values[i]])
                    self.assertNotIn("_sourceLoinc",str(ep))
        self.member(B,"REMOVE")
        for route, body in (("/catalog",None),("/records",{}),("/cdr/multimodal-search",{}),
                            ("/records/episode",dict(episodeId=self.ids[0]))):
            self.call(route, body, B, 403)

    def test_large_labs_only_project(self):
        from app.lab_pages import LabPages
        self.load_scope(large=1001,fields={"labs":["episodeId","localCode"]})
        with patch("app.governance.compute_tenant_multimodal_state",side_effect=AssertionError("全量检验")), \
                patch.object(LabPages, "details", autospec=True, side_effect=LabPages.details) as read:
            catalog = self.call("/catalog")["episodes"]
            self.assertCountEqual([e["episodeId"] for e in catalog], self.ids[:2])
            self.assertEqual([e["lisMetricCount"] for e in catalog], [1,1])
            labs = self.call("/records",dict(view="labs"))
            self.assertEqual((labs["total"],labs["patients"]),(2,1))
            ep = self.call("/records/episode",dict(episodeId=self.ids[0]))
            lab, = ep["lisDetails"]
            self.assertTrue(lab["localCode"])
            self.assertIsNone(lab["valueAsNumber"])
            self.assertFalse(lab["measureTimeShifted"])
            self.call("/records/episode",dict(episodeId=self.ids[2]),status=404)
            self.assertTrue(read.called)
            for call in read.call_args_list:
                self.assertIn(call.args[2]["episodeId"], self.ids[:2])
                self.assertEqual(call.args[4], 1)


class RecordTests(DictionaryCase):
    prepare = gov.ResearchApiTests.prepare
    request = gov.ResearchApiTests.request
    approve = gov.ResearchApiTests.approve

    def lab_terms(self, *codes):
        self.lab_book(
            '12345-5,合成检验甲,ACTIVE,血清,ng/L,酶法\n'
            '1111-4,合成检验甲,ACTIVE,血清,ng/L,酶法\n'
            '2345-7,空腹血糖,ACTIVE,血清,mmol/L,酶法\n'
            '2039-6,"样例,""含逗号""",ACTIVE,血清,ng/mL,酶法')
        names = {"JY_CTNT": "合成检验甲", "JY_CEA": '样例,"含逗号"', "JY_FPG": "空腹血糖"}
        for code in codes:
            self.source(code, names[code])

    def terms(self):
        return self.api(OP, "/standards/catalog")["items"]

    def item(self, code="JY_CTNT"):
        return next(t for t in self.terms() if t["localCode"] == code)

    def entry(self, term=None, code="12345-5"):
        term = term or self.item()
        if term["domain"] == "MEASUREMENT_LIS":
            return dict(key=term["key"], revision=term["revision"], stdCode=code, editionId="LOINC@test",
                        sha256=self.digest, basis="合成参考表", conditionProof=term.get("conditionProof"))
        return {"key": term["key"], "revision": term["revision"], "stdCode": code, "stdName": "仅测试标准项",
                "basis": "合成参考表", "version": "v1"}

    def review(self, term, who=A, decision="APPROVED", status=200):
        body = {"entries": [dict(key=term["key"], revision=term["revision"])], "decision": decision, "reason": "合成数据核对"}
        return self.api(who, "/standards/review", body, status=status)

    def test_approval_publication_and_artifact_share_one_view(self):
        self.lab_terms("JY_CTNT")
        ds = self.prepare()
        receipt = self.request(ds)
        old = self.api(OP, "/release")
        body = {"entries": [self.entry()]}
        self.assertEqual(self.api(OP, "/standards/preview", body), {"terms": 1, "rows": 1})
        self.assertFalse(self.item()["history"])
        self.api(OP, "/standards/submit", body)
        self.assertEqual(self.api(OP, "/release"), old)
        pending = self.item()
        self.assertEqual(pending["pending"]["author"], "验收 op")
        query = {"view": "labs", "query": "12345-5", "datasetId": ds["datasetId"]}
        self.assertEqual(self.api(VIEW, "/records", query)["total"], 0)
        self.review(pending)
        self.review(pending, B, status=409)
        self.api(VIEW, "/records", query, status=403)
        self.assertFalse(self.api(A, "/release")["canPublish"])
        self.assertEqual(self.api(OP, "/release")["version"], old["version"] + 1)
        self.api(OP, "/records", {**query, "version": old["version"]}, status=409)
        self.assertEqual(next(e for e in self.api(A, "/exports") if e["id"] == receipt["id"])["status"], "REVOKED")
        self.assertEqual(self.api(OP, "/records", query)["total"],0)
        new = self.api(OP, "/snapshots/freeze", {"datasetId":ds["datasetId"],"versionTag":"v2","version":old["version"]+1})
        diff = self.api(OP,"/snapshots/compare",{"datasetId":ds["datasetId"],"targetId":new["datasetId"]})
        self.assertEqual((diff["changed"],diff["splitChanged"]),(1,0))
        self.assertFalse(self.api(OP, "/snapshots/evidence", {"datasetId": ds["datasetId"]})["mappings"])
        mapping, = self.api(OP, "/snapshots/evidence", {"datasetId": new["datasetId"]})["mappings"]
        self.assertEqual((mapping["id"], mapping["stdCode"], mapping["editionId"], mapping["sha256"]),
                         (pending["revision"], "12345-5", "LOINC@test", self.digest))
        self.api(A, "/release/publish", {"comment": "复核人不能再发布", "version": old["version"]+2}, status=403)
        self.api(B, "/release/publish", {"comment": "发布已核对版本", "version": old["version"]+2})
        self.assertEqual(self.api(VIEW, "/records", query)["total"],0)
        receipt = self.request(ds, "jsonl")
        self.approve(receipt["id"])
        raw = self.api(VIEW, "/exports/" + receipt["id"] + "/download", {})
        self.assertNotIn(b"12345-5", raw)
        ds = new
        result = self.api(VIEW, "/records", {**query, "datasetId": ds["datasetId"]})
        self.assertEqual(result["total"], 1)
        row = result["rows"][0]
        lab = row["detail"]
        self.assertEqual((lab["localCode"], lab["valueAsNumber"], lab["unitStd"]), ("JY_CTNT", 428.0, "ng/L"))
        self.assertEqual(lab["mappingRevision"], pending["revision"])
        self.assertEqual((lab["specimen"], lab["method"], lab["standardEdition"]), ("血清", "酶法", "LOINC@test"))
        self.assertNotIn("batchId", lab)
        self.assertNotIn("localDiagName", row)
        receipt = self.request(ds, "jsonl")
        self.approve(receipt["id"])
        data = self.api(VIEW, "/exports/" + receipt["id"] + "/download", {})
        labs = [l for line in data.splitlines() for l in json.loads(line)["lis_measurements"]]
        self.assertIn(lab, labs)

    def test_snapshot_bytes_fail_closed_and_members_are_tenant_bound(self):
        ds = self.prepare()
        body = {"datasetId": ds["datasetId"], "view": "events"}
        self.api(VIEW, "/snapshots/freeze",body,status=403)
        self.api(VIEW, "/snapshots/evidence",body,status=403)
        evidence = self.api(OP,"/snapshots/evidence",body)
        self.assertTrue(evidence["batches"])
        self.assertTrue(evidence["policies"])
        self.assertTrue(evidence["rules"])
        self.api(OP, "/snapshots/freeze", body, status=404, tid=EMPTY)
        self.api(OP, "/snapshots/freeze", {**body,"version":-1},status=409)
        with self.svc.db.session() as conn:
            conn.execute("UPDATE dataset_snapshots SET content=x'0001' WHERE dataset_id=?", (ds["datasetId"],))
        self.api(VIEW, "/records", body, status=409)
        self.api(OP, "/records/episode", {**body, "episodeId":ds["episodeIds"][0]},status=409)
        self.api(VIEW, "/exports", {**body,"format":"zip","purpose":"内容损坏检查","expiresInHours":1,"maxDownloads":1},status=409)

    def test_proposal_history_rejection_clear_and_same_user(self):
        self.lab_terms("JY_CTNT")
        body = {"entries": [self.entry()]}
        self.api(ADMIN, "/standards/submit", body)
        self.review(self.item(), ADMIN, status=403)
        self.review(self.item())
        self.api(OP, "/standards/submit", body, status=409)
        self.api(OP, "/standards/submit", {"entries": [self.entry(code="1111-4")]})
        self.review(self.item(), decision="REJECTED")
        self.assertEqual(self.item()["active"]["stdCode"], "12345-5")
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET loinc_code='6598-7' WHERE lab_id='LAB_005'")
        suspended = self.item()
        self.assertTrue(suspended["suspended"])
        report = self.api(A, "/standards/report", {"keys": [suspended["key"]]})["text"]
        row, = csv.DictReader(io.StringIO(report))
        self.api(OP, "/standards/submit", {"entries": [{**self.entry(), "action": "CLEAR"}]})
        self.assertIn("active", self.item())
        self.review(self.item())
        term = self.item()
        self.assertFalse(term.get("active"))
        self.assertEqual([c["status"] for c in term["history"]], ["APPROVED", "REJECTED", "APPROVED"])
        lab = self.api(OP, "/records", {"view": "labs", "query": "JY_CTNT"})["rows"][0]["detail"]
        self.assertEqual(lab["loincCode"], term["native"]["stdCode"])
        self.assertIn("暂停", row["依据或待处理原因"])
        self.assertIn(suspended["warning"], row["依据或待处理原因"])
        self.assertEqual(row["状态"], "待核实")

    def test_all_or_nothing_invalid_rows_and_permissions(self):
        self.lab_terms("JY_CTNT", "JY_CEA")
        one = self.entry()
        body = {"entries": [one]}
        self.api(VIEW, "/standards/catalog", status=403)
        self.api(A, "/standards/submit", body, status=403)
        self.api(OP, "/standards/submit", body, tid=EMPTY, status=409)
        self.api(OP, "/governance/concepts", {}, status=410)
        self.api(OP, "/governance/concepts/x", {}, method="PUT", status=410)
        for second in (one, self.entry(self.item("JY_CEA"), "12345-6"), self.entry(self.item("JY_CEA"), "NOT-LOINC"), {**one, "key": "missing"}):
            self.api(OP, "/standards/submit", {"entries": [one, second]}, status=409 if second["key"]=="missing" else 400)
            self.assertFalse(self.item()["history"])
        self.api(OP, "/standards/submit", body)
        self.review(self.item(), OP, status=403)
        self.api(OP, "/standards/submit", {"entries": [self.entry()]}, status=409)

    def test_native_and_unverified_lab_sources_cannot_be_overridden(self):
        self.lab_terms("JY_CTNT")
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET loinc_code='6598-7' WHERE lab_id='LAB_005'")
        self.assertEqual(self.item()["native"]["stdCode"], "6598-7")
        self.api(OP, "/standards/submit", {"entries": [self.entry()]}, status=409)
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET loinc_code='' WHERE lab_id='LAB_005'")
            db.execute("UPDATE intake_lab_rows SET context='{}' WHERE lab_id='LAB_005'")
        self.api(OP, "/standards/submit", {"entries": [self.entry()]}, status=409)
        self.assertFalse(self.item()["history"])

    def test_identity_includes_unit_and_batch(self):
        with self.svc.db.session() as conn:
            conn.execute("""INSERT INTO raw_labs(lab_id,tenant_id,batch_id,syxh,pat_id_card,exam_date,local_code,local_name,
                val,unit,created_at) SELECT 'OTHER',tenant_id,'BATCH_B',syxh,pat_id_card,exam_date,local_code,local_name,0,unit,created_at
                FROM raw_labs WHERE lab_id='LAB_004'""")
        self.lab_terms("JY_FPG")
        mixed = [t for t in self.terms() if t["localCode"] == "JY_FPG" and t["batchId"] != "BATCH_B"]
        self.assertEqual(len(mixed), 2)
        for term in mixed:
            self.assertEqual(term["splitBy"], ["单位"])
            self.assertEqual(term["conditionCount"], 2)
            self.api(OP, "/standards/submit", {"entries": [self.entry(term, "2345-7")]}, status=409)
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET batch_id='BATCH_C' WHERE lab_id='LAB_007'")
            conn.execute("UPDATE intake_lab_rows SET batch_id='BATCH_C' WHERE lab_id='LAB_007'")
        term = next(t for t in self.terms() if t["localCode"] == "JY_FPG" and t["unit"] == "mmol/L"
                    and t["batchId"] != "BATCH_B")
        self.api(OP, "/standards/submit", {"entries": [self.entry(term, "2345-7")]})
        self.review(next(t for t in self.terms() if t["key"] == term["key"]))
        q = {"view": "labs", "labItem": "JY_FPG", "includeBlocked": True}
        rows = self.api(OP, "/records", q)["rows"]
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["detail"]["measurementId"] for r in rows if r["detail"].get("mappingRevision")], ["LAB_004"])
        self.api(OP, "/records", {**q, "minValue": 1}, status=400)
        q.update(labUnit="mmol/L", minValue=0, maxValue=0)
        self.assertEqual(self.api(OP, "/records", q)["rows"][0]["detail"]["valueAsNumber"], 0)
        self.api(OP, "/records", {**q, "minValue": 2}, status=400)

    def test_dataset_membership_paging_and_viewer_projection(self):
        catalog = self.api(OP, "/catalog")
        valid = [r["episodeId"] for r in catalog["episodes"] if r["crossModalQcStatus"] == "PASS"]
        self.assertNotIn("lisDetails", catalog["episodes"][0])
        self.api(OP, "/datasets", {"episodeIds": []}, status=400)
        ds = self.api(OP, "/datasets", {"episodeIds": valid[:2], "name": "两条"})
        self.api(OP, "/datasets", {"episodeIds": valid[:1], "expectedVersion": catalog["releaseDetails"]["version"]}, status=409)
        scope = {"datasetId": ds["datasetId"], "size": 1}
        page = self.api(OP, "/records", scope)
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["eligible"], valid[:2])
        self.assertEqual(len(page["rows"]), 1)
        page2 = self.api(OP, "/records", {**scope, "page": 2})
        self.assertNotEqual(page["rows"][0]["episodeId"], page2["rows"][0]["episodeId"])
        self.api(OP, "/records", {"datasetId": ""}, status=404)
        self.api(OP, "/records", {"split": "TRAIN"}, status=400)
        self.api(OP, "/records", {**scope, "split": "other"}, status=400)
        self.api(OP, "/records/episode", {**scope, "episodeId": valid[2]}, status=404)
        self.api(OP, "/records/episode", {**scope, "episodeId": valid[0], "split": "TEST"}, status=404)
        self.api(A, "/release/publish", {"comment": "通过", "version": self.api(A, "/release")["version"]})
        self.assertEqual(self.api(VIEW, "/catalog")["datasets"][0]["filterCriteria"], {})
        self.api(VIEW, "/records", {**scope, "view": "slides"}, status=403)
        self.api(VIEW, "/records", {**scope,"view":"series","layout":"preview"},status=403)
        self.api(VIEW, "/records/episode", {**scope,"episodeId":valid[1],"source":True},status=403)
        ep = self.api(VIEW, "/records/episode", {**scope, "episodeId": valid[1]})
        for k in ("lineageTrace", "rawSyxh", "batchId", "sourceImages"):
            self.assertNotIn(k, ep)
        self.assertEqual(self.api(VIEW, "/records", {**scope, "split": "TEST"})["total"], 0)

    def test_diagnosis_procedure_protocol_and_lab_reach_the_same_event(self):
        self.lab_terms("JY_CTNT")
        ep = next(e for e in self.api(OP,"/bootstrap")["episodes"]
                  if e["pacsSeriesList"] and e["localProcCode"] and e["lisDetails"]
                  and e["lisDetails"][0]["localCode"] == "JY_CTNT")
        series, lab = ep["pacsSeriesList"][0], ep["lisDetails"][0]
        specs = [("CONDITION", ep["localDiagName"], "J99.1"), ("PROCEDURE", ep["localProcName"], "32.41"),
                 ("PACS_PROTOCOL", series["rawSeriesDesc"], "LOCAL-CT-TEST"),
                 ("MEASUREMENT_LIS", lab["localItemName"], "12345-5")]
        terms = self.terms()
        entries = [self.entry(next(t for t in terms if t["domain"] == domain and t["rawName"] == raw), code)
                   for domain, raw, code in specs]
        self.api(OP, "/standards/submit", {"entries": entries})
        self.api(A, "/standards/review", {"entries": [self.entry(t) for t in self.terms() if t.get("pending")],
                                         "reason": "仅测试", "decision": "APPROVED"})
        changed = self.api(OP,"/records/episode", {"episodeId": ep["episodeId"]})
        self.assertEqual([changed["primaryIcd10Code"], changed["primaryProcIcd9"],
                          changed["pacsSeriesList"][0]["stdProtocolCode"], changed["lisDetails"][0]["loincCode"]],
                         [x[2] for x in specs])
        for _, _, code in specs:
            hit = self.api(OP, "/records", {"query": code, "mode": "LEXICAL_ONLY", "includeBlocked": True})
            self.assertIn(ep["episodeId"], {r["episodeId"] for r in hit["rows"]})

    def test_missing_crosswalk_is_safe(self):
        with patch("app.lab_reference.FOLDER", self.svc.db.uploads_root):
            result = self.api(A, "/standards/catalog")
            self.assertIn("未安装", result["reference"])
            self.assertTrue(result["items"])
            self.assertFalse(any(t.get("candidate") for t in result["items"]))

    def test_csv_template_round_trip_duplicates_and_stale_keys(self):
        self.lab_terms("JY_CEA")
        keys = [self.item(code)["key"] for code in ("JY_CEA", "JY_CTNT")]
        for wrong in (["unknown"], [keys[0]] * 2, [{}]):
            self.api(OP, "/standards/template", {"keys": wrong}, status=400)
        text = self.api(OP,"/standards/template",{"keys":keys})["text"]
        table = list(csv.reader(io.StringIO(text)))
        table[1][-4:] = ["2039-6",'样例,"含逗号"', "LOINC@test", "合成测试"]
        def encode(rows):
            data = io.StringIO()
            csv.writer(data).writerows(rows)
            return {"csv": "\ufeff"+data.getvalue()}
        preview = self.api(OP, "/standards/preview", encode(table))
        self.assertEqual(preview["terms"], 1)
        self.assertEqual(preview["entries"][0]["stdName"], '样例,"含逗号"')
        self.api(OP, "/standards/preview", encode(table+[table[1]]), status=400)
        self.api(OP, "/standards/preview", encode(table), status=409, tid=EMPTY)
        altered = table[1].copy()
        altered[6] = "另一个单位"
        self.api(OP, "/standards/preview", encode([table[0],altered]), status=409)
        self.api(OP, "/standards/submit", {"entries":preview["entries"]})
        self.api(OP, "/standards/submit", encode(table), status=409)

    def test_qc_preview_execution_and_recheck_after_review(self):
        self.lab_terms("JY_CTNT")
        self.api(VIEW,"/qc/preview",status=403)
        self.api(VIEW,"/qc/catalog",status=403)
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET loinc_code='',val=0,val_text='___' WHERE lab_id='LAB_005'")
        before = self.api(OP, "/release")
        check = self.api(OP, "/qc/preview")
        self.assertEqual(len(check["checks"]), 7)
        self.assertEqual(self.api(OP,"/release"),before)
        self.assertEqual(next(t for t in check["checks"] if t["ruleCode"]=="STD-LAB")["hits"],1)
        params = {"enabled": True, "expectedVersion": check["version"], "ruleCode":"STD-LAB","severity":"BLOCKER"}
        self.api(OP,"/qc/rules",{**params,"ruleCode":"ARBITRARY"},status=400)
        self.api(OP,"/qc/rules",params)
        self.api(OP,"/qc/rules",{**params,"ruleCode":"LAB-RANGE"},status=409)
        current = self.api(OP, "/bootstrap")
        issue = next(i for i in current["qcIssues"] if i["ruleCode"] == "STD-LAB")
        self.assertEqual(issue["status"],"OPEN")
        self.assertEqual(issue["recordKey"], "LAB_005")
        self.assertEqual(issue["termKey"], self.item()["key"])
        quality = self.api(OP, "/qc/catalog")
        self.assertEqual(set(quality), {"tenantId", "qcIssues", "qcRules", "importBatches", "workspaces"})
        self.assertEqual(current["qcIssues"], quality["qcIssues"])
        self.assertEqual(self.api(OP, "/release")["blockedRows"],before["blockedRows"]+1)
        path = "/qc/issues/"+issue["issueId"]+"/resolve"
        self.api(OP,path,{"status":"MANUAL_FIXED"},status=400)
        self.api(OP,path,{"status":"QUARANTINED"})
        self.api(OP,"/qc/rules",{"enabled":False,"ruleCode":"STD-LAB"},status=409)
        self.api(OP,path,{"status":"OPEN"},status=403)
        result = self.api(A,"/qc/review",dict(issueId=issue["issueId"],version=self.api(A,"/release")["version"],
                                              decision="APPROVED",reason="已核对检验来源，继续复查映射"))
        self.assertEqual(result["currentStatus"],"OPEN")
        scope = {"view":"labs","includeBlocked":True,"termKey":self.item()["key"]}
        page = self.api(OP,"/records",scope)
        self.assertEqual(page["total"],1)
        self.assertEqual(float(page["rows"][0]["detail"]["valueAsConcept"]),0)
        self.api(OP, "/standards/submit", {"entries":[self.entry()]})
        self.assertEqual(self.api(OP,"/release")["blockedRows"],before["blockedRows"]+1)
        self.review(self.item())
        self.assertEqual(self.api(OP,"/release")["blockedRows"],before["blockedRows"])
        self.assertFalse(any(i["ruleCode"]=="STD-LAB" for i in self.api(OP,"/bootstrap")["qcIssues"]))

    def test_mapped_fields_reach_labs_and_notes_without_saving_patient_samples(self):
        def post(path, body, status=200):
            return self.api(OP, "/ingestion/"+path, body, tid=EMPTY, status=status)
        tpl = {"templateName":"医院定制", "sourceDomain":"LIS","mappings":[
            {"sourceColumn":name,"targetField":field,"sampleValue":"切勿保存样本"}
            for name,field in [("whenX","ods_staging.event_time_raw"),("itemX","local_name"),
                               ("amountX","cdm_measurement_lis.value_as_number"),("skip","")]]}
        for field in ["bogus","val"]:
            bad = tpl["mappings"]+[{"sourceColumn":"other","targetField":field}]
            post("mapping-templates",{**tpl,"mappings":bad},400)
        data = post("mapping-templates",tpl)
        self.assertNotIn("切勿保存样本",str(data))
        with self.svc.db.session() as db:
            self.assertNotIn("切勿保存样本",db.execute("SELECT mappings_json FROM mapping_templates WHERE template_id=?",
                                             (data["templateId"],)).fetchone()[0])
        def csv_file(name,text):
            return {"name":name+".csv","encoding":"utf-8","content":text}
        his = csv_file("visit","syxh,admit_date,id_card,pat_name\nV1,2026-01-05,P001,测试某甲")
        lab = csv_file("lab","syxh,val,whenX,itemX,amountX,skip,local_code,loinc_code,unit\n"
                       "V1,30,2026-01-05,测试检验,0,略,A02,2345-7,mg/dL")
        note = csv_file("notes","syxh,doc_date,raw_text\nV1,2026-01-05,测试某甲 考虑复查")
        post("upload",{"templateId":data["templateId"],"files":[his]},400)
        post("upload",{"templateId":"unavailable","files":[lab]},400)
        batch = post("upload",{"templateId":data["templateId"],"files":[his,lab,note]})
        manifest = next(m for m in batch["manifest"] if m["modality"]=="LIS")
        self.assertEqual(manifest["fieldMapping"]["val"], "amountX")
        self.assertIn("val",manifest["unmappedColumns"])
        self.assertEqual(manifest["templateId"],data["templateId"])
        ep, = self.api(OP,"/bootstrap",tid=EMPTY)["episodes"]
        measurement, = ep["lisDetails"]
        self.assertEqual((measurement["valueAsNumber"],measurement["loincCode"],measurement["localCode"]),(0,"2345-7","A02"))
        self.assertEqual(ep["emrNotes"][0]["docDateShifted"], ep["anchorEventDate"])
        text = ep["emrNotes"][0]["deidCleanText"]
        self.assertNotIn("测试某甲", text)
        self.assertIn("考虑复查", text)
        bad = csv_file("notes","syxh,pat_id_card,doc_date,raw_text\nV1,OTHER,2026-01-05,不能挂错")
        post("upload",{"files":[bad]},400)
        self.assertEqual(len(self.api(OP,"/bootstrap",tid=EMPTY)["importBatches"]),1)
