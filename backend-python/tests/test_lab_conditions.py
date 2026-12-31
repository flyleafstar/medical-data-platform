"""从通用接入、原单时刻到按条件取数、发布与受控下载。"""
import json

from test_intake_review import request
from test_project_spaces import A, ProjectCase, PICK, FIELDS, VIEW

HIS = "syxh,id_card,visit_type,入院时间,出院时间,dept_name\nV1,P1,住院,2025-01-01 00:00:00,2025-01-02 12:00:00,内科\n"
HEAD = "source_system,source_record_id,syxh,pat_id_card,检验时间,local_code,local_name,val,unit,specimen_type,method\n"


def result(i, clock, value, unit="mg/dL", method="酶法", source="source-private", specimen="血清"):
    return f"{source},S{i},V1,P1,2025-01-01 {clock},S1,演示指标,{value},{unit},{specimen},{method}\n"


class LabConditions(ProjectCase):
    def load_rows(self, *entries, fields=FIELDS):
        self.start(scope={"fields":{"labs":fields}})
        self.grant()
        self.call("/ingestion/upload", request({"his.csv":HIS, "lis.csv":HEAD+"".join(entries)}))

    def journey(self):
        row = self.call("/dashboard", {"view":"patients"})["table"]["rows"][0]
        return self.call("/records/journey",{"episodeId": row["episode"]})

    def selection(self):
        self.govern()
        return self.act("cohort",name="全部",criteria=dict(domain="labs"))["id"]

    def test_date_and_ties_are_not_replaced_or_dropped(self):
        self.load_rows(result(1,"19:40:02",4),result(2,"09:10:03",0),result(3,"09:10:03",1),
                       result(4,"",2),result(5,"16:44",3))
        x = self.journey()
        self.assertEqual([p[1] for p in x["points"]],[0,1,3,4,2])
        self.assertEqual([x["clocks"].get(p[3]) for p in x["points"]],
                         ["09:10:03","09:10:03","16:44","19:40:02",None])
        for _,value,episode,item in x["points"]:
            r = self.call("/records/reports",dict(domain="labs",episodeId=episode,item=item,
                                                  version=self.call("/release")["version"]))
            entry, = r["selected"]["labs"]
            self.assertEqual((entry["item"], entry["valueAsNumber"], entry.get("clock")),
                             (item,value,x["clocks"].get(item)))
        self.assertNotIn("source-private",str(x))

    def test_project_fusion_and_bootstrap_respect_row_scope_and_preserve_receipts(self):
        his = HIS+"V2,P2,住院,2025-01-03,2025-01-04,外科\n"
        visible = result(1,"09:01:00",0)
        outside = result(2,"11:22:00",489621).replace("V1,P1","V2,P2").replace(",S1,演示",",PRIVATE,演示")
        held = result(3,"10:12:00",798654).replace("V1,P1","V2,P1")
        body = request({"his.csv":his, "lis.csv":HEAD+visible+outside+held})
        fields = dict(labs=FIELDS,visits=["episodeId","deptName","anchorEventDate"])
        for limits, count in ((dict(department="内科"),1), (dict(start="2050-01-01"),0)):
            with self.subTest(scope=limits):
                self.start(f"受限项目{count}",scope=dict(fields=fields,**limits))
                self.grant()
                preview = self.call("/ingestion/prepare",body)
                saved = self.call("/ingestion/prepare",dict(body,mode="commit",proof=preview["proof"]))
                batch = saved["batchId"]
                for receipt in (preview, saved, self.call("/ingestion/batches/"+batch)):
                    self.assertTrue(receipt["gate"]["restricted"])
                    self.assertEqual(receipt["gate"]["issues"],[])
                    self.assertFalse(receipt["gate"]["blocked"])
                executed = self.call("/fusion/execute",{})
                self.assertEqual(len(executed),count)
                self.assertNotRegex(str(executed),"rawSyxh|PRIVATE|489621|798654")
                if count:
                    self.assertEqual(executed[0]["lisDetails"][0]["valueAsNumber"],0)
                for actor in (self.owner, A):
                    for path in ("/bootstrap","/bootstrap?compact=1","/fusion/state","/qc/catalog",
                                 "/ingestion/batches","/ingestion/batches/"+batch):
                        data = self.call(path, actor=actor)
                        self.assertNotRegex(json.dumps(data,ensure_ascii=False),
                                            "CONFLICT|归属冲突|rawSyxh|PRIVATE|489621|798654")
                        if path.startswith("/bootstrap") or path=="/fusion/state":
                            self.assertEqual(len(data["episodes"]),count)
                            if count:
                                ep = data["episodes"][0]
                                self.assertEqual((ep["deptName"],ep["lisMetricCount"]),("内科",1))
                                if "compact" not in path:
                                    self.assertEqual(ep["lisDetails"][0]["valueAsNumber"],0)
                        if path.startswith("/bootstrap"):
                            self.assertEqual(len(data["empiRecords"]), count)
                if count:
                    state = self.call("/bootstrap")
                    owner, = state["empiRecords"]
                    self.assertEqual((owner["hisPatCnt"],owner["lisSampleCnt"],owner["pacsStudyCnt"]),(1,1,0))
                    ref = state["episodes"][0]["episodeId"]
                    trace = self.call("/records/episode",dict(episodeId=ref,evidence=True))["lineageTrace"]
                    self.assertEqual([n["stage"] for n in trace],["STAGED","DEIDENTIFIED","FUSED"])
                    self.assertNotRegex(str(trace),"原表|偏移|PRIVATE|V1|P1")
                    self.assertFalse(any(n.get("sm3Digest") for n in trace))
                self.assertNotIn("CONFLICT", str(self.call("/audit/logs",actor=A)))
                with self.svc.db.session() as db:
                    raw, = db.execute("SELECT manifest_json FROM import_batches WHERE tenant_id=? AND batch_id=?",
                                      (self.tid,batch)).fetchone()
                    self.assertIn("CONFLICT",raw)

    def test_project_aliases_preserve_issue_history_without_exposing_visit_ids(self):
        from test_batches import ref
        self.start(scope=dict(department="内科",fields={"visits":["episodeId","deptName"]}))
        self.grant()
        his = ("syxh,id_card,visit_type,admit_date,dept_name,sex_name,local_diag_name\n"
               "PRIVATE11,C11,住院,2025-01-01,内科,男,妊娠\nPRIVATE22,C22,住院,2025-01-02,外科,男,妊娠\n")
        self.call("/ingestion/upload",request({"his.csv":his}))
        catalog = self.call("/qc/catalog")
        issue, = catalog["qcIssues"]
        self.assertNotIn("PRIVATE",str(catalog))
        self.assertEqual(issue["recordKey"],issue["episodeId"])
        self.call("/empi/PRIVATE22/review",{"reviewStatus":"CONFIRMED"},status=403)
        self.call("/archive/commit",{"episodeIds":[issue["episodeId"]]},status=403)
        self.call("/qc/verify-ocr",{"docId":"outside","episodeId":issue["episodeId"]},status=403)
        self.call("/qc/issues/QC_PRIVATE22_SEX_DIAG/resolve",{"status":"QUARANTINED"},status=404)
        held = self.call("/qc/issues/"+issue["issueId"]+"/resolve",{"status":"QUARANTINED"})
        self.assertEqual((held["issueId"],held["status"]),(issue["issueId"],"QUARANTINED"))
        self.call("/qc/issues/QC_PRIVATE11_SEX_DIAG/resolve",{"status":"OPEN"},status=403)
        review = dict(issueId=issue["issueId"],version=self.call("/release")["version"],
                      decision="APPROVED",reason="已核对病案，保留原诊断待核")
        updated = self.call("/qc/review",review,A)
        self.assertEqual((updated["issueId"],updated["currentStatus"]),(issue["issueId"],"OPEN"))
        self.assertNotIn("PRIVATE",str([held,updated]))
        board = self.board()
        self.act("bind",sources=[ref(a) for a in board["assets"] if a["step"]=="ingest"],version=board["version"])
        task = self.board()["projects"][0]["tasks"][0]["id"]
        rows = self.act("inspect",taskId=task)
        self.assertEqual([r["ref"] for r in rows["rows"]],[issue["episodeId"]])
        detail = self.act("inspect",taskId=task,member=issue["episodeId"])
        self.assertNotIn("PRIVATE",str(detail))

    def test_project_lab_grants_hold_without_stage_parameters(self):
        self.load_rows(result(1,"09:00:00",0), result(2,"10:00:00",32),
                       fields=["episodeId","localCode","valueAsConcept","measureTimeShifted","unitStd"])
        episode, = self.call("/bootstrap")["episodes"]
        body = {"episodeId":episode["episodeId"]}
        listed = self.call("/records", {"view":"labs"})
        fused, = self.call("/fusion/state")["episodes"]
        self.assertNotIn("rawSyxh",fused)
        for rows in (episode["lisDetails"], fused["lisDetails"], [r["detail"] for r in listed["rows"]],
                     self.call("/records/episode",body)["lisDetails"],
                     self.call("/records/episode",dict(body,evidence=True))["lisDetails"]):
            self.assertEqual(len(rows), 2)
            for lab in rows:
                self.assertEqual((lab["localCode"], lab["unitStd"]), ("S1","mg/dL"))
                self.assertIsNone(lab.get("valueAsNumber"))
                self.assertIsNone(lab.get("valueAsConcept"))
                self.assertFalse(lab.get("localItemName") or lab.get("method") or lab.get("loincStdName"))
        self.assertEqual(self.call("/records",dict(view="labs",query="演示指标"))["total"], 0)
        journey = self.call("/records/journey", body)
        self.assertFalse(journey["points"] or journey["choices"])
        for item in journey["details"]["labs"]:
            self.assertIsNone(item["result"])
            self.assertFalse(item["name"])

    def test_clock_requires_approved_date(self):
        self.load_rows(result(1,"19:40:02",4), result(2,"09:10:03",0),
                       fields=["episodeId","localCode","valueAsNumber","unitStd"])
        x = self.journey()
        self.assertFalse(x["clocks"] or x["points"] or x["choices"])
        self.assertFalse(any(row["date"] for row in x["details"]["labs"]))
        self.assertNotIn("19:40:02", str(x))
        self.assertFalse(any(row.get("clock") for row in x["details"]["labs"]))

    def test_unit_placeholders_preserved_but_never_used_for_comparisons(self):
        self.load_rows(result(1,"12:00:00",9,"-"), result(2,"13:00:00",12,"-"))
        self.assertFalse(self.journey()["points"])
        cohort = self.selection()
        self.assertFalse(self.act("preview-cohort",view="items")["items"])
        self.act("preview-cohort",criteria=dict(domain="labs",code="S1",unit="-",minimum=10),status=400)
        check = self.act("preview-extract",cohortId=cohort,selection=PICK)["delivery"]
        self.assertTrue(check["blocked"])
        self.assertEqual(check["missing"],2)
        full = self.act("preview-extract",cohortId=cohort,selection=dict(PICK,fields=FIELDS))
        self.assertEqual(full["total"],2)
        self.assertTrue(full["delivery"]["notes"])

    def test_mixed_units_require_projection_before_freeze_and_download(self):
        self.load_rows(result(1,"15:22:33",96),result(2,"16:07:59",5,"mmol/L"))
        cohort = self.selection()
        for fields in (PICK["fields"],["valueAsNumber"]):
            req = dict(selection=dict(PICK,fields=fields),cohortId=cohort)
            pre = self.act("preview-extract",**req)
            self.assertTrue(pre["delivery"]["blocked"])
            self.assertEqual(pre["delivery"]["mixed"],1)
            self.assertEqual({g["unitStd"] for g in pre["delivery"]["groups"]},{"mg/dL","mmol/L"})
            self.act("freeze",status=409,**req,preview=pre["proof"],name="拦截",versionTag="v0",confirm=True)
        self.assertEqual(self.call("/datasets"),[])
        ds = self.freeze(cohort,selection=dict(PICK,fields=[*PICK["fields"],"unitStd"]))
        self.publish(ds)
        records = self.call("/projects/content",dict(datasetId=ds),VIEW)
        self.assertEqual({(r["unitStd"],r["valueAsNumber"]) for r in records["rows"]},{("mg/dL",96),("mmol/L",5)})
        path = self.approve(ds)
        self.assertEqual([json.loads(x) for x in self.call(path,{},VIEW).splitlines()],records["rows"])
        self.assertEqual(self.call("/datasets",actor=VIEW)[0]["delivery"]["mixed"],1)

    def test_profiles_control_cohort_same_item_and_research_table(self):
        self.load_rows(result(1,"09:00:00",10),result(2,"10:00:00",21,method="比色法"),
                       result(3,"12:00:00",30),result(4,"13:00:00",41,method="比色法"),
                       fields=FIELDS+["specimen","method"])
        self.assertEqual(len(self.journey()["choices"]),2)
        self.govern()
        rule = dict(domain="labs",code="S1",unit="mg/dL",minimum=0)
        self.act("preview-cohort",status=409,criteria=rule)
        rule["encounter"] = dict(window="stay",pick="first")
        self.act("preview-cohort",status=409,criteria=rule)
        choices = self.act("preview-cohort",view="items")["items"]
        self.assertEqual({s["method"]:s["count"] for s in choices},{"比色法":2,"酶法":2})
        items = {s["method"]:s["profile"] for s in choices}
        spec = dict(rule,profile=items["比色法"])
        pre = self.act("preview-cohort",criteria=spec)
        self.assertEqual(pre["screening"]["valid"],2)
        self.assertEqual(pre["page"]["rows"][0]["chosen"]["value"],21)
        cohort = self.act("cohort",name="分组",criteria=spec,preview=pre["preview"])["id"]
        sel = dict(PICK, rows="item")
        self.assertEqual(self.act("preview-extract",cohortId=cohort,selection=sel)["total"],2)
        all_rows = dict(PICK, rows="all")
        check = self.act("preview-extract",cohortId=cohort,selection=all_rows)["delivery"]
        self.assertTrue(check["blocked"])
        self.assertEqual(check["variants"],1)
        labs = [dict(code="S1",unit="mg/dL",key="measurement",metrics=["first"])]
        plan = dict(labs=labs,firstHours=24,beforeHours=24,afterHours=24,days=30)
        table = dict(domain="analysis",plan=plan)
        self.act("preview-extract",cohortId=cohort,selection=table,status=409)
        labs[0]["profile"] = items["酶法"]
        labs.append(dict(labs[0],key="alternate",profile=items["比色法"]))
        ds = self.freeze(cohort,selection=table)
        self.publish(ds)
        data = self.call("/projects/content",dict(datasetId=ds),VIEW)
        row, = data["rows"]
        self.assertEqual((row["measurement_first"],row["alternate_first"]),(10,21))

    def test_private_attributes_and_unapproved_conditions_do_not_leak(self):
        self.load_rows(result(1,"12:00:00",10),result(2,"12:07:00",20,source="private-lab",specimen="private-specimen"),
                       result(3,"13:28:09",40,method="private-method"))
        cohort=self.selection()
        pre=self.act("preview-extract",cohortId=cohort,selection=PICK)
        self.assertTrue(pre["delivery"]["blocked"])
        self.assertNotIn("private",str(pre))
        self.assertNotIn("specimen",str(pre))
        self.assertNotIn("method",str(pre))
        simple=self.act("preview-extract",cohortId=cohort,selection=dict(PICK,fields=["localCode"]))
        self.assertIn("索引",simple["delivery"]["purpose"])
