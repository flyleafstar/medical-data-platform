"""CARD-S3 当前来源。实际接入均为每次新造的项目文件或 v5 变更。"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import csv
import io
import json
import os
import secrets
import tempfile
from unittest.mock import patch

from app.extraction import SCHEMA
from app.governance import Actor, Controls
from app.incremental import COURSE
from app.stage_intake import original
from test_project_spaces import A, ProjectCase, ref


def new_key():
    return secrets.token_hex(12)


def csv_text(rows, fields=None):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields or list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


class IntakeView(ProjectCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"TMPDIR":tempfile.gettempdir(), "NO_PROXY":"*", "no_proxy":"*"},
                                     clear=True))
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        with self.svc.db.session() as db:
            for table in ("raw_visits", "raw_labs", "raw_pacs_series", "raw_emr_docs", "feed_events",
                          "import_batches", "raw_care_events", "standard_changes"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0], 0)
        self.start(name="接入原值验证"+new_key()[:6], scope={"fields": {
            k: SCHEMA[k] for k in ("visits","labs","images","notes")}})
        self.grant()
        self.pid_raw, self.vid, self.labid = new_key(), new_key(), new_key()
        self.t0 = datetime(2048,1,1) + timedelta(seconds=secrets.randbelow(31536000))
        self.sent = datetime(2097,1,1,tzinfo=timezone.utc)+timedelta(seconds=secrets.randbelow(31536000))
        self.value = str(secrets.randbelow(600)+5)+".70"
        self.diag = "D"+new_key()[:7]

    def row(self, n, domain, **kw):
        stamp = self.t0 + timedelta(seconds=n)
        row = dict(change_no=n, operation="UPSERT", domain=domain, patient_key=self.pid_raw, visit_key=self.vid,
                   event_date=str(stamp.date()), updated_at=(self.sent+timedelta(seconds=n)).isoformat())
        if domain=="HIS":
            row.update(record_key=self.vid, department="CARD", visit_type="INPATIENT", admitted_at=str(stamp),
                       discharged_at=str(stamp+timedelta(days=4)), item_code=self.diag, item_name="来源诊断")
        elif domain=="LIS":
            row.update(record_key=self.labid, department="CARD", sampled_at=str(stamp), item_code="CAR01",
                       item_name="肌酐", specimen="血清", method="酶法", result_kind="NUMBER",
                       result_value=self.value, unit="mg/dL")
        else:
            row.update(record_key=new_key(), event_kind="treatment", event_code="RXA",
                       event_time=str(stamp), event_value="GIVEN")
        return dict(row, **kw)

    def ingest(self, *rows):
        payload = {"source":"CSV","csv":csv_text(rows,COURSE)}
        pre = self.call("/feeds/preview", payload)
        self.assertEqual(pre["status"], "PREVIEW", pre.get("error"))
        result = self.call("/feeds/run", dict(payload,token=pre["token"]))
        self.assertEqual(result["status"], "APPLIED")
        return result["batchId"]

    def package(self, tables):
        files = [dict(name=name+".csv",encoding="utf-8",content=csv_text(rows)) for name,rows in tables.items()]
        return dict(packageName="合成接入"+new_key()[:8],files=files, profile="general")

    def visit(self, **fields):
        return dict(syxh=self.vid,id_card=self.pid_raw,visit_type="INPATIENT",dept_name="CARD",
                    admit_date=str(self.t0),discharge_date=str(self.t0+timedelta(days=2)),
                    local_diag_code=self.diag,local_diag_name="合成诊断") | fields

    def upload(self, tables):
        body = self.package(tables)
        pre = self.call("/ingestion/prepare",dict(body,mode="preview"))
        result = self.call("/ingestion/prepare",dict(body,mode="commit",proof=pre["proof"]))
        self.assertEqual(result["held"],0)
        return result["batchId"]

    def project(self, sources, transform=None):
        with self.svc.db.session() as db:
            ctl = Controls(self.svc.db,db,self.tid,Actor(*self.owner,"验收"))
            clinical = ctl.clinical_state()["episodes"]
            snapshot = deepcopy(clinical)
            selected = []
            for ep in clinical:
                copy = dict(ep,_hasVisit=ep["batchId"] in sources)
                for field in ("lisDetails","pacsSeriesList","emrNotes"):
                    copy[field] = [r for r in ep[field] if r["batchId"] in sources]
                selected.append(copy)
            if transform:
                selected = transform(deepcopy(selected))
            before = deepcopy(selected)
            writes = db.total_changes
            output = original(ctl, selected, sources)
            self.assertEqual(writes,db.total_changes)
            self.assertTrue(selected==before and clinical==snapshot)
            dump = json.dumps(output,ensure_ascii=False)
            self.assertFalse(any(x in dump for x in (self.vid,self.pid_raw,self.labid,"rawSyxh","MANUAL_LINK",
                "mappingRevision","diagnosisRevision","procedureRevision","standardEdition","standardVersion",
                "crossModalQcStatus","lineageTrace","conflictDetail","archiveNo","careEvents","pixelCopyId")))
            return output,clinical

    def approve(self, targets):
        def catalog():
            return self.call("/standards/catalog")["items"]
        entries = []
        for term in catalog():
            choice = targets.get(term["domain"])
            if not choice:
                continue
            proposal = term.get("candidate") if choice=="candidate" else choice
            self.assertTrue(proposal, term.get("caution"))
            entries.append(dict(proposal,key=term["key"],revision=term["revision"],basis="新造合成数据核验"))
        self.assertEqual(len(entries),len(targets))
        self.call("/standards/submit",dict(entries=entries))
        pending = [dict(key=t["key"],revision=t["revision"]) for t in catalog() if t.get("pending")]
        self.assertEqual(len(pending),len(entries))
        self.call("/standards/review",dict(entries=pending,decision="APPROVED",reason="双人合成核验"),actor=A)

    def test_real_mappings_and_incremental_lifecycle(self):
        first = self.ingest(self.row(1,"HIS"), self.row(2,"LIS"), self.row(3,"EVENT"))
        baseline, _ = self.project({first})
        self.assertEqual(baseline[0]["lisDetails"][0]["valueAsConcept"], self.value)
        self.approve({"MEASUREMENT_LIS":"candidate",
                      "CONDITION":dict(stdCode="Z01.8",stdName="模拟治理后诊断",version="TEST")})
        shown, mapped = self.project({first})
        self.assertTrue(mapped[0]["diagnosisRevision"] and mapped[0]["lisDetails"][0]["mappingRevision"])
        self.assertNotEqual(mapped[0]["lisDetails"][0]["loincCode"],"")
        self.assertEqual(shown,baseline)
        self.assertEqual((shown[0]["primaryIcd10Code"],shown[0]["lisDetails"][0]["loincCode"]),(self.diag,""))
        self.assertEqual(shown[0]["lisDetails"][0]["method"],"酶法")
        self.assertEqual(shown[0]["lisDetails"][0]["specimen"],"血清")
        second = self.ingest(self.row(4,"LIS", result_value="0.00"))
        self.assertEqual(self.project({first})[0][0]["lisDetails"],[])
        only, _ = self.project({second})
        self.assertFalse(only[0]["_hasVisit"])
        self.assertNotIn("primaryIcd10Code",only[0])
        self.assertNotIn(first, json.dumps(only))
        both, _ = self.project({first,second})
        lab, = both[0]["lisDetails"]
        self.assertEqual((lab["valueAsNumber"],lab["valueAsConcept"],lab["batchId"]),(0.0,"0.00",second))
        third = self.ingest(self.row(5,"LIS",operation="DELETE"))
        self.assertEqual(self.project({second,third})[0],[])
        self.assertEqual(self.project({first,second,third})[0][0]["modalitiesBitmap"],["HIS"])
        self.assertEqual(self.project(set())[0],[])

    def test_missing_method_rejected_and_project_isolation(self):
        batch = self.ingest(self.row(1,"HIS"),self.row(2,"LIS",method=""))
        term = next(t for t in self.call("/standards/catalog")["items"] if t["domain"]=="MEASUREMENT_LIS")
        self.assertFalse(term.get("candidate"))
        self.call("/standards/submit",dict(entries=[dict(key=term["key"],revision=term["revision"],stdCode="2160-0",
                  stdName="模拟映射",version="TEST",basis="缺证反例")]),status=409)
        out, clinical = self.project({batch})
        self.assertFalse(out[0]["lisDetails"][0].get("method"))
        self.assertEqual(self.project({new_key()})[0],[])
        self.assertEqual(self.project({batch},lambda rows:[dict(rows[0],rawSyxh=new_key())])[0],[])
        self.start(name="新的隔离项目"+new_key()[:6],scope={"fields":{"labs":["localCode"]}})
        self.grant()
        with self.svc.db.session() as db:
            ctl = Controls(self.svc.db,db,self.tid,Actor(*self.owner,"验收"))
            stale = [dict(clinical[0],_hasVisit=True)]
            self.assertEqual(original(ctl,stale,{batch}),[])

    def test_stale_input_after_his_update_and_withdrawals(self):
        batch = self.ingest(self.row(1,"HIS"), self.row(2,"LIS"))
        _, clinical = self.project({batch})
        stale = [dict(clinical[0],_hasVisit=True)]
        diag = "D"+new_key()[:7]
        correction = self.ingest(self.row(3,"HIS",item_code=diag))
        current, _ = self.project({correction})
        self.assertEqual(current[0]["primaryIcd10Code"],diag)
        self.assertEqual(current[0]["lisDetails"],[])
        earlier, _ = self.project({batch}, lambda _:stale)
        self.assertFalse(earlier[0]["_hasVisit"])
        self.assertNotIn("primaryIcd10Code",earlier[0])
        self.assertEqual(earlier[0]["modalitiesBitmap"],["LIS"])
        self.ingest(self.row(4,"LIS",operation="DELETE"),self.row(5,"HIS",operation="DELETE"))
        self.assertEqual(self.project({batch,correction},lambda _:stale)[0],[])

    def test_restricted_results_and_shifted_note(self):
        pair = dict(syxh=self.vid,pat_id_card=self.pid_raw)
        note = dict(pair,doc_date=str(self.t0),raw_text="合成验证文本 "+self.pid_raw+" "+self.vid)
        lab = dict(pair,exam_date=str(self.t0),local_code="T"+new_key()[:4],local_name="合成定性",val=self.pid_raw)
        batch = self.upload(dict(his=[self.visit()],emr=[note],lis=[lab]))
        out, clinical = self.project({batch})
        ep, = out
        self.assertEqual(ep["anchorEventDate"],clinical[0]["anchorEventDate"])
        self.assertNotEqual(ep["anchorEventDate"],str(self.t0.date()))
        self.assertEqual(ep["emrNotes"][0]["docDateShifted"],ep["anchorEventDate"])
        self.assertIn("合成验证文本",ep["emrNotes"][0]["deidCleanText"])
        self.assertTrue(ep["lisDetails"][0]["resultTextWithheld"])
        def revised(rows):
            rows[0]["emrNotes"][0].update(ocrRevision=1,deidCleanText="手工改动")
            return rows
        self.assertEqual(self.project({batch},revised)[0][0]["emrNotes"][0]["deidCleanText"],"")

    def test_age_from_selected_visit_and_no_keys_in_labels(self):
        visit = self.visit(local_diag_name="来源诊断"+self.pid_raw,age=secrets.randbelow(5)+40)
        first = self.upload(dict(his=[visit]))
        self.upload(dict(his=[dict(visit,syxh=new_key(),age=secrets.randbelow(5)+45,
                                   admit_date=str(self.t0+timedelta(days=1826)),
                                   discharge_date=str(self.t0+timedelta(days=1827)))]))
        out, _ = self.project({first})
        self.assertEqual(len(out),1)
        self.assertEqual(out[0]["patientAgeBand"],"40-44岁")
        self.assertEqual(out[0]["primaryIcd10Name"],"")
        self.assertEqual(out[0]["primaryIcd10Code"],self.diag)
        self.assertEqual(self.project({first},lambda rows:[dict(e,personId=self.pid_raw) for e in rows])[0],[])

    def test_file_correction_only_after_approval(self):
        lab = dict(syxh=self.vid,pat_id_card=self.pid_raw,exam_date=str(self.t0),source_record_id=self.labid,
                   local_code="CAR01",local_name="肌酐",val=self.value,unit="mg/dL",ref_range="1-3")
        batch = self.upload(dict(his=[self.visit()],lis=[lab]))
        old = self.project({batch})[0]
        self.assertEqual(old[0]["lisDetails"][0]["valueAsConcept"],self.value)
        change = self.package(dict(lis=[dict(lab,val="0.00")]))
        preview = self.call("/ingestion/prepare",dict(change,mode="correctionPreview"))
        request = self.call("/ingestion/prepare",dict(change,mode="correctionPropose",proof=preview["proof"]))
        ticket = dict(decisionId=request["ids"][0])
        inspect = self.call("/intake/inspect",ticket,actor=A)
        self.assertTrue(inspect["ready"])
        self.assertEqual(old,self.project({batch})[0])
        self.call("/intake/review",dict(ticket,proof=inspect["proof"],confirmed=True,decision="APPLIED",
                                        comment=inspect["opinions"]["APPLIED"][0]),actor=A)
        out, clinical = self.project({batch})
        self.assertEqual(clinical[0]["lisDetails"][0]["valueAsNumber"],0.0)
        current = out[0]["lisDetails"][0]
        self.assertTrue((current["valueAsConcept"],current["valueAsNumber"])==("0.00",0.0))
        self.assertNotEqual(current["abnormalFlag"],old[0]["lisDetails"][0]["abnormalFlag"])

    def test_incremental_identifiers_in_labels_and_categorical_result(self):
        batch = self.ingest(self.row(1,"HIS",item_name="患者编号："+self.pid_raw),
                            self.row(2,"LIS",item_name="住院号："+self.vid,result_kind="TEXT",
                                     result_value="",result_text="阴性",unit=""))
        ep, = self.project({batch})[0]
        self.assertFalse(ep["primaryIcd10Name"])
        lab, = ep["lisDetails"]
        self.assertFalse(lab["localItemName"])
        self.assertEqual(lab["valueAsConcept"],"阴性")
        self.assertIsNone(lab["valueAsNumber"])

    def test_only_source_values_survive_overlays(self):
        batch = self.ingest(self.row(1,"HIS"), self.row(2,"LIS"),
                            self.row(3,"LIS",record_key=new_key(),result_kind="WITHHELD",result_value=""))
        def altered(rows):
            ep = rows[0]
            ep.update(alignmentMethod="MANUAL_LINK",careEvents=[dict(value="故意污染")],
                      primaryIcd10Code="假编码",localDiagCode="假编码",conflictDetail="人工质控",hba1cValue=42)
            for row in ep["lisDetails"]:
                row.update(loincCode="假编码",valueAsNumber=98542, valueAsConcept="覆盖",alignmentSource="MANUAL_LINK",
                           abnormalFlag="覆盖",localCode="假编码",unitStd="覆盖",mappingRevision=1)
            return rows
        shown,_ = self.project({batch},altered)
        baseline,_ = self.project({batch})
        self.assertEqual(shown,baseline)
        self.assertEqual(shown[0]["lisMetricCount"],2)
        self.assertEqual(sum(bool(r.get("resultTextWithheld")) for r in shown[0]["lisDetails"]),1)
        clipped, _ = self.project({batch},lambda rows:[dict(rows[0],lisDetails=[])])
        self.assertEqual(clipped[0]["modalitiesBitmap"],["HIS"])
        self.assertEqual(self.project({batch},lambda _:[])[0],[])

    def test_approved_independent_image_does_not_move_in_intake(self):
        image = dict(pat_id_card=self.pid_raw,study_date=str(self.t0+timedelta(days=1)),modality="CT",
                     raw_series_desc="合成检查"+new_key()[:4],body_part="CHEST",slice_count=secrets.randbelow(99)+1,
                     study_uid="2.25."+str(secrets.randbits(111)),series_uid="2.25."+str(secrets.randbits(113)))
        his = self.upload(dict(his=[self.visit()]))
        pacs = self.upload(dict(pacs=[image]))
        before, _ = self.project({pacs})
        self.assertEqual(len(before),1)
        self.assertEqual(before[0]["visitTypeStd"],"独立资料")
        board = self.board()
        self.act("bind",sources=[ref(a) for a in board["assets"] if a["step"]=="ingest"],version=board["version"])
        current = dict(batchId=self.board()["projects"][0]["governanceId"])
        path = "/fusion/associations"
        choices = self.call(path,current)
        row, = choices["rows"]
        target, = row["candidates"]
        self.call(path,dict(current,action="propose",target=target["episodeId"],asset=row["asset"],
                            proof=row["proof"],basis=choices["basis"][0]))
        check, = self.call(path,current,actor=A)["rows"]
        self.call(path,dict(current,action="approve",asset=check["asset"],proof=check["proof"]),actor=A)
        after, clinical = self.project({pacs})
        self.assertTrue(len(clinical)==1 and clinical[0]["episodeId"]==target["episodeId"])
        self.assertTrue(len(clinical[0]["pacsSeriesList"])==1)
        self.assertTrue(before==after)
        both, _ = self.project({his,pacs})
        self.assertEqual(len(both),2)
        self.assertTrue(next(e for e in both if e["batchId"]==his)["pacsSeriesList"]==[])
        self.assertEqual(self.project({his})[0][0]["modalitiesBitmap"],["HIS"])

    def test_file_procedure_image_native_loinc_and_manual_misplacement(self):
        other = new_key()
        proc = "P"+new_key()[:8]
        visit = self.visit(local_proc_code=proc,local_proc_name="合成操作")
        day = str(self.t0+timedelta(minutes=secrets.randbelow(1440)))
        attached = dict(syxh=self.vid,pat_id_card=self.pid_raw)
        image = dict(attached,study_date=day,modality="CT",raw_series_desc="合成图像索引"+new_key()[:4],body_part="CHEST",
                     slice_count=secrets.randbelow(50)+1,study_uid="2.25."+str(secrets.randbits(110)),
                     series_uid="2.25."+str(secrets.randbits(112)))
        lab = dict(attached,exam_date=day,local_code="CAR01",local_name="肌酐",val=self.value,unit="mg/dL",
                   loinc_code="2160-0",loinc_std_name="来源声明",specimen_type="血清",method="酶法")
        batch = self.upload(dict(his=[visit,dict(visit,syxh=other,admit_date=str(self.t0+timedelta(days=8)),
                             discharge_date=str(self.t0+timedelta(days=12)))],lis=[lab],pacs=[image]))
        baseline, _ = self.project({batch})
        self.approve({"PROCEDURE":dict(stdCode="45.13",stdName="治理操作",version="TEST"),
                      "PACS_PROTOCOL":dict(stdCode="MAP.X",stdName="治理影像",version="TEST")})
        def moved(rows):
            source = next(e for e in rows if e["rawSyxh"]==self.vid)
            target = next(e for e in rows if e["rawSyxh"]==other)
            for field in ("lisDetails","pacsSeriesList"):
                target[field],source[field] = source[field],[]
                target[field][0]["alignmentSource"]="MANUAL_LINK"
            return rows
        out, state = self.project({batch},moved)
        mapped = next(e for e in state if e["rawSyxh"]==self.vid)
        self.assertEqual(mapped["primaryProcIcd9"], "45.13")
        self.assertEqual(mapped["pacsSeriesList"][0]["stdProtocolCode"], "MAP.X")
        self.assertTrue(out==baseline)
        source = next(e for e in out if e["episodeId"]==mapped["episodeId"])
        self.assertEqual((source["primaryProcIcd9"],source["primaryProcName"]),(proc,"合成操作"))
        self.assertEqual(source["lisDetails"][0]["loincCode"],"2160-0")
        self.assertEqual(source["pacsSeriesList"][0]["rawSeriesDesc"],image["raw_series_desc"])
        self.assertFalse(any(v in json.dumps(out) for v in (other,image["study_uid"],image["series_uid"])))
        without_origin = lambda rows: [e for e in moved(rows) if e["rawSyxh"]!=self.vid]
        limited, _ = self.project({batch},without_origin)
        self.assertEqual(limited[0]["modalitiesBitmap"],["HIS"])
