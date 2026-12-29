"""隔离上传、真实复核及按岗位读取。原件使用自造编号与值。"""
import gzip
import json
from unittest.mock import patch

import test_intake_review as intake
from app.batch_index import fingerprint
from app.governance import Actor, Controls, RequestError
from app.unlinked_labs import listing
from test_project_spaces import A, ADMIN, OP, OTHER, SCIENTIST, VIEW, ProjectCase
from test_research_governance import EMPTY


DICTIONARY = "itemid,label,fluid\n50931,Glucose,Blood\n50912,secret-name,Blood\n"
LABS = (intake.LABS +
        "90001,101,201,501,12,12,2160-03-04 04:00:00,mg/dL\n"
        "90002,101,,50931,___,0,2160-03-04 05:00:00,mg/dL\n"
        "90003,101,702,50912,secret-result,,2160-03-04 06:00:00,secret-unit\n")


class UnlinkedLabs(ProjectCase):
    propose = intake.Intake.propose
    decision = intake.Intake.decision

    def setUp(self):
        super().setUp()
        self.tid, self.owner = EMPTY, OP

    def upload(self, files):
        return self.call("/ingestion/upload", intake.request(files))["batchId"]

    def split(self):
        self.upload({"admissions.csv": intake.ADMIT + intake.STAY})
        return self.upload({"secret-folder/labevents.csv.gz": gzip.compress(LABS.encode()),
                            "d_labitems.csv": DICTIONARY})

    def read(self, who=OP, **body):
        actor = Actor(*who, "核对员")
        with self.svc.db.request_transaction(actor, browse=True) as c:
            return listing(Controls(self.svc.db, c, self.tid, actor), body)

    def denied(self, status, *args, **kwargs):
        with self.assertRaises(RequestError) as error:
            self.read(*args, **kwargs)
        self.assertEqual(error.exception.status, status)
        self.assertNotIn("secret", str(error.exception))

    def test_split_upload_paging_and_only_projected_fields_are_searchable(self):
        batch = self.split()
        source = fingerprint([batch, "secret-folder/labevents.csv.gz"])[:12]
        first = dict(batch=batch, source=source, line=3, reason="missing", code="50931",
                     name="Glucose", value=0, unit="mg/dL")
        last = dict(batch=batch, source=source, line=4, reason="unmatched", code="50912",
                    value=None, withheld=True)
        for actor in (OP, A, ADMIN):
            self.assertEqual(self.read(actor), dict(page=1, size=30, total=2, rows=[first, last]))
        self.assertEqual(self.read(batchId=batch, page=10, size=1), dict(page=2, size=1, total=2, rows=[last]))
        for query in (" GLUCOSE ", "mg/dl", "50931", "0.0"):
            self.assertEqual(self.read(query=query)["rows"], [first])
        for query in ("secret", "___", "90002", "2160-", "702", "501", batch, source):
            self.assertEqual(self.read(query=query)["total"], 0)
        self.denied(400, size=101)
        self.denied(400, page=False)
        self.denied(403, VIEW)

    def test_batch_and_tenant_boundaries_and_linked_later(self):
        batch = self.split()
        corrected = intake.LABS + "90003,101,201,50912,3,3,2160-03-04,mg/dL\n"
        self.start()
        self.grant()
        self.upload({"admissions.csv": intake.ADMIT + intake.STAY, "labevents.csv": corrected})
        self.assertEqual(self.read(batchId=batch)["total"], 0)
        self.tid = EMPTY
        self.assertEqual(self.read()["total"], 2)
        later = self.upload({"labevents.csv": corrected})
        self.assertEqual(self.read(batchId=later)["total"], 0)
        self.assertEqual([r["line"] for r in self.read(batchId=batch)["rows"]], [3])
        with self.svc.db.session() as c:
            c.execute("INSERT INTO work_batches VALUES (?,?,'ingest','','','',1,1,'{}','','')", (self.tid, later))
        self.assertEqual(self.read()["total"], 1)
        with self.svc.db.session() as c:
            c.execute("UPDATE work_batches SET item_id=? WHERE tenant_id=? AND item_id=?", (batch, self.tid, later))
        self.assertEqual(self.read()["total"], 0)

    def test_physical_lines_and_cached_projection_without_reopening_originals(self):
        labs = LABS.replace(",12,12,", ',"line one\nline two",12,').replace("90002", "\n90002")
        batch = self.upload({"admissions.csv": intake.ADMIT + intake.STAY, "labevents.csv": labs})
        store = self.svc.db.upload_store
        with patch.object(store, "read", wraps=store.read) as read:
            self.assertEqual([r["line"] for r in self.read()["rows"]], [5, 6])
            self.assertEqual(self.read(batchId=batch, size=1, page=2)["rows"][0]["line"], 6)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(read.call_args.args[0].name, "labevents.csv")

    def test_project_permissions_apply_before_reading_and_searching(self):
        self.start(scope={"fields": {"labs": ["localCode"]}})
        self.denied(403)
        self.grant()
        self.member(OTHER, "GOVERN")
        self.member(SCIENTIST, "RESEARCH")
        self.split()
        for actor in (OP, A, OTHER):
            first, last = self.read(actor)["rows"]
            self.assertEqual(set(first), {"batch", "source", "line", "reason", "code"})
            self.assertEqual(set(first), set(last))
            self.assertEqual(self.read(actor, query="50931")["total"], 1)
            for query in ("Glucose", "mg/dL", "0.0"):
                self.assertEqual(self.read(actor, query=query)["total"], 0)
        self.denied(403, VIEW)
        self.denied(403, SCIENTIST)
        for options in ({"department": "内科"}, {"start": "2000-01-01"}, {"end": "2200-01-01"}, {"unknown": True},
                        {"fields": {"visits": ["personId"]}}, {"fields": {"labs": ["episodeId"]}}, {}):
            scope = {"fields": {"labs": ["valueAsNumber"]}, **options}
            with self.svc.db.session() as c:
                c.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?", (json.dumps(scope), self.tid))
            if options:
                self.denied(403)
        self.assertEqual(self.read(query="50931")["total"], 0)
        row, = self.read(query="0.0")["rows"]
        self.assertEqual(set(row), {"batch", "source", "line", "reason", "value"})

    def test_review_decisions_replace_cached_rows_without_inventing_reasons(self):
        self.start()
        self.grant()
        labs = LABS + "90004,102,201,504,1,1,2160-03-04,g\n90005,101,,505,2,2,invalid,g\n"
        batch = self.upload({"admissions.csv": intake.ADMIT + intake.STAY, "labevents.csv": labs})
        self.assertEqual([r["line"] for r in self.read()["rows"]], [3, 4])
        key = self.propose(dict(batchId=batch, kind="UNIQUE"))
        self.assertEqual(self.read()["total"], 2)
        self.assertEqual(self.decision(key)["status"], "LINKED")
        self.assertEqual([r["line"] for r in self.read()["rows"]], [4])
        key = self.propose(dict(batchId=batch, kind="MISSING"), "EXCLUDE")
        self.assertEqual(self.decision(key)["status"], "EXCLUDED")
        self.assertEqual(self.read()["total"], 0)

    def test_authenticated_original_and_database_evidence_are_both_required(self):
        batch = self.split()
        self.assertEqual(self.read()["total"], 2)
        with self.svc.db.session() as c:
            c.execute("UPDATE raw_labs SET source_record_id='' WHERE batch_id=?", (batch,))
        self.denied(409)
        with self.svc.db.session() as c:
            c.execute("UPDATE raw_labs SET source_record_id='MIMIC_IV:90001' WHERE batch_id=?", (batch,))
        self.assertEqual(self.read()["total"], 2)
        path = self.svc.db.uploads_root / self.tid / batch / "secret-folder/labevents.csv.gz"
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        self.denied(409)

    def test_inconsistent_quarantine_or_manifest_stops_the_whole_page(self):
        self.start()
        self.grant()
        batch = self.split()
        self.assertEqual(self.read()["total"], 2)
        with self.svc.db.session() as c:
            c.execute("UPDATE intake_holds SET source_row=90 WHERE tenant_id=? AND source_row=4", (self.tid,))
        self.denied(409)
        with self.svc.db.session() as c:
            c.execute("UPDATE intake_holds SET source_row=4 WHERE tenant_id=? AND source_row=90", (self.tid,))
            c.execute("""UPDATE import_batches SET manifest_json=replace(manifest_json,'已关联 1 行','已关联 2 行')
                WHERE tenant_id=? AND batch_id=?""", (self.tid, batch))
        self.denied(409)
