"""Isolated stage history. Direct ResearchDatabase initialization has no workspace seeding."""
import json
import secrets
import sqlite3
import tempfile
import unittest
import zlib
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import stage_versions as history
from app.db import ResearchDatabase
from app.governance import Actor, Controls, RequestError
from app.snapshots import digest, encoded


def key():
    return secrets.token_hex(14)


def when():
    stamp = datetime(2030, 1, 1) + timedelta(seconds=secrets.randbelow(315360000))
    return stamp.isoformat(" ")


def projection():
    return {"counts":{"visits":1},"rows":[{"episodeId":key(),"personId":key(),
            "sampled":when(),"value":secrets.randbelow(1000000)/100,"unit":"合成单位","flag":None}]}


class StageVersions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = ResearchDatabase(self.root/"new.sqlite3",self.root/"uploads")
        self.addCleanup(self.db.close_reader)
        self.owner = Actor(key(),"OPERATOR","负责人")
        self.scope = dict(fields=dict(visits=["episodeId","personId"],labs=["valueAsNumber","unitStd"]),
                          start="",end="",department="")
        with self.db.session() as c:
            for table in ("workspaces","project_spaces","raw_visits","raw_labs","stage_versions","dataset_snapshots"):
                self.assertEqual(c.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
        self.tid,self.project = self.create_project()
        self.batch,self.name = key(),"批次"+key()

    def create_project(self):
        tid,pid,created = key(),key(),when()
        with self.db.session() as c:
            c.execute("INSERT INTO workspaces(tenant_id,tenant_code,hospital_name,created_at) VALUES(?,?,?,?)",
                      (tid,key(),"合成项目",created))
            c.execute("""INSERT INTO research_projects(tenant_id,project_id,title,goal,owner_id,owner_name,
                due,mode,kinds_json,state,revision,created_at,updated_at) VALUES(?,?,?,?,?,?,'','quality',
                '[]','ACTIVE',1,?,?)""",(tid,pid,key(),"隔离测试",self.owner.id,self.owner.name,created,created))
            c.execute("INSERT INTO project_spaces(tenant_id,project_id,scope,status) VALUES(?,?,?,'APPROVED')",
                      (tid,pid,json.dumps(self.scope)))
            c.execute("INSERT INTO project_members VALUES(?,?,?,?,'OWNER')",
                      (tid,self.owner.id,self.owner.name,self.owner.role))
        return tid,pid

    @contextmanager
    def request(self, tid=None, actor=None):
        who = actor or self.owner
        with self.db.request_transaction(who) as c:
            yield Controls(self.db,c,tid or self.tid,who)

    def rejects(self, status, fn, *args):
        with self.assertRaises(RequestError) as error:
            fn(*args)
        self.assertEqual(error.exception.status,status)

    def test_correction_rebind_and_retry(self):
        original,changed = projection(),projection()
        with self.request() as ctl, patch.object(history,"now_str",return_value=when()) as clock:
            def save(name, data):
                return history.save(ctl,"govern",self.batch,name,data)
            first = save(self.name,original)
            self.assertEqual(save(self.name,dict(reversed(original.items()))),first)
            second = save(self.name,changed)
            different = key()
            history.save(ctl,"govern",different,key(),projection())
            new_title = "更名"+key()
            third = save(new_title,original)
            self.assertEqual(len({first,second,third}),3)
            self.assertEqual(history.batches(ctl,"govern")[0],dict(id=self.batch,name=new_title))
            self.assertEqual(len(history.batches(ctl,"govern")),2)
            self.assertEqual(history.versions(ctl,"govern",self.batch),[
                dict(id=vid,name=f"V{n} · 治理后 · {name}",created=clock.return_value)
                for n,vid,name in [(3,third,new_title),(2,second,self.name),(1,first,self.name)]])
            ctl.conn.execute("UPDATE research_projects SET governance_id=?,revision=revision+1 WHERE tenant_id=?",
                             (different,self.tid))
            changed["rows"].clear()
        with self.request() as ctl:
            self.assertEqual(history.load(ctl,"govern",self.batch,first),original)
            copy = history.load(ctl,"govern",self.batch,second)
            self.assertTrue(copy["rows"])
            copy["rows"].clear()
            self.assertTrue(history.load(ctl,"govern",self.batch,second)["rows"])
            self.assertEqual(history.load(ctl,"govern",self.batch,third),original)
            for table in ("dataset_snapshots","project_versions","research_datasets","dataset_releases"):
                self.assertEqual(ctl.conn.execute("SELECT count(*) FROM "+table).fetchone()[0],0)

    def test_no_inner_commit_or_partial_snapshot(self):
        with self.assertRaisesRegex(RuntimeError,"rollback"):
            with self.request() as ctl:
                history.save(ctl,"fusion",self.batch,self.name,projection())
                self.assertTrue(ctl.conn.in_transaction)
                raise RuntimeError("rollback")
        with self.request() as ctl:
            self.assertEqual(history.versions(ctl,"fusion",self.batch),[])
            self.assertEqual(history.batches(ctl,"fusion"),[])

    def test_cross_project_duplicate_ids_and_no_fallback(self):
        other,_ = self.create_project()
        payload = projection()
        with self.request() as ctl:
            ids = {stage:history.save(ctl,stage,self.batch,self.name,payload)
                   for stage in ("intake","govern","fusion")}
            self.assertEqual(len(set(ids.values())),3)
            self.rejects(404,history.load,ctl,"intake",self.batch,ids["fusion"])
            self.rejects(404,history.load,ctl,"fusion",key(),ids["fusion"])
            self.rejects(404,history.load,ctl,"fusion",self.batch,key())
            self.assertEqual(history.versions(ctl,"govern",key()),[])
            with patch.object(history,"_version_id",return_value=ids["fusion"]):
                self.rejects(409,history.save,ctl,"govern",self.batch,key(),projection())
            self.assertEqual(len(history.versions(ctl,"govern",self.batch)),1)
            self.assertEqual(history.load(ctl,"fusion",self.batch,ids["fusion"]),payload)
        with self.request(other) as ctl:
            self.assertEqual(history.batches(ctl,"fusion"),[])
            self.assertEqual(history.versions(ctl,"fusion",self.batch),[])
            own = history.save(ctl,"fusion",self.batch,self.name,payload)
            self.assertNotEqual(own,ids["fusion"])
            self.rejects(404,history.load,ctl,"fusion",self.batch,ids["fusion"])
        with self.request() as ctl:
            self.rejects(404,history.load,ctl,"fusion",self.batch,own)

    def test_member_state_and_scope(self):
        with self.request() as ctl:
            original = history.save(ctl,"intake",self.batch,self.name,projection())
            for duty in ("READ","RESEARCH","GOVERN","REVIEW"):
                actor = Actor(key(),{"READ":"VIEWER","REVIEW":"REVIEWER"}.get(duty,"OPERATOR"),key())
                ctl.conn.execute("INSERT INTO project_members VALUES(?,?,?,?,?)",
                                 (self.tid,actor.id,actor.name,actor.role,duty))
                member = Controls(self.db,ctl.conn,self.tid,actor)
                if duty in ("READ","RESEARCH"):
                    self.rejects(403,history.load,member,"intake",self.batch,original)
                    self.rejects(403,history.batches,member,"intake")
                    self.rejects(403,history.versions,member,"intake",self.batch)
                    self.rejects(403,history.save,member,"intake",self.batch,self.name,projection())
                else:
                    self.assertTrue(history.load(member,"intake",self.batch,original))
            ctl.conn.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                             (json.dumps(self.scope,sort_keys=True,indent=2),self.tid))
        with self.request() as ctl:
            self.assertTrue(history.load(ctl,"intake",self.batch,original))
            ctl.conn.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                             (json.dumps(dict(self.scope,department=key())),self.tid))
        with self.request() as ctl:
            self.rejects(403,history.load,ctl,"intake",self.batch,original)
            self.assertEqual(history.versions(ctl,"intake",self.batch),[])
            self.assertEqual(history.batches(ctl,"intake"),[])
            ctl.conn.execute("UPDATE research_projects SET state='PAUSED' WHERE tenant_id=?",(self.tid,))
        with self.request() as ctl:
            self.rejects(403,history.batches,ctl,"intake")
            self.rejects(403,history.load,ctl,"intake",self.batch,original)

    def test_stale_request_after_scope_or_project_change(self):
        with self.request() as ctl:
            version = history.save(ctl,"govern",self.batch,self.name,projection())
            ctl.conn.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",
                             (json.dumps(dict(self.scope,department=key())),self.tid))
            self.rejects(403,history.load,ctl,"govern",self.batch,version)
            self.rejects(403,history.save,ctl,"govern",self.batch,self.name,projection())
            ctl.conn.execute("UPDATE project_spaces SET scope=? WHERE tenant_id=?",(json.dumps(self.scope),self.tid))
            pid = key()
            ctl.conn.execute("""INSERT INTO research_projects(tenant_id,project_id,title,goal,owner_id,owner_name,
                due,mode,kinds_json,state,revision,created_at,updated_at)
                SELECT tenant_id,?,?,goal,owner_id,owner_name,due,mode,kinds_json,state,revision,created_at,updated_at
                FROM research_projects WHERE tenant_id=? AND project_id=?""",(pid,key(),self.tid,self.project))
            ctl.conn.execute("UPDATE project_spaces SET project_id=? WHERE tenant_id=?",(pid,self.tid))
            self.rejects(403,history.versions,ctl,"govern",self.batch)
        with self.request() as ctl:
            self.assertEqual(history.batches(ctl,"govern"),[])
            self.rejects(404,history.load,ctl,"govern",self.batch,version)

    def test_metadata_only_and_damaged_payload(self):
        with self.request() as ctl:
            a = history.save(ctl,"intake",self.batch,self.name,projection())
            b = history.save(ctl,"intake",self.batch,self.name,projection())
            def no_blob(action,table,column,*unused):
                if action==sqlite3.SQLITE_READ and table=="stage_versions" and column=="payload":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            ctl.conn.set_authorizer(no_blob)
            try:
                self.assertEqual(len(history.versions(ctl,"intake",self.batch)),2)
                self.assertEqual(history.batches(ctl,"intake"),[dict(id=self.batch,name=self.name)])
            finally:
                ctl.conn.set_authorizer(None)
            sql = "SELECT payload,payload_hash FROM stage_versions WHERE version_id=?"
            other,receipt = ctl.conn.execute(sql,(b,)).fetchone()
            self.assertIsInstance(other,bytes)
            self.assertEqual(digest(other),receipt)
            self.assertEqual(encoded(history.load(ctl,"intake",self.batch,b)),zlib.decompress(other))
            ctl.conn.execute("UPDATE stage_versions SET payload=?,payload_hash=? WHERE version_id=?",(other,receipt,a))
            self.rejects(409,history.load,ctl,"intake",self.batch,a)
            ctl.conn.execute("UPDATE stage_versions SET payload=? WHERE version_id=?",(secrets.token_bytes(24),b))
            self.rejects(409,history.load,ctl,"intake",self.batch,b)
            self.rejects(409,history.save,ctl,"intake",self.batch,self.name,json.loads(zlib.decompress(other)))

    def test_input_guards(self):
        with self.request() as ctl:
            for bad in ("",None," ",["bad"],"\n"):
                self.rejects(400,history.save,ctl,"fusion",bad,self.name,projection())
                self.rejects(400,history.load,ctl,"fusion",self.batch,bad)
                self.rejects(400,history.batches,ctl,bad)
            self.rejects(400,history.batches,ctl,"dataset")
            for value in ([],{"x":float("nan")},{"bad":object()}):
                self.rejects(400,history.save,ctl,"fusion",self.batch,self.name,value)
            self.assertEqual(history.batches(ctl,"fusion"),[])

    def test_legacy_schema_upgrade_twice_no_backfill(self):
        path = self.root/"fresh-legacy.sqlite3"
        sentinel = (key(),key(),*(secrets.token_bytes(32) for _ in range(3)))
        with closing(sqlite3.connect(path)) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM sqlite_master").fetchone()[0],0)
            c.execute("""CREATE TABLE dataset_snapshots(tenant_id TEXT NOT NULL,dataset_id TEXT NOT NULL,
                meta BLOB NOT NULL,manifest BLOB NOT NULL,content BLOB NOT NULL,PRIMARY KEY(tenant_id,dataset_id))""")
            c.execute("INSERT INTO dataset_snapshots VALUES(?,?,?,?,?)",sentinel)
            c.commit()
        for _ in range(2):
            db = ResearchDatabase(path,self.root/"legacy-uploads")
            with db.session() as c:
                self.assertEqual(tuple(c.execute("SELECT * FROM dataset_snapshots").fetchone()),sentinel)
                self.assertEqual(c.execute("SELECT count(*) FROM stage_versions").fetchone()[0],0)
                self.assertIn("idx_stage_versions_scope",{r[1] for r in c.execute("PRAGMA index_list(stage_versions)")})
                self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0],"ok")
