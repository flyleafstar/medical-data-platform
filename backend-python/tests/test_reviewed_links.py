"""Use disposable project APIs and real double approvals. No live records or external services."""
import json
from unittest.mock import patch

import test_intake_review as intake
import test_unlinked_labs as unlinked
from test_intake_review import ADMIT, STAY, LABS, HIT
from test_project_spaces import A, B, VIEW, PICK, ProjectCase, ref

SECOND = STAY.replace("101,201", "102,202")
OVERLAP = STAY.replace("201,", "203,")
SELECTION = {**PICK, "fields":["localCode", "valueAsNumber", "unitStd"]}


class ReviewedLinks(ProjectCase):
    add = intake.Intake.add
    propose = intake.Intake.propose
    decision = intake.Intake.decision
    unlinked = unlinked.UnlinkedLabs.read

    def setUp(self):
        super().setUp()
        self.start(scope={"fields":intake.LINK_FIELDS})
        self.grant()

    def link(self, visits=STAY, labs=HIT):
        batch = self.add({"admissions.csv":ADMIT+visits, "labevents.csv":LABS+labs})
        self.batch = batch["batchId"]
        key = self.propose(dict(batchId=self.batch,kind="UNIQUE"))
        self.decision(key)
        return key

    def version(self, code="400"):
        cohort = self.act("cohort", name="检验"+code, criteria=dict(domain="labs", code=code))["id"]
        key = self.freeze(cohort, "v"+code, SELECTION)
        self.publish(key, who=B)
        return key

    def archive(self, batch, action="archive"):
        item = next(x for x in self.board()["assets"] if x["id"]==batch)
        self.call("/batches/change", dict(ref(item),action=action))

    def stored(self, key):
        with self.svc.db.session() as c:
            def row(table, columns):
                return tuple(c.execute(f"SELECT {columns} FROM {table} WHERE tenant_id=? AND dataset_id=?",
                                      (self.tid,key)).fetchone())
            return (row("dataset_snapshots", "meta,manifest,content"),
                    row("dataset_releases", "reviewer,comment,manifest_hash"),
                    row("controlled_exports", "first_reviewer,second_reviewer,review_comments,file_hash,download_count"))

    def test_only_changed_record_reopens_and_affected_grants_stop(self):
        other = HIT.replace("1,101,,400", "2,102,,401")
        same_stay = HIT.replace("1,101,,400", "3,101,201,402")
        old = self.link(STAY+SECOND, HIT+other+same_stay)
        self.govern()
        bad, good, explicit = map(self.version, ("400","401","402"))
        denied, permitted = self.approve(bad), self.approve(good)
        before = self.stored(bad)
        self.add({"admissions.csv":ADMIT+OVERLAP.replace("203,","204,").replace("2160-","2161-")})
        self.assertTrue(self.board()["projects"][0]["ready"])
        self.assertNotIn("impact", self.call("/intake/issues"))
        self.add({"admissions.csv":ADMIT+OVERLAP})
        queue = self.call("/intake/issues")
        group, = queue["groups"]
        self.assertEqual((group["kind"],group["count"]), ("MULTIPLE",1))
        self.assertEqual(queue["history"][0]["status"], "RECHECK")
        self.assertEqual(queue["impact"]["count"],1)
        self.assertEqual([d["datasetId"] for d in queue["impact"]["versions"]],[bad])
        project = self.board()["projects"][0]
        self.assertEqual(queue["impact"]["tasks"][0]["id"], project["tasks"][0]["id"])
        self.assertEqual(project["tasks"][0]["state"], "RETURNED")
        self.assertFalse(project["ready"])
        self.act("preview-cohort",status=409,criteria={"domain":"labs"})
        self.assertTrue(self.call("/intake/inspect",dict(decisionId=old))["stale"])
        current = self.call("/intake/inspect",group)
        self.assertFalse(current["canLink"])
        self.assertEqual(current["rows"][0]["previousDecision"],old)
        self.assertNotIn("MIMIC_",json.dumps(current))
        self.call("/intake/issues",actor=VIEW,status=403)
        self.call("/intake/propose",dict(group,proof=current["proof"],action="LINK",reason="禁止强行挂接"),status=400)
        self.assertCountEqual([v["datasetId"] for v in self.call("/datasets",actor=VIEW)], [good,explicit])
        self.call("/projects/content",dict(datasetId=bad),VIEW,404)
        self.call("/projects/content",dict(datasetId=bad),B,409)
        self.request(bad,status=409)
        self.call(denied,{},VIEW,409)
        self.assertEqual(self.stored(bad),before)
        self.assertEqual(json.loads(self.call(permitted,{},VIEW))["localCode"],"401")
        self.assertEqual(self.call("/projects/content",dict(datasetId=explicit),VIEW)["total"],1)
        self.assertEqual([r["code"] for r in self.unlinked()["rows"]],["400"])
        new = self.propose(group,"EXCLUDE")
        self.assertIn("impact",self.call("/intake/issues"))
        self.decision(new)
        self.assertNotIn("impact",self.call("/intake/issues"))
        self.assertEqual(self.unlinked()["total"],0)
        self.assertEqual(self.stored(bad),before)
        self.assertEqual([v["status"] for v in self.call("/datasets",actor=B) if v["datasetId"]==bad],["SUSPENDED"])
        self.publish(bad,3,who=B,status=409)
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM raw_labs WHERE tenant_id=?", (self.tid,)).fetchone()[0],3)
            self.assertEqual(c.execute("SELECT status FROM intake_decisions WHERE id=?", (old,)).fetchone()[0],"LINKED")
        self.assertEqual(self.board()["inventory"]["labs"],2)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_restored_basis_requires_another_review_and_cannot_reuse_quota(self):
        old = self.link()
        self.govern()
        key = self.version()
        url = self.approve(key)
        extra = self.add({"admissions.csv":ADMIT+OVERLAP})["batchId"]
        self.archive(extra)
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual(group["kind"],"UNIQUE")
        self.assertEqual(self.board()["inventory"]["labs"],0)
        proposal = self.propose(group)
        self.call("/intake/review",dict(decisionId=proposal,decision="APPROVE",comment="不得自审"),status=403)
        self.archive(extra,"restore")
        self.decision(proposal,409)
        self.decision(proposal,decision="RETURN")
        self.archive(extra)
        self.decision(self.propose(group))
        self.assertEqual(self.board()["inventory"]["labs"],1)
        self.assertEqual(self.unlinked()["total"],0)
        history = self.call("/intake/issues")["history"]
        self.assertEqual([h["status"] for h in history],["LINKED","RETURNED","LINKED"])
        self.assertEqual(history[-1]["superseded"],1)
        self.assertTrue(self.call("/intake/inspect",dict(decisionId=old))["stale"])
        self.assertFalse(self.board()["projects"][0]["ready"])
        self.assertEqual(self.call("/datasets",actor=VIEW),[])
        self.call(url,{},VIEW,409)
        task = self.board()["projects"][0]["tasks"][0]["id"]
        for action in ("start","govern","submit"):
            self.act("task",taskId=task,action=action)
        self.act("task",A,taskId=task,action="approve",comment="复核重新关联结果")
        self.assertTrue(self.board()["projects"][0]["ready"])
        self.publish(key,3,who=B)
        self.call(url,{},VIEW,409)
        self.assertEqual(self.call("/projects/content",dict(datasetId=key),VIEW)["total"],1)
        self.archive(extra,"restore")
        self.assertEqual(self.call("/datasets",actor=VIEW),[])
        self.assertEqual(self.call("/intake/issues")["groups"][0]["kind"],"MULTIPLE")

    def legacy(self):
        with self.svc.db.session() as c:
            c.execute("ALTER TABLE intake_link_proofs RENAME TO test_unused_proofs")
        self.svc.db._init_schema()

    def home(self, actor=None):
        with patch("app.governance.compute_tenant_multimodal_state",side_effect=AssertionError("full scan")):
            return next(w for w in self.call("/projects/home",actor=actor)["workspaces"] if w["tenantId"]==self.tid)

    def test_legacy_row_without_receipt_is_checked_before_any_write(self):
        self.link()
        self.govern()
        key = self.version()
        url = self.approve(key)
        self.legacy()
        self.assertTrue(self.home()["stayScreen"])
        self.assertEqual(self.home(VIEW)["publishedCount"],1)
        self.assertEqual(self.call("/projects/content",dict(datasetId=key),VIEW)["total"],1)
        with self.svc.db.session() as c:
            c.execute("UPDATE visit_times SET admitted='2160-03-04 05:00:00' WHERE tenant_id=?",(self.tid,))
        self.assertFalse(self.home()["stayScreen"])
        self.assertEqual(self.home()["jobState"],"RETURNED")
        self.assertEqual(self.home(VIEW)["publishedCount"],0)
        self.assertEqual(self.call("/datasets",actor=B)[0]["status"], "SUSPENDED")
        self.assertEqual(self.call("/datasets",actor=VIEW),[])
        self.assertFalse(self.call("/exports",actor=VIEW)[0]["canDownload"])
        self.call(url,{},VIEW,409)
        self.call("/projects/content",dict(datasetId=key),VIEW,404)
        self.assertFalse(self.board()["projects"][0]["ready"])
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual(group["kind"], "OUTSIDE")
        self.assertEqual(self.unlinked()["total"],1)
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT status FROM dataset_releases WHERE dataset_id=?",(key,)).fetchone()[0],"PUBLISHED")
        self.decision(self.propose(group,"EXCLUDE"))
        self.assertEqual(self.call("/datasets",actor=B)[0]["status"],"SUSPENDED")
        self.assertEqual(self.unlinked()["total"],0)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_patient_merge_and_archived_stay_are_rechecked_in_same_transaction(self):
        self.link(STAY+SECOND)
        self.govern()
        key = self.version()
        episodes = self.call("/fusion/execute",{})
        source, target = sorted(episodes,key=lambda e:-e["lisMetricCount"])
        proposal = dict(action="MERGE",source=source["personId"],target=target["personId"])
        preview = self.call("/identity/preview",proposal)
        change = self.call("/identity/submit",dict(proposal,token=preview["token"],reason="核对两次就诊归属"))
        self.call("/identity/review",dict(id=change["id"],decision="APPROVED",comment="合并归属测试",acknowledged=True),A)
        self.assertEqual(self.call("/intake/issues")["groups"][0]["kind"],"MULTIPLE")
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT status FROM dataset_releases WHERE dataset_id=?",(key,)).fetchone()[0],"SUSPENDED")
        self.archive(self.batch)
        self.assertEqual(self.call("/intake/issues")["groups"][0]["kind"],"MISSING")
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_research_table_membership_depends_on_link_even_if_projected_lab_is_other(self):
        self.link(labs=HIT+HIT.replace("1,101,,400","2,101,201,402"))
        self.govern()
        plan = dict(labs=[dict(key="x",code="402",unit="mmol/L",metrics=["first"])],
                    firstHours=24,beforeHours=1,afterHours=1,days=1)
        versions = []
        for code in ("400","402"):
            cohort = self.act("cohort",name=code,criteria=dict(domain="labs",code=code))["id"]
            version = self.freeze(cohort,code,dict(domain="analysis",plan=plan))
            self.publish(version,who=B)
            versions.append(version)
        self.add({"admissions.csv":ADMIT+OVERLAP})
        self.assertEqual([r["datasetId"] for r in self.call("/datasets",actor=VIEW)],versions[1:])
        self.call("/projects/content",dict(datasetId=versions[0]),VIEW,404)
        self.assertEqual(self.call("/projects/content",dict(datasetId=versions[1]),VIEW)["total"],1)

    def test_old_group_is_split_only_if_original_digest_verifies(self):
        self.link(STAY+SECOND,HIT+HIT.replace("1,101,,400","2,102,,401"))
        self.govern()
        bad, good = self.version(), self.version("401")
        self.legacy()
        self.add({"admissions.csv":ADMIT+OVERLAP})
        self.assertEqual(self.call("/intake/issues")["impact"]["count"],1)
        self.assertEqual(self.home(VIEW)["publishedCount"],1)
        self.call("/projects/content",dict(datasetId=bad),VIEW,404)
        self.assertEqual(self.call("/projects/content",dict(datasetId=good),VIEW)["total"],1)

    def test_new_unique_visit_requires_confirmation_after_original_is_withdrawn(self):
        original = self.add({"admissions.csv":ADMIT+STAY})["batchId"]
        self.batch = self.add({"labevents.csv":LABS+HIT})["batchId"]
        group = dict(batchId=self.batch,kind="UNIQUE")
        self.decision(self.propose(group))
        self.archive(original)
        self.assertEqual(self.call("/intake/issues")["groups"][0]["kind"],"MISSING")
        self.add({"admissions.csv":ADMIT+OVERLAP})
        candidate, = self.call("/intake/inspect",group)["rows"]
        self.assertNotEqual(candidate["episodeId"],candidate["previousEpisodeId"])
        self.assertEqual(self.board()["inventory"]["labs"],0)
        self.decision(self.propose(group))
        attached, = [e for e in self.call("/fusion/execute",{}) if e["lisMetricCount"]]
        self.assertEqual(attached["episodeId"],candidate["episodeId"])
        self.assertEqual(self.board()["inventory"]["labs"],1)
        self.assertEqual(self.unlinked()["total"],0)
        self.assertTrue(self.svc.verify_audit_chain(self.tid)["valid"])

    def test_same_reason_but_changed_candidates_invalidates_exclusion(self):
        self.link()
        self.add({"admissions.csv":ADMIT+OVERLAP})
        group, = self.call("/intake/issues")["groups"]
        detail, = self.call("/intake/inspect",group)["rows"]
        self.assertEqual(detail["candidateCount"],2)
        self.assertIn(detail["previousEpisodeId"],detail["candidates"])
        key = self.propose(group,"EXCLUDE")
        self.add({"admissions.csv":ADMIT+OVERLAP.replace("203,","204,")})
        self.decision(key,409)
        self.decision(key,decision="RETURN")
        self.assertEqual(self.call("/intake/inspect",group)["rows"][0]["candidateCount"],3)
