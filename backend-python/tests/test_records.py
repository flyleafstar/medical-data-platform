"""真实 HTTP 接口，使用临时库中的合成病例。"""
import json
import unittest
from unittest.mock import patch

import test_research_governance as gov
from test_research_governance import A, ADMIN, B, EMPTY, OP, VIEW


class RecordTests(unittest.TestCase):
    setUp = gov.ResearchApiTests.setUp
    api = gov.ResearchApiTests.api
    prepare = gov.ResearchApiTests.prepare
    request = gov.ResearchApiTests.request
    approve = gov.ResearchApiTests.approve

    def terms(self):
        return self.api(OP, "/standards/catalog")["items"]

    def item(self, code="JY_CTNT"):
        return next(t for t in self.terms() if t["localCode"] == code)

    def entry(self, term=None, code="12345-5"):
        term = term or self.item()
        return {"key": term["key"], "revision": term["revision"], "stdCode": code, "stdName": "仅测试标准项",
                "basis": "合成参考表", "version": "v1"}

    def review(self, term, who=A, decision="APPROVED", status=200):
        body = {"entries": [self.entry(term)], "decision": decision, "reason": "合成数据核对"}
        return self.api(who, "/standards/review", body, status=status)

    def test_approval_publication_and_artifact_share_one_view(self):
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
        body = {"entries": [self.entry()]}
        self.api(ADMIN, "/standards/submit", body)
        self.review(self.item(), ADMIN, status=403)
        self.review(self.item())
        self.api(OP, "/standards/submit", body, status=409)
        self.api(OP, "/standards/submit", {"entries": [self.entry(code="1111-4")]})
        self.review(self.item(), decision="REJECTED")
        self.assertEqual(self.item()["active"]["stdCode"], "12345-5")
        self.api(OP, "/standards/submit", {"entries": [{**self.entry(), "action": "CLEAR"}]})
        self.assertIn("active", self.item())
        self.review(self.item())
        term = self.item()
        self.assertFalse(term.get("active"))
        self.assertEqual([c["status"] for c in term["history"]], ["APPROVED", "REJECTED", "APPROVED"])
        lab = self.api(OP, "/records", {"view": "labs", "query": "JY_CTNT"})["rows"][0]["detail"]
        self.assertEqual(lab["loincCode"], term["native"]["stdCode"])

    def test_all_or_nothing_invalid_rows_and_permissions(self):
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

    def test_identity_includes_unit_and_batch(self):
        with self.svc.db.session() as conn:
            conn.execute("""INSERT INTO raw_labs(lab_id,tenant_id,batch_id,syxh,exam_date,local_code,local_name,
                val,unit,created_at) SELECT 'OTHER',tenant_id,'BATCH_B',syxh,exam_date,local_code,local_name,0,unit,created_at
                FROM raw_labs WHERE lab_id='LAB_004'""")
        term = next(t for t in self.terms() if t["localCode"] == "JY_FPG" and t["unit"] == "mmol/L"
                    and t["batchId"] != "BATCH_B")
        self.api(OP, "/standards/submit", {"entries": [self.entry(term)]})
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
        ep = next(e for e in self.api(OP,"/bootstrap")["episodes"]
                  if e["pacsSeriesList"] and e["localProcCode"] and e["lisDetails"])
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
        import csv
        import io
        keys = [t["key"] for t in self.terms() if t["localCode"] in ("JY_CTNT","JY_CEA")]
        for wrong in (["unknown"], [keys[0]] * 2, [{}]):
            self.api(OP, "/standards/template", {"keys": wrong}, status=400)
        text = self.api(OP,"/standards/template",{"keys":keys})["text"]
        table = list(csv.reader(io.StringIO(text)))
        table[1][-4:] = ["12345-5",'样例,"含逗号"', "v1", "合成测试"]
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
        self.api(OP,path,{"status":"OPEN"})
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
