"""End-to-end Chrome flows for the project console, restricted to isolated public fixtures."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from playwright.sync_api import sync_playwright, expect
from project_check import pc, workflow, OUT, REASON, old_project


def button(page, text):
    return page.get_by_role("button",name=text,exact=True)


def link(page, text):
    return page.get_by_role("link",name=text,exact=True)


def check_navigation(page, names):
    menu = page.locator(".sidebar-nav")
    original = menu.element_handle()
    layout = """el => [...el.children].map(item => [item.textContent.trim(), item.offsetLeft,
      item.offsetTop, item.offsetWidth, item.offsetHeight])"""
    expected = menu.evaluate(layout)
    tenant = parse_qs(urlsplit(page.url).query)["tenantId"]
    for name in names:
        link(menu, name).click()
        expect(page.locator("main h1, .breadcrumb-current").first).to_have_text(name)
        expect(menu.locator("[aria-current=page]")).to_have_text([name])
        assert menu.evaluate("(el, first) => el === first", original), name
        assert menu.evaluate(layout) == expected, name
        assert parse_qs(urlsplit(page.url).query)["tenantId"] == tenant, name


class ChromeCheck:
    def __init__(self, audit, browser, out):
        self.base = audit.server.base.split("/api/")[0]
        assert self.base.startswith("http://127.0.0.1:") and not self.base.endswith(":8087")
        self.audit, self.browser, self.out = audit, browser, out
        self.tid = audit.tid
        self.out.mkdir(exist_ok=True, parents=True)
        self.errors = []
        self.pictures = []
        self.last = None

    def login(self, name):
        page=self.browser.new_page(base_url=self.base,viewport={"width":1450,"height":960}, locale="zh-CN")
        page.set_default_timeout(25000)
        page.on("pageerror",lambda e:self.errors.append(str(e)[:130]))
        page.on("request",lambda r:self.errors.append("external request") if r.url.startswith("http")
                and not r.url.startswith(self.base+"/") else None)
        page.goto("/",wait_until="networkidle")
        page.get_by_label("账号",exact=True).fill(name)
        page.get_by_label("密码",exact=True).fill(self.audit.password)
        button(page,"登录").click()
        button(page,"退出登录").wait_for()
        page.on("response",lambda r:self.errors.append((r.status,r.url.split("?")[0]))
                if r.status>=400 and not (r.status==401 and r.url.endswith("/auth/me")) else None)
        page.on("console",lambda m:self.errors.append(m.text[:130]) if m.type=="error" else None)
        return page

    def go(self,p,route):
        self.last=p
        address=route if route.startswith(self.base+"/") else "/research/"+route+"?tenantId="+self.tid
        p.goto(address,wait_until="domcontentloaded")
        p.locator(".app-content").wait_for()
        p.wait_for_load_state("networkidle")

    def capture(self,p,label):
        self.last=p
        p.wait_for_load_state("networkidle")
        dims=p.evaluate("""() => [document.documentElement,document.querySelector('.app-content'),
          ...document.querySelectorAll('.pc,.pc-card,dialog[open],.pc-toolbar,.pc-header,.pc-metrics,.pc-split')]
          .filter(el=>el && el.scrollWidth>el.clientWidth+1).map(el=>[el.className,el.scrollWidth,el.clientWidth])""")
        p.screenshot(path=self.out/(label+".png"))
        assert not dims, (label,dims)
        assert not p.locator("[role=alert]:visible").count(), label
        self.pictures.append(label)
        print("页面通过",label,flush=True)

    def confirm(self,p,action,message=REASON):
        self.last=p
        form=p.locator("dialog[open].pc-dialog")
        if form.locator("textarea[name=comment]").count():
            form.locator("textarea[name=comment]").fill(message)
        button(form,"确认"+action).click()
        form.wait_for(state="hidden")
        p.locator(".pc[aria-busy=false]").wait_for()

    def approval(self,p,action):
        self.last=p
        button(p,action).click()
        self.confirm(p,action)
        p.locator(".pc-inspector .pc-badge").get_by_text("已通过" if action=="复核通过" else "已退回",exact=True).wait_for()

    def run(self):
        project="多模态原件核验"
        dataset=self.audit.query("GET","/datasets")[0]["datasetId"]
        old_project(self.audit,dataset,project,"2030-09-30")
        op=self.login("operator")
        initial_requests=[]
        op.on("request", lambda r:initial_requests.append(r.url.split("?")[0]))
        self.go(op,"projects")
        assert not any(url.endswith("/bootstrap") for url in initial_requests), "项目总览不得拉取全库明细"
        self.capture(op,"01-libraries")
        check_navigation(op, ["数据总览", "数据浏览", "项目管理"])
        expect(button(op,"用此版本立项")).to_have_count(0)
        expect(op.locator(".pc-project-row.pc-row",has_text=project)).to_contain_text("30")
        link(op,"数据资产中心").click()
        op.locator(".pc-asset-steps button",has_text="科研数据集").click()
        op.locator(".pc-inspector").wait_for()
        self.capture(op,"02-versions")
        expect(button(op,"用此版本立项")).to_have_count(0)
        self.go(op,"projects")
        op.locator(".pc-project-row.pc-row",has_text=project).click()
        form=op.locator("dialog[open].pc-dialog")
        assert not op.get_by_text("标注",exact=False).count()
        self.capture(op,"03-restored")
        op.get_by_role("heading",name=project,exact=True).wait_for()
        project_url=op.url
        pid=parse_qs(urlsplit(project_url).query)["projectId"][0]
        button(op,"编辑项目").click()
        form.locator("input[name=due]").fill("2030-10-01")
        self.confirm(op,"编辑项目")
        expect(op.locator(".pc-subtitle")).to_contain_text("2030-10-01")
        for trigger, action in (("暂停","暂停项目"),("继续项目","继续项目")):
            button(op,trigger).click()
            self.confirm(op,action)
        link(op,"查看当前任务").click()
        button(op,"开始任务").click()
        button(op,"提交复核").wait_for()
        job_url=op.url
        for tool in ("查看脱敏","核对质控","核对融合"):
            link(op,tool).click()
            expect(op.locator(".scope-bar")).to_contain_text("30 个融合事件",timeout=15000)
            link(op,"返回任务").click()
            button(op,"提交复核").wait_for()
        self.capture(op,"04-governance-job")
        button(op,"提交复核").click()
        self.confirm(op,"提交复核")
        first=self.login("review_a")
        self.go(first,job_url)
        first.locator(".pc-inspection .pc-kind").first.wait_for()
        button(first,"查看档案").first.click()
        drawer=first.get_by_role("dialog",name="360度多模态临床事件档案")
        drawer.wait_for()
        assert not button(drawer,"提交黄金归档").count()
        drawer.locator(".drawer-header button").last.click()
        drawer.wait_for(state="hidden")
        self.capture(first,"05-review")
        self.approval(first,"退回修改")
        self.go(op,job_url)
        button(op,"重新处理").click()
        button(op,"提交复核").click()
        self.confirm(op,"提交复核")
        self.go(first,job_url)
        self.approval(first,"复核通过")
        self.go(op,project_url)
        button(op,"冻结交付版本").wait_for()
        assert not op.get_by_text("标注",exact=False).count()
        self.capture(op,"06-reviewed")
        link(op,"治理与融合工作台 →").click()
        expect(op.locator(".pc-desks article")).to_have_count(3)
        expect(op.locator(".pc-desks")).to_contain_text("22 页切片或图像")
        self.capture(op,"07-workbench")
        link(op.locator(".pc-desks"),"数据融合").click()
        expect(op.locator(".scope-bar")).to_contain_text("30 个融合事件")
        assert "projectId="+pid in op.url
        for nav in ("质量校验","隐私保护","数据融合"):
            link(op.locator(".sidebar-nav"),nav).click()
            expect(op.locator(".scope-bar")).to_contain_text("30 个融合事件")
            assert "projectId="+pid in op.url
        self.go(op, self.base+f"/research/quality?tenantId={self.tid}&projectId={pid}")
        expect(op.locator(".scope-bar")).to_contain_text("30 个融合事件")
        self.go(op,project_url)
        link(op,"任务中心").click()
        expect(op.locator(".pc-task-cols.pc-row")).to_have_count(1)
        self.capture(op,"08-jobs")
        self.go(op,project_url)
        button(op,"冻结交付版本").click()
        form.locator("input[name=confirm]").check()
        self.confirm(op,"冻结交付版本")
        link(op,"前往发布审核").wait_for()
        self.capture(op,"10-ready")
        self.release(first,op,project_url,project)
        self.go(op,project_url)
        expect(op.locator(".pc-phase .pc-badge")).to_have_text("已交付")
        self.capture(op,"11-delivered")
        link(op,"查看与对比 →").click()
        button(op,"对比当前版本").click()
        expect(op.locator(".pc-preview")).to_contain_text("新增 0 · 移除 0 · 分组变化 0")
        self.capture(op,"12-assets")
        link(op,"治理与融合工作台").click()
        op.locator(".pc-desks").wait_for()
        self.capture(op,"13-workbench")
        self.responsive(op,project_url)
        button(op,"归档项目").click()
        self.confirm(op,"归档项目")
        link(op,"← 全部项目").click()
        button(op,"已归档").click()
        op.locator(".pc-project-row.pc-row",has_text=project).click()
        button(op,"恢复项目").click()
        self.confirm(op,"恢复项目")
        expect(op.locator(".pc-phase .pc-badge")).to_have_text("已交付")
        board=self.audit.query("GET","/projects")
        target=next(p for p in board["projects"] if p["id"]==pid)
        assert target["ready"] and target["stage"]=="DELIVERED" and len(target["tasks"])==1
        assert self.audit.query("GET","/audit/verify",client=self.audit.review_b)["valid"]
        assert not self.errors,self.errors
        (self.out/"result.json").write_text(json.dumps(dict(views=self.pictures,stage=target["stage"],
          members=target["eligible"],tasks=len(target["tasks"]),audit=True,errors=self.errors),ensure_ascii=False,indent=2))

    def release(self,first,op,project_url,project):
        self.go(first,project_url)
        link(first,"前往发布审核").click()
        expect(first.get_by_label("项目交付范围")).to_contain_text(project)
        button(first,"审核并发布").click()
        first.locator(".release-confirm textarea").fill(REASON)
        button(first,"确认审核并发布科研库").click()
        button(first,"撤回科研库发布").or_(button(first,"撤回发布")).wait_for()
        self.go(op,project_url)
        link(op,"申请导出").click()
        expect(op.get_by_label("项目交付范围")).to_contain_text("1 个冻结版本")
        assert op.locator(".release-form select").first.locator("option").count()==2
        op.get_by_label("文件格式").select_option("zip")
        op.get_by_label("使用目的").fill(REASON)
        button(op,"提交导出申请").click()
        button(op,"新建导出申请").wait_for()
        expect(op.locator(".release-item")).to_have_count(1)
        op.set_viewport_size({"width":390,"height":844})
        self.capture(op,"11-release-390")
        op.set_viewport_size({"width":1450,"height":960})
        second=self.login("review_b")
        for reviewer,action in ((first,"第一人审核"),(second,"第二人审核")):
            self.go(reviewer,project_url)
            link(reviewer,"查看导出审批").click()
            reviewer.get_by_label("筛选导出申请").select_option("review")
            row=reviewer.locator(".release-item").filter(has_text=project).first
            button(row,action).click()
            reviewer.locator(".release-confirm textarea").fill(REASON)
            button(reviewer,"确认批准导出").click()
            reviewer.locator(".release-confirm").wait_for(state="hidden")
            reviewer.wait_for_load_state("networkidle")
        self.go(op,project_url)
        link(op,"查看下载授权").click()
        op.get_by_label("筛选导出申请").select_option("download")
        expect(op.locator(".release-item")).to_have_count(1)
        with op.expect_download(timeout=30000) as result:
            button(op,"下载 ZIP").first.click()
        path=result.value.path()
        assert path and path.is_file()
        requests=self.audit.query("GET","/exports",client=self.audit.review_a)
        item=next(r for r in requests if r["datasetName"]==project)
        assert item["downloadCount"]==1 and item["fileHash"]==hashlib.sha256(path.read_bytes()).hexdigest()
        with ZipFile(path) as z:
            assert z.testzip() is None
            assert len(z.read("episodes.jsonl").splitlines())==30
            assert len(z.namelist()) == 4 and json.loads(z.read("manifest.json"))["format"] == "lingshu-governed-v2"
        op.get_by_label("筛选导出申请").select_option("done")
        expect(op.locator(".release-item").filter(has_text=project).first).to_contain_text("下载次数已用完")
        print("浏览器内独立发布、双审、ZIP 真实下载与 30 条回读通过",flush=True)

    def responsive(self,op,url):
        pid=parse_qs(urlsplit(url).query)["projectId"][0]
        for width,height in ((390,844),(320,740),(1024,768)):
            op.set_viewport_size({"width":width,"height":height})
            self.go(op,url)
            self.capture(op,f"14-project-{width}")
            for name in ("tasks","assets","workbench"):
                self.go(op,self.base+f"/research/{name}?tenantId={self.tid}&projectId={pid}")
                self.capture(op,f"15-{name}-{width}")
            self.go(op,"projects")
            self.capture(op,f"16-portfolio-{width}")
            link(op,"独立立项").first.click()
            op.get_by_label("项目名称",exact=True).wait_for()
            self.capture(op,f"17-form-{width}")
        op.set_viewport_size({"width":1450,"height":960})
        self.go(op,url)


def exercise(audit,out):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome",headless=True)
        test=ChromeCheck(audit,browser,out)
        try:
            test.run()
        except Exception:
            if test.last:
                test.last.screenshot(path=out/"failure.png")
            print("browser errors",test.errors[:4],flush=True)
            raise
        finally:
            browser.close()


def main():
    os.umask(0o077)
    manifest=pc.prepare(True)
    with tempfile.TemporaryDirectory(prefix="project-browser-") as tmp:
        folder=Path(tmp)
        app=pc.smoke.Server(shutil.which("java"),pc.JAR,folder)
        try:
            app.start(folder/"data")
            a=pc.Audit(app)
            _,a.tid=workflow.import_public(a,folder,manifest)
            original,policies=workflow.check_state(a,"media")
            workflow.fuse(a,policies)
            workflow.verify_sources(a,original)
            exercise(a,OUT/"browser")
        finally:
            app.stop()
    print("项目管理浏览器验证完成")


if __name__=="__main__":
    main()
