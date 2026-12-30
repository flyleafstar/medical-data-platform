"""无出院依据、明确同日和次日出院应在接入与逐项质控中保持可区分。"""
from datetime import date, timedelta
import secrets
from unittest.mock import patch

from app.fusion_service import compute_tenant_multimodal_state
from app.quality_checks import classify
import test_intake_review as intake
from test_intake_review import LINK_FIELDS, PATH, request
from test_project_spaces import ProjectCase


class DischargeEvidence(ProjectCase):
    add = intake.Intake.add

    def setUp(self):
        with patch("app.server.ensure_default_workspaces_and_seed"):
            super().setUp()
        self.start("日期合成" + secrets.token_hex(5),
                   scope={"fields":dict(LINK_FIELDS, visits=["episodeId","personId","anchorEventDate"])})
        self.grant()
        self.day = date(2029,1,1) + timedelta(days=secrets.randbelow(720))
        self.next = self.day + timedelta(days=1)
        self.patient, self.visit = secrets.token_hex(8), secrets.token_hex(8)

    def files(self, end, *, keyed=True):
        his = f"syxh,id_card,visit_type,admit_date\n{self.visit},{self.patient},住院,{self.day} 09:00:00\n"
        if end is not None:
            his = his.replace("admit_date\n","admit_date,discharge_date\n").rstrip() + f",{end}\n"
        lis = ("syxh,pat_id_card,exam_date,local_code,val,unit\n"
               f"{self.visit if keyed else ''},{self.patient},{self.next} 10:00:00,K,4.2,mmol/L\n")
        return {"his.csv":his, "lis.csv":lis}

    def check_stay(self, end, stored, discharge_hits, lab_reason):
        batch = self.add(self.files(end))
        episode, = self.call("/fusion/execute", {})
        self.assertEqual(episode["lisMetricCount"], 1)
        rules = {r["code"]: r for r in self.call("/batches/evidence",dict(id=batch["batchId"]))["rules"]}
        self.assertEqual((rules["HIS-DISCHARGE"]["hits"],rules["LAB-STAY"]["hits"],
                          rules["LAB-STAY"]["insufficient"]),
                         (discharge_hits,int(lab_reason=="afterStay"),discharge_hits))
        self.assertEqual(rules["WS445-TIME-001"]["insufficient"], discharge_hits)
        self.assertEqual(set(rules["LAB-STAY"]["reasons"]), {lab_reason})
        self.assertEqual("OUTSIDE_STAY" in {r["code"] for r in batch["gate"]["issues"]}, lab_reason=="afterStay")
        with self.svc.db.session() as c:
            row, = c.execute("""SELECT v.discharge_date,t.discharged FROM raw_visits v
                LEFT JOIN visit_times t USING(tenant_id,syxh) WHERE v.tenant_id=?""",(self.tid,))
            self.assertEqual(tuple(row), (stored,end if stored else None))

    def test_blank_end(self):
        self.check_stay("   ", "", 1, "noWindow")

    def test_omitted_column(self):
        self.check_stay(None, "", 1, "noWindow")

    def test_explicit_same_day(self):
        self.check_stay(str(self.day), str(self.day), 0, "afterStay")

    def test_inclusive_next_day(self):
        self.check_stay(f"{self.next} 10:00:00", str(self.next), 0, "clear")

    def test_invalid_or_reversed_end_is_not_treated_as_absent(self):
        for end in (str(self.day-timedelta(days=1)), f"{self.day} 08:59:59",
                    "2031-02-29", f"{self.next} 25:00:00", "invalid"):
            with self.subTest(end=end):
                self.call(PATH,request(self.files(end)),status=400)
        with self.svc.db.session() as c:
            for table in ("raw_visits","raw_labs","visit_times","import_batches"):
                self.assertFalse(c.execute(f"SELECT 1 FROM {table} WHERE tenant_id=?",(self.tid,)).fetchone())

    def test_missing_end_cannot_make_a_later_stay_unique(self):
        data = self.files("", keyed=False)
        data["his.csv"] += f"{secrets.token_hex(8)},{self.patient},住院,{self.next} 08:00:00,{self.next} 12:00:00\n"
        batch = self.add(data)
        self.assertEqual([ep["lisMetricCount"] for ep in self.call("/fusion/execute", {})],[0,0])
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual((group["kind"],group["batchId"]), ("PRECISION",batch["batchId"]))
        page = self.call("/intake/inspect",group)
        self.assertFalse(page["canLink"])
        self.call("/intake/propose",dict(group,action="LINK",reason="仅有时间信息",proof=page["proof"]),status=400)

    def test_workspace_upload_has_no_invented_end_or_temporal_lab(self):
        tid = self.svc.create_workspace({"name":"合成普通库" + secrets.token_hex(5)})["tenantId"]
        self.api(self.owner,"/ingestion/upload",request(self.files(None,keyed=False)),tid=tid)
        episode, = self.api(self.owner,"/fusion/execute",{},tid=tid)
        self.assertEqual(episode["lisMetricCount"],0)
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT discharge_date FROM raw_visits WHERE tenant_id=?",(tid,)).fetchone()[0],"")

    def test_no_temporal_shortcut_when_an_inpatient_end_is_unknown(self):
        for other in (False, True):
            with self.subTest(later_stay=other):
                tid = self.svc.create_workspace({"name":"临时日期核对" + secrets.token_hex(5)})["tenantId"]
                data = self.files("", keyed=False)
                if other:
                    data["his.csv"] += f"{secrets.token_hex(8)},{self.patient},住院,{self.next} 08:00:00,{self.next} 12:00:00\n"
                else:
                    data["lis.csv"] = data["lis.csv"].replace(str(self.next),str(self.day))
                self.api(self.owner,"/ingestion/upload",request(data),tid=tid)
                episodes = self.api(self.owner,"/fusion/execute",{},tid=tid)
                self.assertEqual([ep["lisMetricCount"] for ep in episodes], [0] * (1 + other))

    def test_ordinary_import_keeps_reversal_for_qc_but_rejects_invalid_date(self):
        tid = self.svc.create_workspace({"name":"日期异常" + secrets.token_hex(5)})["tenantId"]
        self.api(self.owner,"/ingestion/upload",request(self.files("2031-02-29")),tid=tid,status=400)
        end = str(self.day-timedelta(days=1))
        batch = self.api(self.owner,"/ingestion/upload",request(self.files(end)),tid=tid)
        self.api(self.owner,"/fusion/execute",{},tid=tid)
        report = self.api(self.owner,"/batches/evidence",dict(id=batch["batchId"]),tid=tid)
        rules = {r["code"]:r for r in report["rules"]}
        self.assertEqual(rules["WS445-TIME-001"]["hits"],1)
        # 普通库的批次只展示内置规则，项目扩展规则直接核对同一份融合证据。
        with self.svc.db.session() as c:
            state = compute_tenant_multimodal_state(c,tid)
        ep, = state["episodes"]
        context = state["qcContext"][ep["episodeId"]]
        self.assertEqual(classify("HIS-DISCHARGE",ep,context),("missed","clear"))
        self.assertEqual(classify("LAB-STAY",ep["lisDetails"][0],context),("insufficient","noWindow"))
