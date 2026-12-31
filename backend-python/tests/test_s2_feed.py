"""CARD-S2 v5 接入测试。每个测试使用新的来源键和独立项目。"""
import csv
import hashlib
import io
import json
import os
import secrets
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.care_events import validate_events
from app.feed_coverage import HEADERS
from app.incremental import CONTRACTS, COURSE, TIMED
from test_project_spaces import ProjectCase


def key():
    return secrets.token_hex(12)


def text(rows, columns=COURSE):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def manifest(rows):
    current = {(r["domain"], r["record_key"]): r for r in rows}
    return text(current.values(), HEADERS)


def revision(row, n, **changes):
    return dict(row, change_no=n, updated_at=(datetime(2097, 1, 1, tzinfo=timezone.utc)
                                             + timedelta(seconds=n)).isoformat(), **changes)


class S2Base(ProjectCase):
    def setUp(self):
        tmp = tempfile.gettempdir()
        self.enterContext(patch.dict(os.environ, {"TMPDIR": tmp, "NO_PROXY": "*", "no_proxy": "*"}, clear=True))
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        self.assertEqual(self.counts(), (0, 0, 0, 0, 0))
        self.start(name="合成病程增量验证", scope={"department": "CARD", "fields": {
            "visits": ["personId", "episodeId"], "labs": ["episodeId", "localCode", "valueAsNumber"]}})
        self.grant()
        self.assertEqual(self.counts(), (0, 0, 0, 0, 0))
        self.folder = self.svc.db.db_path.parent / "sources"
        (self.folder / self.tid).mkdir(parents=True)
        os.environ["PILOT_FEED_DIR"] = str(self.folder)

    def counts(self):
        with self.svc.db.session() as db:
            return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in
                         ("raw_visits", "raw_labs", "raw_care_events", "feed_events", "import_batches"))

    def configure(self, file, source, version=5):
        config = dict(engine="sqlite", database=str(file.resolve()), contract=version, manifest=True)
        (self.folder / self.tid / f"{source}.json").write_text(json.dumps(config))

    def post(self, action, status=200, source="CSV", **params):
        return self.call("/feeds/"+action, dict(source=source, **params), status=status)

    def commit(self, **body):
        state = self.counts()
        pre = self.post("preview", **body)
        self.assertEqual(pre["status"], "PREVIEW", pre.get("error"))
        self.assertEqual(self.counts(), state)
        done = self.post("run", **body, token=pre["token"])
        self.assertIn(done["status"], ("APPLIED", "UNCHANGED"))
        for k in ("start", "end", "added", "updated", "deleted", "skipped", "total", "more"):
            self.assertEqual(pre[k], done[k])
        return done

    def blocked(self, **body):
        before = self.counts()
        result = self.post("preview", **body)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["start"], result["end"])
        self.assertEqual(self.counts(), before)
        return result["error"]


class S2Feed(S2Base):
    def setUp(self):
        super().setUp()
        self.start_at = datetime(2051, 1, 2, 10, 30, 20) + timedelta(days=secrets.randbelow(150))
        self.end_at = self.start_at + timedelta(hours=27)
        vid = key()
        self.his = revision(dict(record_key=vid, visit_key=vid, patient_key=key(), operation="UPSERT",
                                 domain="HIS", department="CARD", event_date=str(self.start_at.date()),
                                 visit_type="INPATIENT", admitted_at=str(self.start_at), discharged_at=str(self.end_at)), 1)
        self.event = self.care(2, "service", "CARD", self.start_at, "START")
        self.lab = revision(dict(domain="LIS", operation="UPSERT", record_key=key(), visit_key=vid,
                                 patient_key=self.his["patient_key"], sampled_at=str(self.start_at),
                                 event_date=str(self.start_at.date()), department="CARD", result_kind="NUMBER",
                                 item_code="CAR03", item_name="钾", result_value="0", unit="mmol/L",
                                 specimen="血清", method="电极法"), 3)

    def care(self, n, kind, code, at, value):
        return revision(dict(domain="EVENT", operation="UPSERT", record_key=key(),
                             visit_key=self.his["visit_key"], patient_key=self.his["patient_key"],
                             event_kind=kind, event_code=code, event_time=str(at), event_value=value,
                             event_date=str(at.date())), n)

    def test_lab_conditions_match_file_projection(self):
        from app.incremental import lab_context
        from app.lab_conditions import file_context
        a, b = "新标本" + key(), "新方法" + key()
        self.commit(csv=text([self.his, self.event, dict(self.lab, specimen=a, method=b)]))
        with self.svc.db.session() as db:
            attrs, = lab_context(db, self.tid).values()
        self.assertNotIn(a, str(attrs))
        self.assertNotIn(b, str(attrs))
        self.assertEqual({k:v for k,v in attrs.items() if k != "labSource"},
                         file_context(self.tid, dict(specimen_type=a, method=b)))

    def test_contract_replay_and_receipt(self):
        self.assertEqual(self.call("/feeds")["course"], TIMED+["event_kind","event_code","event_time","event_value"])
        rows = [self.his, self.event, self.lab, self.care(4, "treatment", "RXA", self.start_at, "GIVEN"),
                self.care(5, "diagnosis", "SYN", self.end_at, "ICD10"),
                self.care(6, "followup", "FU30", self.end_at+timedelta(seconds=1), "0"),
                self.care(7, "service", "OTHER", self.end_at, "START")]
        receipt = self.commit(csv=text(rows))
        self.assertEqual(self.counts(), (1, 1, 5, 7, 1))
        with self.svc.db.session() as db:
            events = list(db.execute("SELECT seq,payload FROM feed_events ORDER BY seq"))
            digest = hashlib.sha256("".join(f"{n}:{raw}\n" for n,raw in events).encode()).hexdigest()
            self.assertEqual(receipt["clockHash"], digest)
            self.assertEqual(db.execute("""SELECT count(*) FROM raw_care_events c
                JOIN raw_visits v ON v.tenant_id=c.tenant_id AND v.syxh=c.syxh AND v.id_card=c.pat_id_card
                JOIN feed_events e ON c.tenant_id=e.tenant_id AND c.id=e.record_key AND c.batch_id=e.run_id""").fetchone()[0], 5)
            self.assertEqual(db.execute("SELECT value FROM raw_care_events WHERE kind='followup'").fetchone()[0], "0")
        replay = self.commit(csv=text(rows))
        self.assertEqual((replay["status"], replay["skipped"]), ("UNCHANGED", 7))
        stats = self.post("reconcile", manifest=manifest(rows), domain="EVENT", kind="matched")
        self.assertEqual((stats["status"], stats["total"]), ("MATCHED", 5))
        saved = json.dumps([stats, receipt, [raw for _, raw in events]])
        self.assertFalse(any(r[k] in saved for r in rows for k in ("record_key", "visit_key", "patient_key")))

    def test_invalid_and_mixed_columns_rollback(self):
        for field in ("visit_key", "record_key", "patient_key", "event_date", "event_time", "event_kind", "event_value",
                      "event_code", "updated_at"):
            with self.subTest(missing=field):
                self.blocked(csv=text([self.his, dict(self.event, **{field: ""})]))
        for field in (k for k in TIMED[7:] if k != "updated_at"):
            with self.subTest(mixed=field):
                self.blocked(csv=text([self.his, dict(self.event, **{field: "X"})]))
        for field in COURSE[-4:]:
            self.blocked(csv=text([dict(self.his, **{field: "X"})]))
            self.blocked(csv=text([self.his, self.event, dict(self.lab, **{field: "X"})]))
        for wrong in (dict(visit_key=key()), dict(patient_key=key()), dict(event_kind="bad"),
                      dict(event_code="OTHER"), dict(event_value="STOP"), dict(event_code="bad code"),
                      dict(event_time=str(self.start_at)[:-3]), dict(event_time=str(self.start_at-timedelta(seconds=1))),
                      dict(event_date=str(self.end_at.date())), dict(updated_at=str(self.start_at))):
            self.blocked(csv=text([self.his, dict(self.event, **wrong)]))
        for bad in [self.care(3, "diagnosis", "SYN", self.end_at-timedelta(seconds=1), "ICD10"),
                    self.care(3, "treatment", "RXA", self.end_at+timedelta(seconds=1), "GIVEN"),
                    self.care(3, "followup", "FU30", self.end_at, "1"),
                    self.care(3, "followup", "FU30", self.end_at+timedelta(seconds=1), "2"),
                    self.care(3, "service", "CARD", self.start_at, "START")]:
            self.blocked(csv=text([self.his, self.event, bad]))
        self.blocked(csv=text([self.his, self.event], TIMED))
        self.blocked(csv=text([self.his, revision(self.event, 3)]))
        self.assertEqual(self.counts(), (0, 0, 0, 0, 0))

    def test_final_clocks_and_preview(self):
        dx = self.care(3, "diagnosis", "SYN", self.end_at, "ICD10")
        self.commit(csv=text([self.his, self.event, dx]))
        at = self.end_at+timedelta(seconds=1)
        discharge = revision(self.his, 4, discharged_at=str(at))
        self.blocked(csv=text([discharge]))
        self.blocked(csv=text([revision(self.his, 4, admitted_at=str(self.start_at+timedelta(seconds=1)))]))
        fixed = revision(dx, 5, event_time=str(at))
        pre = self.post("preview", csv=text([discharge, fixed]))
        self.post("run", status=409, csv=text([discharge, dict(fixed, event_code="SYN2")]), token=pre["token"])
        self.assertEqual(self.counts(), (1,0,2,3,1))
        with patch("app.care_feed.validate_events", wraps=validate_events) as verify:
            applied = self.commit(csv=text([discharge, fixed]))
            self.assertEqual(verify.call_count, 2)  # 每次预检、执行各核对该住院一次。
        self.assertEqual(applied["updated"], 2)
        with self.svc.db.session() as db:
            row = db.execute("SELECT event_time,batch_id FROM raw_care_events WHERE kind='diagnosis'").fetchone()
            self.assertEqual(tuple(row), (str(at), applied["batchId"]))
        self.blocked(csv=text([dict(revision(fixed, 6), updated_at=dx["updated_at"])]))
        self.blocked(csv=text([revision(fixed, 6, patient_key=key())]))
        self.blocked(csv=text([revision(discharge, 6)], TIMED))
        self.assertEqual(self.counts(), (1,0,2,5,2))

    def test_withdrawal_and_manifest(self):
        self.commit(csv=text([self.his, self.event]))
        remove_visit = revision(self.his, 3, operation="DELETE")
        self.blocked(csv=text([remove_visit]))
        remove = revision(dict(domain="EVENT", operation="DELETE", record_key=self.event["record_key"]), 3)
        self.blocked(csv=text([dict(remove, patient_key=key())]))
        done = self.commit(csv=text([remove]))
        self.assertEqual(done["deleted"], 1)
        self.assertEqual(self.counts(), (1,0,0,3,2))
        audit = manifest([self.his,self.event,remove])
        stats = self.post("reconcile", manifest=audit, domain="EVENT", kind="withdrawn")
        self.assertEqual((stats["status"], stats["counts"]["EVENT"]["withdrawn"]), ("MATCHED",1))
        self.post("preview", status=409, mode="repair", repairSeq="2", manifest=audit, csv=text([self.event]))
        self.blocked(csv=text([revision(self.event, 4)]))
        self.commit(csv=text([revision(remove_visit, 4)]))
        self.assertEqual(self.counts(), (0,0,0,4,3))

    def test_delete_must_not_downgrade_or_misstate_the_event(self):
        self.commit(csv=text([self.his, self.event, self.lab]))
        remove = revision(self.event, 4, operation="DELETE")
        self.blocked(csv=text([dict(remove, event_value="UNRELATED")]))
        self.blocked(csv=text([revision(self.lab, 4, operation="DELETE")], TIMED))
        self.commit(csv=text([remove, revision(self.lab, 5, operation="DELETE"),
                              revision(self.his, 6, operation="DELETE")]))
        self.assertEqual(self.counts(), (0,0,0,6,2))

    def test_correction_uses_only_final_affected_visit(self):
        other = key()
        his = revision(self.his, 3, record_key=other, visit_key=other)
        ev = revision(self.event, 4, visit_key=other, record_key=key())
        self.commit(csv=text([self.his, self.event, his, ev]))
        self.blocked(csv=text([revision(self.event, 5, visit_key=other)]))
        new = revision(self.event, 5, event_time=str(self.start_at + timedelta(seconds=1)))
        with patch("app.care_feed.validate_events", wraps=validate_events) as verify:
            self.commit(csv=text([new, revision(self.his, 6, admitted_at=new["event_time"])]))
            self.assertEqual(verify.call_count, 2)
            self.assertTrue(all(len(r)==len(v)==1 for ((r, v), _) in verify.call_args_list))
        self.assertEqual(self.counts(), (2,0,2,6,2))

    def test_repair_and_old_source_rejected(self):
        self.commit(csv=text([self.his, self.event]))
        updated = revision(self.event, 3, event_time=str(self.start_at+timedelta(seconds=1)), event_code="OTHER")
        batch = self.commit(csv=text([updated]))["batchId"]
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("DELETE FROM raw_care_events WHERE tenant_id=?", (self.tid,)).rowcount, 1)
        audit = manifest([self.his, updated])
        stats = self.post("reconcile", manifest=audit)
        self.assertEqual((stats["issues"], stats["rows"][0]["action"]), (1,"RESTORE"))
        body = dict(mode="repair", repairSeq="3", manifest=audit)
        self.post("preview", status=409, mode="repair", repairSeq="2", manifest=audit, csv=text([self.event]))
        self.blocked(**body, csv=text([dict(updated, event_code="CARD")]))
        restored = self.commit(**body, csv=text([updated]))
        self.assertEqual((restored["batchId"], restored["end"]), (batch,3))
        self.blocked(**body, csv=text([updated]))
        self.assertEqual(self.post("reconcile", manifest=audit)["status"], "MATCHED")
        self.assertEqual(self.counts(), (1,0,1,3,2))

    def test_previous_versions_continue_in_sqlite(self):
        for version in range(1,5):
            with self.subTest(version=version):
                source, path = "V"+str(version), self.folder / (key()+".sqlite")
                legacy = {k: self.his.get(k,"") for k in CONTRACTS[version]}
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE source(change_no INTEGER PRIMARY KEY,"+",".join(COURSE[1:])+")")
                    db.execute("CREATE VIEW hospital_changes AS SELECT * FROM source")
                    db.execute("CREATE VIEW hospital_manifest AS SELECT domain,record_key,operation,max(change_no) change_no FROM source GROUP BY domain,record_key")
                    db.execute("INSERT INTO source VALUES ("+",".join("?" for _ in COURSE)+")", tuple(legacy.get(k,"") for k in COURSE))
                self.configure(path, source, version)
                self.commit(source=source)
                self.configure(path, source, 5)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE source SET event_code='bad' WHERE change_no=1")
                self.blocked(source=source)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE source SET event_code='' WHERE change_no=1")
                    db.executemany("INSERT INTO source VALUES ("+",".join("?" for _ in COURSE)+")",
                                   [tuple(r.get(k,"") for k in COURSE) for r in
                                    (revision(self.his, 2),revision(self.event, 3))])
                result = self.commit(source=source, mode="catchup")
                self.assertEqual((result["start"], result["end"], result["updated"], result["added"]), (1,3,1,1))
                self.assertEqual(self.post("reconcile", source=source)["status"], "MATCHED")
        self.assertEqual(self.counts(), (4,0,4,12,8))

    def test_event_requires_timed_visit(self):
        self.commit(csv=text([self.his], CONTRACTS[3]))
        self.blocked(csv=text([self.event]))
        self.commit(csv=text([revision(self.his, 2, discharged_at=""), revision(self.event, 3)]))
        self.blocked(csv=text([self.care(4, "followup", "FU30", self.end_at, "0")]))
        self.commit(csv=text([revision(self.his, 4), self.care(5, "diagnosis", "SYN", self.end_at, "ICD10")]))
        self.assertEqual(self.counts(), (1,0,2,5,3))
