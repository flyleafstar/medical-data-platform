"""临时工作区、真实 HTTP 路由和单独的只读 SQLite 来源。"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_incremental as inc
from test_incremental import VISIT, LAB
from test_project_spaces import ProjectCase, OTHER
from test_research_governance import A, ADMIN, EMPTY, OP, VIEW
from app.incremental import COLUMNS
from app.feed_coverage import HEADERS


def manifest(*rows):
    return {"source": "CSV", "manifest": "\n".join([",".join(HEADERS), *rows])}


def source(test, tid, *rows):
    root = Path(test.svc.db.uploads_root).parent / "feeds"
    folder = root / tid
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "hospital.sqlite"
    config = folder / "H.json"
    config.write_text(json.dumps(dict(engine="sqlite", database=str(path), manifest=True)))
    test.enterContext(patch.dict(os.environ, PILOT_FEED_DIR=str(root)))
    db = test.enterContext(closing(sqlite3.connect(path, isolation_level=None)))
    db.execute(f"CREATE TABLE hospital_changes(change_no INTEGER,{','.join(COLUMNS[1:])})")
    db.execute("CREATE TABLE hospital_manifest(domain,record_key,operation,change_no INTEGER)")
    db.executemany("INSERT INTO hospital_changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", [r.split(",") for r in rows])
    return db, config


class FeedCoverage(unittest.TestCase):
    setUp, api, feed = inc.IncrementTests.setUp, inc.IncrementTests.api, inc.IncrementTests.feed
    csv, apply, labs = inc.IncrementTests.csv, inc.IncrementTests.apply, inc.IncrementTests.labs

    def test_missing_manifest_is_unknown_and_equal_totals_do_not_prove_coverage(self):
        self.apply(self.csv(VISIT, LAB))
        status = self.feed("reconcile", {"source": "CSV"})
        self.assertEqual(status["status"], "UNVERIFIED")
        self.assertIsNone(status["counts"]["HIS"]["expected"])
        self.assertEqual(status["counts"]["LIS"]["received"], 1)
        report = manifest("HIS,V1,UPSERT,1", "LIS,secret-key,UPSERT,3")
        diff = self.feed("reconcile", report)
        lis = diff["counts"]["LIS"]
        self.assertEqual([lis[k] for k in ("expected","received","missing","extra","matched")], [1,1,1,1,0])
        self.assertEqual({r["action"] for r in diff["rows"]}, {"VERIFY", "PULL"})
        self.assertNotIn("secret-key", str(diff))
        with self.svc.db.session() as conn:
            log = conn.execute("SELECT diff_summary_json FROM audit_chain WHERE action_code='FEED_RECONCILE'").fetchall()
            self.assertEqual(len(log), 2)
            self.assertNotIn("secret-key", str([row[0] for row in log]))
        change = manifest("HIS,V1,UPSERT,1", "LIS,L1,UPSERT,3")
        self.assertEqual(self.feed("reconcile", change)["counts"]["LIS"]["changed"], 1)
        self.apply(self.csv(LAB.replace("2,LIS", "3,LIS").replace(",0,", ",8,")))
        self.assertEqual(self.feed("reconcile", change)["status"], "MATCHED")
        deleted = manifest("HIS,V1,UPSERT,1", "LIS,L1,DELETE,4")
        self.assertEqual(self.feed("reconcile", deleted)["counts"]["LIS"]["extra"], 1)
        self.apply(self.csv("4,LIS,DELETE,L1,,,,,,,,"))
        final = self.feed("reconcile", dict(deleted, kind="withdrawn"))
        self.assertEqual((final["status"], final["rows"][0]["kind"]), ("MATCHED","withdrawn"))
        self.assertEqual(self.feed("reconcile", change)["rows"][0]["action"], "VERIFY")
        self.feed("preview", {**change, **self.csv(LAB), "mode":"repair","repairSeq":"3"}, status=409)
        self.assertEqual(self.labs()["total"], 0)

    def test_manifest_contract_page_bounds_and_sequence_precision(self):
        for bad in ("LIS,x,UPSERT,1\nLIS,x,DELETE,2", "HIS,x,UPSERT,1\nLIS,x,UPSERT,1",
                    "LIS,NULL,UPSERT,1", "LIS,x,UPSERT,0001", "LIS,x,UPSERT,1000000000000000000",
                    "LIS,x,UNKNOWN,1", "LIS,x,UPSERT,1,more", "HIS," + "x"*161 + ",UPSERT,1"):
            self.feed("reconcile", manifest(bad), status=400)
        self.feed("reconcile", dict(manifest(),page=True), status=400)
        self.feed("reconcile", self.csv(VISIT), who=VIEW, status=403)
        self.feed("reconcile", manifest(), who=A, status=403)
        with patch("app.feed_coverage.MAX_KEYS", 1):
            self.feed("reconcile", manifest("HIS,x,UPSERT,1","LIS,x,UPSERT,2"), status=400)
        form = manifest(*(f"LIS,{n:05d},UPSERT,{n}" for n in range(1,27)), "HIS,00001,UPSERT,999999999999999999")
        one, two = [self.feed("reconcile", dict(form, page=i)) for i in (1,2)]
        self.assertEqual((one["total"],len(one["rows"]),len(two["rows"])), (27,25,2))
        self.assertEqual(len({r["ref"] for r in one["rows"]+two["rows"]}), 27)
        self.assertEqual(self.feed("reconcile", dict(form,domain="HIS"))["rows"][0]["sourceSeq"], "999999999999999999")

    def test_upstream_without_log_numbers_can_identify_but_never_fill_missing_keys(self):
        self.apply(self.csv(VISIT))
        self.assertEqual(self.feed("reconcile",manifest())["status"], "UNVERIFIED")
        form = manifest("HIS,V1,UPSERT,", "LIS,L1,UPSERT,")
        report = self.feed("reconcile",dict(form,kind="pending"))
        self.assertEqual((report["pending"],report["total"],report["status"]), (2,2,"DIFFERENCES"))
        self.assertEqual(report["counts"]["LIS"]["missing"], 1)
        self.assertEqual({r["action"] for r in report["rows"]},{"VERIFY"})
        self.feed("preview",{**form, **self.csv(VISIT), "mode":"repair", "repairSeq":"1"}, status=409)
        self.assertEqual(self.feed()["sources"][0]["watermark"], 1)

    def test_csv_restore_rechecks_original_row_without_moving_checkpoint_or_duplicating_batches(self):
        first = self.apply(self.csv(VISIT, LAB))
        self.apply(self.csv(LAB.replace("2,LIS", "3,LIS")))
        form = manifest("HIS,V1,UPSERT,1", "LIS,L1,UPSERT,3")
        with self.svc.db.session() as conn:
            conn.execute("DELETE FROM raw_labs WHERE tenant_id=?", (EMPTY,))
        row, = self.feed("reconcile", form)["rows"]
        self.assertEqual((row["action"],row["sourceSeq"]), ("RESTORE","3"))
        old = LAB.replace("2,LIS", "3,LIS")
        repair = {**form, **self.csv(old), "mode":"repair","repairSeq":"3"}
        for records in [(old.replace(",0,", ",9,"),), (old, old), (LAB,), (old, old.replace("3,LIS","4,LIS"))]:
            check = self.feed("preview", {**repair, **self.csv(*records)})
            self.assertEqual(check["status"], "BLOCKED")
        preview = self.feed("preview", repair)
        self.assertEqual(self.labs()["total"], 0)
        post = dict(repair, token=preview["token"])
        self.feed("run", post, who=ADMIN, status=409)
        self.feed("run", dict(post, manifest=form["manifest"]+"\nHIS,V5,UPSERT,5"), status=409)
        self.assertEqual(self.labs()["total"], 0)
        done = self.feed("run", post)
        self.assertEqual((done["batchId"],done["end"],done["repairSeq"]), (first["batchId"],3,"3"))
        self.assertEqual(self.feed("run", post)["status"], "BLOCKED")
        self.assertEqual(self.feed("reconcile", form)["status"], "MATCHED")
        self.assertEqual(self.labs()["total"], 1)
        with self.svc.db.session() as conn:
            for table,n in (("feed_events",3), ("import_batches",1)):
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id=?",(EMPTY,)).fetchone()[0], n)

    def test_readonly_gap_retry_pages_manual_deletion_and_stale_tokens(self):
        extra = LAB.replace("2,LIS", "3,LIS").replace(",L1,", ",L2,")
        db, config = source(self, EMPTY, VISIT, extra)
        db.executemany("INSERT INTO hospital_manifest VALUES(?,?,?,?)",
                       [("HIS","V1","UPSERT",1), ("LIS","L1","UPSERT",2), ("LIS","L2","UPSERT",3)])
        form = {"source":"H"}
        catch = dict(form, mode="catchup")
        self.feed("reconcile", dict(form, manifest="fake"), status=400)
        self.feed("preview", dict(self.csv(VISIT),mode="catchup"), status=409)
        self.assertIn("#2", self.feed("reconcile", form)["alert"])
        with patch("app.incremental.LIMIT",1):
            self.assertEqual(self.feed("preview",catch)["status"], "BLOCKED")
        self.assertEqual(self.feed()["sources"][1]["watermark"], 0)
        db.execute("INSERT INTO hospital_changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", LAB.split(","))
        token = self.feed("preview",catch)["token"]
        self.feed("run", dict(form,token=token), status=409)
        config.write_text(config.read_text()+"\n")
        self.feed("run", dict(catch,token=token), status=409)
        self.assertEqual(self.feed()["sources"][1]["watermark"], 0)
        with patch("app.incremental.LIMIT", 1):
            for seq in range(1,4):
                run = self.apply(catch)
                self.assertEqual((run["end"], run["more"]), (seq, seq<3))
        next_page = dict(catch,after=run["after"])
        self.assertEqual(self.feed("preview",next_page)["end"],3)
        self.feed("preview",next_page,who=ADMIN,status=409)
        config.write_text(config.read_text()+" ")
        self.feed("preview",next_page,status=409)
        self.assertNotIn("after", self.feed()["history"][0])
        self.assertTrue(self.feed()["sources"][1]["lastSuccess"])
        self.assertEqual(self.feed("reconcile", form)["status"], "MATCHED")
        db.execute("INSERT INTO hospital_changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)","4,LIS,DELETE,L1,,,,,,,,".split(","))
        pre = self.feed("preview", catch)
        self.assertTrue(pre["manual"])
        self.assertNotIn("token",pre)
        self.feed("run", catch, status=409)
        before = self.feed("preview", form)
        release = self.api(OP, "/release", tid=EMPTY)
        self.api(A, "/release/publish", {"version":release["version"],"comment":"核实"}, tid=EMPTY)
        self.assertFalse(self.feed()["canCatchup"])
        self.feed("preview", catch, status=409)
        self.feed("run", dict(form,token=before["token"]), status=409)
        self.assertEqual(self.labs()["total"], 2)
        self.assertEqual(self.apply(form)["deleted"], 1)

    def test_view_restore_requires_unchanged_source_row_and_checkpoint(self):
        db, config = source(self, EMPTY, VISIT, LAB)
        source_path = config.parent/"hospital.sqlite"
        form = {"source":"H"}
        db.execute("DROP TABLE hospital_manifest")
        result = self.feed("reconcile", form)
        self.assertEqual((result["status"],result["sourceEnd"]), ("UNVERIFIED","2"))
        self.assertNotIn(str(source_path),str(result))
        db.execute("CREATE TABLE hospital_manifest(domain,record_key,operation,change_no)")
        db.executemany("INSERT INTO hospital_manifest VALUES(?,?,?,?)",[("HIS","V1","UPSERT",1), ("LIS","L1","UPSERT",2)])
        self.apply(form)
        with self.svc.db.session() as conn:
            conn.execute("DELETE FROM raw_visits WHERE tenant_id=?", (EMPTY,))
        repair = dict(form,mode="repair",repairSeq="1")
        preview = self.feed("preview", repair)
        db.execute("UPDATE hospital_changes SET department='改变' WHERE change_no=1")
        self.assertEqual(self.feed("run",dict(repair,token=preview["token"]))["status"],"BLOCKED")
        db.execute("UPDATE hospital_changes SET department='科室一' WHERE change_no=1")
        before = source_path.read_bytes()
        self.assertEqual(self.apply(repair)["end"], 2)
        self.assertEqual(self.feed("reconcile",form)["status"],"MATCHED")
        self.assertEqual(source_path.read_bytes(), before)


class ProjectFeedCoverage(ProjectCase):
    def test_running_project_check_keeps_original_context_across_pages(self):
        self.start()
        self.grant()
        source(self, self.tid, VISIT, LAB)
        form = {"source":"H","mode":"catchup"}
        with patch("app.incremental.LIMIT", 1):
            for end in (1,2):
                pre = self.call("/feeds/preview",form)
                done = self.call("/feeds/run",dict(form,token=pre["token"]))
                self.assertEqual(done["end"],end)
                form["after"] = done["after"]
        self.member(OTHER,"GOVERN")
        self.call("/feeds/preview",form,status=409)

    def test_project_membership_revision_and_publication_protection(self):
        cohort = self.prepare()
        dataset = self.freeze(cohort)
        source(self, self.tid, VISIT)
        form = {"source":"H", "mode":"catchup"}
        self.call("/feeds/reconcile", {"source":"H"}, actor=A, status=403)
        self.call("/feeds/reconcile", {"source":"H"}, actor=VIEW, status=403)
        first = self.call("/feeds/preview", form)
        self.member(OTHER,"GOVERN")
        self.call("/feeds/run", dict(form,token=first["token"]), status=409)
        self.assertTrue(self.call("/feeds")["canCatchup"])
        second = self.call("/feeds/preview", form)
        self.publish(dataset)
        self.assertFalse(self.call("/feeds")["canCatchup"])
        self.call("/feeds/run", dict(form,token=second["token"]), status=409)
        self.assertEqual(self.call("/feeds")["sources"][1]["watermark"], 0)
        self.start(name="乙")
        self.grant()
        source(self, self.tid, VISIT)
        self.call("/feeds/run", dict(form,token=first["token"]), status=409)
        self.assertEqual(self.call("/feeds")["sources"][1]["watermark"], 0)
