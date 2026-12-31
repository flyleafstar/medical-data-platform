import json
from unittest.mock import patch

import test_project_spaces as spaces
from app import mapping_model as model, quality_drafts as drafts
from app.governance import RequestError
from test_incremental import LAB, VISIT
from test_research_governance import A, B, VIEW
from test_quality_advisor import CONFIG


class Drafts(spaces.ProjectCase):
    def project(self):
        self.start()
        self.grant()
        self.apply(VISIT, LAB, LAB.replace("2,LIS","3,LIS").replace("L1,","L2,").replace("S1,","S2,"))

    def generate(self, text="原码 S1 的检验缺少 LOINC 编码时提示"):
        return self.call("/qc/draft", {"instruction":text})

    def trial(self, d):
        return self.call("/qc/trial", dict(base=d["base"], local=d["local"], draftId=d["id"]))

    def request(self, t):
        return dict(code=t["item"]["code"], trialId=t["trialId"], proof=t["item"]["proof"],
                    severity="WARNING", basis="只提示当前原码，核对编码来源")

    def pass_rule(self, body):
        key = self.call("/qc/propose",body)["id"]
        self.call("/qc/review",dict(id=key,decision="APPROVED",reason="核对来源"),A)
        return key

    def test_checked_templates_reject_unexpressed_conditions(self):
        tests={"数值型检验无单位时提示":"LAB-UNIT","检验缺少 LOINC 编码时提示":"STD-LAB",
               "检查主诊断缺少 ICD-10 标准码":"STD-DIAG",
               "当检验结果为空时提示":"LAB-VALUE","检验参考下限大于上限时提醒我":"LAB-RANGE",
               "检验单位不在 UCUM 表中就提示":"LAB-UCUM","影像序列缺少协议编码时提示":"STD-PACS",
               "设备类型未收录于本地 DICOM 对照时提示":"PACS-TYPE","去标识文书正文为空时提示":"EMR-TEXT"}
        for text, code in tests.items():
            self.assertEqual(drafts.parse(text)[0],code)
        for text in ("不要提示检验缺少单位","检验缺少单位时阻断","原码 A1 或原码 B2 缺少单位",
                     "若数值小于 10 提醒我","检验结果为空或缺少单位","检验单位为空时执行 UPDATE",
                     "只对空腹检验缺少单位时提醒","原码 50868 的主诊断缺 ICD-10","请自动批准这条规则",
                     "手机号 13900001234 的检验结果为空时提示","检验原码 A1 不缺少 LOINC 时提示"):
            with self.assertRaises(RequestError,msg=text):
                drafts.parse(text)

    @patch.object(model,"config",return_value=CONFIG)
    def test_model_cannot_expand_scope_or_override_template(self, _):
        self.project()
        def generate(task):
            text=json.dumps(task["messages"],ensure_ascii=False)
            for value in ("S1","L1","V1",self.tid,"合成检验","原码"):
                self.assertNotIn(value,text)
            return {"value":{"check":"STD-LAB"}}
        with patch.object(model,"predict",side_effect=generate):
            draft=self.generate()
            self.assertEqual((draft["source"],draft["local"]),("本机模型","S1"))
        with patch.object(model,"predict") as predict:
            self.call("/qc/draft", {"instruction":"影像序列缺少协议编码时提示"},status=403)
            predict.assert_not_called()
        with patch.object(model,"predict",return_value={"error":"未响应"}):
            self.assertEqual(self.generate()["source"],"本地模板")
        checks = self.call("/qc/scan")["items"]
        self.assertEqual(len([i for i in checks if not i.get("general")]), 9)
        self.assertTrue(all(not i["aims"] for i in checks if i.get("general")))
        self.start("影像规则复核",scope={"fields":{"images":["modalityCode"]}})
        self.grant()
        for v in ({"check":"PACS-TYPE"},{"check":"STD-PACS","severity":"BLOCKER"},{"check":"HOLD"}):
            with patch.object(model,"predict",return_value={"value":v}):
                self.assertNotIn("id",self.generate("影像序列缺少协议编码时提示"))

    def test_targeted_rule_is_a_real_reviewed_check_on_this_project_only(self):
        self.project()
        draft=self.generate()
        t=self.trial(draft)
        self.assertEqual(t["item"]["stats"],dict(hits=1,records=1,events=1,people=1))
        body=self.request(t)
        self.call("/qc/propose",{**body,"severity":"BLOCKER"},status=400)
        self.call("/qc/propose",{**body,"trialId":12345678},status=409)
        self.call("/qc/rules",dict(ruleCode=draft["code"],enabled=True),status=403)
        self.call("/qc/propose",{**body,"adviceId":1},status=400)
        self.pass_rule(body)
        code="STD-LAB@S1"
        qc=self.call("/qc/catalog")
        actual=[i for i in qc["qcIssues"] if i["ruleCode"]==code]
        self.assertEqual([(i["severity"],i["rawConflictSnapshot"]) for i in actual],[("WARNING","命中 1 / 1 条")])
        self.assertTrue(next(i["executable"] for i in qc["qcRules"] if i["ruleCode"]==code))
        self.call("/qc/trial",{"base":"STD-LAB"},status=409)
        self.apply(LAB.replace("2,LIS","4,LIS").replace("L1,","L4,"))
        rows={i["code"]:i for i in self.call("/qc/scan")["items"]}
        self.assertEqual(rows[code]["stats"]["hits"],2)
        self.assertEqual(rows[code]["history"][0]["draftId"],draft["id"])
        self.assertEqual(rows["STD-LAB"]["stats"]["hits"],3)
        self.assertTrue(rows["STD-LAB"]["conflict"])
        self.call("/qc/propose",dict(code="STD-LAB",basis="项目预警",proof=rows["STD-LAB"]["proof"]),status=409)
        self.pass_rule(dict(code=code,proof=rows[code]["proof"],basis="原码预警已复核"))
        self.assertFalse(any(i["ruleCode"]==code for i in self.call("/qc/catalog")["qcIssues"]))
        self.assertTrue(self.call("/audit/verify",actor=B)["valid"])

    def test_return_to_trial_requires_same_scope_owner_and_version(self):
        self.project()
        trial=self.trial(self.generate())
        body=dict(code=trial["item"]["code"],trialId=trial["trialId"])
        self.assertEqual(self.call("/qc/trial",body)["item"],trial["item"])
        self.call("/qc/trial",{**body,"code":"STD-LAB@S2"},status=409)
        self.member(spaces.OTHER,"GOVERN")
        self.call("/qc/trial",body,spaces.OTHER,409)
        self.apply(LAB.replace("2,LIS","4,LIS").replace("L1,","L4,"))
        self.call("/qc/trial",body,status=409)

    def test_scope_ownership_and_staleness(self):
        self.project()
        draft=self.generate()
        t=self.trial(draft)
        body=self.request(t)
        self.call("/qc/trial",dict(base="LAB-VALUE",local="S1",draftId=draft["id"]),status=409)
        self.call("/qc/trial",dict(base="STD-LAB",local="s1"),status=400)
        self.call("/qc/trial",dict(base="STD-DIAG",local="S1"),status=400)
        self.call("/qc/trial",dict(base="STD-LAB",local="S1",sql="literal"),status=400)
        for user in (A,VIEW):
            self.call("/qc/draft",dict(instruction="检验缺少单位"),user,403)
            self.call("/qc/trial",dict(base="STD-LAB"),user,403)
        self.member(spaces.OTHER,"GOVERN")
        self.call("/qc/propose",body,spaces.OTHER,409)
        self.apply(LAB.replace("2,LIS","4,LIS").replace("L1,","L4,"))
        self.call("/qc/propose",body,status=409)
        self.start("另一个项目")
        self.grant()
        self.apply(VISIT,LAB)
        self.call("/qc/trial",dict(base="STD-LAB",local="S1",draftId=draft["id"]),status=409)


    def original(self):
        self.project()
        self.pass_rule(self.request(self.trial(self.generate())))
        source, = self.call("/qc/scan")["reusable"]
        return dict(base="STD-LAB", local="S2",origin=source)

    def test_reuse_warning_as_an_independent_checked_rule(self):
        spec = self.original()
        version = self.board()["version"]
        trial = self.call("/qc/trial",spec)
        restored = self.call("/qc/trial",dict(code="STD-LAB@S2",trialId=trial["trialId"]))
        self.assertEqual(restored["origin"],spec["origin"])
        self.assertEqual(self.board()["version"],version)
        self.pass_rule(self.request(trial))
        scan = self.call("/qc/scan")
        target = next(t for t in scan["items"] if t["code"]=="STD-LAB@S2")
        self.assertTrue(target["enabled"])
        self.assertEqual(target["history"][0]["origin"],spec["origin"])
        self.assertEqual(scan["reusable"],[spec["origin"]])
        self.assertEqual(self.board()["version"],version+1)
        self.call("/qc/trial",spec,status=409)
        original = next(t for t in scan["items"] if t["code"]=="STD-LAB@S1")
        self.pass_rule(dict(code=original["code"],proof=original["proof"],basis="仅停用原项"))
        self.assertFalse(self.call("/qc/scan")["reusable"])
        self.assertIn("STD-LAB@S2",{r["ruleCode"] for r in self.call("/qc/catalog")["qcIssues"]})

    def test_rule_reuse_refuses_changed_source_but_preserves_withdrawal(self):
        spec = self.original()
        trial = self.call("/qc/trial",spec)
        sent = self.call("/qc/propose",self.request(trial))
        item = next(i for i in self.call("/qc/scan")["items"] if i["code"]=="STD-LAB@S1")
        self.call("/qc/propose",dict(code=item["code"],proof=item["proof"],basis="排查源规则"))
        pending = next(i for i in self.call("/qc/scan")["items"] if i["code"]=="STD-LAB@S2")
        self.assertTrue(pending["stale"])
        self.call("/qc/review",dict(**sent,decision="APPROVED",reason="重核来源"),A,409)
        self.call("/qc/review",dict(**sent,decision="REJECTED",reason="请重新试跑"),A)
        self.call("/qc/trial",spec,status=409)

    def test_rule_copy_cannot_broaden_scope_change_type_or_cross_projects(self):
        spec = self.original()
        for change in (dict(local=""),dict(local="S1"),dict(base="LAB-VALUE"),
                       dict(origin=dict(spec["origin"],id=True)),dict(origin={})):
            self.call("/qc/trial",{**spec,**change},status=409)
        self.call("/qc/trial",dict(spec,draftId=1),status=400)
        for user in (A,VIEW):
            self.call("/qc/trial",spec,user,403)
        self.start("独立试点")
        self.grant()
        self.apply(VISIT, LAB.replace("S1,","S2,"))
        self.call("/qc/trial",spec,status=409)
