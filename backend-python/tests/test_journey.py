"""按项目、患者和证据来源复核，验证陈旧资料及越权访问被阻止。"""
from unittest.mock import patch

from test_project_spaces import A, SCIENTIST, VIEW, ProjectCase
from test_incremental import VISIT, LAB
from test_records import RestrictedProject


class RestrictedJourney(RestrictedProject):
    def test_hidden_conditions_separate_repeats_without_disclosure(self):
        req = self.fields_only({"labs":["measureTimeShifted","unitStd","valueAsNumber"]}, variants=True)
        journey = self.call("/records/journey",req)
        self.assertCountEqual([x["count"] for x in journey["choices"]],[2,3,4,5,6])
        self.assertEqual(len({x["id"] for x in journey["choices"]}),5)
        for choice in journey["choices"]:
            selected = self.call("/records/journey",dict(req,trend=choice["id"]))
            self.assertEqual([p[1] for p in selected["points"]],self.groups[choice["count"]-2])
            self.assertEqual(choice["unit"], "mmol/L" if choice["count"] == 6 else "mg/dL")
            for hidden in [self.code,*self.hidden,"酶法","血清","血浆","比色法","_profile"]:
                self.assertNotIn(hidden,str(selected))

    def test_visit_and_measurement_windows_precede_trends(self):
        self.load_scope()
        for eid in self.ids[2:]:
            with self.subTest(episode=eid):
                self.call("/records/journey",dict(episodeId=eid),status=404)
        req = dict(episodeId=self.ids[0])
        item = self.call("/records/journey",req,A)
        self.assertCountEqual([e["episodeId"] for e in item["timeline"]],self.ids[:2])
        self.assertEqual([p[1] for p in item["points"]],self.values[:2])
        self.assertEqual([c["count"] for c in item["choices"]],[2])
        self.assertEqual(len(item["details"]["labs"]),1)
        self.assertIn(self.markers[0],item["details"]["notes"][0]["text"])
        self.member(A,"REMOVE")
        self.call("/records/journey",req,A,403)


class JourneyTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.start(scope={"fields": {"visits": ["personId","episodeId"], "notes": ["deidCleanText"],
                                     "labs": ["localCode","valueAsNumber","unitStd","measureTimeShifted"]}})
        self.grant()

    def note(self, *, authorized=True):
        self.call("/ingestion/upload", {"files": [
            dict(name="visits.csv",encoding="utf-8",content="syxh,admit_date,id_card,pat_name\nV1,2026-03-01,P001,测试某甲"),
            dict(name="notes.csv",encoding="utf-8",content="syxh,pat_id_card,doc_date,raw_text\nV1,P001,2026-03-01,测试某甲 未见积液。建议随访。")]})
        intake = self.call("/dashboard", {"view":"notes"})
        self.assertEqual(intake["dataScope"]["stage"], "intake")
        self.assertNotIn("pending", intake["counts"])
        self.assertFalse(self.call("/dashboard", {"view":"pending"})["table"]["rows"])
        self.govern()
        if not authorized:
            self.assertFalse(intake["table"]["rows"])
            self.assertFalse(self.call("/dashboard", {"view":"pending"})["table"]["rows"])
            batch = intake["dataScope"]["batches"][0]["id"]
            self.assertFalse(self.call("/dashboard", {"batchId":batch,"view":"notes","query":"积液"})["table"]["rows"])
            # 以测试端已知的真实文书号验证拒绝，不能靠越权的列表取号。
            with self.svc.db.session() as db:
                doc, = db.execute("SELECT doc_id FROM raw_emr_docs WHERE tenant_id=?", (self.tid,)).fetchone()
            visit, = self.call("/dashboard", {"view":"visits"})["table"]["rows"]
            return {"episodeId":visit["episode"], "docId":doc}
        original, = intake["table"]["rows"]
        self.assertFalse(original["check"])
        for stage in ("govern", "fusion"):
            data = self.call("/dashboard", {"stage":stage, "view":"pending"})
            row, = data["table"]["rows"]
            self.assertTrue(row["check"])
            self.assertEqual((row["episode"],row["item"]), (original["episode"],original["item"]))
        return {"episodeId":row["episode"], "docId":row["item"]}

    def test_repeated_visits_and_grouping(self):
        self.apply(VISIT, LAB,
                   VISIT.replace("1,HIS","3,HIS").replace("V1","V2").replace("04-04","04-05"),
                   LAB.replace("2,LIS","4,LIS").replace("L1","L2").replace("V1","V2").replace("04-04","04-05").replace(",0,",",1,"),
                   LAB.replace("2,LIS","5,LIS").replace("L1","L3").replace("mg/dL","mmol/L"),
                   VISIT.replace("1,HIS","6,HIS").replace("V1","V3").replace("P1","P2"))
        self.assertEqual(self.call("/dashboard",{"view":"browse"})["view"],"patients")
        d = self.call("/dashboard",{"view":"visits2"})
        self.assertEqual((d["counts"]["patients"],d["counts"]["repeat"],d["table"]["total"]),(2,1,1))
        row = d["table"]["rows"][0]
        self.assertTrue(row["journey"])
        self.assertEqual(self.call("/dashboard",{"query":row["person"],"view":"patients"})["table"]["total"],1)
        req = {"episodeId":row["episode"]}
        x = self.call("/records/journey",req)
        self.assertEqual([p[1] for p in x["points"]],[0,1])
        self.assertEqual([c["unit"] for c in x["choices"]],["mg/dL"])
        self.assertEqual(len(x["timeline"]),2)
        point = x["points"][1]
        located = self.call("/records/journey",{"episodeId":point[2], "measurementId":point[3]})
        self.assertEqual(located["details"]["labs"][0]["id"],point[3])
        self.assertEqual(located["trend"], x["choices"][0]["id"])
        self.assertNotIn("rawSyxh",str(x))
        self.assertEqual(x["details"]["reports"], [])
        self.assertEqual(x["details"]["proof"], {})
        self.assertEqual(self.call("/records/journey",req,A)["person"],row["person"])
        self.call("/records/journey",{**req,"trend":"other"},status=409)
        self.call("/records/journey",{**req,"datasetId":"other"},status=400)
        self.member(SCIENTIST,"RESEARCH")
        for who in (VIEW,SCIENTIST):
            self.call("/records/journey",req,who,403)
        self.start("独立项目")
        self.grant()
        self.call("/records/journey",req,status=404)

    def test_standalone_is_not_a_person(self):
        self.call("/ingestion/upload",{"files":[dict(name="note.txt",content="未见异常。",encoding="utf-8")]})
        row = self.call("/dashboard",{"view":"notes"})["table"]["rows"][0]
        self.assertEqual(self.call("/dashboard",{"view":"browse"})["view"],"notes")
        self.assertFalse(row.get("journey"))
        records = self.call("/records",{"view":"notes","includeBlocked":True})
        self.assertEqual((records["independent"], records["patients"]),(1,0))
        self.call("/records/journey",{"episodeId":row["episode"]},status=404)

    def test_intake_preserves_pending_identity_and_rejects_journey(self):
        self.apply(VISIT, VISIT.replace("1,HIS","2,HIS").replace("V1","V2").replace("P1","P2"))
        # 模拟存量表里出现大小写歧义，两次就诊都不能据此串成病程。
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_visits SET id_card=CASE WHEN rowid=(SELECT min(rowid) FROM raw_visits "
                       "WHERE tenant_id=?) THEN 'Ab123' ELSE 'ab123' END WHERE tenant_id=?",(self.tid,self.tid))
        d = self.call("/dashboard", {"stage":"intake","view":"visits"})
        self.assertEqual(d["table"]["total"],2)
        self.assertNotIn("repeat",d["counts"])
        self.assertNotIn("patients",d["counts"])
        for row in d["table"]["rows"]:
            self.assertEqual(row["cells"][0],"归属待核")
            self.assertFalse(row.get("journey"))
            self.call("/records/journey",dict(episodeId=row["episode"],stage="intake",
                      scopeDigest=d["dataScope"]["digest"],version=d["version"]),status=409)

    def test_document_requires_correct_episode_scope_and_release(self):
        note = self.note()
        request = dict(episodeId=note["episodeId"], document=note["docId"], version=self.call("/release")["version"])
        doc = self.call("/records/episode", request)
        self.assertIn("未见积液", doc["text"])
        self.assertNotIn("测试某甲", str(doc))
        self.assertFalse(doc["independent"])
        self.assertFalse(set(doc) & {"batch","pages","revision"})
        for key in ("batchId","document","episodeId"):
            self.call("/records/episode", {**request, key:"another"}, status=404)
        self.call("/records/episode", {**request, "version":request["version"]+1}, status=409)
        self.call("/records/episode", {**request, "source":True}, status=400)
        self.call("/records/episode", request, VIEW, 403)
        self.start("未授权病历", scope={"fields":{"visits":["personId","episodeId"]}})
        self.grant()
        note = self.note(authorized=False)
        self.call("/records/check",note,status=403)
        self.call("/records/episode",dict(episodeId=note["episodeId"], document=note["docId"],
                                           version=self.call("/release")["version"]),status=403)

    def test_evidence_version_and_lock(self):
        req = self.note()
        def apply(last, action, status=200, **body):
            return self.call("/records/check",{**req,"action":action,"revision":last["revision"],
                             "source":last["source"],**body},status=status)
        d = self.call("/records/check",req)
        self.assertNotIn("测试某甲",str(d))
        release = self.call("/release")
        with patch("app.mapping_model.status",return_value={"mode":"external"}), patch("app.mapping_model.predict") as fn:
            draft = apply(d,"suggest")
            fn.assert_not_called()
        self.assertEqual(draft["history"][0]["engine"],"RULES")
        self.assertEqual(draft["evidence"]["1"],"检查所见/否定")
        for invalid in ({"3":"诊断/否定"},{"1":"编造的诊断"},[],{}):
            apply(draft,"verify",400,evidence=invalid)
        apply(d,"dismiss",409)
        locked = apply(draft,"verify",evidence={"2":"随访/原文描述"})
        self.assertEqual(locked["status"],"VERIFIED")
        apply(locked,"rules",409)
        dash = self.call("/dashboard",{"view":"verified"})
        self.assertEqual(dash["dataScope"]["stage"],"fusion")
        self.assertEqual(dash["table"]["total"],1)
        self.assertNotIn("pending",dash["counts"])
        self.assertFalse(self.call("/dashboard",{"stage":"intake","view":"verified"})["table"]["rows"])
        saved = dash["dataScope"]["versions"][0]["id"]
        previous = self.call("/dashboard",{"stage":"fusion","stageVersion":saved,"view":"pending"})
        self.assertFalse(previous["table"]["rows"][0]["check"])
        self.assertEqual(self.call("/release")["version"],release["version"])
        reopened = apply(locked,"reopen")
        self.assertEqual(reopened["history"][1]["evidence"],locked["evidence"])
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_emr_docs SET raw_text='来源已更新。' WHERE tenant_id=?",(self.tid,))
        stale = self.call("/records/check",req)
        self.assertEqual((stale["status"],stale["evidence"]),("OUTDATED",{}))
        self.assertIsNone(stale["history"][0]["evidence"])
        apply(reopened,"dismiss",409)
        self.member(SCIENTIST,"RESEARCH")
        for who in (VIEW,SCIENTIST):
            self.call("/records/check",req,who,403)
        self.start("其他项目")
        self.grant()
        self.call("/records/check",req,status=404)

    def test_rules_preserve_uncertainty_and_family_context(self):
        from app.note_checks import suggestions
        picks = suggestions({"1":"家族史中未见肿瘤。", "2":"Cannot rule out pneumonia.",
                             "3":"No new findings.", "4":"检查日期。"})
        self.assertEqual(picks, {"1":"病史/家族史", "2":"其他/不确定", "3":"检查所见/否定", "4":"其他/原文描述"})

    def test_model_drafts_cannot_replace_a_concurrent_review(self):
        req = self.note()
        d = self.call("/records/check",req)
        cmd = {**req,"source":d["source"],"revision":0}
        def predict(job):
            self.call("/records/check",{**cmd,"action":"dismiss"})
            return {"value":{"1":"检查所见/否定"}}
        with patch("app.mapping_model.config",return_value={"mode":"local","model":"test"}), \
                patch("app.mapping_model.predict",side_effect=predict):
            self.call("/records/check",{**cmd,"action":"suggest"},status=409)
        result = self.call("/records/check",req)
        self.assertEqual((result["revision"],result["status"]),(1,"DISMISSED"))

    def test_ocr_needs_page_review_before_ai(self):
        req = self.note()
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_emr_docs SET doc_type='EMR_PDF_OCR' WHERE tenant_id=?", (self.tid,))
        d = self.call("/records/check",req)
        self.assertTrue(d["reviewOcr"])
        self.assertFalse(self.call("/records/check",req,A)["reviewOcr"])
        self.assertIn("OCR",d["reason"])
        with patch("app.mapping_model.predict") as predict:
            for action in ("suggest","rules","verify","dismiss"):
                self.call("/records/check",{**req,"action":action,"source":d["source"],"revision":0},status=409)
            predict.assert_not_called()
        self.assertEqual(self.call("/records/check",req)["history"],[])

    def test_empty_answer_and_partial_invalid_tags(self):
        req = self.note()
        d = self.call("/records/check",req)
        with patch("app.mapping_model.config",return_value={"mode":"local","model":"test"}):
            for raw in ({}, {"1":"检查所见/否定", "2":"自创类别", "999":"诊断/否定"}):
                with patch("app.mapping_model.predict",return_value={"value":raw}):
                    d = self.call("/records/check",{**req,"source":d["source"],"revision":d["revision"],"action":"suggest"})
                self.assertEqual(d["history"][0]["engine"],"test")
                self.assertEqual(d["status"],"DRAFT")
                self.assertEqual(d["evidence"],{"1":"检查所见/否定"} if raw else {})
                self.assertIn("已忽略 2" if raw else "未选出证据句",d["warning"])
                self.assertEqual(self.call("/records/check",req)["evidence"],d["evidence"])

    def test_local_model_only_selects_sentences(self):
        req = self.note()
        cfg={"mode":"local","model":"local-qa"}
        def predict(job):
            self.assertNotIn("测试某甲",str(job))
            return {"value":{"1":"检查所见/否定"}}
        with patch("app.mapping_model.config",return_value=cfg), patch("app.mapping_model.predict",side_effect=predict):
            d = self.call("/records/check",req)
            result = self.call("/records/check",{**req,"source":d["source"],"revision":0,"action":"suggest"})
        self.assertEqual(result["history"][0]["engine"],"local-qa")
        self.assertEqual(result["status"],"DRAFT")
        with patch("app.mapping_model.config",return_value=cfg), patch("app.mapping_model.predict",return_value={"value":{"9":"诊断/否定"}}):
            result = self.call("/records/check",{**req,"source":d["source"],"revision":1,"action":"suggest"})
        self.assertEqual(result["history"][0]["engine"],"RULES")
