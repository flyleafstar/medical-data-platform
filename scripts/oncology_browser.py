"""Headless interactive checks for public oncology workspaces on the disposable gateway."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import re
from zipfile import ZipFile

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright


def run(base, password, tenants, out: Path, *, publish=True, after_import=None):
    out.mkdir(parents=True, exist_ok=True)
    results = []
    errors = []
    pages = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)

        def button(p, name):
            return p.get_by_role("button", name=name, exact=True)

        def login(name):
            if name in pages:
                return pages[name]
            p = browser.new_page(base_url=base, viewport={"width": 1450, "height": 940})
            p.set_default_timeout(20000)
            p.on("crash", lambda *_: errors.append(("page crashed", name)))
            p.on("pageerror", lambda e: errors.append(str(e)[:140]))
            p.on("request", lambda r: errors.append("external request") if r.url.startswith("http")
                 and not r.url.startswith(base + "/") else None)
            p.on("response", lambda r: errors.append((r.status, r.url.split("?")[0]))
                 if r.status >= 400 and not (r.status == 401 and r.url.endswith("/auth/me")) else None)
            p.goto("/", wait_until="networkidle")
            p.get_by_label("账号", exact=True).fill(name)
            p.get_by_label("密码", exact=True).fill(password)
            button(p, "登录").click()
            button(p, "退出登录").wait_for()
            p.on("console", lambda e: errors.append(e.text[:150]) if e.type == "error" else None)
            pages[name] = p
            return p

        def capture(p, label):
            p.wait_for_load_state("networkidle")
            widths = p.locator(".app-content").evaluate("e => [e.clientWidth, e.scrollWidth]")
            assert widths[0] == widths[1], (label, widths)
            assert p.locator(".onc [role=alert]").count() == 0, label
            p.screenshot(path=out/(label + ".png"))
            results.append(label)

        def confirm(p, label):
            popup = p.get_by_role("dialog")
            popup.get_by_role("textbox").fill("公开数据软件测试，复核版本、数量、范围及关联结果，不用于临床。")
            popup.get_by_role("button", name=label, exact=True).click()
            popup.wait_for(state="hidden")

        def release(tenant, kind, marker):
            route = "/research/release?tenantId=" + tenant
            first, second, viewer = login("review_a"), login("review_b"), login("viewer")
            first.goto(route, wait_until="networkidle")
            button(first, "审核并发布").click()
            confirm(first, "确认审核并发布科研库")
            button(first, "撤回发布").wait_for()
            viewer.goto("/research/datasets?tenantId=" + tenant, wait_until="networkidle")
            viewer.get_by_label("检索科研数据集版本").fill("无匹配版本")
            expect(viewer.get_by_text("没有匹配的版本，请修改检索条件。")).to_be_visible()
            viewer.get_by_label("检索科研数据集版本").fill(marker + " v1.0")
            viewer.locator(".onc-sheet").filter(has_text=marker).get_by_role("link", name="申请导出").click()
            viewer.get_by_label("文件格式").select_option("zip")
            viewer.get_by_label("使用目的").fill("本地公开专题数据软件测试，核实病程和批准范围")
            button(viewer, "提交导出申请").click()
            viewer.locator("article").filter(has_text=marker).first.wait_for()
            for reviewer, title in ((first, "第一人审核"), (second, "第二人审核")):
                reviewer.goto(route, wait_until="networkidle")
                button(reviewer, title).click()
                confirm(reviewer, "确认批准导出")
            viewer.goto(route, wait_until="networkidle")
            with viewer.expect_download() as info:
                button(viewer, "下载 ZIP").click()
            raw = info.value.path().read_bytes()
            with ZipFile(io.BytesIO(raw)) as archive:
                assert archive.testzip() is None
                meta = json.loads(archive.read("manifest.json"))
                assert meta["patients"] >= 1 and meta["format"] == "lingshu-oncology-v2"
                assert not {"annotations","regions","annotationTags"}.intersection(meta)
                records = [json.loads(row) for row in archive.read("patients.jsonl").splitlines()]
                assert len(records) == meta["patients"] and sum(r["eventCount"] for r in records) == meta["events"]
                assert not any("annotations" in row for row in records)
                assert not meta["originalPixels"]
            viewer.get_by_text("下载次数已用完", exact=True).first.wait_for()
            capture(viewer, kind + "-release")
            results.append({"format": "ZIP", "patients": meta["patients"], "sha256": hashlib.sha256(raw).hexdigest()})
            viewer.goto("/research/oncology?tenantId=" + tenant, wait_until="networkidle")
            viewer.locator(".onc-person-head").wait_for()
            assert not viewer.locator(".onc-viewport").count() and not button(viewer, "保存当前队列").count()

        try:
            op = login("operator")
            for kind, item in tenants.items():
                tenant = item["tenant"]
                suffix = "?tenantId=" + tenant
                url = "/research/oncology" + suffix
                if after_import:
                    op.goto("/research/ingestion" + suffix, wait_until="networkidle")
                    op.get_by_text("接入公开全病程数据", exact=True).click()
                    if kind == "msk":
                        op.get_by_label("公开研究", exact=True).select_option("ispy")
                        file_count = op.get_by_text(re.compile(r"^来源文件 [0-3] / 3 份$"))
                        file_count.wait_for()
                        if op.get_by_text("本机资料尚未备齐", exact=True).count():
                            expect(button(op, "校验并导入当前空库")).to_be_disabled()
                        with op.expect_response(lambda r: "/oncology/preparation/ispy" in r.url and r.status == 200):
                            button(op, "刷新准备状态").click()
                        file_count.wait_for()
                    op.get_by_label("公开研究", exact=True).select_option(kind)
                    op.get_by_text("文件已备齐，导入时将复核内容", exact=True).wait_for()
                    if kind == "ispy":
                        op.get_by_text("已有像素校验记录 9,032 / 9,032 个序列", exact=False).wait_for()
                    op.set_viewport_size({"width":390, "height":844})
                    expect(button(op, "校验并导入当前空库")).to_be_enabled()
                    op.get_by_text("文件已备齐，导入时将复核内容", exact=True).scroll_into_view_if_needed()
                    capture(op, kind + "-preparation-390")
                    op.set_viewport_size({"width":1450, "height":940})
                    capture(op, kind + "-prepare")
                    button(op, "校验并导入当前空库").click()
                    op.wait_for_url("**/research/oncology?tenantId=" + tenant, timeout=195000)
                    after_import(kind, item)
                else:
                    op.goto(url, wait_until="networkidle")
                op.locator(".onc-person-head").wait_for()
                capture(op, kind + "-desktop")
                picker = op.get_by_label("切换科研数据库")
                expect(picker.locator("option:checked")).to_contain_text("全库 24,950 人" if kind == "msk" else "全库 222 人")
                first_metric = op.locator(".onc-metrics strong").first
                expect(first_metric).to_have_text("7,809" if kind == "msk" else "222")
                original = op.locator(".onc-person-head strong").inner_text()
                button(op, "下一页").click()
                expect(op.locator(".onc-person-head strong")).not_to_have_text(original)
                button(op, "上一页").click()
                expect(op.locator(".onc-person-head strong")).to_have_text(original)
                if kind == "msk":
                    op.get_by_label("选择病种").select_option("COLON")
                    expect(first_metric).to_have_text("5,543")
                    op.get_by_label("选择病种").select_option("NSCLC")
                    expect(first_metric).to_have_text("7,809")
                    button(op, "至少两次明确评估").click()
                    expect(first_metric).to_have_text("5,449")
                    button(op, "仅单癌种样本").click()
                    expect(first_metric).to_have_text("5,388")
                    button(op, "肺癌严格队列").click()
                    expect(first_metric).to_have_text("7,809")
                    button(op, "肺癌严格队列").click()
                    expect(first_metric).to_have_text("5,388")
                    op.locator(".onc-filter-more summary").click()
                    op.get_by_label("用药记录", exact=True).select_option("OSIMERTINIB")
                    expect(first_metric).not_to_have_text("5,388")
                    expect(first_metric).not_to_have_text("0")
                    op.get_by_label("用药记录", exact=True).select_option("")
                    expect(first_metric).to_have_text("5,388")
                    op.get_by_label("突变基因").fill("EGFR")
                    button(op, "检索").click()
                    expect(first_metric).not_to_have_text("5,388")
                    op.locator(".onc-molecular summary").first.click()
                    op.locator(".onc-variants").first.get_by_text("EGFR").first.wait_for()
                    assert not op.get_by_label("事件标记类型").count()
                    current = op.locator(".onc-person-head strong").inner_text()
                    assert not op.locator(".onc-viewport").count()
                    op.get_by_label("选择核对环节").select_option("progression")
                    dates = op.get_by_label("定位记录日")
                    assert dates.locator("option").count() >= 2
                    dates.select_option(index=0)
                    button(op, "下一次").click()
                    assert dates.evaluate("e=>e.selectedIndex") == 1
                    proof = op.locator(".ev-trace .ev-source").first
                    proof.locator("summary").click()
                    expect(proof).to_contain_text("PROGRESSION")
                    op.get_by_label("事件类别").select_option("treatment")
                    expect(proof).to_contain_text("PROGRESSION")
                    expect(op.locator(".onc-event-data strong").first).to_have_text("药物治疗")
                    capture(op, kind + "-mutation")
                else:
                    if after_import:
                        op.goto(url+"&issue=LD_WITHOUT_PHASE", wait_until="networkidle")
                        ref = op.locator(".onc-person-head strong").inner_text()
                        missing = op.locator(".onc-phases button:disabled").filter(has_text="mm").first
                        phase = missing.locator("span").inner_text().split()[0]
                        record = op.locator('.onc-event[data-target^="diameter."]').filter(has_text=phase).first
                        op.goto(url+"&ref="+ref+"&event="+record.get_attribute("data-target"), wait_until="networkidle")
                        expect(op.locator(".onc-imaging")).to_contain_text("未自动切换到其他阶段")
                        expect(op.locator(".onc-comparison img")).to_have_count(0)
                        op.locator(".onc-phases button:enabled").first.click()
                        expect(op.locator(".onc-comparison img").first).to_be_visible()
                        op.goto(url, wait_until="networkidle")
                    button(op, "四期原片、长径与结局").click()
                    if "input" in item:
                        expect(first_metric).to_have_text(f"{item['input']['fourPhaseWithOutcome']:,}")
                    if item.get("testRef"):
                        op.get_by_label("患者编号").fill(item["testRef"])
                        button(op, "检索").click()
                        expect(first_metric).to_have_text("1")
                    op.locator(".onc-pair img").last.wait_for()
                    assert not button(op, "保存区域").count()
                    current = op.locator(".onc-person-head strong").inner_text()
                    expect(op.locator(".onc-phases button")).to_have_count(4)
                    scope = op.locator(".onc-comparison").first
                    expect(scope.locator(".ev-stage")).to_contain_text("病灶长径")
                    left, right = op.get_by_label("主图检查阶段"), op.get_by_label("对照图检查阶段")
                    phases = left.input_value(), right.input_value()
                    left.select_option(phases[1])
                    expect(right).to_have_value(phases[0])
                    left.select_option(phases[0])
                    expect(right).to_have_value(phases[1])
                    image = scope.locator("img")
                    image.evaluate("el=>el.decode()")
                    before = op.get_by_label("主图帧号").input_value()
                    initial = image.get_attribute("src")
                    button(scope,"主图下一帧").click()
                    expect(op.get_by_label("主图帧号")).to_have_value(str(int(before)+1))
                    expect(image).not_to_have_attribute("src", initial)
                    image.evaluate("el=>el.decode()")
                    button(scope,"主图上一帧").click()
                    expect(op.get_by_label("主图帧号")).to_have_value(before)
                    image.evaluate("el=>el.decode()")
                    assert not op.evaluate("""() => performance.getEntriesByType("resource")
                        .some(r => r.name.includes("/assets/cornerstone-") || r.name.includes(".dcm?"))""")
                    button(scope,"专业阅片").click()
                    frame = scope.get_by_label("影像帧号",exact=True)
                    expect(frame).to_have_value(before, timeout=30000)
                    button(scope,"下一帧").click()
                    expect(frame).to_have_value(str(int(before)+1))
                    button(scope,"全屏阅片").click()
                    expect(scope.locator(".src-reader:modal")).to_be_visible()
                    scope.locator(".src-stage .src-frame").press("Escape")
                    expect(scope.locator(".src-reader:modal")).to_have_count(0)
                    button(scope,"返回快速预览").click()
                    expect(op.get_by_label("主图帧号")).to_have_value(str(int(before)+1))
                    button(scope,"主图上一帧").click()
                    image.evaluate("el=>el.decode()")
                    capture(op, kind + "-compare")
                    op.get_by_label("对照图检查阶段").select_option("T2")
                    check = op.get_by_label("对照图影像序列")
                    seg = check.locator("option").filter(has_text="SEG").first
                    check.select_option(seg.get_attribute("value"))
                    op.locator(".onc-pair img").last.wait_for()
                    capture(op, kind + "-seg")
                marker = "网页验收 · " + ("肺癌基因与随访" if kind=="msk" else "乳腺癌多期对照")
                assert not op.get_by_text("标注",exact=False).count()
                assert not op.get_by_role("button",name="保存区域").count()
                expect(op.locator(".onc-person-head strong")).to_have_text(current)
                button(op, "保存当前队列").click()
                op.get_by_label("队列名称").fill(marker)
                button(op, "确认保存").click()
                op.get_by_role("link", name="查看已存版本").click()
                op.get_by_text(marker, exact=False).first.wait_for()
                capture(op, kind + "-datasets")
                op.goto(url+"&ref="+current, wait_until="networkidle")
                expect(op.locator(".onc-person-head strong")).to_have_text(current)
                if kind == "ispy":
                    op.locator(".onc-pair img").last.evaluate("el=>el.decode()")
                for w,h in [(390,844),(1024,768)]:
                    op.set_viewport_size({"width":w, "height":h})
                    op.locator(".app-content").evaluate("e=>e.scrollTop=0")
                    capture(op, kind + "-" + str(w))
                    op.locator(".onc-detail").evaluate("e=>e.scrollIntoView({block:'start'})")
                    capture(op, kind + "-detail-" + str(w))
                op.set_viewport_size({"width":1450, "height":940})
                op.goto("/research/ingestion"+suffix, wait_until="networkidle")
                op.locator(".onc-qc button").first.wait_for()
                capture(op, kind + "-qc")
                button(op, "新建个人科研库").click()
                popup = op.get_by_role("dialog", name="新建科研库")
                expect(popup.get_by_label("科研数据库名称")).to_be_visible()
                button(popup, "取消").click()
                op.locator(".onc-qc button").first.click()
                op.locator(".onc-person-head").wait_for()
                assert op.get_by_label("质控提示").input_value()
                op.goto("/research/annotation/pathology"+suffix,wait_until="networkidle")
                expect(op.locator(".pc-desks")).to_contain_text("病程关联")
                assert "/research/workbench?tenantId="+tenant in op.url
                assert not op.get_by_text("标注",exact=False).count()
                capture(op,kind+"-workbench")
                if publish:
                    release(tenant, kind, marker)
                print("浏览器已验证", kind, len(results), flush=True)
            assert not errors, errors[:8]
            return results
        except BaseException:
            for name, page in pages.items():
                # Preserve the original exception even if Chrome has already closed a page.
                if not page.is_closed():
                    try:
                        page.screenshot(path=out/("failure-" + name + ".png"), timeout=5000)
                    except PlaywrightError as capture_error:
                        print("无法保存失败截图", name, str(capture_error)[:160])
            if errors:
                print("browser errors", errors[:8])
            raise
        finally:
            browser.close()
