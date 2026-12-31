"""HTTP and browser acceptance. Temporary service, local MIMIC tables and separate synthetic feed."""
import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
from zipfile import ZipFile

from playwright.sync_api import sync_playwright, expect
import project_spaces_check as flow
from project_browser import ChromeCheck, button
from project_spaces_check import pc, SCOPE, PURPOSE, OUT

LOCAL = os.getenv("CHECK_LOCAL_MODEL") == "1"
FILES = OUT / ("learning-local" if LOCAL else "learning-offline")
HEADERS = ["就诊号","患者编号","报出时间","院内项目代码","检测项目名称","测定结果值","计量单位"]
TARGETS = ["syxh","pat_id_card","exam_date","local_code","local_name","val","unit"]


def tables(folder):
    """Use the admission key and numeric result from MIMIC. No manufactured specimen information."""
    with ZipFile(flow.SOURCE) as z:
        def table(name):
            return csv.DictReader(io.StringIO(gzip.decompress(z.read(f"hosp/{name}.csv.gz")).decode()))
        names = {r["itemid"]:r["label"] for r in table("d_labitems")}
        patients, events, keys = {}, [], set()
        with (folder/"visits.csv").open("w",newline="") as f:
            w = csv.writer(f)
            w.writerow(["syxh","patient_id","admit_date","discharge_date"])
            for r in table("admissions"):
                patients[r["hadm_id"]] = r["subject_id"]
                w.writerow([r["hadm_id"],r["subject_id"],r["admittime"][:10],r["dischtime"][:10]])
        with (folder/"labs.tsv").open("w",newline="") as f:
            w = csv.writer(f,delimiter="\t")
            w.writerow(HEADERS)
            for r in table("labevents"):
                code = r["itemid"]
                if not r["hadm_id"] or code not in ("50912","50931","51266","50920","50955","50873"):
                    continue
                assert patients[r["hadm_id"]] == r["subject_id"]
                assert r["labevent_id"] and r["labevent_id"] not in keys
                keys.add(r["labevent_id"])
                w.writerow([r["hadm_id"],r["subject_id"],r["charttime"][:10],code,names[code],r["valuenum"] or r["value"],r["valueuom"]])
                events.append((r["hadm_id"],code,r["valueuom"],float(r["valuenum"]) if r["valuenum"] else None))
    assert len(patients)==275 and len(events)==5221
    return [r for r in events if r[1] not in ("51266","50920")]


def project(a, name):
    a.tid = a.query("POST","/projects",dict(title=name,goal=PURPOSE,scope=SCOPE))["tenantId"]
    flow.authorize(a,{"review_a":"REVIEW","review_b":"REVIEW","viewer":"READ"})
    return a.tid


class Learning(ChromeCheck):
    def screen(self,p,name):
        self.capture(p,name)
        assert not p.evaluate("""()=>[...document.querySelectorAll('.drawer-body,.fw-column,.rb-form,.mp-controls,.rb-box,.sp-box')]
            .some(n=>n.clientWidth&&n.scrollWidth>n.clientWidth+1)"""),name

    def fields(self,p,folder):
        q=self.audit.query
        version=q("GET","/projects")["version"]
        self.go(p,"ingestion")
        sent=[]
        p.on("request",lambda r:sent.append(r.post_data_json) if r.url.endswith("/ingestion/fields") else None)
        with p.expect_response("**/ingestion/fields") as call:
            p.locator("input[type=file]").first.set_input_files(folder/"labs.tsv")
        assert call.value.ok
        button(p,"打开字段映射向导").click()
        d=p.get_by_role("dialog",name="字段映射向导")
        self.screen(p,"01-fields")
        if d.get_by_label("映射数据域").input_value()!="LIS":
            d.get_by_label("映射数据域").select_option("LIS")
        if LOCAL:
            button(d,"AI 核对 4 列").click()
            button(d,"采用 报出时间 为 exam_date").wait_for(timeout=36000)
            self.screen(p,"02-advice")
        for col, target in zip(HEADERS[2:6],TARGETS[2:6]):
            choice=d.get_by_label("映射列 "+col)
            expect(choice).to_have_value("")
            if LOCAL:
                button(d,"采用 "+col+" 为 "+target).click()
            else:
                choice.select_option(target)
            expect(choice).to_have_value(target)
        assert all(set(b)<={"headers","ask","domain"} and b["headers"]==HEADERS for b in sent) and sent
        p.set_viewport_size({"width":390,"height":844})
        self.screen(p,"03-mobile-fields")
        d.get_by_label("字段模板名称").fill("公开检验表核对")
        button(d,"保存映射模板").click()
        d.wait_for(state="hidden")
        p.set_viewport_size({"width":1450,"height":960})
        template=next(t for t in q("GET","/ingestion/mapping-templates") if t["templateName"]=="公开检验表核对")
        assert all(not t["sampleValue"] for t in template["mappings"])
        assert sum("adviceId" in t for t in template["mappings"])==(4 if LOCAL else 0)
        assert q("GET","/projects")["version"]==version
        button(p.get_by_role("row").filter(has_text=template["templateId"]),"在向导中查看").click()
        expect(d.get_by_text("原模板 AI 核对",exact=False)).to_have_count(4 if LOCAL else 0)
        button(d,"关闭").click()
        expect(p.locator("#intake-template")).to_have_value(template["templateId"])
        with p.expect_response("**/ingestion/prepare",timeout=50000) as res:
            button(p,"预览接入").click()
        preview=res.value.json()["data"]
        with (folder/"labs.tsv").open(newline="") as file:
            first, positions = {}, []
            for line,row in enumerate(csv.reader(file,delimiter="\t"),1):
                prior=first.setdefault(tuple(row),line)
                if prior!=line:
                    positions.append([1,line,0,1,prior])
        assert (preview["records"],preview["held"],len(positions))==(4694,527,257)
        assert {v["code"]:v["count"] for v in preview["gate"]["issues"] if v["level"]=="hold"}=={"RESULT":527}
        assert preview["labReplay"]["positions"]==positions
        group=p.get_by_role("group",name="疑似重传位置")
        page=group.get_by_label("跳转页码")
        expect(group.locator("p")).to_have_count(20)
        page.fill("13")
        page.press("Enter")
        expect(group.locator("p")).to_have_count(17)
        expect(group.locator("p").last).to_contain_text(f"第 {positions[-1][1]} 行")
        p.set_viewport_size({"width":390,"height":844})
        group.scroll_into_view_if_needed()
        self.screen(p,"03-mobile-replay")
        p.set_viewport_size({"width":1450,"height":960})
        assert q("GET","/projects")["version"]==version
        expect(button(p,"提交上传")).to_be_disabled()
        p.get_by_label("我已核对原件，确认疑似重传的检验均为独立记录").check()
        with p.expect_response("**/ingestion/prepare",timeout=50000) as res:
            button(p,"提交上传").click()
        assert res.value.ok,res.value.status
        batch=q("GET","/ingestion/batches/"+res.value.json()["data"]["batchId"])
        assert batch["parsedRecordCnt"]==4694 and batch["manifest"][0]["fieldMapping"]==dict(zip(TARGETS,HEADERS))
        assert batch["manifest"][0]["templateId"]==template["templateId"]
        receipt=p.locator(".inline-banner").filter(has_text=batch["batchId"])
        expect(receipt).to_contain_text("检验 4694",timeout=30000)
        receipt.scroll_into_view_if_needed()
        self.screen(p,"04-upload")
        self.go(p,"ingestion")
        with p.expect_response("**/ingestion/fields") as call:
            p.locator("input[type=file]").first.set_input_files(folder/"labs.tsv")
        button(p,"打开字段映射向导").click()
        expect(d.get_by_text("本项目已有 1 份表使用此映射",exact=True)).to_have_count(4)
        self.screen(p,"05-history")
        button(d,"关闭").click()
        self.audit.ok("公开衍生表字段、表头请求、模板、二次识别", columns=7, suggested=4 if LOCAL else 0, suspected=preview["labReplay"]["suspected"],
                      rows=batch["parsedRecordCnt"],history=4,model=call.value.json()["data"]["model"])


    def domains(self):
        """A separate synthetic stay checks four saved templates, including a skipped contact field."""
        project(self.audit,"字段联查 · 合成就诊")
        q=self.audit.query
        cases = [
            ("HIS","admittime dischtime 就诊科别 主要诊断名称 手术名称","admit_date discharge_date dept_name local_diag_name local_proc_name",
             "2026-02-01 2026-02-03 合成科室 合成诊断 合成操作"),
            ("LIS","charttime itemid valuenum valueuom label","exam_date local_code val unit local_name",
             "2026-02-02 TEST-L 5.6 mmol/L 合成项目"),
            ("PACS","影像检查时间 设备类型 序列名称 检查所见 扫描部位 检查结论","study_date modality raw_series_desc findings body_part impression",
             "2026-02-02 CT CT_CHEST 合成所见 胸部 合成结论"),
            ("EMR","文书记录时间 病历内容","doc_date raw_text","2026-02-02 合成文书，联系电话13800000000"),
        ]
        for domain, source, targets, row in cases:
            headers=["syxh",*source.split(),"patient_id","联系人员电话"]
            expected=["syxh",*targets.split(),"id_card" if domain=="HIS" else "pat_id_card",""]
            body=dict(domain=domain,headers=headers)
            url="/ingestion/fields"
            cols=q("POST",url,body)["columns"]
            ask=[i for i,c in enumerate(cols) if c.get("eligible")]
            assert len(headers)-1 not in ask
            if LOCAL:
                answer=q("POST",url,dict(body,ask=ask))
                cols=answer["columns"]
                assert [c["targetField"] or c.get("suggestion","") for c in cols]==expected,cols
                assert all(not cols[i]["targetField"] for i in ask)
            mappings=[dict(sourceColumn=h,targetField=k) for h,k in zip(headers,expected)]
            if LOCAL:
                for i in ask:
                    mappings[i]["adviceId"]=answer["adviceId"]
            template=q("POST","/ingestion/mapping-templates",dict(templateName=domain+" 核对",sourceDomain=domain,mappings=mappings))
            data=["T-1",*row.split(),"S-1","未采集"]
            # Deliberately change column order at upload.
            raw=(",".join(headers[::-1])+"\n"+",".join(data[::-1])+"\n").encode()
            filename="合成-"+domain+".csv"
            (FILES/filename).write_bytes(raw)
            metadata=dict(packageName=filename,templateId=template["templateId"])
            uploaded=q("POST","/ingestion/upload",multipart=dict(filename=filename,bytes=raw,fields={"metadata":json.dumps(metadata)}))
            entry,=uploaded["manifest"]
            assert entry["templateId"]==template["templateId"] and entry["rowCount"]==1
            assert entry["fieldMapping"]=={k:h for k,h in zip(expected,headers) if k}
            self.audit.ok("表头分域核对 · "+domain,headers=source.split(),targets=targets.split(),suggested=len(ask) if LOCAL else 0)
        event,=q("POST","/fusion/execute",{})
        assert (event["deptName"],event["localDiagName"],event["localProcName"])==("合成科室","合成诊断","合成操作")
        lab,=event["lisDetails"]
        assert (lab["localCode"],lab["localItemName"],lab["unitStd"],lab["valueAsNumber"])==("TEST-L","合成项目","mmol/L",5.6)
        image,=event["pacsSeriesList"]
        assert (image["modalityCode"],image["rawSeriesDesc"],image["findings"],image["impression"])==("CT","CT_CHEST","合成所见","合成结论")
        note,=event["emrNotes"]
        assert "合成文书" in note["deidCleanText"] and "13800000000" not in str(event)
        assert q("GET","/audit/verify",client=self.audit.review_a)["valid"]
        self.audit.ok("四张合成表换序导入、跳过联系列、文书脱敏和就诊关联",templates=4,events=1)

    def reuse(self,p,review):
        q=self.audit.query
        source=q("POST","/qc/trial",dict(base="LAB-VALUE",local="50955"))
        item=source["item"]
        assert item["stats"]["hits"]==17
        sent=q("POST","/qc/propose",dict(code=item["code"],trialId=source["trialId"],proof=item["proof"],basis=PURPOSE))
        q("POST","/qc/review",dict(**sent,decision="APPROVED",reason=PURPOSE),client=self.audit.review_b)
        url=self.base+"/research/flow?tenantId="+self.tid+"&step=govern"
        self.go(p,url)
        button(p,"起草质控规则").click()
        d=p.get_by_role("dialog",name="起草质控规则")
        d.get_by_label("搜索已有规则").fill("LAB-VALUE@50955")
        d.locator(".qd-options button").click()
        button(d,"复用至其他原码").click()
        d.get_by_label("新的检验原码").fill("50955")
        expect(button(d,"试跑并核对影响")).to_be_disabled()
        d.get_by_label("新的检验原码").fill("50873")
        button(d,"试跑并核对影响").click()
        trial=p.get_by_role("dialog",name="质控规则试跑")
        expect(trial).to_contain_text("原规则 LAB-VALUE@50955")
        expect(trial).to_contain_text("7 / 7")
        button(trial,"关闭").click()
        button(p,"复用质控规则 · 1").click()
        d=p.get_by_role("dialog")
        d.get_by_label("新的检验原码").fill("50873")
        self.screen(p,"06-reuse")
        button(d,"试跑新原码").click()
        d.get_by_label("送审依据").fill("已核对来源遮蔽标志，按新检验原码独立试跑")
        expect(d).to_contain_text("7 / 7")
        expect(d).to_contain_text("LAB-VALUE@50955")
        p.set_viewport_size({"width":390,"height":844})
        self.screen(p,"07-mobile-reuse")
        button(d,"申请启用提示").click()
        d.wait_for(state="hidden")
        p.set_viewport_size({"width":1450,"height":960})
        self.go(review,url)
        review.locator(".qa-check").filter(has_text="待复核").click()
        d=review.get_by_role("dialog")
        expect(d).to_contain_text("原规则 LAB-VALUE@50955")
        d.get_by_label("审核意见").fill("已核对来源、范围与试跑命中数")
        self.screen(review,"08-approval")
        button(d,"通过并启用提示").click()
        d.wait_for(state="hidden")
        rules={t["code"]:t for t in q("GET","/qc/scan")["items"]}
        applied=rules["LAB-VALUE@50873"]
        assert applied["enabled"] and applied["history"][0]["origin"]["id"]==sent["id"]
        self.audit.ok("限定原码的规则只复制条件，复核后分别生效", before=item["stats"],after=applied["stats"])

    def delivery(self,expected):
        a=self.audit
        q=a.query
        board=q("GET","/projects")
        p=board["projects"][0]
        args=dict(sources=[flow.pointer(r) for r in board["assets"] if r["step"]=="ingest"],version=board["version"])
        task=flow.action(a,p,"bind",**args)["taskId"]
        def step(action,who=None):
            p=q("GET","/projects")["projects"][0]
            flow.action(a,p,"task",who,taskId=task,action=action,comment=PURPOSE)
        step("claim" if q("GET","/projects")["projects"][0]["tasks"][0]["state"]=="OPEN" else "start")
        step("govern")
        eps=q("POST","/fusion/execute",{})
        actual=[(e["episodeId"],r["localCode"],r["unitStd"],r["valueAsNumber"]) for e in eps for r in e["lisDetails"]]
        assert flow.grouped(actual)==flow.grouped(expected)
        assert len({e["personId"] for e in eps})==100
        assert len(eps)==275 and sum(bool(e["lisDetails"]) for e in eps)==250
        step("submit")
        step("approve",a.review_a)
        p=q("GET","/projects")["projects"][0]
        assert p["ready"] and not p["errors"]
        c=flow.choose(a,p,"50931",120)
        p=q("GET","/projects")["projects"][0]
        key,pre=flow.freeze(a,p,c,"hit","v1")
        request,records=flow.receipt(a,key,pre,"zip")
        hits=[r for r in expected if r[1:3]==("50931","mg/dL") and r[3] is not None and r[3]>=120]
        assert flow.grouped(hits)==flow.grouped([r[f] for f in flow.FIELDS[:-1]] for r in records)
        assert (c["patients"],c["events"],len(records))==(87,192,1209)
        a.ok("公开衍生表治理、融合、取数、发布、双审与下载逐值核对",events=len(eps),linked=250,checked=len(actual),
             people=c["patients"],stays=c["events"],exported=len(records),download=request["fileHash"])
        return request


    def glossary(self,p,review):
        a=self.audit
        q=a.query
        self.tid=project(a,"院内检验换码 · 模拟接口")
        assert not q("GET","/qc/scan")["reusable"]
        preview=q("POST","/ingestion/fields",dict(domain="LIS",headers=HEADERS))
        assert all(not c.get("suggestion") for c in preview["columns"])
        name="葡萄糖测定" if LOCAL else "葡萄糖"
        def apply(*lines):
            header=",".join(q("GET","/feeds")["extended"])
            body=dict(source="CSV",csv="\n".join([header,*lines]))
            (FILES/("合成-增量"+lines[0][0]+".csv")).write_text(body["csv"])
            pre=q("POST","/feeds/preview",body)
            assert pre["status"]=="PREVIEW",pre
            q("POST","/feeds/run",dict(body,token=pre["token"]))
        def lab(i,code,unit="mg/dL"):
            return f"{i},LIS,UPSERT,L{i},H1,P1,2026-04-04,,{code},{name},125,{unit},2026-04-04T08:30:00Z,血清,,,,,,"
        apply("1,HIS,UPSERT,H1,H1,P1,2026-04-04,测试科室,T1,合成诊断,,,2026-04-04T08:00:00Z,,,,,,,",lab(2,"G-A"))
        catalog=q("GET","/standards/catalog")
        assert not catalog["features"]["presets"]
        original=next(t for t in catalog["items"] if t["localCode"]=="G-A")
        query=dict(key=original["key"],revision=0)
        if LOCAL:
            advice=q("POST","/standards/assist",dict(**query,confirmed=True))
            entry=dict(advice["suggestion"],basis="合成检验字典和标本单位核实")
        else:
            entry=original["candidate"]
        q("POST","/standards/submit",dict(entries=[dict(query,**entry)]))
        pending=next(t for t in q("GET","/standards/catalog")["items"] if t.get("pending"))
        q("POST","/standards/review",dict(entries=[dict(query,revision=pending["revision"])],
            reason=PURPOSE,decision="APPROVED"),client=a.review_b)
        apply(lab(3,"G-B"),lab(4,"G-C","mmol/L"))
        catalog=q("GET","/standards/catalog")
        group, = catalog["features"]["vocabulary"]
        target=next(t for t in catalog["items"] if t["localCode"]=="G-B")
        assert group["ready"]==[target["key"]] and not target.get("active")
        assert not any(t.get("prior") for t in catalog["items"] if t["localCode"]=="G-C")
        d=p.get_by_role("dialog")
        for action in ("暂停","恢复"):
            self.go(p,"governance")
            button(p,"院内术语学习 · 1").click()
            button(d,action+"换码建议").click()
            d.get_by_label("调整原因").fill("模拟接口版本核对")
            if action=="暂停":
                self.screen(p,"09-pause")
            button(d,"确认"+action).click()
            d.wait_for(state="hidden")
            state=q("GET","/standards/catalog")["features"]["vocabulary"][0]
            assert state["paused"]==(action=="暂停") and len(state["ready"])==int(action=="恢复")
        for stage in ("save","use"):
            self.go(p,"governance")
            button(p,"院内术语学习 · 1").click()
            expect(d).to_contain_text("新原码 G-B")
            if stage=="save":
                p.set_viewport_size({"width":390,"height":844})
                self.screen(p,"10-mobile-learning")
                p.set_viewport_size({"width":1450,"height":960})
            button(d,"试跑 1 项换码建议").click()
            if stage=="use":
                d.get_by_label("项目映射规则").select_option(index=1)
            button(d,"试跑当前规则").click()
            expect(d).to_contain_text("院内术语换码 G-A → G-B")
            if stage=="save":
                d.get_by_text("保存为项目映射规则").click()
                d.get_by_label("映射规则名称").fill("检验换码确认")
                self.screen(p,"11-template")
                button(d,"保存规则模板").click()
                expect(d).to_contain_text("保存成功")
                button(d,"关闭").click()
        self.screen(p,"12-use")
        button(d,"提交全部 1 项候选，等待独立复核").click()
        d.wait_for(state="hidden")
        self.go(review,"governance")
        button(review,"复核").click()
        d=review.get_by_role("dialog")
        expect(d).to_contain_text("复用映射规则 #")
        expect(d).to_contain_text("院内换码 · G-A → G-B")
        d.get_by_label("复核意见").fill("核对原审批与新名称，标本、方法与单位均一致")
        self.screen(review,"13-review")
        button(d,"通过并生效").click()
        d.wait_for(state="hidden")
        self.go(p,"governance")
        button(p,"院内术语学习 · 1").click()
        expect(p.get_by_role("dialog")).to_contain_text("已复用 1 项")
        d=p.get_by_role("dialog")
        d.get_by_label("检索院内术语").fill("G-B")
        d.get_by_text("查看换码审批").click()
        self.screen(p,"14-applied")
        d.get_by_role("button",name="G-B · 审批").click()
        expect(d).to_contain_text("检验换码确认")
        expect(d).to_contain_text("院内换码 · G-A → G-B")
        d.get_by_text("院内换码 · G-A → G-B").scroll_into_view_if_needed()
        self.screen(p,"15-lineage")
        v=q("GET","/standards/catalog")
        applied=next(t for t in v["items"] if t["key"]==target["key"])["active"]
        assert applied["priorCode"]=="G-A" and applied["stdCode"]=="2345-7"
        assert applied["presetId"]==v["features"]["presets"][0]["id"]
        assert applied["priorId"]==pending["revision"] and "adviceId" not in applied
        measures=q("POST","/fusion/execute",{})[0]["lisDetails"]
        assert {r["localCode"] for r in measures if r["loincCode"]=="2345-7"}=={"G-A","G-B"}
        a.ok("模拟增量接口换码、暂停、恢复、复用规则、审批及融合回读",approved=1,suggested=1,learned=1,held=1)


def main():
    os.umask(0o077)
    FILES.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fields-qa-") as tmp, sync_playwright() as pw:
        folder=Path(tmp)
        expected=tables(folder)
        server=pc.smoke.Server(shutil.which("java"),os.getenv("PILOT_QA_JAR") or pc.JAR,folder)
        browser=pw.chromium.launch(channel="chrome",headless=True)
        try:
            server.start(folder/"data")
            a=pc.Audit(server)
            data=project(a,"MIMIC-IV · 公开检验表")
            a.upload(folder/"visits.csv")
            ui=Learning(a,browser,FILES)
            try:
                owner=ui.login("operator")
                ui.fields(owner,folder)
                flow.exclude(a,{"RESULT":527})
                reviewer=ui.login("review_b")
                ui.reuse(owner,reviewer)
                request=ui.delivery(expected)
                ui.domains()
                ui.glossary(owner,reviewer)
                assert not ui.errors,ui.errors
                server.stop()
                server.start(folder/"data")
                a.login()
                assert len(a.query("GET","/standards/catalog")["features"]["vocabulary"][0]["applied"])==1
                assert a.query("GET","/audit/verify",client=a.review_a)["valid"]
                a.tid=data
                assert not a.query("GET","/standards/catalog")["features"]["vocabulary"]
                payload=a.query("POST","/exports/"+request["id"]+"/download",{},client=a.viewer)
                assert hashlib.sha256(payload).hexdigest()==request["fileHash"]
                assert a.query("GET","/audit/verify",client=a.review_a)["valid"]
                a.ok("项目隔离、重启后换码来源、导出回读与审计链通过")
            except Exception:
                if ui.last:
                    ui.last.screenshot(path=FILES/"failure.png")
                    print(ui.errors,ui.last.locator("body").inner_text()[-500:])
                raise
            (FILES/"summary.json").write_text(json.dumps(dict(tests=a.results,views=ui.pictures),ensure_ascii=False,indent=2))
            print("字段、术语与规则复用浏览器验收通过",len(ui.pictures))
        finally:
            browser.close()
            server.stop()


if __name__=="__main__":
    main()
