"""旧科研库的挂接和解绑须经另一位审核人确认。只用新建空库。"""
from datetime import date, timedelta
import secrets

from test_intake_review import request
from test_project_spaces import A, B, ADMIN, OP, VIEW
from test_s2_course import EmptyCourseCase, fresh


class LegacyLinkReview(EmptyCourseCase):
    def setUp(self):
        super().setUp()
        self.owner = OP
        self.tid = self.svc.create_workspace({"name":fresh()})["tenantId"]
        patient, visit = fresh(), fresh()
        self.patient = patient
        day = date(2037,1,1) + timedelta(days=secrets.randbelow(3000))
        his = "syxh,id_card,admit_date,discharge_date\n" + f"{visit},{patient},{day},{day}\n"
        lis = "syxh,pat_id_card,exam_date,local_code,val,unit\n" + f",{patient},{day-timedelta(days=231)},LAB07,0,mg/L\n"
        self.call("/ingestion/upload", request({"his.csv":his,"lis.csv":lis}))
        view = self.call("/bootstrap")
        item, = view["orphanRecords"]
        ep, = view["episodes"]
        self.link = dict(episodeId=ep["episodeId"], recordId=item["recordId"], modality="LIS",
                         action="LINK", basis="来源系统已确认归属")

    def review(self, actor=A):
        item, = self.call("/fusion/links",actor=actor)["pending"]
        return {"id":item["id"],"proof":item["proof"],"action":"APPROVE"}

    def count(self):
        return sum(ep["lisMetricCount"] for ep in self.call("/bootstrap")["episodes"])

    def test_pending_has_no_clinical_effect_and_is_not_self_approvable(self):
        version = self.call("/release")["version"]
        self.call("/fusion/links",self.link,ADMIN)
        self.assertEqual(self.count(),0)
        self.assertEqual(self.call("/release")["version"],version)
        self.call("/fusion/links",self.link,status=409)
        self.call("/fusion/links",self.review(ADMIN),ADMIN,403)
        approval = self.review()
        self.call("/fusion/links",approval,B,409)
        self.assertEqual(self.call("/fusion/links",approval,A)["status"],"APPROVED")
        self.assertEqual(self.count(),1)
        self.assertEqual(self.call("/release")["version"],version+1)
        self.call("/fusion/links",approval,A,409)
        unlink = dict(self.link,action="UNLINK",basis="原关联依据已撤回")
        self.call("/fusion/links",unlink)
        self.assertEqual(self.count(),1)
        self.call("/fusion/links",self.review(B),B)
        self.assertEqual(self.count(),0)
        with self.svc.db.session() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM raw_labs WHERE tenant_id=?",(self.tid,)).fetchone()[0],1)

    def test_wrong_roles_targets_and_cross_workspace_cannot_apply(self):
        self.call("/fusion/links",actor=VIEW,status=403)
        self.call("/fusion/links",self.link,A,403)
        self.call("/fusion/links",dict(self.link,episodeId=fresh()),status=400)
        self.call("/fusion/links",dict(self.link,basis="时间相同"),status=400)
        self.call("/fusion/links",self.link)
        approval = self.review()
        other = self.svc.create_workspace({"name":fresh()})["tenantId"]
        self.api(A,"/fusion/links",approval,tid=other,status=409)
        self.call("/fusion/links",approval,OP,403)
        self.call("/fusion/links",dict(approval,action="RETURN"),A)
        self.assertFalse(self.call("/fusion/links")["pending"])
        self.assertEqual(self.count(),0)

    def test_changed_source_cannot_be_approved(self):
        self.call("/fusion/links",self.link)
        approval = self.review()
        with self.svc.db.session() as db:
            db.execute("UPDATE raw_labs SET pat_id_card=? WHERE tenant_id=?",(fresh(),self.tid))
        self.call("/fusion/links",approval,A,409)
        row, = self.call("/fusion/links",actor=A)["pending"]
        self.assertTrue(row["stale"])
        self.call("/fusion/links",self.review(),A,409)
        self.call("/fusion/links",dict(self.review(),action="RETURN"),A)
        self.assertEqual(self.count(),0)
