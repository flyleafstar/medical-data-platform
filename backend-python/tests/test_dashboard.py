"""首页按会话、工作空间和批次隔离，抽查明细和权限变化。"""
from unittest.mock import patch
from app.fusion_service import compute_tenant_multimodal_state
from test_incremental import VISIT, LAB
import test_oncology
from test_project_spaces import A, CRITERIA, OP, PICK, VIEW, SCIENTIST, ProjectCase


class Dashboard(ProjectCase):
    def test_navigation_reuses_one_projection_but_rechecks_data_and_access(self):
        self.start()
        self.grant()
        self.apply(VISIT, LAB)
        with patch("app.governance.compute_tenant_multimodal_state", wraps=compute_tenant_multimodal_state) as fuse:
            def labs():
                return self.call("/dashboard", {"view": "labs"})["table"]["rows"][0]
            first = labs()
            self.call("/dashboard", {"view":"visits"})
            self.call("/records/journey", {"episodeId":first["episode"]})
            self.call("/catalog")
            self.board()
            self.assertEqual(fuse.call_count, 1)
            self.assertEqual(first["cells"][4], "0")
            with self.svc.db.session() as conn:
                self.assertEqual(conn.execute("""SELECT count(*) FROM audit_chain
                    WHERE tenant_id=? AND action_code='DASHBOARD_READ'""", (self.tid,)).fetchone()[0], 2)
                conn.execute("UPDATE raw_labs SET val=5,val_text='5' WHERE tenant_id=?", (self.tid,))
            self.assertEqual(labs()["cells"][4], "5")
            self.assertEqual(fuse.call_count, 2)
            self.call("/dashboard", {"view":"labs"}, A)
            self.assertEqual(fuse.call_count, 3)
            self.assertNotIn("table", self.call("/dashboard", {"view":"labs"}, VIEW))
            self.call("/records/episode", {"episodeId":first["episode"]}, VIEW, status=403)
            self.start("乙")
            self.grant()
            self.assertEqual(self.call("/dashboard", {"view":"labs"})["table"]["total"], 0)

    def test_switch_reuses_only_two_authorized_projects_and_refreshes_changes(self):
        ids = []
        for title in ("甲","乙","丙"):
            self.start(title)
            self.grant()
            self.apply(VISIT, LAB)
            ids.append(self.tid)
        with patch("app.governance.compute_tenant_multimodal_state", wraps=compute_tenant_multimodal_state) as fuse:
            def show(i, since=""):
                self.tid = ids[i]
                return self.call("/dashboard", {"view":"labs", "since":since})
            a, b = show(0), show(1)
            self.assertNotEqual(a["table"], b["table"])
            self.assertEqual(show(0)["table"], a["table"])
            self.assertEqual(fuse.call_count, 2)
            show(2)
            self.assertEqual(show(1)["table"], b["table"])
            self.assertEqual(fuse.call_count, 4)
            with self.svc.db.session() as db:
                db.execute("UPDATE raw_labs SET val=3,val_text='3' WHERE tenant_id=?", (ids[1],))
            refreshed = show(1, b["revision"])
            self.assertEqual(refreshed["table"]["rows"][0]["cells"][4], "3")
            self.assertEqual(show(1, refreshed["revision"]), {"unchanged":True})

    @patch("app.lab_pages.MIN_LABS", 1)
    def test_indexed_labs_match_full_fusion_including_original_and_mapped_codes(self):
        self.start()
        self.grant()
        self.apply(VISIT, LAB, LAB.replace("2,LIS","3,LIS").replace("L1","L2").replace(",0,mg",",1,mg"))
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET loinc_code='2345-7' WHERE tenant_id=?", (self.tid,))
            batch, code, name, unit = db.execute("""SELECT batch_id,local_code,local_name,unit FROM raw_labs
                WHERE tenant_id=? LIMIT 1""", (self.tid,)).fetchone()
        change = {("MEASUREMENT_LIS",batch,code,name,unit): {"id":1,"version":"test","stdCode":"1558-6"}}
        def selected():
            data = [self.call("/dashboard", {"view":v,"page":n,"size":1})
                    for v,n in (("browse",1),("labs",1),("labs",2),("visits",1))]
            data.append(self.call("/dashboard", {"view":data[0]["groups"][0]["id"]}))
            data.extend(self.call("/dashboard", {"view":"labs","query":q,"size":1,"page":2})
                        for q in ("2345-7","1558-6","MG/dL","无匹配项"))
            data.append(self.call("/dashboard", {"view":"patients","query":"男"}))
            return data
        with patch("app.lab_pages.approved",return_value=change), patch("app.standards.approved",return_value=change):
            with patch("app.governance.compute_tenant_multimodal_state",side_effect=AssertionError("full scan")):
                quick = selected()
                rows = [q["table"]["rows"][0] for q in quick[1:3]]
                self.assertEqual(rows[0]["cells"][-2:], ["2345-7","1558-6"])
                self.assertNotEqual(rows[0]["item"],rows[1]["item"])
                event = {"episodeId":rows[0]["episode"]}
                course = self.call("/records/journey", event)
                self.assertTrue(self.call("/bootstrap?compact=1")["episodes"][0]["labsDeferred"])
                summary = self.call("/catalog")["episodes"][0]
                detail = self.call("/records/episode", event)
                self.assertEqual(len(detail["lisDetails"]), 2)
            self.svc.db.close_reader()
            with patch("app.lab_pages.MIN_LABS", 1000):
                full = selected()
                for fast, slow in zip(quick,full):
                    for field in ("table","counts","groups"):
                        self.assertEqual(fast[field],slow[field])
                self.assertEqual(self.call("/records/journey",event),course)
                self.assertEqual(self.call("/catalog")["episodes"][0],summary)
                self.assertEqual(self.call("/records/episode",event),detail)
        self.svc.db.close_reader()
        query = {"view":"labs","query":"2345-7"}
        self.assertEqual(self.call("/dashboard",query)["table"]["total"],2)
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET loinc_code='' WHERE tenant_id=?", (self.tid,))
        self.assertEqual(self.call("/dashboard",query)["table"]["total"],0)
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET syxh='' WHERE tenant_id=?", (self.tid,))
        with patch("app.governance.compute_tenant_multimodal_state", wraps=compute_tenant_multimodal_state) as fuse:
            self.call("/dashboard", {"view":"labs"})
            fuse.assert_called_once()

    @patch("app.lab_pages.MIN_LABS", 1)
    def test_version_list_skips_fusion_but_open_rechecks_each_selected_value(self):
        self.start()
        self.grant()
        self.apply(VISIT,LAB)
        self.govern()
        group = self.act("cohort",name="入组名单",criteria=CRITERIA)["id"]
        key = self.freeze(group)
        route = "/projects?view=versions"
        self.assertEqual(self.call(route,actor=VIEW)["space"]["versions"], [])
        self.publish(key)
        with patch("app.governance.compute_tenant_multimodal_state",side_effect=AssertionError("full scan")):
            light = self.call(route)
            self.assertFalse(light["projects"] or light["assets"] or light["space"]["members"])
            self.assertEqual(light["space"]["versions"][0]["cohortName"],"入组名单")
            self.assertNotIn("cohortName", self.call(route,actor=VIEW)["space"]["versions"][0])
            body = {"datasetId":key}
            self.assertEqual(self.call("/projects/content",body,VIEW)["total"],1)
            with self.svc.db.session() as db:
                db.execute("UPDATE raw_labs SET val=9 WHERE tenant_id=?", (self.tid,))
            self.call("/projects/content",body,VIEW,status=409)

    @patch("app.lab_pages.MIN_LABS", 1)
    def test_item_preview_keeps_other_measurements_and_rechecks_membership(self):
        self.start()
        self.grant()
        self.apply(VISIT,LAB,LAB.replace("2,LIS","3,LIS").replace("L1","L2").replace(",0,mg",",1,mg"))
        self.govern()
        group = self.act("cohort",name="入组名单",criteria={**CRITERIA,"minimum":1})["id"]
        key = self.freeze(group,selection={**PICK,"rows":"item"})
        self.publish(key)
        with patch("app.governance.compute_tenant_multimodal_state",side_effect=AssertionError("full scan")):
            self.assertEqual(self.call("/projects/content",{"datasetId":key},VIEW)["total"],2)
            with self.svc.db.session() as db:
                db.execute("UPDATE raw_labs SET val=0 WHERE tenant_id=?", (self.tid,))
            self.call("/projects/content",{"datasetId":key},VIEW,status=409)

    def test_compact_bootstrap_keeps_labs_on_demand(self):
        self.start()
        self.grant()
        self.apply(VISIT, LAB)
        compact = self.call("/bootstrap?compact=1")
        ep = compact["episodes"][0]
        self.assertTrue(ep["labsDeferred"])
        self.assertNotIn("lisDetails", ep)
        self.assertEqual(ep["lisMetricCount"], 1)
        version = compact["releaseDetails"]["version"]
        detail = self.call("/records/episode", {"episodeId":ep["episodeId"],"version":version})
        full = self.call("/bootstrap")
        self.assertEqual(detail["lisDetails"], full["episodes"][0]["lisDetails"])
        self.assertEqual(full["mappingTemplates"], self.call("/ingestion/mapping-templates"))
        self.call("/bootstrap?compact=1", actor=VIEW, status=403)
        self.apply(LAB.replace("2,LIS", "3,LIS").replace("L1", "L2"))
        self.call("/records/episode", {"episodeId":ep["episodeId"],"version":version}, status=409)

    def test_cached_version_rechecks_selected_values_and_revocation(self):
        key = self.freeze(self.prepare())
        self.publish(key)
        body = {"datasetId":key}
        expected = self.call("/projects/content", body, VIEW)
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET val=42 WHERE tenant_id=? AND local_code='S2'", (self.tid,))
        self.assertEqual(self.call("/projects/content", body, VIEW), expected)
        with self.svc.db.session() as conn:
            conn.execute("UPDATE raw_labs SET val=42 WHERE tenant_id=? AND local_code='S1'", (self.tid,))
        self.call("/projects/content", body, VIEW, status=409)
        self.call("/release/revoke", dict(body,revision=2,comment="软件测试撤回授权"), A)
        self.call("/projects/content", body, VIEW, status=404)

    def test_counts_match_pages_and_import_refresh(self):
        self.start()
        self.call("/dashboard",{},status=403)
        self.grant()
        empty = self.call("/dashboard",{})
        self.assertFalse(empty["counts"])
        self.assertEqual(self.call("/dashboard",{"since":empty["revision"]}),{"unchanged":True})
        visit = self.apply(VISIT)["batchId"]
        lab = self.apply(LAB, LAB.replace("2,LIS","3,LIS").replace("L1","L2"))["batchId"]
        current = self.call("/dashboard",{"since":empty["revision"]})
        counts = current["counts"]
        self.assertEqual([counts[k] for k in ("patients","visits","labs","tested","unmapped")],[1,1,2,1,2])
        self.assertNotIn("labs",self.call("/dashboard",{"batchId":visit})["counts"])
        page = self.call("/dashboard",{"batchId":lab,"size":1,"page":2})
        self.assertEqual((page["table"]["page"],page["table"]["total"]),(2,2))
        self.assertNotIn("visits",page["counts"])
        self.assertEqual(page["table"]["rows"][0]["cells"][4],"0")
        self.assertEqual(self.call("/dashboard",{"view":current["groups"][0]["id"]})["table"]["total"],2)
        for bad in ({"size":0},{"page":False},{"tenantId":"OTHER"},{"batchId":[]},{"view":{}},{"view":"constructor"},{"view":"lab-missing"}):
            self.call("/dashboard",bad,status=400)
        self.start("乙")
        self.grant()
        self.call("/dashboard",{"batchId":lab},status=404)
        self.assertFalse(self.call("/dashboard",{"since":current["revision"]})["counts"])

    def test_readers_see_only_permitted_versions_even_on_refresh(self):
        group = self.prepare()
        first = self.call("/qc/effects",{"baselineId":"latest"})
        self.assertTrue(first["history"][0]["automatic"])
        self.assertEqual(first["priorTotals"],first["totals"])
        self.assertEqual(first["history"][0]["id"],first["baselineId"])
        self.member(SCIENTIST,"RESEARCH")
        key = self.freeze(group)
        for who,n in ((VIEW,0),(SCIENTIST,1)):
            d = self.call("/dashboard",{"view":"labs"},who)
            self.assertEqual(len(d["versions"]),n)
            self.assertTrue(d["limited"])
            self.assertFalse(d.keys() & {"counts","table","groups"})
            self.call("/dashboard",{"batchId":"anything"},who,403)
        self.publish(key)
        seen = self.call("/dashboard",{},VIEW)
        self.assertEqual([v["datasetId"] for v in seen["versions"]],[key])
        self.call("/release/revoke",{"datasetId":key,"revision":2,"comment":"停止访问"},A)
        self.assertFalse(self.call("/dashboard",{"since":seen["revision"]},VIEW)["versions"])

    def test_standalone_and_legacy_projection(self):
        self.start(scope={"fields":{"notes":["noteDomain"]}})
        self.grant()
        self.call("/ingestion/upload",{"files":[dict(name="note.txt",content="独立文书",encoding="utf-8")]})
        d = self.call("/dashboard",{})
        self.assertEqual((d["counts"]["assets"],d["counts"]["notes"]),(1,1))
        self.assertNotIn("patients",d["counts"])
        self.assertNotIn("visits",d["counts"])
        self.api(VIEW,"/dashboard",{},status=403)
        self.api(OP,"/datasets",{"name":"只看已获准记录"})
        rel = self.api(A,"/release")
        self.api(A,"/release/publish",{"version":rel["version"],"comment":"只发布合格数据"})
        read = self.api(VIEW,"/dashboard",{"view":"events"})
        self.assertEqual(read["table"]["total"],rel["validRows"])
        self.assertFalse(read["counts"].keys() & {"blocked","slides","before","held","sources"})
        self.api(VIEW,"/dashboard",{"batchId":"any"},status=403)

    def test_image_catalogue_respects_project_membership_and_index_only_data(self):
        self.start(scope={"fields":{"images":["modalityCode"]}})
        self.grant()
        self.member(SCIENTIST,"RESEARCH")
        csv = "patient_id,study_date,study_uid,series_uid,modality\nP01,2025-01-01,1.2.3,1.2.3.4,CT\n"
        self.call("/ingestion/upload",{"files":[dict(name="pacs.csv",content=csv,encoding="utf-8")]})
        def entries(actor):
            return {w["tenantId"]:w for w in self.api(actor,"/projects/home")["workspaces"]}
        self.assertEqual(entries(OP)[self.tid]["imaging"],dict(series=1,stored=0,slides=0))
        for actor in (VIEW,SCIENTIST):
            self.assertNotIn("imaging", entries(actor)[self.tid])
            self.call("/dashboard",{"view":"images"},actor,status=403)
            self.call("/dashboard",{"view":"series","layout":"preview"},actor,status=403)
        request = dict(view="series",layout="preview")
        table = self.call("/dashboard",request)["table"]
        self.assertEqual(1,table["total"])
        self.assertEqual(1,table["gallery"]["counts"]["series"])
        series = table["gallery"]["table"]["rows"][0]["series"][0]
        self.assertFalse(series["available"])
        self.call("/dashboard",dict(request,activeItem="absent"),status=404)
        self.call("/dashboard",dict(request,activeItem=series["seriesKey"]))
        self.call("/dashboard",dict(view="series",activeItem=series["seriesKey"]),status=400)
        for query in ("CT","仅索引","MR"):
            table = self.call("/dashboard",dict(request,query=query))["table"]
            self.assertEqual(table["total"],table["gallery"]["counts"]["series"])
        for extra in (dict(view="events"),dict(episodeId="any"),dict(modality=[]),dict(layout="unknown")):
            self.call("/dashboard",{**request,**extra},status=400)
        self.assertEqual(self.call("/dashboard",{"view":"images"})["counts"]["stored"],0)
        for extra in ({"batchId":"any"},{"cohort":"ALL"},{"modality":[]},{"seriesKey":"missing"},{"episodeId":0}):
            self.call("/dashboard",{"view":"images",**extra},status=400)
        self.call("/dashboard",{"view":"series","modality":"CT"},status=400)
        self.api(VIEW,"/dashboard",{"view":"images"},status=403)

    def test_large_course_last_page(self):
        from app.batch_service import page_of
        events = range(2294371)
        page = page_of(events, {"size":20,"page":114719})
        self.assertEqual(page["rows"],events[-11:])

    def test_study_drills_are_paged_by_event(self):
        from app.extraction import SCHEMA
        test_oncology.OncologyHttpTests.prepare_study(self)
        self.start(scope={"fields":{"study":SCHEMA["study"]}})
        self.grant()
        self.call("/oncology/import",{"study":"msk"})
        d = self.call("/dashboard",{"view":"course","size":4,"page":2})
        self.assertEqual(d["population"]["ALL"],3)
        rows = self.call("/dashboard",{"view":"course"})["table"]["rows"]
        self.assertEqual([(r["ref"], r["cells"][2]) for r in rows],
                         sorted((r["ref"], r["cells"][2]) for r in rows))
        self.assertEqual(len({(r["ref"], r["item"]) for r in rows}),6)
        self.assertEqual(d["table"]["total"],6)
        self.assertEqual(len(d["table"]["rows"]),2)
        self.assertEqual(self.call("/dashboard",{"view":"strict"})["table"]["total"],1)
        self.call("/dashboard",{"cohort":"ISPY"},status=400)
