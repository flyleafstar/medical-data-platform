"""首页按会话、工作空间和批次隔离，抽查明细和权限变化。"""
from datetime import date, timedelta
from unittest.mock import patch
from app.crypto_utils import compute_patient_empi
from app.fusion_service import compute_tenant_multimodal_state
from test_incremental import VISIT, LAB
from test_intake_review import PATH, request
from test_s2_course import EmptyCourseCase, fresh
import test_oncology
from test_project_spaces import A, CRITERIA, FIELDS, OP, PICK, VIEW, SCIENTIST, ProjectCase
from test_research_governance import EMPTY


LAB_SCOPE = {"fields":{"visits":["episodeId"], "labs":[*FIELDS,"localItemName","loincCode","loincStdName"]}}


class ScopedDashboard(EmptyCourseCase):
    def test_batch_members_and_sources_match_visible_records_before_paging(self):
        from app.identity import episode_id
        from test_batches import ref
        day = date(2045,6,1)
        self.start(fresh(),scope=dict(LAB_SCOPE,department="CARD",start=str(day),end=str(day)))
        self.grant()

        def add(name,rows):
            data = request({name:"\n".join(rows)},profile="general")
            proof = self.call(PATH,data)["proof"]
            return self.call(PATH,dict(data,mode="commit",proof=proof))["batchId"]

        rows = ["syxh,id_card,dept_name,admit_date,discharge_date"]
        keys = []
        for dept,offset in (("CARD",0),("CARD",0),("OTHER",0),("CARD",1)):
            key,person = fresh(),fresh()
            origin = day + timedelta(days=offset-compute_patient_empi(person,self.tid)[2])
            keys.append((key,person,origin))
            rows.append(f"{key},{person},{dept},{origin},{origin+timedelta(days=2)}")
        his = add("his.csv",rows)
        key,person,origin = keys[0]
        outside = add("labs.csv",["source_record_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit",
                                 f"{fresh()},{key},{person},{origin+timedelta(days=1)},S,合成,1,mg/dL"])
        # 唯一阻断来自窗外那条检验。治理标志保留，来源与工单仍不可见。
        with self.svc.db.session() as db:
            db.execute("""INSERT INTO qc_rules VALUES('STD-LAB',?,'LIS','合成','空编码','LOCAL','','',
                'CRITICAL',1,?)""",(self.tid,str(day)))
            issue, = [i for i in compute_tenant_multimodal_state(db,self.tid)["qcIssues"] if i["ruleCode"]=="STD-LAB"]
        b = self.board()
        self.act("bind",sources=[ref(a) for a in b["assets"] if a["step"]=="ingest"],version=b["version"])
        before = self.board()["projects"][0]
        gid = before["governanceId"]
        expected = sorted(episode_id(self.tid,k) for k,_,_ in keys[:2])
        for batch in (his,gid):
            for page,member in enumerate(expected,1):
                d = self.call("/batches/detail",dict(id=batch,size=1,page=page))
                self.assertEqual(d["total"],2)
                self.assertEqual([(r["ref"],r["sources"]) for r in d["rows"]],[(member,[his])])
            hidden = episode_id(self.tid,keys[2][0])
            self.assertEqual(self.call("/batches/detail",dict(id=batch,query=hidden))["total"],0)
            for mode in ("blocked","flagged"):
                row, = self.call("/batches/detail",dict(id=batch,filter=mode))["rows"]
                self.assertEqual(row,{"ref":episode_id(self.tid,key),"pass":False,"flagged":True,"sources":[his]})
        self.assertEqual(self.call("/batches/detail",dict(id=outside))["total"],0)
        for params in (dict(id=gid),dict(projectId=self.pid)):
            scope = self.call("/batches/scope",params,A)
            self.assertEqual((scope["refs"],scope["sources"]),(expected,[his]))
            self.call("/batches/scope",dict(params,termKey=issue["termKey"]),A,404)
        self.assertEqual(before,self.board()["projects"][0])

    def test_reviews_follow_visible_series_and_refresh_on_another_batch(self):
        from test_s3_media import dicom, uid
        fields = {"images":["episodeId","modalityCode","instanceSliceCount"]}
        self.start(fresh(),scope=dict(fields=fields,department="CARD"))
        self.grant()
        day = "2041-06-07"
        for dept in ("CARD","OTHER"):
            visit, patient, study = fresh(), fresh(), uid()
            body = request({
                "his.csv": "syxh,id_card,dept_name,admit_date,discharge_date\n"
                           f"{visit},{patient},{dept},{day},{day}\n",
                "pacs.csv": "visit_id,patient_id,study_date,study_uid,modality,body_part,slice_count\n"
                            f"{visit},{patient},{day},{study},OT,CHEST,1\n",
                "capture.dcm": dicom(patient,study,day,1),
            },profile="general")
            pre = self.call(PATH,body)
            batch = self.call(PATH,dict(body,mode="commit",proof=pre["proof"]))["batchId"]
            with self.svc.db.session() as db:
                db.execute("""INSERT INTO pixel_jobs(id,tenant_id,pacs_id,author,status,created)
                    SELECT ?,tenant_id,pacs_id,?,'PENDING',? FROM raw_pacs_series
                    WHERE tenant_id=? AND batch_id=?""",(fresh(),fresh(),day,self.tid,batch))
                db.execute("""INSERT INTO asset_decisions(tenant_id,batch_id,asset,target,digest,basis,author,created)
                    VALUES(?,?,?,?,?,?,?,?)""",(self.tid,batch,fresh(),fresh(),fresh(),"合成",fresh(),day))
            visible = int(dept=="CARD")
            for params in ({},dict(stage="intake",stageBatch=batch),dict(batchId=batch)):
                page = self.call("/dashboard",dict(params,view="series"),A)
                total = visible if params else 1
                self.assertEqual(page["table"]["total"],total)
                self.assertEqual(page["counts"].get("series",0),total)
                if "batchId" not in params:
                    workflow = page["workflow"]
                    self.assertEqual(workflow["pixelReviews"],total)
                    self.assertEqual(workflow["associationReviews"],0)
                    self.assertEqual(workflow["reviewCount"],total)

    def test_project_and_batch_hide_unprovable_records_and_keep_visible_reviews(self):
        import json
        day = date(2041, 7, 17)
        self.start(fresh(), scope=LAB_SCOPE)
        self.grant()
        his = ["syxh,id_card,dept_name,admit_date,discharge_date"]
        header = "source_record_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit"
        labs = [header]
        for dept in ("CARD", "OTHER"):
            visit, patient = fresh(), fresh()
            origin = day - timedelta(days=compute_patient_empi(patient, self.tid)[2])
            his.append(f"{visit},{patient},{dept},{origin},{origin + timedelta(days=1)}")
            for offset in (0, 1):
                labs.append(f"{fresh()},{visit},{patient},{origin + timedelta(days=offset)},S,合成检验,0,mg/dL")
        labs.append(f"{fresh()},,{fresh()},{day},U,待复核,1,mg/dL")
        body = request({"his.csv":"\n".join(his), "lis.csv":"\n".join(labs)},profile="general",gateMode="isolate")
        pre = self.call(PATH,body)
        batch = self.call(PATH,dict(body,mode="commit",proof=pre["proof"]))["batchId"]
        # 同科且平移日期合规的更正仍可复核，另一科、窗外以及缺就诊依据的不能计入。
        for lab in labs[1:4]:
            change = request({"change.csv":header+"\n"+lab.replace(",0,mg",",2,mg")})
            preview = self.call(PATH,dict(change,mode="correctionPreview"))
            self.call(PATH,dict(change,mode="correctionPropose",proof=preview["proof"]))
        self.assertEqual(self.call("/dashboard",{},A)["workflow"]["intakeReviews"],3)
        with self.svc.db.session() as db:
            scope = dict(LAB_SCOPE, department="CARD", start=str(day), end=str(day))
            db.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(scope),self.tid))
            db.execute("""INSERT INTO raw_labs(lab_id,tenant_id,batch_id,syxh,pat_id_card,exam_date,local_name,created_at)
                VALUES(?,?,?,?,?,?,'无关联',?)""",(fresh(),self.tid,batch,fresh(),fresh(),str(day),str(day)))
        for params in ({}, dict(stage="intake",stageBatch=batch), dict(batchId=batch)):
            d = self.call("/dashboard",dict(params,view="labs"),A)
            self.assertEqual((d["counts"]["labs"],d["table"]["total"],len(d["table"]["rows"])),(1,1,1))
            self.assertEqual([g["count"] for g in d["groups"]],[1])
            for view in ("held","excluded","orphans"):
                result = self.call("/dashboard",dict(params,view=view),A)
                self.assertEqual(result["counts"].get(view,0),0)
                self.assertEqual(result["table"]["total"],0)
                self.assertFalse(result["table"]["rows"])
            if "batchId" not in params:
                self.assertEqual(d["workflow"]["intakeReviews"],1)
                self.assertEqual(d["workflow"]["reviewCount"],1)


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
            self.assertIs(type(first["cells"][4]), float)
            self.assertEqual(first["cells"][4], 0.0)
            self.assertEqual(first["cells"][-2:], ["未授权","未授权"])
            detail = self.call("/records/episode", {"episodeId":first["episode"]})
            self.assertFalse({"loincCode","loincStdName"} & detail["lisDetails"][0].keys())
            with self.svc.db.session() as conn:
                self.assertEqual(conn.execute("""SELECT count(*) FROM audit_chain
                    WHERE tenant_id=? AND action_code='DASHBOARD_READ'""", (self.tid,)).fetchone()[0], 2)
                conn.execute("UPDATE raw_labs SET val=5,val_text='5' WHERE tenant_id=?", (self.tid,))
            self.assertEqual(labs()["cells"][4], 5.0)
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
            self.assertEqual(refreshed["table"]["rows"][0]["cells"][4], 3.0)
            self.assertEqual(show(1, refreshed["revision"]), {"unchanged":True})

    def test_indexed_labs_match_full_fusion_including_original_and_mapped_codes(self):
        self.start(scope=LAB_SCOPE)
        self.grant()
        self.check_indexed_labs(intake=True)

    def test_legacy_indexed_labs_include_reviewed_mapping(self):
        self.owner, self.tid = OP, EMPTY
        self.check_indexed_labs(intake=False)

    @patch("app.lab_pages.MIN_LABS", 1)
    def check_indexed_labs(self, *, intake):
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
                if intake:
                    self.assertEqual(quick[1]["dataScope"]["stage"], "intake")
                    self.assertEqual(rows[0]["cells"][-2:], ["2345-7","2345-7"])
                    self.assertEqual(quick[6]["table"]["total"],0)
                else:
                    self.assertNotIn("dataScope", quick[1])
                    self.assertEqual(rows[0]["cells"][-2:], ["2345-7","1558-6"])
                    self.assertEqual(quick[6]["table"]["total"],2)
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
        self.start(scope=LAB_SCOPE)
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
        self.start(scope=LAB_SCOPE)
        self.call("/dashboard",{},status=403)
        self.grant()
        empty = self.call("/dashboard",{})
        self.assertFalse(empty["counts"])
        self.assertEqual(self.call("/dashboard",{"since":empty["revision"]}),{"unchanged":True})
        visit = self.apply(VISIT)["batchId"]
        lab = self.apply(LAB, LAB.replace("2,LIS","3,LIS").replace("L1","L2"))["batchId"]
        current = self.call("/dashboard",{"since":empty["revision"]})
        counts = current["counts"]
        self.assertEqual(current["dataScope"]["stage"],"intake")
        self.assertFalse(counts.keys() & {"pass","blocked","changed"})
        self.assertEqual([counts[k] for k in ("patients","visits","labs","tested","unmapped")],[1,1,2,1,2])
        self.assertNotIn("labs",self.call("/dashboard",{"batchId":visit})["counts"])
        page = self.call("/dashboard",{"batchId":lab,"size":1,"page":2})
        self.assertEqual((page["table"]["page"],page["table"]["total"]),(2,2))
        self.assertNotIn("visits",page["counts"])
        self.assertEqual(page["table"]["rows"][0]["cells"][4],"0")
        staged = self.call("/dashboard",{"stage":"intake","stageBatch":lab,"size":1,"page":2})
        self.assertEqual(staged["table"]["total"],2)
        self.assertNotIn("visits",staged["counts"])
        self.assertEqual(staged["table"]["rows"][0]["cells"][4],0.0)
        self.assertEqual(self.call("/dashboard",{"view":current["groups"][0]["id"]})["table"]["total"],2)
        for bad in ({"size":0},{"page":False},{"tenantId":"OTHER"},{"batchId":[]},{"view":{}},{"view":"constructor"},{"view":"lab-missing"}):
            self.call("/dashboard",bad,status=400)
        self.start("乙")
        self.grant()
        self.call("/dashboard",{"batchId":lab},status=404)
        self.assertFalse(self.call("/dashboard",{"since":current["revision"]})["counts"])

    @patch("app.lab_pages.MIN_LABS", 1)
    def test_batch_preview_cannot_reveal_hidden_values_or_mapping_counts(self):
        self.start(scope={"fields":{"labs":["localCode"]}})
        self.grant()
        visit = self.apply(VISIT)["batchId"]
        lab = self.apply(LAB.replace(",0,mg",",731,mg"))["batchId"]
        for params in (dict(batchId=lab), dict(stage="intake",stageBatch=lab), {}):
            d = self.call("/dashboard",dict(params,view="labs"))
            self.assertFalse(d["counts"].keys() & {"visits","before","changed","mapped","unmapped"})
            row, = d["table"]["rows"]
            self.assertEqual(row["cells"][1:],["","","S1",None,"","未授权","未授权"])
            self.assertNotIn("合成检验",str(d["groups"]))
            for query in ("合成检验","mg/dL"):
                self.assertEqual(self.call("/dashboard",dict(params,view="labs",query=query))["table"]["total"],0)
        self.assertNotIn("labs",self.call("/dashboard",dict(stage="intake",stageBatch=visit))["counts"])
        for params in (dict(size=0),dict(page=False)):
            self.call("/dashboard",dict(params,stage="fusion"),status=400)
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET pat_id_card='different' WHERE tenant_id=?", (self.tid,))
        with patch("app.governance.compute_tenant_multimodal_state",wraps=compute_tenant_multimodal_state) as fuse:
            self.assertFalse(self.call("/dashboard",{"view":"labs"})["table"]["rows"])
            fuse.assert_called_once()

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

    def test_home_does_not_publish_workspace_wide_media_counts_in_restricted_projects(self):
        for i,scope in enumerate(({"fields":{"visits":["episodeId"]}},
                                  {"department":"心内科","fields":{"images":["modalityCode"]}})):
            self.start(name=f"受限影像目录{i}",scope=scope)
            self.grant()
            csv = "patient_id,study_date,study_uid,series_uid,modality\nP01,2025-01-01,1.2.3,1.2.3.4,CT\n"
            self.call("/ingestion/upload",{"files":[dict(name="pacs.csv",content=csv,encoding="utf-8")]})
            entry = next(w for w in self.api(OP,"/projects/home")["workspaces"] if w["tenantId"]==self.tid)
            self.assertNotIn("imaging",entry)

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
