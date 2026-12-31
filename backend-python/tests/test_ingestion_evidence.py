"""新造普通来源记录，经环回接口验证空患者号的补号证据。"""
from datetime import datetime, timedelta
from secrets import randbelow, token_hex

import test_intake_review as intake
from test_s2_course import EmptyCourseCase


class IngestionEvidence(EmptyCourseCase):
    add = intake.Intake.add
    counts = intake.Intake.counts

    def setUp(self):
        super().setUp()
        self.start("来源校验" + token_hex(6), scope={"fields":intake.LINK_FIELDS})
        self.grant()
        self.v, self.p, self.org, self.sys = (token_hex(8) for _ in range(4))
        self.t = datetime(2035,1,1,9) + timedelta(days=randbelow(500),seconds=randbelow(7200))
        self.his = (f"syxh,id_card,visit_type,admit_date,discharge_date\n"
                    f"{self.v},{self.p},住院,{self.t},\n")
        self.lis = ("syxh,pat_id_card,exam_date,local_code,val,unit\n"
                    f"{self.v},,{self.t},K,0,mmol/L\n")

    def named(self, text, *, system_only=False):
        head, *rows = text.splitlines()
        columns, prefix = ("source_system",self.sys) if system_only else ("source_org,source_system",f"{self.org},{self.sys}")
        return f"{columns},{head}\n" + "".join(f"{prefix},{r}\n" for r in rows)

    def upload(self, files, status=200, **options):
        return self.call("/ingestion/upload",intake.request(files,**options),status=status)

    def test_selected_blank_and_skipped_patient_are_checked_on_each_row(self):
        head, row = self.lis.splitlines()
        text = f"{head},patient_id\n{row},\n{row.replace(',0,',',3.70,')},{token_hex(7)}\n"
        batch = self.upload({"his.csv":self.his, "lis.csv":text},customMapping={"patient_id":""})
        self.assertEqual(self.counts(),(1,1,1,1))
        self.assertEqual(batch["gate"]["issues"][0]["lines"],[3])
        detail = self.call("/intake/inspect",dict(batchId=batch["batchId"],kind="CONFLICT"))
        self.assertFalse(detail["canLink"] or detail["canPatientOnly"])
        self.assertEqual(set(detail["rows"][0]),{"ref","table","line"})
        with self.svc.db.session() as c:
            only, = c.execute("SELECT syxh,pat_id_card,val FROM raw_labs WHERE tenant_id=?",(self.tid,))
            self.assertEqual(tuple(only),(self.v,self.p,0))

    def test_chosen_blank_visit_does_not_become_a_time_candidate(self):
        his = self.his.rstrip()+str(self.t+timedelta(hours=3))+"\n"
        head, row = self.lis.replace(self.v+",,",","+self.p+",").splitlines()
        self.upload({"his.csv":his,"lis.csv":f"visit_id,{head}\n{token_hex(6)},{row}\n"},
                    customMapping={"syxh":"syxh","visit_id":""})
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual(group["kind"],"CONFLICT")

    def test_skipped_sources_and_patient_via_saved_template(self):
        self.add({"his.csv":self.named(self.his)})
        head,row = self.named(self.lis).splitlines()
        columns = head.split(",") + ["来源机构","来源系统","患者编号"]
        mapping = [dict(sourceColumn=c,targetField=c if c in head.split(",") else "") for c in columns]
        tpl = self.call("/ingestion/mapping-templates",dict(templateName="多列核对",sourceDomain="LIS",mappings=mapping))
        lis = ",".join(columns)+"\n" + f"{row},,,\n"
        for n in range(3):
            extras = ["","",""]
            extras[n] = token_hex(7)
            lis += row.replace(",K,",f",K{n},")+","+",".join(extras)+"\n"
        self.add({"lis.csv":lis},templateId=tpl["templateId"])
        self.assertEqual(self.counts(),(1,1,3,2))

    def test_weak_source_cannot_prove_patient_but_keeps_explicit_identity(self):
        self.add({"his.csv":self.named(self.his,system_only=True)})
        data = self.named(self.lis,system_only=True)
        explicit = data.splitlines()[1].replace(self.v+",,",self.v+","+self.p+",").replace(",K,",",K2,")
        self.add({"lis.csv":data + explicit + "\n"})
        self.assertEqual(self.counts(),(1,1,1,2))
        with self.svc.db.session() as c:
            self.assertEqual(c.execute("SELECT local_code FROM raw_labs WHERE tenant_id=?",(self.tid,)).fetchone()[0],"K2")

    def test_partial_clock_survives_batch_without_opening_a_time_window(self):
        self.add({"his.csv":self.named(self.his)})
        head, row = self.named(self.lis).splitlines()
        early = row.replace(str(self.t),str(self.t-timedelta(minutes=1))).replace(",K,",",K1,")
        no_visit = row.replace(self.v+",,",","+self.p+",").replace(",K,",",K2,")
        self.add({"lis.csv":"\n".join([head,row,early,no_visit])+"\n"})
        self.assertEqual(self.counts(),(1,1,2,2))
        groups = self.call("/intake/issues")["groups"]
        self.assertCountEqual([g["kind"] for g in groups],["CONFLICT","PRECISION"])
        with self.svc.db.session() as c:
            v, = c.execute("SELECT open_admitted,discharge_date FROM raw_visits WHERE tenant_id=?",(self.tid,))
            self.assertEqual(tuple(v),(str(self.t),""))
            self.assertFalse(c.execute("SELECT 1 FROM visit_times WHERE tenant_id=?",(self.tid,)).fetchone())
            only, = c.execute("SELECT local_code,val FROM raw_labs WHERE tenant_id=?",(self.tid,))
            self.assertEqual(tuple(only),("K",0))

    def test_ordinary_workspace_rejects_weak_source_and_early_specimen(self):
        for weak in (True,False):
            with self.subTest(weak=weak):
                self.tid = self.svc.create_workspace(dict(name="合成"+token_hex(6)))["tenantId"]
                self.upload({"his.csv":self.named(self.his,system_only=weak)})
                lab = self.named(self.lis,system_only=weak)
                if not weak:
                    lab = lab.replace(str(self.t),str(self.t-timedelta(seconds=1)))
                self.upload({"lis.csv":lab},status=400)
                self.assertEqual(self.counts(),(1,0,0,1))
                self.upload({"lis.csv":lab.replace(self.v+",,",self.v+","+self.p+",")})
                self.assertEqual(self.counts(),(1,1,0,2))

    def test_same_package_system_only_remains_local_to_the_package(self):
        self.add({"his.csv":self.named(self.his,system_only=True),
                  "lis.csv":self.named(self.lis,system_only=True)})
        self.assertEqual(self.counts(),(1,1,0,1))
        self.add({"later.csv":self.named(self.lis.replace(",K,",",K2,"),system_only=True)})
        self.assertEqual(self.counts(),(1,1,1,2))

    def test_skipped_his_organization_does_not_lend_a_valid_visit(self):
        v2, p2 = token_hex(8), token_hex(8)
        head, row = self.named(self.his).splitlines()
        other = row.replace(self.v,v2).replace(self.p,p2)
        self.upload({"his.csv":f"{head},来源机构\n{row},\n{other},{token_hex(7)}\n"},
                    customMapping={"来源机构":""})
        header,lab = self.named(self.lis).splitlines()
        self.add({"lis.csv":f"{header}\n{lab}\n{lab.replace(self.v,v2)}\n"})
        self.assertEqual(self.counts(),(2,1,1,2))
        with self.svc.db.session() as c:
            only, = c.execute("SELECT syxh,val FROM raw_labs WHERE tenant_id=?",(self.tid,))
            self.assertEqual(tuple(only),(self.v,0))

    def test_date_only_is_not_midnight_and_remains_ineligible_for_time_matching(self):
        day = str(self.t.date())
        self.add({"his.csv":self.named(self.his.replace(str(self.t),day))})
        with self.svc.db.session() as c:
            v, = c.execute("SELECT open_admitted,discharge_date FROM raw_visits WHERE tenant_id=?",(self.tid,))
            self.assertEqual(tuple(v),(day,""))
        self.add({"lis.csv":self.named(self.lis.replace(self.v+",,",","+self.p+","))})
        self.assertEqual(self.counts(),(1,0,1,2))
        group, = self.call("/intake/issues")["groups"]
        self.assertEqual(group["kind"],"PRECISION")

    def test_ordinary_workspace_rejects_hidden_identity_without_partial_write(self):
        self.tid = self.svc.create_workspace(dict(name="合成"+token_hex(6)))["tenantId"]
        head, row = self.lis.splitlines()
        mixed = f"patient_id,{head}\n,{row}\n{token_hex(8)},{row.replace(',K,',',K2,')}\n"
        self.upload({"his.csv":self.his,"lis.csv":mixed},status=400,
                    customMapping={"patient_id":"","pat_id_card":"pat_id_card"})
        self.assertEqual(self.counts(),(0,0,0,0))
        self.upload({"his.csv":self.his,"lis.csv":self.lis})
        self.assertEqual(self.counts(),(1,1,0,1))
