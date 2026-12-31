"""阶段读取使用新建空库、随机合成来源。直接调用接入服务，不启动网关或示例工作区。"""
from copy import deepcopy
import csv
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
from secrets import randbelow, token_hex
import tempfile
import unittest
from unittest.mock import patch

from app import incremental, lab_timing, reports, stage_fields, stage_versions, stage_views, variable_sources
from app.db import ResearchDatabase
from app.governance import Actor, Controls, RequestError
from app.identity import episode_id
from app.ingestion_service import ingest_uploaded_files
from app.stage_events import events


def key():
    return token_hex(12)


class StageEvents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.assertFalse(any(root.iterdir()))
        self.enterContext(patch.dict("os.environ", PILOT_FEED_DIR=str(root)))
        self.db = ResearchDatabase(root/"new.db", root/"files")
        self.addCleanup(self.db.close_reader)
        self.tid, self.visit, self.patient = key(), key(), key()
        self.actor = Actor(key(), "OPERATOR", "合成核对")
        self.seq = 0
        self.start = datetime(2034, 1, 1, 7) + timedelta(days=randbelow(720), seconds=randbelow(3600))
        self.turn = 600 + randbelow(1000)
        self.end = self.turn + 86400
        scope = dict(fields={"visits":["episodeId","deptName"], "labs":["episodeId","personId","measureTimeShifted",
                         "localCode","unitStd","valueAsNumber"], "notes":["noteDomain"],"images":["modalityCode"],
                         "slides":["widthPx"]}, department="", variables=list(variable_sources.GRANTS))
        pid, ts = key(), self.at(0)
        with self.db.session() as c:
            for name in ("workspaces","import_batches","raw_visits","raw_labs","raw_care_events","feed_events"):
                self.assertEqual(c.execute("SELECT count(*) FROM "+name).fetchone()[0], 0)
            c.execute("INSERT INTO workspaces(tenant_id,tenant_code,hospital_name,created_at) VALUES(?,?,?,?)",
                      (self.tid,key(),"合成医院",ts))
            c.execute("""INSERT INTO research_projects(tenant_id,project_id,title,goal,owner_id,owner_name,due,mode,
                      kinds_json,state,revision,created_at,updated_at) VALUES(?,?,?,?,?,?,'','quality','[]','ACTIVE',1,?,?)""",
                      (self.tid,pid,key(),"阶段复核",self.actor.id,self.actor.name,ts,ts))
            c.execute("INSERT INTO project_spaces(tenant_id,project_id,scope,status) VALUES(?,?,?,'APPROVED')",
                      (self.tid,pid,json.dumps(scope)))
            c.execute("INSERT INTO project_members VALUES(?,?,?,?,?)",
                      (self.tid,self.actor.id,self.actor.name,self.actor.role,"OWNER"))
            self.scope = reports.scope_for(Controls(self.db, c, self.tid, self.actor))
            self.assertTrue(self.scope)

    def at(self, seconds):
        return str(self.start+timedelta(seconds=seconds))

    def read(self):
        c = self.enterContext(self.db.request_transaction(self.actor, browse=True))
        return Controls(self.db, c, self.tid, self.actor)

    def feed(self, *records):
        buf = io.StringIO()
        writer = csv.DictWriter(buf, incremental.COURSE)
        writer.writeheader()
        for entry in records:
            self.seq += 1
            row = dict(change_no=self.seq, operation="UPSERT", record_key=key(), visit_key=self.visit,
                       patient_key=self.patient, updated_at=self.at(self.seq)+"+08:00")
            row.update(entry)
            time = row.get("event_time") or row.get("admitted_at") or row.get("sampled_at")
            writer.writerow(dict(row,event_date=time[:10]))
        body = dict(source="CSV", csv=buf.getvalue())
        with self.db.request_transaction(self.actor) as conn:
            ctl = Controls(self.db, conn, self.tid, self.actor)
            prev = incremental.handle(ctl, "POST /feeds/preview", body)
            self.assertEqual(prev["status"], "PREVIEW", prev.get("error"))
            run = incremental.handle(ctl, "POST /feeds/run", dict(body,token=prev["token"]))
            self.assertEqual(run["status"], "APPLIED")
            return run["batchId"]

    def his(self, department="CARD", **extra):
        return dict(domain="HIS", visit_type="INPATIENT", admitted_at=self.at(0), discharged_at=self.at(self.end),
                    record_key=extra.get("visit_key",self.visit), department=department, **extra)

    def lab(self, second, **extra):
        return dict(domain="LIS", sampled_at=self.at(second), item_code="CAR01", item_name="肌酐",
                    result_value=str(0.5+randbelow(200)/100), result_kind="NUMBER", unit="mg/dL", **extra)

    def event(self, second, code="CARD", kind="service", value="START", **extra):
        return dict(domain="EVENT", event_time=self.at(second), event_kind=kind, event_code=code, event_value=value, **extra)

    def test_transfer_and_reentry_in_separate_batches(self):
        t = self.turn
        h = self.feed(self.his(), self.event(0))
        m = self.feed(self.event(t,"OTHER"), self.event(t+5,"RXA","treatment","GIVEN"))
        l = self.feed(*(self.lab(n) for n in (-1,0,t-1,t,t+9,t+10,self.end,self.end+1)))
        r = self.feed(self.event(t+10), self.event(self.end,"I10","diagnosis","ICD10"))
        f = self.feed(self.event(self.end+17,"FU30","followup","0"))
        ctl = self.read()
        cached = ctl.clinical_state()
        old = deepcopy(cached)
        original = variable_sources.with_course(ctl, cached["episodes"][0], self.scope)
        with patch.object(lab_timing,"originals",wraps=lab_timing.originals) as reader:
            full, = events(ctl,{h,m,l,r,f},None,self.scope,fused=True)
            self.assertEqual(reader.call_count,1)
        self.assertEqual(full["course"],original["course"])
        self.assertEqual(full["course"]["counts"],dict(matched=6,outside=2,unknown=0,conflict=0))
        self.assertEqual([s["count"] for s in full["course"]["segments"]],[2,2,2])
        self.assertEqual({x["sampleSeconds"]:x.get("service") for x in full["lisDetails"]},
                         {-1:None,0:"CARD",t-1:"CARD",t:"OTHER",t+9:"OTHER",t+10:"CARD",self.end:"CARD",self.end+1:None})
        self.assertEqual(full["course"]["events"][-1]["value"],"0")
        full["lisDetails"][0]["localCode"] = key()
        full["course"]["events"].clear()
        only_labs, = events(ctl,{l},None,self.scope,fused=True)
        self.assertFalse(only_labs["_hasVisit"])
        self.assertEqual(only_labs["batchId"],h)
        self.assertEqual(only_labs["modalitiesBitmap"],["LIS"])
        self.assertEqual(only_labs["course"]["events"],[])
        self.assertEqual(only_labs["course"]["counts"]["unknown"],6)
        self.assertTrue(all(x["batchId"]==l and "service" not in x for x in only_labs["lisDetails"]))
        partial, = events(ctl,{h,l,r},None,self.scope,fused=True)
        self.assertEqual(partial["course"]["segments"],[])
        self.assertEqual(partial["course"]["counts"]["unknown"],6)
        self.assertEqual({x["batch"] for x in partial["course"]["events"]},{h,r})
        follow, = events(ctl,{f},None,self.scope,fused=True)
        self.assertFalse(follow["_hasVisit"])
        self.assertEqual(follow["lisMetricCount"],0)
        self.assertEqual([x["batch"] for x in follow["course"]["events"]],[f])
        self.assertEqual(events(ctl,{f},None,dict(self.scope,variables=["service"]),fused=True),[])
        self.assertEqual(cached,old)
        self.assertIs(cached,ctl.clinical_state())
        self.assertEqual(variable_sources.with_course(ctl,cached["episodes"][0],self.scope),original)

    def test_fusion_missing_middle_batch(self):
        self._check_transfer_evidence(missing_clock=False)

    def test_fusion_missing_middle_clock(self):
        self._check_transfer_evidence(missing_clock=True)

    def _check_transfer_evidence(self, missing_clock):
        t, repeat = self.turn, dict(visit_key=key())
        h = self.feed(self.his(), self.event(0), self.his(**repeat), self.event(0, **repeat))
        m = self.feed(self.event(t, "OTHER"))
        r = self.feed(self.event(t+10), self.event(t+11, "RXA", "treatment", "GIVEN"))
        samples = (-1, 0, t-1, t, t+9, t+10, self.end, self.end+1)
        l = self.feed(*(self.lab(n) for n in samples), self.lab(t, **repeat))
        all_batches = {k:k for k in (h,m,r,l)}
        selected = dict(all_batches)
        with self.db.request_transaction(self.actor) as c:
            ctl = Controls(self.db, c, self.tid, self.actor)
            if missing_clock:
                summary = c.execute("SELECT summary FROM feed_runs WHERE tenant_id=? AND run_id=?",
                                    (self.tid,m)).fetchone()[0]
                c.execute("UPDATE feed_runs SET summary=json_remove(summary,'$.clockHash') WHERE tenant_id=? AND run_id=?",
                          (self.tid,m))
            else:
                del selected[m]
            raw = events(ctl, selected, None, self.scope, fused=True)
            ep, = [e for e in raw if len(e["lisDetails"]) == len(samples)]
            expected = dict(unknown=6, matched=0, outside=2, conflict=0)
            self.assertEqual(ep["course"]["counts"], expected)
            sparse = stage_views.materialize(ctl, "fusion", selected, None)
            without_labs = stage_views.materialize(ctl, "fusion", {k:k for k in selected if k != l}, {ep["episodeId"]})
            with self.subTest(view="no_labs"):
                row, = without_labs["episodes"]
                self.assertFalse(row["lisDetails"])
                self.assertEqual(row["course"]["segments"], [])
            batch = key()
            version = stage_versions.save(ctl, "fusion", batch, "合成转科", sparse)
            if missing_clock:
                c.execute("UPDATE feed_runs SET summary=? WHERE tenant_id=? AND run_id=?", (summary,self.tid,m))
            full = stage_views.materialize(ctl, "fusion", all_batches, None)
            complete, = [e for e in full["episodes"] if e["episodeId"] == ep["episodeId"]]
            self.assertEqual([s["count"] for s in complete["course"]["segments"]], [2,2,2])
            self.assertEqual({x["sampleSeconds"]:x.get("service") for x in complete["lisDetails"]},
                             dict(zip(samples, (None,"CARD","CARD","OTHER","OTHER","CARD","CARD",None))))
            history = stage_versions.load(ctl, "fusion", batch, version)
            for label, data in (("live", sparse), ("history", history)):
                with self.subTest(view=label):
                    main, second = sorted(data["episodes"], key=lambda e: -len(e["lisDetails"]))
                    self.assertEqual(second["lisDetails"][0]["service"], "CARD")
                    self.assertEqual([x["batch"] for x in main["course"]["events"]], [h,r,r])
                    self.assertEqual(main["course"]["counts"], expected)
                    self.assertEqual(main["course"]["segments"], [])
                    self.assertFalse(any("service" in x for x in main["lisDetails"]))
                    self.assertEqual({x["sampleSeconds"]:x["serviceStatus"] for x in main["lisDetails"]},
                                     {n:"unknown" if 0 <= n <= self.end else "outside" for n in samples})
            limited = stage_fields.project(ctl, [ep], dict(self.scope, variables=["treatment"]), "fusion")[0]
            self.assertEqual([x["code"] for x in limited["course"]["events"]], ["RXA"])
            self.assertFalse({"segments","counts"} & limited["course"].keys())
            self.assertFalse(any({"service","serviceStatus","sampleSeconds"} & x.keys() for x in limited["lisDetails"]))

    def test_fusion_preserves_conflicting_starts(self):
        h = self.feed(self.his(), self.event(0), self.lab(1))
        ctl = self.read()
        ep, = events(ctl, {h}, None, self.scope, fused=True)
        # 增量接入会拒绝重复起点，直接构造投影层遇到的冲突病程。
        course = ep["course"]
        course["events"].append(dict(course["events"][0], code="OTHER"))
        course["segments"] = []
        row, = stage_fields.project(ctl, [ep], self.scope, "fusion")
        self.assertEqual(row["course"]["segments"], [])
        self.assertEqual(row["lisDetails"][0]["serviceStatus"], "conflict")

    def test_increment_only_and_scope(self):
        h = self.feed(self.his())
        detail = self.feed(self.event(0), self.event(self.turn,"OTHER"), self.lab(self.turn),
                           self.lab(self.end),self.event(self.end+1,"FU30","followup","1"))
        ctl = self.read()
        card = dict(self.scope,department="CARD",variables=["service"])
        ep, = events(ctl,{detail},None,card,fused=True)
        self.assertFalse(ep["_hasVisit"])
        self.assertEqual(ep["course"]["counts"]["matched"],2)
        self.assertEqual({x["service"] for x in ep["lisDetails"]},{"OTHER"})
        self.assertEqual({x["batch"] for x in ep["course"]["events"]},{detail})
        self.assertEqual(events(ctl,{h,detail},None,dict(card,department="OTHER"),fused=True),[])
        day = ep["anchorEventDate"]
        cut, = events(ctl,{h,detail},None,dict(self.scope,end=day),fused=True)
        self.assertEqual(cut["lisMetricCount"],1)
        self.assertTrue(cut["course"]["truncated"])
        self.assertNotIn("duration",cut["course"])
        self.assertEqual({x["kind"] for x in cut["course"]["events"]},{"service"})
        reduced, = events(ctl,{h,detail},None,dict(self.scope,variables=["followup"]),fused=True)
        self.assertEqual([x["kind"] for x in reduced["course"]["events"]],["followup"])
        self.assertFalse(any({"service","serviceStatus","sampleSeconds"} & x.keys() for x in reduced["lisDetails"]))
        no_grant, = events(ctl,{h,detail},None,dict(self.scope,variables=[]),fused=True)
        self.assertNotIn("course",no_grant)
        self.assertNotIn("course",events(ctl,{h,detail},None,self.scope)[0])

    def upload(self, **files):
        data = [dict(name=k.replace("_csv",".csv"), content=v,encoding="utf-8") for k,v in files.items()]
        return ingest_uploaded_files(self.db,self.tid,data,key(),profile="general")["batchId"]

    def test_file_batch_single_scan_refs_and_empty_selection(self):
        his = "visit_id,patient_id,visit_type,department,admit_time,discharge_time\n"
        labs = "visit_id,patient_id,exam_time,item_code,item_name,val,unit\n"
        care = "visit_id,patient_id,kind,code,event_time,value\n"
        keys = []
        for i in range(8):
            v, p = key(), key()
            keys.append(episode_id(self.tid,v))
            dept = "OTHER" if i == 7 else "CARD"
            his += f"{v},{p},INPATIENT,{dept},{self.at(0)},{self.at(self.end)}\n"
            care += f"{v},{p},service,{dept},{self.at(0)},START\n"
            care += f"{v},{p},treatment,RXA,{self.at(self.turn)},GIVEN\n"
            labs += f"{v},{p},{self.at(self.turn)},CAR01,肌酐,{1+randbelow(500)/100},mg/dL\n"
        src = self.upload(his_csv=his,lis_csv=labs,research_events_csv=care)
        late = self.upload(lis_csv=labs.splitlines()[0]+"\n"+f"{v},{p},{self.at(5)},CAR03,钾,{randbelow(5)+1},mmol/L\n")
        unrelated = self.feed(self.his(),self.event(0),self.lab(3))
        ctl = self.read()
        with patch.object(ctl,"clinical_state",wraps=ctl.clinical_state) as state:
            for fmt in (False,True):
                self.assertEqual(events(ctl,set(),None,self.scope,fused=fmt),[])
                self.assertEqual(events(ctl,{src},set(),self.scope,fused=fmt),[])
                self.assertEqual(events(ctl,{src},None,{},fused=fmt),[])
            state.assert_not_called()
        with patch.object(lab_timing,"originals",wraps=lab_timing.originals) as scan:
            eps = events(ctl,{src},None,self.scope,fused=True)
            self.assertEqual(scan.call_count,1)
        self.assertEqual({ep["episodeId"] for ep in eps},set(keys))
        for ep in eps:
            self.assertEqual(ep["lisMetricCount"],1)
            lab, = ep["lisDetails"]
            self.assertEqual((lab["batchId"],lab["sampleSeconds"],lab["service"]),(src,self.turn,ep["deptName"]))
            self.assertEqual([e["kind"] for e in ep["course"]["events"]],["service","treatment"])
        only, = events(ctl,{late},None,self.scope,fused=True)
        self.assertEqual(only["episodeId"],keys[-1])
        self.assertFalse(only["_hasVisit"])
        self.assertEqual(only["course"]["events"],[])
        self.assertEqual(only["lisDetails"][0]["serviceStatus"],"unknown")
        combined, = events(ctl,{src,late,unrelated},{keys[-1]},self.scope,fused=True)
        self.assertEqual(combined["lisMetricCount"],2)
        self.assertEqual(combined["course"]["counts"]["matched"],2)
        self.assertEqual(events(ctl,{unrelated},set(keys),self.scope,fused=True),[])
        self.assertEqual(events(ctl,{key()},None,self.scope,fused=True),[])
        card = events(ctl,{src,late},None,dict(self.scope,department="CARD"),fused=True)
        self.assertEqual({ep["episodeId"] for ep in card}, set(keys[:-1]))

    def test_selection_per_document_series_and_slide(self):
        h = self.feed(self.his())
        first, later = self.feed(self.lab(0)), self.feed(self.lab(self.turn))
        with self.db.session() as c:
            visit,patient = c.execute("SELECT syxh,id_card FROM raw_visits WHERE tenant_id=?",(self.tid,)).fetchone()
            eid = episode_id(self.tid,visit)
            for batch in (first,later):
                doc = key()
                c.execute("""INSERT INTO raw_emr_docs(doc_id,tenant_id,batch_id,syxh,pat_id_card,doc_date,raw_text,created_at)
                    VALUES(?,?,?,?,?,?,?,?)""",(doc,self.tid,batch,visit,patient,self.at(0)[:10],"模拟记录"+key(),self.at(0)))
                c.execute("""INSERT INTO raw_pacs_series(pacs_id,tenant_id,batch_id,syxh,pat_id_card,study_date,study_uid,series_uid,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",(key(),self.tid,batch,visit,patient,self.at(0)[:10],key(),key(),self.at(0)))
                c.execute("""INSERT INTO pathology_slides(slide_id,tenant_id,batch_id,episode_id,specimen_no,created_at)
                    VALUES(?,?,?,?,?,?)""",(key(),self.tid,batch,eid,key(),self.at(0)))
                if batch == later:
                    c.execute("INSERT INTO fusion_links VALUES(?,?,?,?,?,?,?,?,?)",
                              (key(),self.tid,eid,"EMR",doc,"LINK",self.actor.id,"",self.at(0)))
        ctl = self.read()
        state = deepcopy(ctl.clinical_state())
        for fused in (False,True):
            his, = events(ctl,{h},None,self.scope,fused=fused)
            self.assertTrue(his["_hasVisit"])
            self.assertEqual(his["modalitiesBitmap"],["HIS"])
            self.assertEqual(his["alignmentMethod"],"VISIT_ONLY")
            self.assertEqual([his[k] for k in ("seriesCount","emrDocumentCount","pathologySlideCount","lisMetricCount")],[0]*4)
            for src,method in ((first,"EXACT_APPLY_NO"),(later,"MANUAL_LINK")):
                ep, = events(ctl,{src},{eid},self.scope,fused=fused)
                self.assertEqual(ep["alignmentMethod"],method)
                self.assertFalse(ep["_hasVisit"])
                self.assertEqual(ep["modalitiesBitmap"],["LIS","EMR","PACS","PATHOLOGY"])
                for field in ("lisDetails","emrNotes","pacsSeriesList","sourceImages"):
                    child, = ep[field]
                    self.assertEqual(child["batchId"],src)
                    child.clear()
                self.assertEqual([ep[k] for k in ("seriesCount","emrDocumentCount","pathologySlideCount","lisMetricCount")],[1]*4)
        self.assertEqual(state,ctl.clinical_state())

    def test_independent_blocked_and_without_identity(self):
        standalone = self.upload(**{"note.txt":"合成独立资料"+key()})
        clean = self.feed(self.his())
        blocked = self.feed(self.his(visit_key=key(),patient_key=key()))
        with self.db.session() as c:
            visit,patient = c.execute("SELECT syxh,id_card FROM raw_visits WHERE batch_id=?",(blocked,)).fetchone()
            c.execute("""INSERT INTO raw_emr_docs(doc_id,tenant_id,batch_id,syxh,pat_id_card,doc_date,doc_type,raw_text,created_at)
                VALUES(?,?,?,?,?,?,'EMR_PDF_OCR',?,?)""",(key(),self.tid,blocked,visit,patient,self.at(0)[:10],key(),self.at(1)))
            card = "Ab"+key()
            pending = key()
            for value in (card,card.lower()):
                c.execute("""INSERT INTO raw_visits(id,tenant_id,batch_id,syxh,pat_name,id_card,admit_date,discharge_date,
                         local_diag_name,created_at) VALUES(?,?,?,?,'',?,?,?,'',?)""",
                         (key(),self.tid,pending,key(),value,self.at(0)[:10],self.at(self.end)[:10],self.at(0)))
        ctl = self.read()
        sources = {standalone,clean,blocked,pending}
        before = events(ctl,sources,None,self.scope)
        self.assertEqual(len(before),5)
        asset, = [e for e in before if e["independent"]]
        self.assertFalse(asset["_hasVisit"])
        self.assertEqual(asset["alignmentMethod"],"STANDALONE")
        self.assertEqual(asset["modalitiesBitmap"],["EMR"])
        self.assertEqual(sum(bool(e.get("identityPending")) for e in before),2)
        self.assertEqual(sum(e["crossModalQcStatus"]!="PASS" for e in before),3)
        after, = events(ctl,sources,None,self.scope,fused=True)
        self.assertEqual(after["batchId"],clean)

    def test_update_withdrawal_and_bad_receipt(self):
        h = self.feed(self.his())
        lab, change = key(), key()
        old = self.feed(self.lab(2,record_key=lab),self.event(0,record_key=change))
        new = self.feed(self.lab(3,record_key=lab),self.event(0,record_key=change,operation="DELETE"))
        ctl = self.read()
        self.assertEqual(events(ctl,{old},None,self.scope,fused=True),[])
        ep, = events(ctl,{h,new,old},None,self.scope,fused=True)
        self.assertEqual(ep["course"]["events"],[])
        self.assertEqual(ep["lisDetails"][0]["sampleSeconds"],3)
        self.assertEqual(ep["lisDetails"][0]["serviceStatus"],"unknown")
        ctl.conn.execute("UPDATE feed_events SET payload=payload||' ' WHERE tenant_id=? AND run_id=?",(self.tid,new))
        with self.assertRaises(RequestError) as error:
            events(ctl,{h,new},None,self.scope,fused=True)
        self.assertEqual(error.exception.status,409)
        self.assertEqual(events(ctl,{h},None,self.scope,fused=True)[0]["lisDetails"],[])


    def test_followup_only_outside_authorized_window(self):
        self.feed(self.his())
        follow = self.feed(self.event(self.end+5,"FU30","followup","1"))
        ctl = self.read()
        end = ctl.clinical_state()["episodes"][0]["anchorEventDate"]
        for fused in (False,True):
            with self.subTest(fused=fused):
                self.assertEqual(len(events(ctl,{follow},None,self.scope,fused=fused)),1)
                self.assertEqual(len(events(ctl,{follow},None,dict(self.scope,end=end),fused=fused)),0,
                                 "不能通过空事件泄露授权截止后的随访")

    def test_incomplete_transfer_receipt_never_extends_first_service(self):
        h = self.feed(self.his(),self.event(0))
        m = self.feed(self.event(self.turn,"OTHER"))
        l = self.feed(self.lab(self.turn))
        with self.db.session() as c:
            c.execute("UPDATE feed_runs SET summary=json_remove(summary,'$.clockHash') WHERE tenant_id=? AND run_id=?",
                      (self.tid,m))
        ctl = self.read()
        ep, = events(ctl,{h,m,l},None,self.scope,fused=True)
        self.assertEqual(ep["lisDetails"][0]["serviceStatus"],"unknown")
        self.assertEqual(ep["course"]["segments"],[])

    def test_two_people_and_two_stays_refs_are_not_patient_selection(self):
        other, repeat = dict(visit_key=key(),patient_key=key()),dict(visit_key=key())
        h = self.feed(self.his(),self.his(**other),self.his(**repeat))
        m = self.feed(self.lab(3),self.lab(4,**other),self.lab(5,**repeat),
                      self.event(0),self.event(0,**other),self.event(0,**repeat))
        ctl = self.read()
        with patch.object(lab_timing,"originals",wraps=lab_timing.originals) as reader:
            all_rows = events(ctl,{m},None,self.scope,fused=True)
            self.assertEqual(reader.call_count,2)
        self.assertEqual(len(all_rows),3)
        self.assertEqual(len({ep["personId"] for ep in all_rows}),2)
        for ep in all_rows:
            selected, = events(ctl,{h,m},{ep["episodeId"]},self.scope,fused=True)
            self.assertEqual(selected["lisDetails"],ep["lisDetails"])
            self.assertEqual(selected["course"],ep["course"])
            self.assertTrue(selected["_hasVisit"])
            self.assertFalse(ep["_hasVisit"])
        self.assertEqual({e["lisDetails"][0]["sampleSeconds"] for e in all_rows},{3,4,5})


    def test_no_initial_start_and_only_service_batch(self):
        h = self.feed(self.his())
        late = self.feed(self.event(self.turn,"OTHER"))
        labs = self.feed(self.lab(self.turn-1),self.lab(self.turn),self.lab(self.turn+1))
        ctl = self.read()
        for fused in (False,True):
            selected, = events(ctl,{late},None,self.scope,fused=fused)
            self.assertFalse(selected["_hasVisit"])
            self.assertEqual(selected["modalitiesBitmap"],["EVENT"])
            if fused:
                self.assertEqual([r["batch"] for r in selected["course"]["events"]],[late])
            else:
                self.assertNotIn("course",selected)
        full, = events(ctl,{h,late,labs},None,self.scope,fused=True)
        self.assertEqual(full["course"]["segments"],[])
        self.assertEqual(full["course"]["counts"]["unknown"],3)
        self.assertTrue(all("service" not in r for r in full["lisDetails"]))

    def test_cross_person_event_not_admitted(self):
        other = dict(visit_key=key(),patient_key=key())
        h = self.feed(self.his(),self.his(**other))
        buf = io.StringIO()
        writer = csv.DictWriter(buf,incremental.COURSE)
        writer.writeheader()
        writer.writerow(dict(self.event(0,patient_key=other["patient_key"]), visit_key=self.visit,
                             change_no=self.seq+1, record_key=key(), operation="UPSERT",
                             event_date=self.at(0)[:10],updated_at=self.at(1)+"+08:00"))
        with self.db.request_transaction(self.actor) as conn:
            ctl = Controls(self.db,conn,self.tid,self.actor)
            preview = incremental.handle(ctl,"POST /feeds/preview",dict(source="CSV",csv=buf.getvalue()))
            self.assertEqual(preview["status"],"BLOCKED")
            self.assertIn("同一患者",preview["error"])
            self.assertEqual(conn.execute("SELECT count(*) FROM raw_care_events").fetchone()[0],0)
        result = events(self.read(),{h},None,self.scope,fused=True)
        self.assertEqual(len(result),2)
        self.assertTrue(all(not ep["course"]["events"] for ep in result))


    def test_bulk_read_only_scan(self):
        his = ["visit_id,patient_id,visit_type,department,admit_time,discharge_time"]
        labs = ["visit_id,patient_id,exam_time,item_code,item_name,val,unit"]
        care = ["visit_id,patient_id,kind,code,event_time,value"]
        for i in range(128):
            if i % 2 == 0:
                patient = key()
            visit = key()
            base = (i//2)*180 + (i%2)*3*86400
            his.append(f"{visit},{patient},INPATIENT,CARD,{self.at(base)},{self.at(base+self.end)}")
            for second,dept in ((self.turn+7,"CARD"),(0,"CARD"),(self.turn,"OTHER")):
                care.append(f"{visit},{patient},service,{dept},{self.at(base+second)},START")
            for second in (-1,0,self.turn-1,self.turn,self.turn+7,self.end,self.end+1):
                labs.append(f"{visit},{patient},{self.at(base+second)},CAR01,肌酐,{randbelow(1000)/100+0.1:.2f},mg/dL")
        src = self.upload(his_csv="\n".join(his),lis_csv="\n".join(labs),research_events_csv="\n".join(care))
        ctl = self.read()
        prior = deepcopy(ctl.clinical_state()["episodes"])
        writes = ctl.conn.total_changes
        ctl.conn.execute("PRAGMA query_only=ON")
        store = ctl.db.upload_store
        with patch.object(lab_timing,"originals",wraps=lab_timing.originals) as scan, \
                patch.object(store,"read",wraps=store.read) as read:
            result = events(ctl,{src},None,self.scope,fused=True)
        self.assertEqual((scan.call_count,read.call_count),(1,3))
        self.assertEqual((len(result),len({ep["personId"] for ep in result})),(128,64))
        for ep in result:
            self.assertEqual(ep["course"]["counts"],dict(outside=2,matched=5,unknown=0,conflict=0))
            self.assertEqual([s["count"] for s in ep["course"]["segments"]],[2,1,2])
        self.assertEqual(ctl.conn.total_changes,writes)
        self.assertEqual(ctl.clinical_state()["episodes"],prior)

if __name__ == "__main__":
    unittest.main()
