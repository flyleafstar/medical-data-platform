"""通用检验文件的重传、复核与逐行原件核对，全部使用临时项目。"""
import json
import secrets
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app.governance import Actor, Controls
from app.lab_reports import provenance
from app.lab_timing import originals, offsets
import test_intake_review as intake
from test_intake_review import request, PATH
from test_project_spaces import B, PICK, VIEW, ProjectCase


VISIT = ("syxh,id_card,admit_date,discharge_date,visit_type\n"
         "V1,P1,2025-01-01 08:00:00,2025-01-02 00:00:00,住院\n")
HEADER = "source_record_id,syxh,pat_id_card,exam_date,local_code,local_name,val,unit,method\n"
FIRST = "SAMPLE-A,V1,P1,2025-01-01 09:00:00,L1,甲,96,mg/dL,酶法\n"
SECOND = FIRST.replace("SAMPLE-A", "SAMPLE-B")
THIRD = FIRST.replace("SAMPLE-A", "SAMPLE-C").replace("09:00:00", "10:02:03")


class ScopedReplay(ProjectCase):
    add = intake.Intake.add

    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM raw_labs").fetchone()[0],0)

    def test_restricted_replay_preserves_the_count_without_exposing_positions(self):
        self.start(scope=dict(department="心内科", fields={"labs":["localCode"]}))
        self.grant()
        row = FIRST.replace("SAMPLE-A","")
        prior = self.add({"his.csv":VISIT,"lis.csv":HEADER+row})
        body = request({"next.csv":HEADER+row+"\n"})
        preview = self.call(PATH,body)
        detail = preview["labReplay"]
        self.assertEqual((detail["unkeyed"],detail["suspected"]),(1,1))
        self.assertTrue(detail["restricted"])
        self.assertEqual((detail["positions"],detail["batches"],detail["examples"]),([],[],[]))
        self.assertNotIn(prior["batchId"],str(preview))
        self.call(PATH,dict(body,mode="commit",proof=preview["proof"],confirmIndependent=True),status=409)

    def test_same_key_conflict_blocks_without_disclosing_location(self):
        for rule in ({"department":"CARD"},{"end":"2032-12-31"},{}):
            self.start(name=secrets.token_hex(8),scope=dict(fields={"labs":["valueAsNumber"]},**rule))
            self.grant()
            v,p,k = (secrets.token_hex(12) for _ in range(3))
            day = f"2044-10-{1+secrets.randbelow(25):02d}"
            value = 30 + secrets.randbelow(100)
            his = f"syxh,id_card,dept_name,admit_date,discharge_date,visit_type\n{v},{p},OTHER,{day},{day},住院\n"
            row = f"{k},{v},{p},{day},X,合成检验,{value},mg/dL,酶法\n"
            self.add({"his.csv":his,"lis.csv":HEADER+row})
            other = row.replace(f",{value},",f",{value+1},")
            fresh = secrets.token_hex(12)
            for data in (other, (row+other).replace(k,fresh)):
                req = Request(self.base+PATH, data=json.dumps(request({"next.csv":HEADER+data})).encode(),
                              headers={"Content-Type":"application/json","X-Research-Token":self.secret,
                                       "X-LingShu-Tenant":self.tid,"X-Research-User":self.owner[0],
                                       "X-Research-Role":self.owner[1],"X-Research-Name":"test"})
                with self.assertRaises(HTTPError) as failed:
                    urlopen(req,timeout=8)
                with failed.exception as err:
                    self.assertEqual(err.code,409)
                    message = json.dumps(json.load(err),ensure_ascii=False)
                self.assertEqual("张表第" in message,not rule)
                if rule:
                    self.assertNotIn("原批次第",message)
                self.assertNotIn(k,message)
            with self.svc.db.session() as db:
                self.assertEqual([r[0] for r in db.execute("SELECT val FROM raw_labs WHERE tenant_id=?", (self.tid,))],
                                 [value])


class Replay(ProjectCase):
    add = intake.Intake.add
    counts = intake.Intake.counts
    propose = intake.Intake.propose
    decision = intake.Intake.decision

    def setUp(self):
        super().setUp()
        self.project("甲")

    def project(self, name):
        self.start(name)
        self.grant()
        self.visit = self.add({"his.csv": VISIT})["batchId"]

    def test_reordered_and_identical_replays_preserve_published_data(self):
        one = self.add({"a.csv": HEADER + FIRST + SECOND})
        self.assertEqual(one["counts"]["labs"], 2)
        self.assertEqual(one["labReplay"]["defaultSource"], 2)
        self.govern()
        study = self.act("cohort", name="检验", criteria={"domain":"labs"})["id"]
        version = self.freeze(study, selection=dict(PICK, fields=["localCode", "valueAsNumber", "unitStd"]))
        self.publish(version, who=B)
        before = self.board()["version"]
        for rows in (SECOND + FIRST, FIRST + SECOND):
            two = self.add({"b.csv": HEADER + rows})
            self.assertEqual((two["counts"]["labs"], two["labReplay"]["duplicates"], two["batchId"]), (0, 2, None))
        self.assertEqual(before, self.board()["version"])
        self.assertEqual(self.counts(), (1, 2, 0, 2))
        self.assertEqual(self.call("/projects/content", dict(datasetId=version), VIEW)["total"], 2)
        self.assertEqual(len(list((self.svc.db.uploads_root/self.tid).iterdir())), 2)
        with self.svc.db.session() as c:
            keys = {r[0] for r in c.execute("SELECT source_record_id FROM raw_labs WHERE tenant_id=?", (self.tid,))}
            self.assertEqual(len(keys), 2)
            self.assertTrue(all(k.startswith("LIS:") and "SAMPLE" not in k for k in keys))
            self.assertNotIn("SAMPLE", json.dumps(two))

    def test_preview_bound_to_upload_options(self):
        data = request({"lab.csv": HEADER + FIRST}, sourceDept="检验中心", hasForeignApplyNo=True)
        commit = dict(data, mode="commit", proof=self.call(PATH, data)["proof"])
        self.call(PATH, dict(commit, sourceDept="其他科室"), status=409)
        self.call(PATH, dict(commit, hasForeignApplyNo=False), status=409)
        batch = self.call(PATH, commit)["batchId"]
        with self.svc.db.session() as c:
            opts = c.execute("SELECT source_dept,has_foreign_apply_no FROM import_batches WHERE batch_id=?", (batch,)).fetchone()
            self.assertEqual(tuple(opts), ("检验中心", 1))

    def test_mixed_replay_keeps_ordinal_physical_line_and_original_clock(self):
        old = self.add({"one.csv": HEADER + FIRST.replace("酶法", '"方法\n一"')})
        more = self.add({"two.csv": HEADER + FIRST.replace("酶法", '"方法\n一"') + "\n" + THIRD + THIRD})
        self.assertEqual((more["counts"]["labs"], more["labReplay"]["duplicates"], more["tables"][0]["rows"]), (1, 2, 3))
        actor = Actor(*self.owner, "检查")
        with self.svc.db.request_transaction(actor, browse=True) as c:
            ctl = Controls(self.svc.db, c, self.tid, actor)
            rid = more["batchId"] + "_L0_002"
            row = provenance(ctl)[rid]
            self.assertEqual((row["line"], row["clock"]), (5, "10:02:03"))
            locations = {}
            files = list(originals(ctl, {self.visit, old["batchId"], more["batchId"]}))
            points = offsets(ctl, files, {"L1"}, locations=locations)
            self.assertEqual((len(points), points[rid][1], locations[rid]["line"]), (2, 7323, 5))

    def test_keyed_conflict_rolls_back_all_rows_and_original_values(self):
        self.add({"one.csv": HEADER + FIRST})
        before = self.board()["version"]
        for changed in (FIRST.replace("96", "97"), FIRST.replace("09:", "10:"),
                        FIRST.replace("酶法", "其他"), FIRST.replace("mg/dL", "g/L"), FIRST.replace("P1", "P2")):
            self.call(PATH, request({"two.csv": HEADER + SECOND + changed}), status=409)
        self.call(PATH, request({"two.csv": HEADER + SECOND, "three.csv": HEADER + SECOND.replace("96", "90")}), status=409)
        self.assertEqual(self.board()["version"], before)
        self.assertEqual(self.counts(), (1, 1, 0, 2))
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT val FROM raw_labs WHERE tenant_id=?", (self.tid,)).fetchone()[0], 96)
        self.assertEqual(self.add({"two.csv": HEADER + SECOND})["counts"]["labs"], 1)

    def test_source_namespaces_column_order_and_projects(self):
        header = "来源系统," + HEADER.replace("source_record_id", "来源记录编号")
        files = {"a.csv": header + "甲," + FIRST, "b.csv": header + "乙," + FIRST, "c.csv": header + "甲," + FIRST}
        for name in ("甲", "乙"):
            if name == "乙":
                self.project(name)
            first = self.add(files)
            self.assertEqual((first["counts"]["labs"], first["labReplay"]["duplicates"]), (2, 1))
            reordered = ",".join(reversed(HEADER.strip().split(","))) + ",source_system\n"
            row = ",".join(reversed(FIRST.strip().split(","))) + ",甲\n"
            self.assertEqual(self.add({"d.csv": reordered + row})["counts"]["labs"], 0)
            self.call(PATH, request({"x.csv": "来源记录号," + HEADER + "另一个," + FIRST}), status=400)
            self.assertEqual(self.counts(), (1, 2, 0, 2))

    def test_unkeyed_records_require_actual_confirmation_and_are_never_merged(self):
        rows = (FIRST + THIRD).replace("SAMPLE-A", "").replace("SAMPLE-C", "NULL")
        first = self.add({"one.csv": HEADER + rows})
        self.assertEqual((first["labReplay"]["unkeyed"], first["counts"]["labs"]), (2, 2))
        self.call(PATH, request({"renamed.csv": HEADER + rows}), status=409)
        for raw in ("".join(reversed(rows.splitlines(True))), rows + "\n"):
            body = request({"two.csv": HEADER + raw})
            pre = self.call(PATH, body)
            self.assertEqual((pre["labReplay"]["suspected"], pre["labReplay"]["duplicates"]), (2, 0))
            commit = dict(body, mode="commit", proof=pre["proof"])
            self.call(PATH, commit, status=409)
            self.call(PATH, dict(commit, confirmIndependent="true"), status=409)
            approved = dict(commit, confirmIndependent=True)
            self.assertEqual(self.call(PATH, approved)["counts"]["labs"], 2)
            self.call(PATH, approved, status=409)
        self.assertEqual(self.counts(), (1, 6, 0, 4))
        self.call("/ingestion/upload", request({"old.csv": HEADER + rows}, sourceType="PROJECT_FILES"), status=409)

    def test_preview_accounts_for_every_suspect_without_saving_the_full_list(self):
        row = FIRST.replace("SAMPLE-A", "")
        other = HEADER + THIRD.replace("SAMPLE-C", "")
        batch = self.add({"a.csv":other,"b.csv":HEADER+row})["batchId"]
        body = request({"again.csv":HEADER+row*11})
        pre = self.call(PATH, body)
        detail = pre["labReplay"]
        self.assertEqual(detail["batches"],[batch])
        self.assertEqual(detail["positions"],[[1,i,0,2,2] for i in range(2,13)])
        result = self.call(PATH, dict(body, mode="commit",proof=pre["proof"], confirmIndependent=True))
        self.assertEqual(result["counts"]["labs"],11)
        self.assertNotIn("positions",result["labReplay"])
        with self.svc.db.session() as c:
            receipt = c.execute("SELECT summary FROM intake_receipts WHERE batch_id=?", (result["batchId"],)).fetchone()[0]
            self.assertNotIn("positions",receipt)

    def test_pending_then_reviewed_and_direct_upload_cannot_bypass_ledger(self):
        source = HEADER + FIRST.replace(",V1,", ",,")
        batch = self.add({"missing.csv": source})
        self.assertEqual(batch["held"], 1)
        self.assertEqual(self.add({"replay.csv": source})["held"], 0)
        self.decision(self.propose(dict(batchId=batch["batchId"], kind="UNIQUE")))
        self.assertEqual(self.add({"again.csv": source})["records"], 0)
        before = self.board()["version"]
        self.call("/ingestion/upload", request({"b.csv": source}), status=409)
        self.call("/ingestion/upload", request({"b.csv": HEADER + FIRST}), status=409)
        self.assertEqual(self.board()["version"], before)
        self.assertEqual(self.counts(), (1, 1, 1, 2))

    def test_legacy_untagged_data_is_only_a_hint(self):
        with self.svc.db.session() as c:
            c.execute("""INSERT INTO raw_labs(lab_id,tenant_id,batch_id,syxh,pat_id_card,exam_date,
                local_code,local_name,val,val_text,unit,created_at)
                VALUES ('BATCH_old_L0_001',?,'BATCH_old','V1','P1','2025-01-01','L1','甲',96,'96','mg/dL','2025')""", (self.tid,))
        body = request({"new.csv": HEADER + FIRST})
        pre = self.call(PATH, body)
        self.assertEqual((pre["labReplay"]["legacy"], pre["labReplay"]["suspected"], pre["counts"]["labs"]), (1, 1, 1))
        self.call(PATH, dict(body, mode="commit", proof=pre["proof"]), status=409)
        self.assertEqual(self.counts(), (1, 1, 0, 1))

    def test_context_is_internal_and_compared_without_exposing_source_values(self):
        header = "来源系统,标本类型," + HEADER.replace("method", "检测方法")
        source = header + "LIS-private,标本-private," + FIRST.replace("酶法", "方法-private")
        result = self.add({"one.csv": source})
        self.assertNotIn("private", json.dumps(result))
        self.call(PATH, request({"two.csv": source.replace("标本-private", "血液")}), status=409)
        with self.svc.db.session() as c:
            value, = c.execute("SELECT context FROM intake_lab_rows WHERE tenant_id=?", (self.tid,)).fetchone()
            self.assertEqual(json.loads(value), dict(source_system="LIS-private", specimen_type="标本-private", method="方法-private"))

    def test_stale_proof_and_wrong_project_cannot_be_used(self):
        body = request({"a.csv": HEADER + FIRST + SECOND})
        pre = self.call(PATH, body)
        self.add({"b.csv": HEADER + SECOND})
        commit = dict(body, mode="commit", proof=pre["proof"])
        self.call(PATH, commit, status=409)
        self.assertEqual(self.counts(), (1, 1, 0, 2))
        self.project("乙")
        self.call(PATH, commit, status=409)
        self.assertEqual(self.counts(), (1, 0, 0, 1))

    def test_confirmed_column_mapping_and_non_lis_domain(self):
        other = "source_record_id,source_system,syxh,id_card,admit_date\nSAMPLE-A,院内,V2,P2,2025-01-01\n"
        self.assertEqual(self.add({"table.csv": other})["counts"]["visits"], 1)
        columns = ["source_system", *HEADER.strip().split(",")]
        custom = ["数据站点", "院内唯一行号", *columns[2:]]
        mappings = [dict(sourceColumn=c, targetField=t) for c, t in zip(custom, columns)]
        template = self.call("/ingestion/mapping-templates", dict(templateName="核对", sourceDomain="LIS", mappings=mappings))
        initial = self.add({"one.csv": ",".join(custom) + "\n院内," + FIRST}, templateId=template["templateId"])
        self.assertEqual(initial["tables"][0]["mapping"]["source_record_id"], "院内唯一行号")
        self.assertEqual(self.add({"two.csv": "source_system," + HEADER + "院内," + FIRST})["labReplay"]["duplicates"], 1)

    def test_distinct_repeat_without_identifiers_in_same_file_is_not_silently_dropped(self):
        body = request({"one.csv": HEADER + FIRST.replace("SAMPLE-A", "") * 2})
        pre = self.call(PATH, body)
        self.assertEqual((pre["labReplay"]["suspected"], pre["labReplay"]["duplicates"]), (1, 0))
        self.assertEqual(pre["labReplay"]["examples"], [dict(table=1, line=3, batch="本批", priorLine=2)])
        done = self.call(PATH, dict(body, mode="commit", proof=pre["proof"], confirmIndependent=True))
        self.assertEqual(done["counts"]["labs"], 2)
