"""The HTTP field wizard never needs a patient row or a writable model endpoint."""
import json
from unittest.mock import patch

from app import mapping_model as model
from test_project_spaces import ProjectCase
from test_quality_advisor import CONFIG
from test_research_governance import A, VIEW

PATH = "/ingestion/fields"
SAVE = "/ingestion/mapping-templates"
SCHEMA = dict(domain="LIS", headers=["syxh","报出时间","检测项目名称","测定结果值","计量单位","忽略","手机"])
ASK = dict(SCHEMA, ask=[1,2,3])
ANSWER = {"C1":"exam_date","C2":"local_name","C3":"val"}


class Fields(ProjectCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.grant()

    def template(self):
        def compare(job):
            text = json.dumps(job["messages"],ensure_ascii=False)
            for secret in ("手机","忽略","syxh","计量单位不外发",self.tid):
                self.assertNotIn(secret,text)
            return {"value":ANSWER}
        with patch.object(model,"config",return_value=CONFIG),patch.object(model,"predict",side_effect=compare):
            out = self.call(PATH, ASK)
        rows = []
        for c in out["columns"]:
            row = dict(sourceColumn=c["sourceColumn"],targetField=c["targetField"],sampleValue="不可记录")
            if c.get("suggestion"):
                row.update(targetField=c["suggestion"],adviceId=out["adviceId"])
                self.assertFalse(c["targetField"])
            rows.append(row)
        return dict(templateName="检验接口",sourceDomain="LIS",mappings=rows)

    def test_model_choices_explicit_save_import_replay_and_isolation(self):
        version = self.board()["version"]
        body = self.template()
        self.assertFalse(self.call(PATH,SCHEMA)["columns"][1].get("suggestion"))
        template = self.call(SAVE,body)
        self.assertNotIn("不可记录",str(template))
        self.assertEqual(self.board()["version"],version)
        self.assertFalse(self.call(PATH,SCHEMA)["columns"][1].get("suggestion"))
        csv = ",".join(SCHEMA["headers"])+"\nV1,2026-03-02,合成项目,0,mmol/L,1,2"
        def upload(raw, status=200):
            files=[dict(name="table.csv",content=raw,encoding="utf-8")]
            return self.call("/ingestion/upload",dict(files=files,templateId=template["templateId"]),status=status)
        upload(csv.replace("忽略","val"),400)
        upload(csv.replace("手机","手机,额外").replace("1,2","1,2,3"),400)
        self.call("/ingestion/upload",dict(templateId=template["templateId"],files=[
            dict(name="accepted.csv",content=csv,encoding="utf-8"),
            dict(name="changed.csv",content=csv.replace("手机","新列"),encoding="utf-8")]),status=400)
        self.assertEqual(self.board()["version"],version)
        batch = upload(csv)
        self.assertEqual(batch["manifest"][0]["fieldMapping"]["val"],"测定结果值")
        self.assertEqual(self.board()["version"],version+1)
        next_col = self.call(PATH,SCHEMA)["columns"][3]
        self.assertEqual((next_col["targetField"],next_col["suggestion"]),("","val"))
        self.assertIn("本项目",next_col["reason"])
        self.call(SAVE,body,status=409)
        self.start("独立项目")
        self.grant()
        self.assertFalse(self.call(PATH,SCHEMA)["columns"][3].get("suggestion"))
        self.call(SAVE,body,status=409)
        upload(csv,400)

    def test_body_and_columns_restricted_before_model(self):
        for user in (A, VIEW):
            self.call(PATH,ASK,user,403)
        with patch.object(model,"predict") as predict:
            for change in (dict(sampleRows=[{}]),dict(headers=["a","a"]),dict(headers=[""]),dict(domain="OTHER"),
                           dict(ask=[0]),dict(ask=[1,1]),dict(ask=[6]),dict(ask=[True]),dict(ask=[50])):
                self.call(PATH,{**ASK,**change},status=400)
            with patch.object(model,"config",return_value=dict(CONFIG,mode="external")):
                self.call(PATH,ASK,status=403)
                self.assertFalse(self.call(PATH,SCHEMA)["model"])
            self.call(PATH,ASK,status=409)
            predict.assert_not_called()

    @patch.object(model,"config",return_value=CONFIG)
    def test_invalid_duplicates_identifiers_and_manual_override(self,_):
        for bad in (dict(ANSWER,C1="pat_id_card",C2="unit",C3="not_a_field"),
                    dict(C1="val",C2="val",C3="unit"),dict(ANSWER,C4="local_code")):
            with patch.object(model,"predict",return_value={"value":bad}):
                self.assertFalse(any(i.get("suggestion") for i in self.call(PATH,ASK)["columns"]))
        cols = self.call(PATH,dict(domain="LIS",headers=["单位","unit","_自由文本","医生_手机号13900000000"]))["columns"]
        self.assertTrue(all(not c.get("eligible") and not c["targetField"] for c in cols))
        tpl = self.template()
        del tpl["mappings"][2]["targetField"]
        self.call(SAVE,tpl,status=409)
        tpl["mappings"][2]["targetField"]="local_code"
        self.call(SAVE,tpl,status=409)
        del tpl["mappings"][2]["adviceId"]
        self.call(SAVE,tpl)

    def test_offline_previews_are_domain_specific(self):
        for domain,name,field in [("HIS","入院日期","admit_date"),("PACS","影像模态","modality"),
                                  ("EMR","文书正文","raw_text"),("LIS","计量单位","unit")]:
            result=self.call(PATH,dict(domain=domain,headers=[name]))
            self.assertEqual(result["columns"][0]["targetField"],field)

    def test_contradictory_labels_and_ambiguous_history_require_manual_choice(self):
        with patch.object(model, "predict") as predict:
            for domain, label in [("HIS","入院出院时间"), ("HIS","手术诊断名称"), ("PACS","所见结论")]:
                body = dict(domain=domain, headers=[label])
                self.assertFalse(self.call(PATH,body)["columns"][0].get("eligible"))
                self.call(PATH,dict(body,ask=[0]),status=400)
            predict.assert_not_called()
        header = ["就诊号","报告日期","项目"]
        for i, target in enumerate(["local_name","local_code"]):
            rows = [dict(sourceColumn=h,targetField=k) for h,k in zip(header,["syxh","exam_date",target])]
            template = self.call(SAVE,dict(templateName="字段复核",sourceDomain="LIS",mappings=rows))
            file = dict(name="test.csv",encoding="utf-8",content=",".join(header)+f"\nV{i},2026-01-01,L{i}")
            self.call("/ingestion/upload",dict(files=[file],templateId=template["templateId"]))
        col = self.call(PATH,dict(domain="LIS",headers=header))["columns"][2]
        self.assertIn("冲突",col["reason"])
        self.assertFalse(col.get("suggestion") or col.get("eligible") or col["targetField"])
