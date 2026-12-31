"""Exercise the isolated-project UI against a disposable Java pilot and the two public source batches."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright, expect
from project_browser import ChromeCheck, button, check_navigation, link
from project_spaces_check import pc, prepare, OUT, SCOPE, authorize, new_account

NAME = "MIMIC-IV Demo · 住院检验研究"


def nav(page, name):
    page.locator(".sidebar-nav a").filter(has_text=name).click()
    page.get_by_role("heading", name=name, exact=True).first.wait_for()


def ready(page):
    page.locator("fieldset:not([disabled])").first.wait_for()
    page.wait_for_load_state("networkidle")
    expect(page.locator("[role=alert]")).to_have_count(0)


class Workflow(ChromeCheck):
    def home(self, page):
        self.last = page
        page.goto("/research/?tab=work", wait_until="networkidle")
        page.locator(".app-content").wait_for()

    def row(self, page):
        return page.locator(".sp-list-row").filter(has_text=NAME)

    def goto(self, page, step):
        self.home(page)
        self.row(page).get_by_role("link", name=NAME).click()
        ready(page)
        nav(page, step)

    def configure(self, p):
        self.home(p)
        link(p, "＋ 新建项目").click()
        p.get_by_label("项目名称").fill(NAME)
        p.get_by_label("研究目的").fill("软件验收，核对公开样本的检验字段和记录范围。")
        for key in ("患者代号", "事件代号", "项目编码", "数值结果", "单位", "检验时间"):
            p.get_by_role("checkbox", name=key, exact=True).check()
        self.capture(p, "01-scope")
        button(p, "创建独立项目").click()
        ready(p)
        for user in ("review_a","review_b","viewer","steward","doctor"):
            p.get_by_label("选择账号").select_option(label="验收 "+user)
            if user=="doctor":
                p.get_by_label("项目岗位").select_option("RESEARCH")
            button(p, "添加成员").click()
            ready(p)
            p.get_by_text("验收 "+user, exact=True).first.wait_for()
        self.capture(p, "02-members")

    def permit(self, p):
        self.home(p)
        self.row(p).get_by_role("link",name="范围待审 →").click()
        p.get_by_label("审核意见").fill("同意本次项目的检验取数范围")
        button(p,"批准范围").click()
        ready(p)
        self.capture(p,"03-authorized")
        tid = parse_qs(urlsplit(p.url).query)["tenantId"][0]
        p.goto(f"/research/batches?tenantId={tid}&step=govern", wait_until="networkidle")
        expect(p.locator("main h1")).to_have_text("项目管理")
        expect(p.locator(".sidebar-nav [aria-current=page]")).to_have_text("项目管理")

    def navigation(self, p, viewer, previous):
        tid = parse_qs(urlsplit(p.url).query)["tenantId"][0]
        assert previous and previous != tid
        p.goto("/research/?tenantId="+previous, wait_until="networkidle")
        nav(p, "我的项目")
        directory = "**/api/research/v1/projects"
        held = []
        p.route(directory, held.append)
        with p.expect_request(directory):
            link(self.row(p), NAME).click()
        p.get_by_text("正在读取工作区…", exact=True).wait_for()
        overview = link(p.locator(".sidebar-nav"), "数据总览")
        for entry in (overview, p.locator(".sidebar-brand")):
            assert parse_qs(urlsplit(entry.get_attribute("href")).query)["tenantId"] == [tid]
        overview.click()
        expect(p.get_by_label("切换项目或科研库")).to_have_value(tid)
        held[0].continue_()
        p.unroute(directory)
        for page, route, title in [(p,"assets?step=ingest","数据接入"), (p,"assets?step=govern","数据治理"),
                                   (p,"assets?step=dataset","科研数据集"), (p,"annotation/text?old=1","项目管理"),
                                   (viewer,"tasks?step=govern","科研数据集")]:
            self.last = page
            page.goto("/research/"+route+"&tenantId="+tid, wait_until="networkidle")
            expect(page.locator("main h1").first).to_have_text(title)
            expect(page.locator(".sidebar-nav [aria-current=page]")).to_have_text([title])
            assert parse_qs(urlsplit(page.url).query)["tenantId"] == [tid]
        self.last = p
        for route in ("assets?step=govern&batchId=", "flow?step=fusion&batchId=missing"):
            p.goto("/research/"+route+"&tenantId="+tid, wait_until="networkidle")
            expect(p.get_by_role("alert")).to_contain_text("批次与当前项目或任务不符")
            expect(p.locator("fieldset button")).to_have_count(0)
        link(p,"返回当前治理任务 →").click()
        ready(p)

    def ingest(self,p,folder,review):
        self.last=p
        p.reload()
        nav(p,"数据接入")
        for name in ("stays.zip","labs.zip"):
            p.locator("input[type=file]").set_input_files(folder/name)
            button(p,"预览接入").click()
            ready(p)
            button(p,"导入批次").click()
            ready(p)
            preview=p.get_by_role("region",name="批次数据预览")
            expect(preview.locator("tbody tr")).to_have_count(5,timeout=30000)
            expect(preview).to_contain_text("关联检验 73,883" if name=="labs.zip" else "就诊次数 275")
            p.get_by_role("checkbox", name=name).check()
        self.capture(p, "04-ingest")
        for label in ("采样时刻在住院范围外","同患者且精确时刻","检验结果列均为空"):
            p.locator("button.qa-check").filter(has_text=label).click()
            p.get_by_label("处理理由").fill("对照队列仅纳入有明确住院号且结果列非空的检验")
            button(p,"申请排除并留档").click()
            ready(p)
        self.home(review)
        self.row(review).get_by_role("link",name="3 张异常单待审 →").click()
        for _ in range(3):
            review.locator("button.qa-check").filter(has_text="复核申请").first.click()
            review.get_by_label("异常复核意见").fill("核对原始入组条件，确认保留在异常清单")
            button(review,"同意排除并留档").click()
            ready(review)
        review.get_by_text("复核历史 · 3 单").wait_for()
        self.capture(review,"04-review")
        self.last=p
        button(p,"建立治理批次").click()
        p.get_by_label("治理负责人").wait_for(timeout=45000)
        ready(p)
        p.get_by_label("治理负责人").select_option(label="验收 steward")
        button(p,"转派任务").click()
        ready(p)

    def mobile(self,p,label):
        p.set_viewport_size({"width":390,"height":844})
        assert not p.get_by_role("dialog").evaluate("el=>[...el.querySelectorAll('fieldset,.drawer-body')].some(x=>x.scrollWidth>x.clientWidth+1)")
        self.capture(p,label)
        p.set_viewport_size({"width":1450,"height":960})

    def effects(self,p,before=False):
        button(p,"治理效果").click()
        d=p.get_by_role("dialog",name="治理效果")
        expect(d).to_contain_text("0.0% → "+("0.0%" if before else "67.3%"), timeout=30000)
        if before:
            expect(d.get_by_label("选择对照").locator("option:checked")).to_contain_text("建立治理批次")
            button(d,"保存当前基线").click()
            expect(d).to_contain_text("沿用基线",timeout=25000)
            expect(d.get_by_label("选择对照").locator("option")).to_have_count(2,timeout=25000)
            self.capture(p,"qa-before")
        else:
            d.get_by_label("选择对照").select_option(index=1)
            expect(d).to_contain_text("关联记录、事件或患者归属改变", timeout=25000)
            expect(d).to_contain_text("减少 49,734 条")
            with p.expect_download() as dl:
                button(d,"下载汇总 CSV").click()
            rows=list(csv.reader(io.StringIO(dl.value.path().read_text(encoding="utf-8-sig"))))
            lab=next(r for r in rows if len(r)>2 and r[2]=="STD-LAB")
            assert lab[1].startswith("基线 #") and lab[4:6]==["73883","73883"] and lab[8:13]==["73883","24149","252","100","49734"]
            assert lab[14:16]==["QC-3","QC-3"] and lab[20:]==["73883","49734","0","0"]
            checks={r[2]:r for r in rows if len(r)==len(rows[0])}
            assert checks["LAB-RANGE"][20:]==["73883","66676","0","7207"]
            assert checks["LAB-UNIT"][20:]==["73883","67394","3429","2654"]
            assert checks["LAB-UCUM"][20:]==["73883","65236","3429","3060"]
            domain = d.get_by_label("治理效果数据类型")
            domain.select_option("LIS")
            expect(d.locator(".effect-row").filter(has_text="LAB-STAY")).to_have_count(1)
            domain.select_option("PATH")
            expect(d.locator(".effect-row")).to_have_count(0)
            expect(d).to_contain_text("3 项没有对应资料")
            domain.select_option("")
            self.capture(p,"qa-effects")
            self.mobile(p,"qa-mobile-effects")
        button(d,"关闭").click()

    def compose(self,p,local):
        button(p,"起草质控规则").click()
        library=p.get_by_role("region",name="已有质控规则")
        expect(library).to_contain_text("已有规则 · 40 项",timeout=30000)
        domain=library.get_by_label("已有规则数据类型")
        for value,n in (("HIS",9),("LIS",13),("PACS",9),("EMR",6),("PATH",3)):
            domain.select_option(value)
            expect(library.locator(".qd-option")).to_have_count(n)
        domain.select_option("")
        state=library.get_by_label("已有规则状态")
        state.select_option("强制")
        expect(library.locator(".qd-option")).to_have_count(2)
        expect(library.get_by_role("link")).to_have_count(0)
        state.select_option("仅试跑")
        domain.select_option("LIS")
        library.get_by_label("已有规则分类").select_option("一致性")
        library.get_by_label("搜索已有规则").fill("LAB-STAY")
        expect(link(library,"申请启用 LAB-STAY")).to_be_visible()
        library.locator(".qd-options button").click()
        expect(library.locator(".qd-picked")).to_contain_text("通用规则")
        expect(button(library,"带入起草")).to_have_count(0)
        library.get_by_label("已有规则分类").select_option("编码规范")
        library.get_by_label("搜索已有规则").fill("LAB-UCUM")
        expect(link(library,"申请启用 LAB-UCUM")).to_be_visible()
        library.locator(".qd-options button").click()
        expect(library).to_contain_text("证据不足 3,060")
        button(library,"带入起草").click()
        expect(p.get_by_label("检查类型")).to_have_value("LAB-UCUM")
        p.get_by_label("用一句话描述检查").fill("如果检验原码 50868 缺少 LOINC 编码，就提示")
        button(p,"本机 AI 起草" if local else "用本地模板起草").click()
        expect(p.get_by_label("检查类型")).to_have_value("STD-LAB",timeout=30000)
        expect(p.get_by_label("限定检验原码")).to_have_value("50868")
        self.capture(p,"qa-draft")
        self.mobile(p,"qa-mobile-draft")
        button(p,"试跑并核对影响").click()
        d=p.get_by_role("dialog",name="质控规则试跑")
        expect(d).to_contain_text("命中 2,336 / 2,336 条",timeout=25000)
        expect(d).to_contain_text("本机模型" if local else "本地模板")
        expect(d.get_by_label("执行级别")).to_have_count(0)
        self.capture(p,"qa-preview")
        d.locator(".qa-terms a").first.click()
        expect(p.locator(".rb-table tbody tr")).to_contain_text("Anion Gap",timeout=20000)
        link(p,"返回质控试跑 →").click()
        expect(d).to_contain_text("STD-LAB@50868",timeout=30000)
        expect(d).to_contain_text("仅提示，尚未生效")
        self.mobile(p,"qa-return")
        button(d,"关闭").click()

    def batch(self,p):
        dialog=p.get_by_role("dialog",name="检验映射批量比对")
        button(p,"AI 批量比对").click()
        expect(dialog).to_contain_text("本批 49 项")
        button(dialog,"开始比对").click()
        button(dialog,"暂停比对").click()
        button(dialog,"继续比对").wait_for()
        self.capture(p,"qa-paused")
        button(dialog,"关闭").click()
        button(p,"AI 批量比对").click()
        history=dialog.get_by_label("本项目比对记录")
        history.select_option(index=1)
        button(dialog,"继续比对").wait_for()
        progress=dialog.get_by_role("progressbar").get_attribute("value")
        history.select_option("0")
        button(dialog,"开始比对").wait_for()
        history.select_option(index=1)
        expect(dialog.get_by_role("progressbar")).to_have_attribute("value",progress)
        button(dialog,"继续比对").click()
        expect(dialog).to_contain_text("已处理 49 / 49 项 · 调用模型 36 项",timeout=360000)
        expect(dialog.get_by_label("本项目比对记录").locator("option:checked")).to_contain_text("49 项完成")
        self.capture(p,"qa-compared")
        dialog.get_by_label("比对结果").select_option("待核实")
        self.mobile(p,"qa-mobile-held")
        dialog.get_by_label("比对结果").select_option("有候选")
        select=dialog.get_by_role("button",name="勾选词典一致项")
        n=int(select.inner_text().split("(")[1][:-1])
        assert 0<n<=36
        select.click()
        button(dialog,"预览送审范围").click()
        expect(dialog).to_contain_text(f"送审前核对 · {n} 项")
        self.capture(p,"qa-batch-preview")
        button(dialog,"返回选择").click()
        button(dialog,"预览送审范围").click()
        button(dialog,"确认提交独立复核").click()
        dialog.wait_for(state="hidden")
        if n<36:
            button(p,"规则试跑").click()
            button(p,"试跑当前规则").click()
            button(p,f"提交全部 {36-n} 项候选，等待独立复核").click()

    def mapping(self,p,review):
        link(p,"标准映射").click()
        button(p,"MIMIC 高频核对 · 49").click()
        p.get_by_text("优先试跑 36 项",exact=False).wait_for()
        self.capture(p,"05a-standards")
        button(p,"查看建议范围").click()
        expect(p.get_by_role("dialog")).to_contain_text("36 个词条 · 49,734 条源记录")
        button(p,"关闭").click()
        p.get_by_label("检索标准映射").fill("50931")
        button(p,"映射").click()
        dialog=p.get_by_role("dialog")
        expect(dialog).to_contain_text("OMOP 3004501")
        if os.getenv("CHECK_LOCAL_MODEL")=="1":
            button(p,"AI 比对候选").click()
            dialog.get_by_text("2345-7 候选与规则一致",exact=False).wait_for()
        self.capture(p,"05b-compare")
        dialog.get_by_role("link",name="查看",exact=False).first.click()
        p.get_by_text("限定来源",exact=False).wait_for()
        self.capture(p,"05c-origin")
        link(p,"返回标准映射").click()
        button(p,"MIMIC 高频核对 · 49").click()
        button(p,"规则试跑").click()
        if os.getenv("CHECK_LOCAL_MODEL")=="1":
            p.get_by_label("用一句话起草条件").fill("只看葡萄糖，单位 mg/dL，找能映射的项目")
            button(p,"AI 起草规则").click()
            p.get_by_text("已整理为规则草案",exact=False).wait_for()
        else:
            expect(dialog).to_contain_text("未启用模型")
            dialog.get_by_role("combobox",name="检验项目").select_option("葡萄糖")
            dialog.get_by_role("combobox",name="单位写法").select_option("mg/dL")
        button(p,"试跑当前规则").click()
        dialog.get_by_text("全部 1 项",exact=True).wait_for(state="attached")
        self.capture(p,"05d-rule")
        p.set_viewport_size({"width":390,"height":844})
        assert not dialog.evaluate("el=>[...el.querySelectorAll('fieldset,.drawer-body')].some(x=>x.scrollWidth>x.clientWidth+1)")
        self.capture(p,"05e-mobile-rule")
        p.set_viewport_size({"width":1450,"height":960})
        button(p,"重置").click()
        button(p,"试跑当前规则").click()
        expect(dialog).to_contain_text("可送审 49,734 条")
        expect(dialog).to_contain_text("待核实 · 15,819 条")
        self.capture(p,"05f-trial")
        if os.getenv("CHECK_LOCAL_MODEL")=="1":
            button(p,"关闭").click()
            self.batch(p)
        else:
            button(p,"提交全部 36 项候选，等待独立复核").click()
        dialog.wait_for(state="hidden")
        link(p,"返回项目工作台 →").click()
        ready(p)
        expect(button(p,"完成治理，进入融合")).to_be_disabled()
        self.home(review)
        self.row(review).get_by_role("link",name="36 条映射待审 →").click()
        button(review,"复核映射 36 项").click()
        if os.getenv("CHECK_LOCAL_MODEL")=="1":
            expect(review.get_by_role("dialog")).to_contain_text("比对记录 #")
        self.capture(review,"05g-review")
        review.get_by_label("复核意见").fill("逐项核对高频表、标本与单位，保留其他项目待核实")
        button(review,"通过并生效").click()
        review.get_by_role("dialog").wait_for(state="hidden")
        self.last=p
        p.reload()
        ready(p)
        expect(button(p,"完成治理，进入融合")).to_be_enabled()

    def quality(self,p,review):
        link(p,"项目映射库").click()
        button(p,"项目映射库 · 36").wait_for()
        p.get_by_label("检索标准映射").fill("50931")
        p.get_by_text("公开样本核对结果只适用于原版数据",exact=True).first.wait_for()
        self.capture(p,"05h-project-library")
        if os.getenv("CHECK_LOCAL_MODEL")=="1":
            button(p,"AI 批量比对").click()
            dialog=p.get_by_role("dialog")
            dialog.get_by_label("本项目比对记录").select_option(index=1)
            dialog.get_by_label("比对结果").select_option("已送审")
            expect(dialog).to_contain_text("已通过")
            expect(dialog).not_to_contain_text("仍需独立复核")
            expect(button(dialog,"预览送审范围")).to_have_count(0)
            self.capture(p,"qa-approved")
            button(dialog,"关闭").click()
        link(p,"返回项目工作台 →").click()
        ready(p)
        local=os.getenv("CHECK_LOCAL_MODEL")=="1"
        p.locator(".qa-check").first.wait_for()
        self.capture(p,"05i-scan")
        self.effects(p)
        self.compose(p,local)
        if local:
            p.get_by_label("治理目标").select_option("STANDARD")
            button(p,"AI 推荐规则").click()
        else:
            expect(button(p,"AI 推荐规则")).to_have_count(0)
            p.locator(".qa-check").filter(has_text="STD-LAB").click()
        dialog=p.get_by_role("dialog",name="质控规则试跑")
        if local:
            expect(dialog).to_contain_text("本机 AI 推荐", timeout=35000)
        expect(dialog).to_contain_text("事件 1")
        button(dialog,"查看全部 351 项").click()
        terms = dialog.locator(".qa-terms")
        expect(terms).to_contain_text("筛选出 351 项 · 命中 24,149 条", timeout=25000)
        expect(terms.locator("a")).to_have_count(6)
        self.capture(p,"05q-term-list")
        button(terms,"下一页").click()
        expect(terms).to_contain_text("MCHC")
        expect(terms).not_to_contain_text("Anion Gap")
        terms.get_by_label("跳转页码").fill("59")
        terms.get_by_label("跳转页码").press("Enter")
        expect(terms.locator("a")).to_have_count(3)
        p.set_viewport_size({"width":390,"height":844})
        search=terms.get_by_label("检索命中词条")
        search.fill("未找到的检验")
        expect(terms).to_contain_text("筛选出 0 项")
        search.fill("50868 meq/l")
        expect(terms).to_contain_text("筛选出 1 项 · 命中 2,336 条")
        expect(terms.locator("a")).to_have_count(1)
        assert not dialog.evaluate("el=>[...el.querySelectorAll('.drawer-body')].some(x=>x.scrollWidth>x.clientWidth+1)")
        self.capture(p,"05r-term-mobile")
        p.set_viewport_size({"width":1450,"height":960})
        terms.locator("a").first.click()
        p.locator(".rb-table tbody tr").first.wait_for()
        expect(p.locator(".rb-table tbody tr")).to_have_count(1)
        self.capture(p,"05p-term")
        link(p,"返回质控试跑 →").click()
        if local:
            expect(dialog).to_contain_text("本机 AI 推荐", timeout=25000)
        dialog.get_by_text("查看命中的接入批次").click()
        p.get_by_label("送审依据").fill("核实公开样本的编码与单位，仅启用提示")
        self.capture(p,"05j-proposal")
        p.set_viewport_size({"width":390,"height":844})
        assert not dialog.evaluate("el=>[...el.querySelectorAll('.drawer-body')].some(x=>x.scrollWidth>x.clientWidth+1)")
        self.capture(p,"05k-mobile-proposal")
        button(p,"申请启用提示").click()
        dialog.wait_for(state="hidden")
        p.locator(".qa-check").filter(has_text="待复核").first.wait_for()
        p.get_by_role("region",name="批次治理工作台").wait_for()
        expect(link(p,"查看申请 STD-LAB")).to_be_visible()
        expect(link(p,"申请启用 STD-LAB")).to_have_count(0)
        expect(button(p,"完成治理，进入融合")).to_be_disabled()
        p.locator(".qa-list").scroll_into_view_if_needed()
        self.capture(p,"05l-mobile-scan")
        self.home(review)
        self.row(review).get_by_role("link",name="1 条质控规则待审 →").click()
        ready(review)
        expect(review.locator(".qa-check").filter(has_text="待复核").first).to_be_visible()
        link(review,"查看申请 STD-LAB").click()
        review.get_by_label("审核意见").fill("已按接入批次和试跑结果复核")
        self.capture(review,"05m-quality-review")
        button(review,"通过并启用提示").click()
        review.get_by_role("dialog").wait_for(state="hidden")
        ready(review)
        if not review.locator(".qa-check").filter(has_text="已启用").count():
            button(review,"全部检查与历史").click()
        review.locator(".qa-check").filter(has_text="已启用").first.wait_for()
        p.set_viewport_size({"width":1450,"height":960})
        self.last=p
        p.reload()
        ready(p)
        if button(p,"重新核验批次").is_visible():
            button(p,"重新核验批次").click()
            ready(p)
        if not p.locator(".qa-check").filter(has_text="已启用").count():
            button(p,"全部检查与历史").click()
        p.locator(".qa-check").filter(has_text="已启用").first.click()
        p.get_by_text("变更历史",exact=False).first.click()
        expect(p.get_by_role("dialog")).to_contain_text("已通过")
        self.capture(p,"05n-quality-history")
        link(p,"处理本规则的质控工单 →").click()
        p.get_by_role("heading",name="质量校验").wait_for()
        self.capture(p,"05o-issues")
        link(p,"质控试跑与复核").click()
        ready(p)
        expect(button(p,"完成治理，进入融合")).to_be_enabled()

    def evidence(self, p, before=False):
        desk=p.get_by_role("region",name="批次治理工作台")
        def capture(label):
            desk.evaluate("el=>el.scrollIntoView({block:'start'})")
            self.capture(p, "gov-"+label)
            assert not desk.evaluate("""d=>[d,...d.querySelectorAll('.gd-split,.gd-pad,.gd-line,.gd-record,.gd-map,.gd-check')]
                .some(el=>el.scrollWidth>el.clientWidth+1)"""), label

        if before:
            button(desk,"新建质控规则").click()
            draft=p.get_by_role("dialog",name="起草质控规则")
            expect(draft).to_contain_text("试跑并核对影响")
            draft.get_by_label("已有规则状态").select_option("已启用")
            draft.get_by_label("已有规则分类").select_option("合理性")
            expect(draft.locator(".qd-option")).to_have_count(2)
            p.route("**/api/research/v1/qc/builtin*", lambda r: r.fulfill(json={"code":503,"message":"试跑服务暂不可用"}), times=1)
            link(draft,"申请停用 WS445-TIME-001").click()
            trial=p.get_by_role("dialog",name="质控规则试跑")
            expect(trial.get_by_role("alert")).to_contain_text("试跑服务暂不可用",timeout=30000)
            button(trial,"重试").click()
            expect(trial).to_contain_text("已启用 · 严重",timeout=30000)
            expect(button(trial,"申请停用严重")).to_be_disabled()
            button(trial,"关闭").click()
            expect(desk.locator(".qd-state .qd-action")).to_have_count(38)
            kind=desk.get_by_label("质控数据类型")
            kind.select_option("LIS")
            expect(desk.locator(".gd-name")).to_have_count(13)
            expect(desk.locator(".gd-chips")).to_contain_text("仅试跑 11")
            link(desk,"申请启用 LAB-STAY").click()
            expect(trial).to_contain_text("通用规则，仅提示",timeout=30000)
            expect(trial.get_by_label("执行级别")).to_have_count(0)
            p.set_viewport_size({"width":320,"height":850})
            assert trial.locator(".drawer-body").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
            p.set_viewport_size({"width":1450,"height":960})
            button(trial,"关闭").click()
            kind.select_option("")
            desk.locator(".gd-check").filter(has_text="LOINC-UNIT-008").locator(".gd-name").click()
            capture("01-rules")
            button(desk,"跳过明细").click()
            expect(desk).to_contain_text("73,883 条 · 跳过记录")
            button(desk,"返回质控规则").click()
            link(desk,"试跑与变更").click()
            trial=p.get_by_role("dialog",name="质控规则试跑")
            trial.wait_for()
            self.capture(p,"gov-02-builtin")
            button(trial,"关闭").click()
            button(desk,"执行并留存").click()
            expect(desk).to_contain_text("历史执行 #", timeout=30000)
            expect(desk.locator(".qd-action")).to_have_count(0)
            button(desk,"返回当前").click()
            ready(p)
            return

        button(desk,"映射规则").click()
        expect(desk).to_contain_text("49,734 / 73,883 行")
        capture("03-map")
        basis=desk.locator(".gd-plans button").filter(has_text="LOINC@2.83-MIMIC-IV-2.2")
        basis.click()
        expect(desk).to_contain_text("当前筛选 36 项 · 49,734 行")
        basis.click()
        expect(desk).to_contain_text("49,734 / 73,883 行")
        q=desk.get_by_label("检索本批词条")
        q.fill("50931")
        button(desk,"查询").click()
        expect(desk).to_contain_text("1 项 · 2,304 行")
        desk.locator(".gd-map .gd-name").first.click()
        dialog=p.get_by_role("dialog",name="映射依据与历史")
        expect(dialog).to_contain_text("2345-7")
        self.capture(p,"gov-04-basis")
        button(dialog,"查看 2,304 条记录").click()
        expect(desk).to_contain_text("2,304 条 · 词条记录")
        desk.locator("button.gd-record").first.click()
        trace=p.get_by_role("dialog",name="记录追溯")
        expect(trace.locator("section")).to_have_count(4)
        expect(trace).to_contain_text("2345-7")
        expect(trace).to_contain_text("查看本项目完整就诊")
        self.capture(p,"gov-05-trace")
        self.mobile(p,"gov-06-mobile-trace")
        button(trace,"关闭").click()
        button(desk,"返回映射规则").click()
        expect(q).to_have_value("50931")
        q.clear()
        expect(desk).to_contain_text("当前筛选 387 项")
        button(desk,"新建规则与试跑").click()
        lab=p.get_by_role("dialog")
        lab.get_by_role("combobox",name="检验项目").select_option("葡萄糖")
        lab.get_by_role("combobox",name="单位写法").select_option("mg/dL")
        button(lab,"试跑当前规则").click()
        lab.get_by_text("保存为项目映射规则").click()
        lab.get_by_label("映射规则名称").fill("血糖单位核查")
        button(lab,"保存规则模板").click()
        expect(lab).to_contain_text("保存成功")
        button(lab,"关闭").click()
        desk.locator(".gd-plans button").filter(has_text="血糖单位核查").click()
        button(lab,"停用模板，保留历史").click()
        button(lab,"确认停用此模板").click()
        expect(lab).not_to_contain_text("确认停用此模板")
        button(lab,"关闭").click()
        desk.get_by_label("映射试跑记录").select_option(index=1)
        expect(desk).to_contain_text("试跑时匹配")
        capture("07-trial")
        button(desk,"治理前后对比").click()
        desk.get_by_label("查看范围").select_option("changed")
        expect(desk).to_contain_text("49,734 条 · 有治理变化")
        delta=desk.locator(".gd-effects>div").filter(has_text="LOINC")
        expect(delta).to_contain_text("73,883")
        expect(delta).to_contain_text("24,149")
        delta.get_by_role("button",name="已消除",exact=False).click()
        expect(desk).to_contain_text("49,734 条 · 已消除")
        button(desk,"治理前后对比").click()
        desk.get_by_label("查看范围").select_option("changed")
        expect(desk).to_contain_text("49,734 条 · 有治理变化")
        capture("08-compare")
        for width in (1024,768,390,320):
            p.set_viewport_size({"width":width,"height":844})
            capture("09-compare-"+str(width))
        button(desk,"质控规则").click()
        capture("10-mobile-rules")
        p.set_viewport_size({"width":1450,"height":960})
        desk.locator(".gd-tabs button").filter(has_text="执行历史").click()
        capture("11-history")
        desk.locator("button.gd-run").filter(has_text="手动执行").last.click()
        expect(desk).to_contain_text("历史执行 #", timeout=30000)
        expect(desk).to_contain_text("覆盖 0 条记录")
        button(desk,"映射规则").click()
        expect(desk).to_contain_text("已生效 0 / 387 项")
        expect(button(desk,"新建规则与试跑")).to_have_count(0)
        button(desk,"返回当前").click()
        expect(desk).to_contain_text("49,734 / 73,883 行", timeout=30000)
        button(desk,"质控规则").click()
        desk.locator(".gd-check").filter(has_text="LAB-UCUM").locator(".gd-name").click()
        button(desk,"查看命中明细").click()
        expect(desk).to_contain_text("2,158 条 · 命中记录")
        capture("12-hits")
        desk.locator(".qd-outcomes button").filter(has_text="不适用").click()
        desk.locator(".qd-tips button").filter(has_text="无量纲").click()
        button(desk,"项目分布").click()
        expect(desk.locator("button.qd-line")).to_have_count(3)
        desk.locator("button.qd-line").filter(has_text="51237").first.click()
        expect(desk.locator("button.qd-line").first).to_contain_text("EMPI_")
        desk.locator("button.qd-line").first.click()
        desk.locator("button.gd-record").first.click()
        expect(p.locator(".qd-origin")).to_contain_text("51237",timeout=25000)
        button(p.get_by_role("dialog",name="记录追溯"),"关闭").click()
        button(desk,"返回质控规则").click()
        expect(desk.locator(".gd-side")).to_contain_text("UCUM")
        desk.get_by_role("button",name="检验缺少有效格式的 LOINC 编码 未命中 49734 条",exact=True).click()
        expect(desk).to_contain_text("49,734 条 · 未命中记录")
        desk.get_by_label("检索本批记录").fill("50931")
        button(desk,"查询").click()
        expect(desk).to_contain_text("当前筛选 2,304 条 / 共 49,734 条")
        button(desk,"清除筛选").click()
        expect(desk.get_by_label("检索本批记录")).to_have_value("")
        capture("12-missed")
        batch=desk.get_by_label("选择治理范围")
        current=batch.input_value()
        batch.select_option(label="接入 · labs.zip")
        expect(desk).to_contain_text("1 个来源", timeout=30000)
        expect(desk).to_contain_text("387 词条")
        button(desk,"数据追溯").click()
        expect(desk).to_contain_text("检验")
        desk.locator(".gd-source summary").click()
        capture("13-source")
        batch.select_option(current)
        expect(desk).to_contain_text("2 个来源", timeout=30000)

    def work(self,p,review):
        self.home(p)
        p.get_by_role("heading",name="我的任务").wait_for()
        self.row(p).get_by_role("link",name="待治理 →").click()
        button(p,"开始治理").click()
        ready(p)
        p.get_by_role("region",name="批次治理工作台").wait_for()
        button(p,"核对事件清单").click()
        button(p,"查看档案").first.wait_for()
        self.capture(p, "05-governance")
        self.effects(p,before=True)
        self.evidence(p, before=True)
        self.mapping(p, review)
        self.quality(p, review)
        self.evidence(p)
        button(p,"完成治理，进入融合").click()
        ready(p)
        p.get_by_text("73,883", exact=True).wait_for()
        self.capture(p, "06-fusion")
        p.get_by_label("融合说明").fill("共 275 次住院，252 次含有关联检验")
        button(p,"提交统一复核").click()
        ready(p)

    def review(self,p):
        self.home(p)
        self.row(p).get_by_role("link", name="统一复核 →").click()
        p.get_by_label("复核意见").fill("复核检验与住院关联数量通过")
        button(p,"统一复核通过").click()
        ready(p)
        self.capture(p, "07-reviewed")
        toggle = p.get_by_text("来源批次和处理记录",exact=True)
        with p.expect_response(lambda r:r.url.split("?")[0].endswith("/projects/history") and r.status==200):
            toggle.click()
        expect(p.locator(".pc-history")).to_contain_text("复核检验与住院关联数量通过")
        toggle.click()
        expect(p.locator(".pc-history")).to_have_count(0)

    def stays(self,p):
        # This fixture has no LOINC grant. Select the authorized local code without a label hint.
        field=p.get_by_label("检验项目",exact=True)
        field.fill("50931")
        expect(button(p,"试算葡萄糖示例")).to_have_count(0)
        p.get_by_label("来源编码与单位").select_option(index=1)
        p.get_by_label("下限（含）",exact=True).fill("120")
        button(p,"预览住院队列").click()
        result=p.get_by_role("region",name="住院筛选结果")
        expect(result.locator(".st-counts strong")).to_have_text(["275 次住院","119 次住院","104 次住院","52 次住院"])
        expect(result.locator("summary")).to_contain_text("275 → 246 → 239 → 223 → 119")
        result.locator(".st-hint>.btn-link").click()
        expect(result.locator(".st-filters>span")).to_have_text("17 次住院")
        result.locator("button.st-record").first.click()
        d=p.get_by_role("dialog",name="住院入组依据")
        expect(d.locator(".chosen")).to_contain_text("不符合数值条件")
        expect(d).not_to_contain_text("2345-7")
        expect(d.locator(".unused").get_by_text("符合数值条件",exact=True).first).to_be_visible()
        self.mobile(p,"08-stay-proof")
        button(d,"关闭").click()
        result.get_by_label("对照方法").select_option("last")
        sides=result.locator(".st-sides button")
        expect(sides).to_have_text(["仅当前入组 15 次","两者都入组 104 次","仅对照入组 15 次","都未入组 141 次"])
        sides.nth(2).click()
        expect(result.locator(".st-filters>span")).to_have_text("15 次住院")
        result.locator("button.st-record").first.click()
        expect(d.locator(".st-alt")).to_contain_text("末次有效值")
        expect(d.locator(".st-alt")).to_contain_text("取值符合条件")
        expect(d).not_to_contain_text("2345-7")
        button(d,"关闭").click()
        result.locator("button.st-unknown").click()
        expect(result.locator(".st-filters>span")).to_have_text("52 次住院")
        result.get_by_label("按判定原因筛选").select_option("noLabs")
        expect(result.locator(".st-filters>span")).to_have_text("23 次住院")
        p.get_by_label("住院名单名称").fill("入院 24 小时 · 软件验收")
        button(p,"保存全部符合的 119 次住院").click()
        expect(p.locator(".st-choices b")).to_have_text(["119 行","1,339 行","43,443 行"],timeout=30000)
        button(p,"查看名单").click()
        p.get_by_role("button",name="看依据",exact=True).first.click()
        expect(d).to_contain_text("取值符合条件")
        button(d,"关闭").click()
        p.locator(".st-choices button").first.click()
        button(p,"预览取数").click()
        expect(p.get_by_text("119 行",exact=True)).to_have_count(2)
        expect(p.locator(".sp-divider .sp-scroll tbody tr")).to_have_count(10)
        ready(p)
        self.capture(p,"08-stay-preview")

    def extract(self,p):
        self.home(p)
        self.row(p).get_by_role("link",name="科研取数 →").click()
        self.stays(p)
        button(p,"通用筛选").click()
        p.get_by_label("项目编码",exact=True).fill("50931")
        p.get_by_label("单位",exact=True).fill("mg/dL")
        p.get_by_label("数值下限（含）").fill("120")
        button(p,"预览入组").click()
        p.get_by_text("87 人 · 192 次事件 · 1,209 条命中记录").wait_for()
        p.get_by_label("名单名称",exact=True).fill("葡萄糖达标事件 · 软件验收")
        button(p,"保存入组名单").click()
        ready(p)
        button(p,"查看名单").click()
        p.get_by_text("名单明细", exact=False).wait_for()
        button(p,"收起名单").click()
        p.get_by_label("记录范围").select_option("hit")
        p.get_by_label("时间范围").select_option("event")
        for field in ("项目编码","数值结果","单位","事件代号"):
            p.get_by_role("checkbox",name=field,exact=True).check()
        button(p,"预览取数").click()
        ready(p)
        p.get_by_text("1,209 行",exact=True).wait_for()
        p.get_by_label("数据集名称").fill("住院检验明细")
        p.get_by_label("版本号").fill("v1")
        self.capture(p, "08-preview")
        button(p,"确认并冻结版本").click()
        ready(p)
        button(p,"查看数据").click()
        p.get_by_text("版本内容 · 1,209 行").wait_for()
        button(p,"下一页").click()
        p.get_by_text("2 / 81",exact=False).wait_for()
        self.capture(p,"09-data")
        p.set_viewport_size({"width":390,"height":844})
        self.capture(p,"10-mobile")
        nav(p,"科研取数")
        self.capture(p,"11-mobile-extraction")

    def publish(self,p):
        self.home(p)
        self.row(p).get_by_role("link", name="版本待审 →").click()
        p.get_by_label("发布意见").fill("已核对字段和受控范围")
        button(p,"发布本版").click()
        ready(p)
        button(p,"撤回本版").wait_for()
        self.capture(p, "12-published")

    def request(self,p):
        self.home(p)
        self.row(p).get_by_role("link",name="查看已发布版本 →").click()
        button(p,"查看数据").click()
        p.get_by_text("版本内容 · 1,209 行").wait_for()
        link(p,"申请导出").click()
        p.get_by_label("导出用途").fill("公开样本数据核对")
        button(p,"提交双审").click()
        ready(p)
        p.get_by_text("待初审",exact=False).wait_for()
        self.capture(p, "13-requested")

    def approve(self,p,stage):
        self.home(p)
        self.row(p).get_by_role("link",name="导出待审 →").click()
        p.get_by_label("操作意见").fill("审核通过")
        button(p, stage+"通过").click()
        ready(p)
        self.capture(p,"14-"+stage)

    def aliases(self,p,review):
        from mapping_cases import ingest
        a=self.audit
        a.login()
        a.tid=a.query("POST","/projects",dict(title="院内检验别名 · 合成测试",goal="验证人工复核",scope=SCOPE))["tenantId"]
        authorize(a,{"review_a":"REVIEW"})
        ingest(a)
        for action in ("退回","通过并生效"):
            self.go(p,self.base+"/research/governance?tenantId="+a.tid)
            p.get_by_label("检索标准映射").fill("葡萄糖测定")
            p.get_by_text("建议核对别名",exact=False).wait_for()
            basis="合成目录第一版，名称及标本核对一致"
            if action=="退回":
                button(p,"AI 批量比对").click()
                d=p.get_by_role("dialog")
                d.get_by_role("checkbox",name="允许本机核对院内别名").check()
                button(d,"开始比对").click()
                d.get_by_role("checkbox",name="S2 · 葡萄糖测定").check()
                expect(button(d,"预览送审范围")).to_be_disabled()
                d.get_by_label("别名独立依据").fill(basis)
                self.capture(p,"16-alias-"+action)
                button(d,"预览送审范围").click()
                expect(d).to_contain_text(basis)
                button(d,"确认提交独立复核").click()
            else:
                button(p,"查看这项").click()
                button(p,"用本机模型查找别名").click()
                p.get_by_label("独立核对依据").fill(basis)
                self.capture(p,"16-alias-"+action)
                button(p,"预览别名映射").click()
                button(p,"提交复核").click()
            p.get_by_role("dialog").wait_for(state="hidden")
            self.home(review)
            review.locator(".sp-list-row").filter(has_text="院内检验别名").get_by_role("link",name="1 条映射待审 →").click()
            button(review,"复核").click()
            expect(review.get_by_role("dialog")).to_contain_text("来自本机别名建议")
            review.get_by_label("复核意见").fill("回查合成检验字典和单位")
            button(review,action).click()
            review.get_by_role("dialog").wait_for(state="hidden")
            self.capture(review,"17-"+action)
        t=next(t for t in a.query("GET","/standards/catalog")["items"] if t["localCode"]=="S2")
        assert [v["status"] for v in t["history"]]==["REJECTED","APPROVED"]
        assert t["active"]["stdCode"]=="2345-7"
        self.knowledge(p,review,t)
        assert a.query("GET","/audit/verify",client=a.review_a)["valid"]

    def knowledge(self,p,review,seed):
        a=self.audit
        q=a.query
        start=next(s["watermark"] for s in q("GET","/feeds")["sources"] if s["name"]=="CSV")
        for i,unit in enumerate(("mg/dL","mmol/L"),start+1):
            header=",".join(q("GET","/feeds")["extended"])
            row=f"{i},LIS,UPSERT,L{i},H1,P1,2026-04-04,,S2,葡萄糖测定,10,{unit},2026-04-04T08:30:00Z,血清,,,,,,"
            body=dict(source="CSV",csv=header+"\n"+row)
            check=q("POST","/feeds/preview",body)
            q("POST","/feeds/run",dict(body,token=check["token"]))
        self.go(p,self.base+"/research/governance?scope=knowledge&tenantId="+a.tid)
        expect(p.locator(".rb-table")).to_contain_text("单位不同")
        self.capture(p,"18-library")
        button(p,"跨批试跑").click()
        button(p,"试跑当前规则").click()
        dialog=p.get_by_role("dialog")
        expect(dialog).to_contain_text("可送审 1 条")
        expect(dialog).to_contain_text("单位不同")
        self.capture(p,"19-library-trial")
        button(p,"提交全部 1 项候选，等待独立复核").click()
        dialog.wait_for(state="hidden")
        self.home(review)
        review.locator(".sp-list-row").filter(has_text="院内检验别名").get_by_role("link",name="1 条映射待审 →").click()
        button(review,"复核").click()
        review.get_by_text("查看原审核记录").click()
        expect(review.get_by_role("dialog")).to_contain_text("合成目录第一版")
        review.get_by_label("复核意见").fill("复查标本、方法、来源和原审核记录")
        self.capture(review,"20-library-review")
        button(review,"通过并生效").click()
        review.get_by_role("dialog").wait_for(state="hidden")
        p.reload()
        p.set_viewport_size({"width":390,"height":844})
        p.get_by_text("引用项目映射并经复核",exact=False).first.wait_for()
        p.locator(".rb-table").scroll_into_view_if_needed()
        self.capture(p,"21-library-mobile")
        terms=[t for t in q("GET","/standards/catalog")["items"] if t["localCode"]=="S2"]
        assert len(terms)==3 and sum(bool(t.get("active")) for t in terms)==2
        active=next(t["active"] for t in terms if t["knowledge"]["state"]=="LINKED")
        assert active["priorId"]==seed["active"]["id"] and "adviceId" not in active

    def revoke_member(self,worker,tid):
        p=self.last=self.browser.new_page(base_url=self.base,storage_state=worker.context.storage_state())
        p.goto("/research/?tenantId="+tid,wait_until="networkidle")
        expect(p.locator(".app-topbar")).to_contain_text("治理人员")
        owner=self.audit.operator
        space=owner.study("GET","/projects",workspace=tid)["space"]
        uid=next(m["id"] for m in space["members"] if m["duty"]=="GOVERN")
        with p.expect_response(lambda r:r.url.endswith("/dashboard") and r.status==403):
            owner.study("POST","/projects/member",dict(projectId=space["id"],revision=space["revision"],
                        userId=uid,duty="REMOVE"),workspace=tid)
            button(p,"刷新").click()
        expect(p.locator("main [role=alert]")).to_contain_text("不是此项目成员")
        expect(p.get_by_label("切换项目或科研库")).to_have_value("")
        expect(p.locator(f'option[value="{tid}"], .app-sidebar a[href*="{tid}"]')).to_have_count(0)
        expect(p.locator(".app-topbar")).not_to_contain_text("治理人员")
        nav(p,"我的项目")
        expect(self.row(p)).to_have_count(0)
        p.close()

    def trace_issue(self,p,folder):
        a=self.audit
        a.new("跨批次质控")
        his=a.upload(folder/"stays.zip")["batchId"]
        lis=a.upload(folder/"labs.zip")["batchId"]
        q=a.query
        q("POST","/qc/rules",dict(enabled=True,ruleCode="STD-LAB",severity="WARNING",
                                  expectedVersion=q("GET","/qc/preview")["version"]))
        batch=next(i["id"] for i in q("GET","/batches")["items"] if i["step"]=="govern" and i["sources"]==[his])
        self.go(p,self.base+f"/research/quality?tenantId={a.tid}&batchId={batch}&rule=STD-LAB")
        issue=link(p,"核对映射").first
        term=parse_qs(urlsplit(issue.get_attribute("href")).query)["term"]
        issue.click()
        row=p.locator(".rb-table tbody tr")
        expect(row).to_have_count(1,timeout=15000)
        expect(row.locator('[data-field="来源"] small')).to_have_text(lis)
        href=row.locator('[data-field="源记录"] a').get_attribute("href")
        assert parse_qs(urlsplit(href).query)["term"]==term
        link(p,"返回质控工单 →").click()
        expect(p.get_by_label("工单规则")).to_have_value("STD-LAB")
        assert parse_qs(urlsplit(p.url).query)["batchId"]==[batch]

    def retry_panels(self, p):
        for name, endpoint in (("来源对账与补采","intake/manifest"), ("院内增量","feeds"),
                               ("异常复核","intake/issues"), ("独立资料","intake/inspect")):
            url = "**/api/research/v1/" + endpoint + "*"
            p.route(url, lambda r: r.fulfill(json={"code":503,"message":"清单暂不可用"}), times=1)
            nav(p, name)
            expect(p.get_by_role("alert")).to_contain_text("清单暂不可用")
            with p.expect_response(url) as response:
                button(p, "刷新").first.click()
            assert response.value.ok
            ready(p)
            expect(p.locator(".sidebar-nav [aria-current=page]")).to_have_text([name])

    def scenario(self,folder):
        owner,a,b,viewer,worker,doctor=[self.login(k) for k in ("operator","review_a","review_b","viewer","steward","doctor")]
        owner.get_by_role("heading",name="数据总览",exact=True).wait_for()
        previous = owner.get_by_label("切换项目或科研库").input_value()
        self.configure(owner)
        self.permit(a)
        self.ingest(owner,folder,a)
        self.navigation(owner,viewer,previous)
        check_navigation(owner, ["数据总览", "数据浏览", "数据接入", "来源对账与补采", "院内增量",
                                 "数据治理", "异常复核", "数据融合", "独立资料", "科研取数",
                                 "科研数据集", "发布与导出", "项目管理", "我的项目", "我的任务", "历史科研库", "新建项目"])
        self.retry_panels(owner)
        self.work(worker,b)
        self.review(a)
        self.extract(doctor)
        self.publish(a)
        self.request(viewer)
        self.approve(a,"初审")
        self.approve(b,"复审")
        self.last=viewer
        viewer.reload()
        with viewer.expect_download() as download:
            button(viewer,"下载文件").click()
        data=download.value.path().read_bytes()
        with pc.ZipFile(pc.io.BytesIO(data)) as z:
            manifest=json.loads(z.read("manifest.json"))
            assert manifest["records"]==1209 and len(manifest["fields"])==4
            assert hashlib.sha256(z.read("records.jsonl")).hexdigest()==manifest["jsonl"]
        ready(viewer)
        self.capture(viewer,"15-downloaded")
        viewer.set_viewport_size({"width":390,"height":844})
        check_navigation(viewer, ["数据总览", "科研数据集", "发布与导出"])
        for title in ("数据治理","独立资料","异常复核","院内增量","来源对账与补采"):
            expect(viewer.locator(".sidebar-nav")).not_to_contain_text(title)
        self.revoke_member(worker,parse_qs(urlsplit(viewer.url).query)["tenantId"][0])
        self.trace_issue(owner,folder)
        if os.getenv("CHECK_LOCAL_MODEL")=="1":
            self.aliases(owner,a)
        assert not self.errors,self.errors[:4]
        print("分角色浏览器验收通过",len(self.pictures),flush=True)


def main():
    os.umask(0o077)
    out=OUT/("isolated-browser" if os.getenv("CHECK_LOCAL_MODEL")=="1" else "offline-browser")
    with tempfile.TemporaryDirectory(prefix="spaces-browser-") as tmp, sync_playwright() as pw:
        folder=Path(tmp)
        prepare(folder)
        server=pc.smoke.Server(shutil.which("java"),os.getenv("PILOT_QA_JAR") or pc.JAR,folder)
        browser=pw.chromium.launch(channel="chrome",headless=True)
        try:
            server.start(folder/"data")
            audit=pc.Audit(server)
            admin=pc.smoke.Client(server.base)
            admin.call("POST","/auth/login",dict(username="bootstrap",password=audit.password))
            for username in ("doctor","steward"):
                new_account(audit,admin,username)
            ui=Workflow(audit,browser,out)
            try:
                ui.scenario(folder)
            except Exception:
                if ui.last:
                    ui.last.screenshot(path=out/"failure.png")
                    print(ui.last.url,ui.last.locator("body").inner_text()[:650],ui.errors[:4])
                raise
        finally:
            browser.close()
            server.stop()


if __name__=="__main__":
    main()
