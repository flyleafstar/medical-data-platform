"""从通用接入、原单时刻到按条件取数、发布与受控下载。"""
import json

from test_intake_review import request
from test_project_spaces import ProjectCase, PICK, FIELDS, VIEW

HIS = "syxh,id_card,visit_type,入院时间,出院时间,dept_name\nV1,P1,住院,2025-01-01 00:00:00,2025-01-02 12:00:00,内科\n"
HEAD = "source_system,source_record_id,syxh,pat_id_card,检验时间,local_code,local_name,val,unit,specimen_type,method\n"


def result(i, clock, value, unit="mg/dL", method="酶法", source="source-private", specimen="血清"):
    return f"{source},S{i},V1,P1,2025-01-01 {clock},S1,演示指标,{value},{unit},{specimen},{method}\n"


class LabConditions(ProjectCase):
    def load_rows(self, *entries, fields=FIELDS):
        self.start(scope={"fields":{"labs":fields}})
        self.grant()
        self.call("/ingestion/upload", request({"his.csv":HIS, "lis.csv":HEAD+"".join(entries)}))

    def journey(self):
        row = self.call("/dashboard", {"view":"patients"})["table"]["rows"][0]
        return self.call("/records/journey",{"episodeId": row["episode"]})

    def selection(self):
        self.govern()
        return self.act("cohort",name="全部",criteria=dict(domain="labs"))["id"]

    def test_date_and_ties_are_not_replaced_or_dropped(self):
        self.load_rows(result(1,"19:40:02",4),result(2,"09:10:03",0),result(3,"09:10:03",1),
                       result(4,"",2),result(5,"16:44",3))
        x = self.journey()
        self.assertEqual([p[1] for p in x["points"]],[0,1,3,4,2])
        self.assertEqual([x["clocks"].get(p[3]) for p in x["points"]],
                         ["09:10:03","09:10:03","16:44","19:40:02",None])
        for _,value,episode,item in x["points"]:
            r = self.call("/records/reports",dict(domain="labs",episodeId=episode,item=item,
                                                  version=self.call("/release")["version"]))
            entry, = r["selected"]["labs"]
            self.assertEqual((entry["item"], entry["valueAsNumber"], entry.get("clock")),
                             (item,value,x["clocks"].get(item)))
        self.assertNotIn("source-private",str(x))

    def test_clock_requires_approved_date(self):
        self.load_rows(result(1,"19:40:02",4), result(2,"09:10:03",0),
                       fields=["episodeId","localCode","valueAsNumber","unitStd"])
        x = self.journey()
        self.assertFalse(x["clocks"])
        self.assertNotIn("19:40:02", str(x))
        self.assertFalse(any(row.get("clock") for row in x["details"]["labs"]))

    def test_unit_placeholders_preserved_but_never_used_for_comparisons(self):
        self.load_rows(result(1,"12:00:00",9,"-"), result(2,"13:00:00",12,"-"))
        self.assertFalse(self.journey()["points"])
        cohort = self.selection()
        self.assertFalse(self.act("preview-cohort",view="items")["items"])
        self.act("preview-cohort",criteria=dict(domain="labs",code="S1",unit="-",minimum=10),status=400)
        check = self.act("preview-extract",cohortId=cohort,selection=PICK)["delivery"]
        self.assertTrue(check["blocked"])
        self.assertEqual(check["missing"],2)
        full = self.act("preview-extract",cohortId=cohort,selection=dict(PICK,fields=FIELDS))
        self.assertEqual(full["total"],2)
        self.assertTrue(full["delivery"]["notes"])

    def test_mixed_units_require_projection_before_freeze_and_download(self):
        self.load_rows(result(1,"15:22:33",96),result(2,"16:07:59",5,"mmol/L"))
        cohort = self.selection()
        for fields in (PICK["fields"],["valueAsNumber"]):
            req = dict(selection=dict(PICK,fields=fields),cohortId=cohort)
            pre = self.act("preview-extract",**req)
            self.assertTrue(pre["delivery"]["blocked"])
            self.assertEqual(pre["delivery"]["mixed"],1)
            self.assertEqual({g["unitStd"] for g in pre["delivery"]["groups"]},{"mg/dL","mmol/L"})
            self.act("freeze",status=409,**req,preview=pre["proof"],name="拦截",versionTag="v0",confirm=True)
        self.assertEqual(self.call("/datasets"),[])
        ds = self.freeze(cohort,selection=dict(PICK,fields=[*PICK["fields"],"unitStd"]))
        self.publish(ds)
        records = self.call("/projects/content",dict(datasetId=ds),VIEW)
        self.assertEqual({(r["unitStd"],r["valueAsNumber"]) for r in records["rows"]},{("mg/dL",96),("mmol/L",5)})
        path = self.approve(ds)
        self.assertEqual([json.loads(x) for x in self.call(path,{},VIEW).splitlines()],records["rows"])
        self.assertEqual(self.call("/datasets",actor=VIEW)[0]["delivery"]["mixed"],1)

    def test_profiles_control_cohort_same_item_and_research_table(self):
        self.load_rows(result(1,"09:00:00",10),result(2,"10:00:00",21,method="比色法"),
                       result(3,"12:00:00",30),result(4,"13:00:00",41,method="比色法"),
                       fields=FIELDS+["specimen","method"])
        self.assertEqual(len(self.journey()["choices"]),2)
        self.govern()
        rule = dict(domain="labs",code="S1",unit="mg/dL",minimum=0)
        self.act("preview-cohort",status=409,criteria=rule)
        rule["encounter"] = dict(window="stay",pick="first")
        self.act("preview-cohort",status=409,criteria=rule)
        choices = self.act("preview-cohort",view="items")["items"]
        self.assertEqual({s["method"]:s["count"] for s in choices},{"比色法":2,"酶法":2})
        items = {s["method"]:s["profile"] for s in choices}
        spec = dict(rule,profile=items["比色法"])
        pre = self.act("preview-cohort",criteria=spec)
        self.assertEqual(pre["screening"]["valid"],2)
        self.assertEqual(pre["page"]["rows"][0]["chosen"]["value"],21)
        cohort = self.act("cohort",name="分组",criteria=spec,preview=pre["preview"])["id"]
        sel = dict(PICK, rows="item")
        self.assertEqual(self.act("preview-extract",cohortId=cohort,selection=sel)["total"],2)
        all_rows = dict(PICK, rows="all")
        check = self.act("preview-extract",cohortId=cohort,selection=all_rows)["delivery"]
        self.assertTrue(check["blocked"])
        self.assertEqual(check["variants"],1)
        labs = [dict(code="S1",unit="mg/dL",key="measurement",metrics=["first"])]
        plan = dict(labs=labs,firstHours=24,beforeHours=24,afterHours=24,days=30)
        table = dict(domain="analysis",plan=plan)
        self.act("preview-extract",cohortId=cohort,selection=table,status=409)
        labs[0]["profile"] = items["酶法"]
        labs.append(dict(labs[0],key="alternate",profile=items["比色法"]))
        ds = self.freeze(cohort,selection=table)
        self.publish(ds)
        data = self.call("/projects/content",dict(datasetId=ds),VIEW)
        row, = data["rows"]
        self.assertEqual((row["measurement_first"],row["alternate_first"]),(10,21))

    def test_private_attributes_and_unapproved_conditions_do_not_leak(self):
        self.load_rows(result(1,"12:00:00",10),result(2,"12:07:00",20,source="private-lab",specimen="private-specimen"),
                       result(3,"13:28:09",40,method="private-method"))
        cohort=self.selection()
        pre=self.act("preview-extract",cohortId=cohort,selection=PICK)
        self.assertTrue(pre["delivery"]["blocked"])
        self.assertNotIn("private",str(pre))
        self.assertNotIn("specimen",str(pre))
        self.assertNotIn("method",str(pre))
        simple=self.act("preview-extract",cohortId=cohort,selection=dict(PICK,fields=["localCode"]))
        self.assertIn("索引",simple["delivery"]["purpose"])
