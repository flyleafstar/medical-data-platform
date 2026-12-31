"""Project evidence, independent review, and order-independent collection."""
import json
from test_project_spaces import ProjectCase, A, OTHER, VIEW, ref
import test_intake_review as intake

HIS = "syxh,id_card,dept_name,visit_type,admit_date,discharge_date\n"
FIRST = "V101,P001,心血管内科,住院,2026-01-01,2026-01-15\n"
SECOND = "V102,P001,心血管内科,住院,2026-01-18,2026-01-20\n"
CT = "syxh,pat_id_card,study_date,study_uid,series_uid,modality,slice_count\n,P001,2026-01-12,1.22,1.22.1,CT,120\n"
PATH = "/fusion/associations"
SCOPE = {"fields":{"images":["personId","episodeId","studyDateShifted","modalityCode","alignmentSource"],
                   "visits":["personId","episodeId","anchorEventDate"], "notes":["personId","episodeId","noteDomain"]}}


class Associations(ProjectCase):
    add = intake.Intake.add

    def setUp(self):
        super().setUp()
        self.start(scope=SCOPE)
        self.grant()

    def test_long_stay_cannot_silently_move_to_next_admission(self):
        self.add({"his.csv":HIS+FIRST+SECOND,"pacs.csv":CT})
        episodes = self.call("/bootstrap")["episodes"]
        images = [e for e in episodes if e["pacsSeriesList"]]
        self.assertEqual([e["alignmentMethod"] for e in images],["STANDALONE"])
        self.assertEqual(len(episodes),3)

    def test_generic_pacs_and_notes_keep_their_own_patient_namespace(self):
        self.add({"admissions.csv":intake.ADMIT+intake.STAY})
        records = {"pacs.csv":CT.replace("P001,2026-01-12","MIMIC_P_101,2160-03-04"),
                   "note.csv":"syxh,pat_id_card,doc_date,raw_text\n,MIMIC_P_101,2160-03-04,独立记录\n"}
        for name,row in records.items():
            explicit = row.replace("\n,","\nMIMIC_H_201,")
            self.call(intake.PATH,intake.request({name:explicit}),status=400)
        lower = {"note.csv": records["note.csv"].replace("MIMIC_P_101", "mimic_p_101")}
        self.call(intake.PATH, intake.request({**records, **lower}), status=409)
        self.assertEqual(len(self.call("/bootstrap")["episodes"]), 1)
        self.add(records)
        self.call(intake.PATH, intake.request(lower), status=409)
        self.bind()
        episodes = self.call("/fusion/execute",{})
        self.assertEqual(len({r["personId"] for r in episodes}),2)
        self.assertEqual(len(episodes),3)
        assets = self.list()
        self.assertEqual([r["candidates"] for r in assets],[[],[]])
        # 列表对跨来源重号隐藏患者标识。按事件核对普通文书和影像同人，且与 MIMIC 就诊分开。
        self.assertFalse(any(a["personId"] for a in assets))
        visit, = [e for e in episodes if "HIS" in e["modalitiesBitmap"]]
        owners = {e["episodeId"]: e["personId"] for e in episodes}
        first, second = [owners[a["asset"]] for a in assets]
        self.assertTrue(first)
        self.assertEqual(first, second)
        self.assertNotEqual(first, visit["personId"])

    def bind(self,only=None):
        b = self.board()
        ingests = [ref(r) for r in b["assets"] if r["step"]=="ingest" and (not only or r["id"] in only)]
        self.act("bind",sources=ingests,version=b["version"])
        self.batch = self.board()["projects"][0]["governanceId"]

    def list(self, actor=None, **kwargs):
        return self.call(PATH,dict(batchId=self.batch,**kwargs),actor)["rows"]

    def act_on(self,row,action,actor=None,status=200,**data):
        return self.call(PATH,dict(action=action,batchId=self.batch,asset=row["asset"],proof=row["proof"],**data),actor,status)

    def propose(self,row,target):
        return self.act_on(row,"propose",target=target,basis="来源检查申请与就诊一致" if target else "仅能确认患者")

    def test_review_link_revert_and_protect_scope(self):
        self.add({"his.csv":HIS+FIRST+SECOND,"pacs.csv":CT})
        self.bind()
        current, = self.list()
        self.assertNotIn("P001",json.dumps(current))
        self.assertEqual([v["label"] for v in current["candidates"]],["就诊期间","入院前 6 天"])
        first,second = [v["episodeId"] for v in current["candidates"]]
        self.call(PATH,dict(batchId=self.batch),VIEW,403)
        self.call(PATH,dict(batchId="other"),status=409)
        self.act_on(current,"propose",target="other",basis="来源检查申请与就诊一致",status=409)
        self.call("/fusion/links",dict(modality="PACS",episodeId=second,recordId="foo"),status=409)
        self.propose(current,first)
        self.assertIn("待复核",str(self.board()["projects"][0]["errors"]))
        self.act_on(self.list()[0],"approve",status=403)
        self.assertTrue(self.list(A)[0]["canReview"])
        self.act_on(self.list(A)[0],"approve",A)
        confirmed, = self.list()
        self.assertEqual(confirmed["status"],"LINKED")
        ep = self.call("/bootstrap")["episodes"]
        self.assertEqual([r["episodeId"] for r in ep if r["pacsSeriesList"]],[first])
        self.assertEqual(len(ep),2)
        self.propose(confirmed,"")
        self.act_on(self.list(A)[0],"approve",A)
        self.assertEqual(len(self.call("/bootstrap")["episodes"]),3)
        kept, = self.list()
        self.assertEqual((kept["status"],len(kept["history"])),("KEPT",2))
        journey = self.call("/records/journey",dict(episodeId=first,version=self.board()["version"]))
        self.assertEqual(len(journey["timeline"]),2)
        self.assertEqual([r["asset"] for r in journey["assets"]],[current["asset"]])

    def test_missing_patient_and_unsigned_document_never_form_a_joint_case(self):
        other = CT.splitlines(True)[1].replace("1.22","1.23")
        self.add({"his.csv":HIS+FIRST,"pacs.csv":(CT+other).replace("P001","NULL"),"unpaired.txt":"无归属文书"})
        self.bind()
        items = self.list()
        self.assertCountEqual([r["domain"] for r in items],["PACS","PACS","EMR"])
        self.assertTrue(all(not r["personId"] and not r["candidates"] for r in items))
        self.assertEqual(len({r["personId"] for r in self.call("/bootstrap")["episodes"]}),4)
        self.act_on(items[0],"propose",target="",basis="仅能确认患者",status=400)

    def test_legacy_unpaired_record_is_readable_without_rewriting_source(self):
        self.add({"his.csv":HIS+FIRST,"pacs.csv":CT})
        with self.svc.db.session() as c:
            c.execute("UPDATE raw_pacs_series SET syxh='' WHERE tenant_id=?",(self.tid,))
            c.execute("DELETE FROM raw_visits WHERE tenant_id=? AND channel='ASSET'",(self.tid,))
        self.bind()
        row, = self.list()
        self.assertEqual(row["candidates"][0]["label"],"就诊期间")
        self.propose(row,row["candidates"][0]["episodeId"])
        self.act_on(self.list(A)[0],"approve",A)
        ep, = self.call("/bootstrap")["episodes"]
        self.assertEqual(len(ep["pacsSeriesList"]),1)
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT syxh FROM raw_pacs_series WHERE tenant_id=?",(self.tid,)).fetchone()[0],"")

    def test_same_study_cannot_be_split_between_visits(self):
        series = CT+"V102,P001,2026-01-12,1.22,1.22.2,CT,120\n"
        self.add({"his.csv":HIS+FIRST+SECOND,"pacs.csv":series})
        self.bind()
        row, = self.list()
        linked, = [e for e in self.call("/bootstrap")["episodes"] if e["alignmentMethod"]=="EXACT_APPLY_NO"]
        self.assertEqual([v["episodeId"] for v in row["candidates"]],[linked["episodeId"]])
        other = CT.replace("1.22.1","1.22.3").replace("2026-01-12","2026-01-13")
        self.call(intake.PATH,intake.request({"part.csv":other}),status=400)

    def test_pending_locks_scope_and_removal_invalidates_proposal(self):
        batch = self.add({"his.csv":HIS+FIRST})["batchId"]
        self.add({"pacs.csv":CT})
        self.bind()
        self.member(OTHER,"GOVERN")
        row, = self.list(OTHER)
        self.act_on(row,"propose",OTHER,target=row["candidates"][0]["episodeId"],basis="来源检查申请与就诊一致")
        board = self.board()
        self.act("bind",sources=[ref(r) for r in board["assets"] if r["id"]==batch],
                 version=board["version"],replace=True,comment="缩小批次",status=409)
        self.member(OTHER,"REMOVE")
        current, = self.list(A)
        self.assertTrue(current["stale"])
        self.act_on(current,"approve",A,status=409)
        self.act_on(current,"return",A)

    def test_reversed_import_and_late_evidence(self):
        self.add({"pacs.csv":CT})
        self.add({"his.csv":HIS+FIRST})
        self.bind()
        row, = self.list()
        self.assertEqual(row["candidates"][0]["label"],"就诊期间")
        self.propose(row,row["candidates"][0]["episodeId"])
        self.act_on(self.list(A)[0],"approve",A)
        self.add({"his2.csv":HIS+SECOND})
        row, = self.list()
        self.assertEqual(row["status"],"RECHECK")
        self.assertTrue(row["outside"])
        self.assertEqual(len(row["candidates"]),1)
        self.assertEqual([r["alignmentMethod"] for r in self.call("/bootstrap")["episodes"] if r["pacsSeriesList"]],["STANDALONE"])

    def test_pending_replay_and_independent_return(self):
        self.add({"his.csv":HIS+FIRST})
        self.add({"pacs.csv":CT})
        self.bind()
        item, = self.list()
        self.propose(item,item["candidates"][0]["episodeId"])
        prior, = self.list(A)
        self.add({"his2.csv":HIS+SECOND})
        self.act_on(prior,"approve",A,status=409)
        current, = self.list(A)
        self.assertTrue(current["stale"])
        self.act_on(current,"approve",A,status=409)
        self.act_on(current,"return",A)
        self.assertEqual(self.list()[0]["history"][0]["status"],"RETURNED")

    def test_day_limits_explicit_key_and_separate_studies(self):
        def image(day,index,key=""):
            return f"{key},P001,{day},1.2.{index},1.3.{index},CT,1\n"
        rows = "".join(image(day,i) for i,day in enumerate(("2025-12-24","2025-12-25","2026-01-01","2026-01-15",
                              "2026-01-22","2026-01-23","2026-01-23")))
        self.add({"pacs.csv":CT.splitlines()[0]+"\n"+rows+image("2026-03-01",7,"V101"),"his.csv":HIS+FIRST})
        self.bind()
        result = self.list()
        self.assertEqual(len(result),7)
        self.assertCountEqual([v["label"] for r in result for v in r["candidates"]],
                              ["入院前 7 天","就诊期间","就诊期间","出院后 7 天"])
        linked, = [r for r in self.call("/bootstrap")["episodes"] if r["alignmentMethod"]=="EXACT_APPLY_NO"]
        self.assertEqual(len(linked["pacsSeriesList"]),1)
