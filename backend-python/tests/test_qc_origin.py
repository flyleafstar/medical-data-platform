"""在隔离库用实际接入、角色和批次明细验证单行回查。"""
import gzip
import io
import json
from unittest.mock import patch

import openpyxl

from app.batch_evidence import Evidence
from app.batch_index import Index
from app.batch_service import Catalog
from app.extraction import SCHEMA
from app.governance import Actor, Controls
from app.oncology_msk import packed
from app.qc_origin import original
from app.seed import DEFAULT_TENANT_ID
from test_incremental import VISIT, LAB
from test_intake_review import request
from test_project_spaces import A, VIEW, SCIENTIST, ProjectCase
from test_quality_coverage import FILES
from test_research_governance import OP, EMPTY
import test_oncology

HIS = "syxh,id_card,admit_date,local_diag_name,sex_name\nVR-private,PR-private,2025-02-01,张三妊娠,男\n"
HEADER = "syxh,pat_id_card,检验时间,项目编码,项目名称,检验结果,单位,参考下限,参考上限,来源记录编号\n"
RESULT = "VR-private,PR-private,2025-02-02,S1,张三信息,38.5,mg/dL,4,13,lab-private\n"
ALL = {"fields": {k:v for k,v in SCHEMA.items() if k != "study"}}


def pairs(result):
    return {f["label"]: (f["source"], f["current"]) for f in result["fields"]}


class Origin(ProjectCase):
    def setUp(self):
        super().setUp()
        self.owner, self.tid = OP, EMPTY

    def upload(self, **files):
        return self.call("/ingestion/upload", request(files))["batchId"]

    def detail(self, batch, domain, who=OP, index=0, override=None):
        actor = Actor(*who, "核对")
        db = self.svc.db
        with db.request_transaction(actor, browse=True) as conn:
            ctl = Controls(db, conn, self.tid, actor)
            catalog = Catalog(ctl, Index(ctl))
            ev = Evidence(catalog, catalog.items[batch])
            row = [r for r in ev.rows if r["domain"] == domain][index]
            current = ev.details.get(row["id"], {})
            if override:
                override(ctl, row, current)
            before = conn.total_changes
            with patch.object(ctl, "clinical_state", side_effect=AssertionError("重复加载")):
                result = original(ctl, row, current)
            self.assertEqual(conn.total_changes, before)
            for field in result["fields"]:
                self.assertEqual(set(field), {"label", "source", "current"})
                self.assertTrue(all(isinstance(v, str) for v in field.values()))
            for private in ("private", "张三", "___", "/Users/", "2025-02", "2160-03", "MIMIC_", "1.2.840", batch):
                self.assertNotIn(private, json.dumps(result, ensure_ascii=False))
            return result

    def test_mimic_physical_line_numeric_zero_and_mask(self):
        self.start(scope=ALL)
        self.grant()
        lines = FILES["labevents.csv"].replace("ref_range_upper", "ref_range_upper,comments")
        raw = lines.replace(",1,2\n", ',1,2,"two\nlines"\n').replace("mg/dL,,\n", "mg/dL,,,\n")
        raw = raw.replace("mg/dL,0,\n", "mg/dL,0,,\n").replace(",,7,3\n", ",,7,3,\n")
        files = dict(FILES, **{"labevents.csv.gz": gzip.compress(raw.encode())})
        del files["labevents.csv"]
        batch = self.upload(**files)
        first = self.detail(batch, "LIS", A)
        self.assertEqual(first["status"], "verified", first)
        self.assertEqual(pairs(first)["数值结果"], ("0", "0"))
        self.assertEqual(pairs(first)["结果文本"][0], "来源已遮蔽")
        hidden = self.detail(batch, "LIS", index=1)
        self.assertEqual(hidden["locator"], "labevents 第 5 行")  # Empty row stays isolated.
        self.assertEqual(pairs(hidden)["结果文本"], ("来源已遮蔽", "来源已遮蔽"))
        self.assertEqual(pairs(hidden)["参考下限"], ("0", "0"))
        visit = self.detail(batch, "HIS")
        self.assertIn("diagnoses_icd 第 2 行", visit["locator"])
        self.assertEqual(pairs(visit)["诊断编码（目标 ICD-10）"], ("ICD-9 0123", "未提供"))

    def test_generic_xlsx_legacy_dates_and_tampered_original(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "张三"
        sheet.append(HEADER.strip().split(","))
        sheet.append([])
        sheet.append(RESULT.strip().split(","))
        content = io.BytesIO()
        book.save(content)
        batch = self.upload(**{"his.csv": HIS, "private.xlsx": content.getvalue()})
        lab = self.detail(batch, "LIS")
        self.assertEqual(lab["status"], "verified", lab)
        self.assertIn("第 3 行", lab["locator"])
        self.assertEqual(pairs(lab)["参考下限"], ("4", "4"))
        self.assertEqual(pairs(lab)["参考上限"], ("13", "13"))
        visit = self.detail(batch, "HIS")
        self.assertIn("缺少", pairs(visit)["入出院顺序"][0])
        self.assertEqual(pairs(visit)["诊断名称关键词"], ("含妊娠", "含妊娠"))
        path = self.svc.db.upload_store.root / self.tid / batch / "private.xlsx"
        path.write_bytes(b"corrupt")
        self.assertEqual(self.detail(batch, "LIS")["status"], "unavailable")

    def test_no_scope_or_wrong_record_fails_closed(self):
        self.start(scope={"fields":{"labs":["localCode"]}})
        self.grant()
        self.member(SCIENTIST, "RESEARCH")
        batch = self.upload(**{"his.csv": HIS, "lab.csv": HEADER + RESULT})
        for who in (VIEW, SCIENTIST):
            self.assertEqual(self.detail(batch, "LIS", who)["fields"], [])
        self.assertEqual(self.detail(batch, "HIS")["fields"], [])
        data = self.detail(batch, "LIS")
        self.assertEqual(data["status"], "verified")
        self.assertNotIn("38.5", json.dumps(data))
        self.assertNotIn("参考下限", pairs(data))
        cases = [
            lambda c, r, d: d.update(recordId="other"),
            lambda c, r, d: r.update(batch="other"),
            lambda c, r, d: r.update(ref="other"),
            lambda c, r, d: setattr(c, "tid", "other"),
            lambda c, r, d: setattr(c, "space", dict(c.space, status="PENDING")),
            lambda c, r, d: setattr(c, "space", dict(c.space, scope=json.dumps(dict(ALL, department="其他")))),
            lambda c, r, d: setattr(c, "space", dict(c.space, scope=json.dumps(dict(ALL, start="2999-01-01")))),
        ]
        for override in cases:
            self.assertEqual(self.detail(batch, "LIS", override=override)["status"], "unavailable")

    def test_incremental_and_changed_target(self):
        self.start(scope=ALL)
        self.grant()
        batch = self.apply(VISIT, LAB)["batchId"]
        lab = self.detail(batch, "LIS")
        self.assertEqual(lab["locator"], "变更序号 2")
        self.assertEqual(self.detail(batch, "HIS")["locator"], "变更序号 1")
        term, = self.call("/batches/evidence", dict(id=batch, view="terms", domain="MEASUREMENT_LIS"))["rows"]
        entry = dict(key=term["key"], stdCode="2345-7", stdName="合成检验", version="测试版", basis="合成检验核对")
        item = next(r for r in self.call("/standards/catalog")["items"] if r["key"] == entry["key"])
        self.call("/standards/submit", {"entries": [dict(entry, revision=item["revision"])]})
        term, = self.call("/batches/evidence", dict(id=batch, view="terms", group="pending"))["rows"]
        self.call("/standards/review", dict(entries=[dict(key=term["key"], revision=term["history"][-1]["id"])],
                                           decision="APPROVED", reason="复核合成资料"), A)
        self.assertEqual(pairs(self.detail(batch, "LIS"))["LOINC 编码"], ("未提供", "2345-7"))

    def test_notes_and_images_do_not_repeat_free_text(self):
        self.tid = DEFAULT_TENANT_ID
        for domain in ("PACS", "EMR", "LIS", "HIS"):
            result = self.detail("BATCH_SEED_001", domain)
            self.assertEqual(result["status"], "partial", result)
            self.assertTrue(result["fields"])
            self.assertIn("教学样例", result["note"])
            for text in ("陆振华", "2026-", "ZY2026", "310112", "恶性肿瘤", "双肺", "HRCT"):
                self.assertNotIn(text, json.dumps(result, ensure_ascii=False))

    def test_study_reads_only_deidentified_metrics(self):
        test_oncology.OncologyHttpTests.prepare_study(self)
        self.call("/oncology/import", {"study": "msk"})
        with self.svc.db.session() as conn:
            batch, = conn.execute("SELECT batch_id FROM oncology_sources WHERE tenant_id=?", (self.tid,)).fetchone()
            data = packed(dict(events={"progression":[[1, "Indeterminate", "张三"]]}, samples=[dict(cohort="private")]))
            conn.execute("UPDATE oncology_patients SET issues='INDETERMINATE',payload=? WHERE tenant_id=?", (data, self.tid))
        result = self.detail(batch, "STUDY")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(pairs(result)["含不确定评估"], ("不确定评估 1 条", "已标记"))

    def test_ispy_counts_only_verified_mr_and_does_not_show_measurements(self):
        test_oncology.OncologyHttpTests.prepare_study(self)
        self.call("/oncology/import", {"study": "msk"})
        with self.svc.db.session() as conn:
            batch, = conn.execute("SELECT batch_id FROM oncology_sources WHERE tenant_id=?", (self.tid,)).fetchone()
            ref, = conn.execute("SELECT ref FROM oncology_patients WHERE tenant_id=? ORDER BY ref LIMIT 1",
                                (self.tid,)).fetchone()
            conn.execute("UPDATE oncology_sources SET study='ispy' WHERE tenant_id=?", (self.tid,))
            conn.execute("UPDATE oncology_members SET cohort='ISPY' WHERE tenant_id=?", (self.tid,))
            events = dict(mr=[["T1", "private"]], diameter=[["T1", 33.89]], pathology=[["POST", 0]])
            data = packed(dict(events=events, profile=dict(pcr=0, rfsDays=0, rfsEvent=0)))
            conn.execute("""UPDATE oncology_patients SET issues='LD_WITHOUT_PHASE,RGB_CAPTURE',payload=?
                WHERE tenant_id=? AND ref=?""", (data, self.tid, ref))
            conn.execute("""INSERT INTO oncology_series VALUES (?,?,'private','private','T1','SEG','private',1,'private',
                'verified',X'11',1,16,16,'{"rgbFrames":[1],"sex":["F"]}')""", (self.tid, ref))
        result = self.detail(batch, "STUDY")
        self.assertEqual(result["status"], "partial", result)
        self.assertEqual(pairs(result)["测量无对应阶段原片"], ("无对应核验影像的测量阶段 1 个", "已标记"))
        self.assertEqual(pairs(result)["含彩色二次采集"], ("有此标记的序列 1 个", "已标记"))
        self.assertEqual(pairs(result)["缺病理缓解结果"], ("已有记录", "未标记"))
        self.assertNotIn("33.89", json.dumps(result))

    def test_seed_correction_cannot_supply_its_own_original(self):
        from app.fusion_service import resolve_qc_issue_in_db
        self.tid = DEFAULT_TENANT_ID
        resolve_qc_issue_in_db(self.svc.db, self.tid, "QC_LAB_007_UNIT", "AUTO_CLEANED")
        labs = [self.detail("BATCH_SEED_001", "LIS", index=i) for i in range(8)]
        fixed, = [r for r in labs if pairs(r)["单位"][0] == "改写前未留存"]
        self.assertEqual(pairs(fixed)["数值结果"], ("改写前未留存", "11"))

    def test_mixed_batches_and_archived_or_swapped_source(self):
        first = self.upload(**{"his.csv": HIS, "a.csv": HEADER + RESULT})
        second = self.upload(**{"b.csv": HEADER + RESULT.replace("38.5", "7").replace("lab-private", "other")})
        self.assertEqual(pairs(self.detail(first, "LIS"))["数值结果"], ("38.5", "38.5"))
        self.assertEqual(pairs(self.detail(second, "LIS"))["数值结果"], ("7", "7"))
        root = self.svc.db.upload_store.root / self.tid
        (root / first / "a.csv").write_bytes((root / second / "b.csv").read_bytes())
        self.assertEqual(self.detail(first, "LIS")["status"], "unavailable")
        with self.svc.db.session() as conn:
            conn.execute("""INSERT INTO work_batches VALUES (?,?,'ingest','暂停','test','',1,1,'{}','','')""",
                         (self.tid, second))
        self.assertEqual(self.detail(second, "LIS")["status"], "unavailable")
