"""只使用临时库、合成来源和环回 HTTP 检查门槛、原件和复核边界。"""
import gzip
import io
import json
import secrets
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

from app.governance import Actor, Controls
from app.unlinked_labs import listing, row_limited
import test_intake_review as intake
from test_intake_review import ADMIT, LABS, PATH, STAY, request
from test_project_spaces import A, SCOPE, ProjectCase


UPLOAD = "/ingestion/upload"
HIS = "syxh,id_card,admit_date,discharge_date,birth_date\nV1,P1,2025-01-01,,\n"
HEAD = "syxh,pat_id_card,exam_date,local_code,local_name,val,ref_range,range_low,range_high\n"
MIXED = HEAD + """V1,,2025-01-01,NA,,0,,,
V1,P1,2025-01-01,,甲,阴性,,,
V1,P1,2025-01-01,L2,,NONE,,,
V1,P1,2025-01-01,L3,,-,,,
V1,P1,2025-01-01,L4,,___,,,
V1,P1,2025-01-01,L5,,,,,
V1,P1,2025-01-01,,,+,,,
V1,P1,2025-01-01,L6,,1e999,,,
V1,P1,2025-01-01,L7,,4,9~2,,
V1,P1,2025-01-01,L8,,4,1~4,1,5
V1,P1,2025-01-01 24:20,L9,,4,,,
V1,private-patient,2025-01-01,private-code,,private-result,,,
,,2025-01-01,L10,,0,,,
"""


def issues(gate):
    return {item["code"]: item for item in gate["issues"]}


class Gate(ProjectCase):
    add = intake.Intake.add
    counts = intake.Intake.counts
    propose = intake.Intake.propose
    decision = intake.Intake.decision

    def setUp(self):
        super().setUp()
        self.start()
        self.grant()

    def assert_clean(self):
        self.assertEqual(self.counts(), (0,0,0,0))
        self.assertFalse(list((self.svc.db.uploads_root / self.tid).rglob("*")))
        with self.svc.db.session() as db:
            for table in ("intake_lab_rows", "intake_receipts"):
                self.assertFalse(db.execute(f"SELECT 1 FROM {table} WHERE tenant_id=?", (self.tid,)).fetchone())

    def test_preview_commit_original_receipt_and_safe_review(self):
        body = request({"his.csv": HIS, "lis.csv": MIXED})
        pre = self.call(PATH, body)
        self.assert_clean()
        gate = pre["gate"]
        self.assertEqual((gate["mode"],gate["blocked"],gate["accepted"],gate["held"]), ("isolate",False,6,8))
        expected = ["WITHHELD","RESULT","ITEM","NUMBER","RANGE","REFERENCE","DATE","CONFLICT","PATIENT"]
        checks = issues(gate)
        self.assertEqual(len(checks),len(expected))
        for i,code in enumerate(expected, 6):
            check = checks[code]
            self.assertEqual((check["count"],check["lines"]), (1,[i]))
            self.assertEqual(check["tables"], [2])
            self.assertEqual(check["level"], "warn" if code=="WITHHELD" else "hold")
        self.assertNotIn("private",json.dumps(gate))
        self.call(PATH,dict(body,mode="commit",proof=pre["proof"],gateMode="reject"),status=409)
        self.assert_clean()
        batch = self.call(PATH,dict(body,mode="commit",proof=pre["proof"]))
        self.assertEqual(batch["gate"],gate)
        self.assertEqual(self.counts(),(1,5,8,1))
        bid = batch["batchId"]
        self.assertEqual(self.call("/ingestion/batches/"+bid)["gate"],gate)
        db = self.svc.db
        self.assertEqual(db.upload_store.read(db.uploads_root/self.tid/bid/"lis.csv"),MIXED.encode())
        with db.session() as c:
            saved = c.execute("SELECT summary FROM intake_receipts WHERE batch_id=?", (bid,)).fetchone()[0]
            self.assertEqual(json.loads(saved)["gate"],gate)
            audits = [json.loads(r[0])["gate"] for r in c.execute("""SELECT diff_summary_json FROM audit_chain
                WHERE tenant_id=? AND action_code IN ('LOCAL_RESEARCH_UPLOAD','INTAKE_PREVIEW')""",(self.tid,))]
            self.assertEqual(audits,[gate,gate])
            values = dict(c.execute("SELECT val_text,val FROM raw_labs WHERE tenant_id=?", (self.tid,)))
            self.assertEqual(values, {"0":0,"阴性":None,"NONE":None,"-":None,"___":None})
        groups = self.call("/intake/issues")["groups"]
        self.assertEqual({g["kind"] for g in groups},set(expected)-{"WITHHELD"})
        for group in groups:
            result = self.call("/intake/inspect",group)
            self.assertFalse(result["canLink"])
            row, = result["rows"]
            self.assertEqual(set(row),{"ref","table","line"})
            self.assertEqual(row["table"],2)
            self.assertNotIn("private",json.dumps(result))

    def test_held_dashboard_explains_invalid_rows_without_disclosing_results(self):
        batch = self.add({"his.csv":HIS,"lis.csv":MIXED})
        expected = {i["lines"][0]:i for i in batch["gate"]["issues"] if i["level"] == "hold"}
        key = batch["batchId"]
        stage = dict(stage="intake",stageBatch=key)
        version = self.call("/dashboard",stage)["dataScope"]["versions"][0]["id"]
        for scope in (stage, dict(stage,stageVersion=version), dict(batchId=key)):
            table = self.call("/dashboard",dict(scope,view="held"))["table"]
            self.assertEqual(table["total"],len(expected))
            self.assertNotIn("private",json.dumps(table))
            for item in table["rows"]:
                row = dict(zip(table["columns"],item["cells"],strict=True))
                issue = expected[row["原表行"]]
                self.assertEqual(row["隔离原因"],issue["label"])
                self.assertIn(issue["action"],row["处理建议"])
                self.assertIn("已隐藏",row["处理建议"])
                self.assertEqual([row[k] for k in ("项目编码","数值","单位")],[None]*3)

    def test_direct_upload_pins_the_same_safe_intake_view(self):
        batch = self.call(UPLOAD,request({"his.csv":HIS,"lis.csv":MIXED}))
        scope = dict(view="held",stage="intake",stageBatch=batch["batchId"])
        current = self.call("/dashboard",scope)
        version, = current["dataScope"]["versions"]
        saved = self.call("/dashboard",dict(scope,stageVersion=version["id"]))
        self.assertEqual(saved["table"],current["table"])
        self.assertNotIn("private",json.dumps(saved))

    def test_reject_and_invalid_modes_have_no_side_effects(self):
        body = request({"his.csv":HIS,"lis.csv":MIXED},gateMode="reject")
        pre = self.call(PATH,body)
        gate = pre["gate"]
        self.assertTrue(gate["blocked"])
        self.assertEqual(issues(gate)["RESULT"]["level"],"block")
        self.assertEqual(issues(gate)["WITHHELD"]["level"],"warn")
        for mode in ("isolate", "reject"):
            self.call(PATH,dict(body,mode="commit",proof=pre["proof"],gateMode=mode),status=409)
        self.call(UPLOAD,body,status=409)
        for mode in ("", "skip", False, None, []):
            self.call(PATH,dict(body,gateMode=mode),status=400)
            self.call(UPLOAD,dict(body,gateMode=mode),status=400)
        self.assert_clean()
        good = request({"his.csv":HIS},gateMode="reject")
        proof = self.call(PATH,good)["proof"]
        self.call(PATH,dict(good,mode="commit",proof=proof,gateMode="isolate"),status=409)
        self.assert_clean()

    def test_direct_zip_template_and_no_link_after_missing_visit_arrives(self):
        title = ["就诊来源","患者来源","实验日期","项目原码","实验值"]
        columns = ["syxh","pat_id_card","exam_date","local_code","val"]
        mappings = [dict(sourceColumn=k,targetField=v) for k,v in zip(title,columns)]
        template = self.call("/ingestion/mapping-templates",dict(templateName="检验导入",sourceDomain="LIS",mappings=mappings))
        data = ",".join(title)+"\nV1,P1,2025-01-01,L1,\nV1,P1,2025-01-01,L2,2\n"
        raw = io.BytesIO()
        with zipfile.ZipFile(raw,"w") as archive:
            archive.writestr("dir/test.csv",data)
        body = request({"report.zip":raw.getvalue()},templateId=template["templateId"])
        self.call(UPLOAD,dict(body,gateMode="reject"),status=409)
        self.assert_clean()
        batch = self.call(UPLOAD,body)
        self.assertEqual(set(issues(batch["gate"])),{"RESULT","VISIT"})
        self.add({"his.csv":HIS})
        item = dict(batchId=batch["batchId"],kind="RESULT")
        view = self.call("/intake/inspect",item)
        self.assertFalse(view["canLink"])
        self.call("/intake/propose",dict(item,proof=view["proof"],action="LINK",reason="不可绕过门槛"),status=400)
        self.assertEqual(self.decision(self.propose(item,"EXCLUDE"))["status"],"EXCLUDED")
        self.assertEqual(self.decision(self.propose(dict(item,kind="EXACT")))["status"],"LINKED")
        self.assertEqual(self.counts(),(1,1,2,2))

    def test_index_and_note_without_reliable_evidence_fail_as_a_unit(self):
        header = "syxh,patient_id,study_date,study_uid,series_uid,modality,slice_thickness_mm\n"
        image = "V1,P1,2025-01-01,1.2.3,1.2.3.4,CT,1.5\n"
        note = "syxh,patient_id,doc_date,raw_text\nV1,P1,2025-01-01,"
        for name, text in [
            ("pacs.csv", header + image.replace("1.5", "NaN")),
            ("pacs.csv", header + image.replace("1.5", "-2")),
            ("pacs.csv", header + image.replace("V1", "missingVisit")),
            ("pacs.csv", header + ",,2025-01-01,,,,\n"),
            ("pacs.csv", header + image.replace("2025-01-01", "2025-01-01 25:20")),
            ("notes.csv", note + "___\n"),
            ("notes.csv", note + "NULL\n"),
        ]:
            with self.subTest(name=name, text=text):
                self.call(PATH,request({"his.csv":HIS, name:text}),status=400)
                self.assert_clean()

    def test_his_missing_keys_invalid_dates_and_same_day_order_rollback(self):
        for bad in (",P1,2025-01-01,,","V1,,2025-01-01,,","V1,UNLINKED_a,2025-01-01,,",
                    "NA,P1,2025-01-01,,","V1,P1,2025-01-01,,2026-01-01","V1,P1,2025-02-30,,",
                    "V1,P1,2025-01-01 14:00,2025-01-01 12:00,","V1,P1,2025-01-01,2024-12-31,"):
            body = request({"lis.csv":MIXED, "visits.csv":HIS.splitlines()[0]+"\n"+bad})
            for path in (PATH, UPLOAD):
                self.call(path,body,status=400)
        bad = ADMIT + STAY.replace("05 12:00","04 03:00")
        self.call(UPLOAD,request({"admissions.csv":bad}),status=400)
        self.assert_clean()

    def test_binary_zip_and_multipart_cannot_skip_checks(self):
        def upload(content_type, payload, **extra):
            headers = {"Content-Type":content_type, "X-Research-Token":self.secret, "X-LingShu-Tenant":self.tid,
                       "X-Research-User":self.owner[0], "X-Research-Role":self.owner[1], "X-Research-Name":"owner"}
            req = Request(self.base+UPLOAD, payload, headers | extra)
            try:
                response = urlopen(req, timeout=5)
            except HTTPError as error:
                response = error
            with response:
                return json.load(response)

        raw = io.BytesIO()
        with zipfile.ZipFile(raw,"w") as archive:
            archive.writestr("his.csv",HIS)
            archive.writestr("lab.csv",MIXED)
        blob = raw.getvalue()
        self.assertEqual(upload("application/zip",blob,**{"X-Gate-Mode":"reject"})["code"],409)
        content = (b'--sep\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n{"gateMode":"reject"}\r\n'
                   b'--sep\r\nContent-Disposition: form-data; name="files"; filename="labs.zip"\r\n'
                   b'Content-Type: application/zip\r\n\r\n'+blob+b'\r\n--sep--\r\n')
        self.assertEqual(upload("multipart/form-data; boundary=sep",content)["code"],409)
        self.assert_clean()
        result = upload("application/zip",blob)["data"]
        self.assertEqual(result["gate"]["held"],8)
        self.assertEqual(self.counts(),(1,5,8,1))

    def test_standalone_keeps_the_report_and_excludes_bad_measurements(self):
        data = """report_id,patient_id,exam_date,local_code,val,range_low,range_high
R1,P1,2025-01-01,T1,0,,
R1,P1,2025-01-01,T2,,,
R1,P1,2025-01-01,T3,4,6,2
R1,P1,2025-01-01,,2,,
R1,P1,2025-01-01,T4,___,,
"""
        batch = self.add({"lis.csv":data},profile="lis")
        self.assertEqual(set(issues(batch["gate"])),{"ITEM","RESULT","RANGE","WITHHELD"})
        self.assertEqual((batch["records"],batch["held"],batch["counts"]["visits"]),(2,3,0))
        self.assertEqual(self.counts(),(1,2,3,1))
        check = next(r for r in self.call("/qc/scan")["items"] if r["code"]=="LAB-VALUE")
        self.assertEqual((check["stats"]["hits"],check["stats"]["people"]),(1,0))
        summary = self.call("/batches/evidence",dict(id=batch["batchId"]))
        self.assertEqual(summary["sources"][batch["batchId"]]["gate"], batch["gate"])
        view = self.call("/batches/evidence",dict(id=batch["batchId"],proof=summary["proof"],
            view="rows",rule="LAB-VALUE",group="hits",by="patients"))
        self.assertEqual((view["breakdown"]["patients"],view["breakdown"]["independent"]),(0,1))
        direct = self.call(UPLOAD,request({"second.csv":data.replace("R1,P1","R2,P2")},profile="lis"))
        self.assertEqual(direct["gate"],batch["gate"])
        self.assertEqual(self.counts(),(2,4,6,2))

    def test_mimic_empty_results_take_priority_and_keep_physical_source_lines(self):
        data = LABS.strip()+""",ref_range_lower,ref_range_upper,comments
1,101,201,501,___,0,2160-03-04 04:00:00,,,,"private
comment"

2,101,,502,,,2160-03-04 08:00:00,,,,private
3,101,,503,___,,2160-03-04 08:00:00,,,,
4,101,201,504,___,,2160-03-04 08:00:00,,,,
5,101,201,505,1,2,2160-03-04 08:00:00,,,,
6,101,201,506,2,2,2160-03-04 08:00:00,,3,1,
7,101,201,507,NEGATIVE,,2160-03-03 08:00:00,,,,
8,101,201,,3,3,2160-03-04 08:00:00,,,,
9,,201,509,3,3,2160-03-04 08:00:00,,,,
10,101,201,510,3,NaN,2160-03-04 08:00:00,,,,
"""
        batch = self.add({"admissions.csv":ADMIT+STAY,"labevents.csv.gz":gzip.compress(data.encode())})
        self.assertEqual(self.counts(),(1,3,7,1))
        self.assertEqual(batch["mimic"]["unmatchedInvalid"],1)
        checks = issues(batch["gate"])
        self.assertEqual(checks["RESULT"]["lines"],[5])
        self.assertEqual(checks["WINDOW"]["lines"],[6])
        self.assertEqual(checks["WITHHELD"]["lines"],[6,7])
        self.assertEqual(checks["NUMBER"]["lines"],[8,13])
        self.assertEqual(checks["OUTSIDE_STAY"]["lines"],[10])
        self.assertNotIn("private",json.dumps(batch))
        actor = Actor(*self.owner,"核对")
        with self.svc.db.request_transaction(actor,browse=True) as c:
            view = listing(Controls(self.svc.db,c,self.tid,actor),{})
            self.assertEqual([r["line"] for r in view["rows"]],[6])
        self.assertEqual(self.decision(self.propose(dict(batchId=batch["batchId"],kind="UNIQUE")))["status"],"LINKED")
        self.assertEqual(self.counts(),(1,4,7,1))


class RestrictedGate(ProjectCase):
    add = intake.Intake.add
    propose = intake.Intake.propose

    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        self.start("合成接入" + secrets.token_hex(5))
        self.grant()
        visit, patient, self.source = (secrets.token_hex(8) for _ in range(3))
        day = f"2025-05-{1 + secrets.randbelow(28):02d}"
        self.his = f"syxh,id_card,dept_name,admit_date\n{visit},{patient},CARD,{day} 08:00:00\n"
        self.header = "source_record_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit\n"
        self.row = f"{self.source},{visit},{patient},{day} 09:00:00,CAR03,钾,4.25,mmol/L\n"

    def scope(self, **options):
        with self.svc.db.session() as c:
            c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                      (json.dumps(dict(SCOPE, **options)), self.tid))

    def test_row_limits_require_valid_project_grant_but_not_specific_lab_fields(self):
        actor = Actor(*self.owner, "核对")
        with self.svc.db.request_transaction(actor, browse=True) as c:
            ctl = Controls(self.svc.db, c, self.tid, actor)
            space = dict(ctl.space)
            self.assertFalse(row_limited(ctl))
            for change in (dict(state="PAUSED"), dict(status="PENDING"), dict(due="2000-01-01"),
                           dict(scope="invalid"), dict(scope="{}"), dict(duty="READ")):
                ctl.space = dict(space, **change)
                self.assertTrue(row_limited(ctl))
            ctl.space = dict(space, scope=json.dumps({"fields":{"visits":["personId"]}}))
            self.assertFalse(row_limited(ctl))
            ctl.space = None
            self.assertFalse(row_limited(ctl))

    def test_restricted_quarantine_denies_old_links_requests_and_review(self):
        empty = self.call("/intake/issues")
        self.assertEqual(empty["groups"], [])
        self.assertIs(empty["restricted"], False)
        missing = self.row.replace("4.25", "")
        other = self.row.replace(self.source, secrets.token_hex(8)).replace("CAR03,钾", ",")
        batch = self.add({"his.csv":self.his, "lis.csv":self.header + missing + other})["batchId"]
        item = dict(batchId=batch, kind="RESULT")
        key = self.propose(dict(batchId=batch, kind="ITEM"), "EXCLUDE")
        preview = self.call("/intake/inspect", item)
        self.assertEqual([r["line"] for r in preview["rows"]], [2])
        proposal = dict(item, proof=preview["proof"], action="EXCLUDE", reason="合成空值复核")
        page = self.call("/intake/inspect", dict(decisionId=key), A)
        review = dict(decisionId=key, proof=page["proof"], comment="核对合成输入")
        before = self.call("/intake/issues")
        self.assertEqual([r["id"] for r in before["history"]], [key])
        for change in (dict(department="CARD"), dict(department="OTHER"), dict(start="2000-01-01"),
                       dict(end="2100-01-01"), dict(unknown=True)):
            with self.subTest(change=change):
                self.scope(**change)
                for actor in (self.owner, A):
                    self.assertEqual(self.call("/intake/issues", actor=actor),
                                     dict(restricted=True, groups=[], history=[], corrections=[]))
                for body in (item, dict(view="patientLabs"), dict(decisionId=key),
                             dict(decisionId=key, kind="LAB_CORRECTION"), dict(decisionId=key+1)):
                    self.call("/intake/inspect", body, A, 403)
                self.call("/intake/propose", proposal, status=403)
                for action in ("RETURN", "APPROVE"):
                    self.call("/intake/review", dict(review, decision=action), A, 403)
        self.scope()
        self.assertEqual(self.call("/intake/issues"), before)
        self.assertEqual(self.call("/intake/review", dict(review, decision="APPROVE"), A)["status"], "EXCLUDED")

    def test_scoped_exact_lab_correction_still_requires_independent_review(self):
        approved = dict(department="CARD", start="2000-01-01", end="2100-01-01")
        self.scope(**approved)
        self.add({"his.csv":self.his, "lis.csv":self.header + self.row})
        data = request({"change.csv":self.header + self.row.replace("4.25", "4.38")})
        pre = self.call(PATH, dict(data, mode="correctionPreview"))
        key, = self.call(PATH, dict(data, mode="correctionPropose", proof=pre["proof"]))["ids"]
        overview = self.call("/intake/issues")
        self.assertIs(overview["restricted"], True)
        self.assertEqual([r["id"] for r in overview["corrections"]], [key])
        page = self.call("/intake/inspect", dict(decisionId=key), A)
        self.assertTrue(page["ready"])
        review = dict(decisionId=key, decision="APPLIED", confirmed=True, proof=page["proof"],
                      comment=page["opinions"]["APPLIED"][0])
        self.call("/intake/review", review, status=403)
        self.call("/intake/inspect", dict(view="patientLabs", decisionId=key), A, 403)
        self.scope(unknown=True)
        self.assertEqual(self.call("/intake/issues")["corrections"], [])
        self.call("/intake/inspect", dict(decisionId=key), A, 403)
        self.call("/intake/review", review, A, 403)
        self.scope(**approved)
        self.assertEqual(self.call("/intake/review", review, A)["status"], "APPLIED")
