"""从公开 MIMIC-IV 检验记录核对到受控 JSONL。始终在临时科研库运行。"""
import json
import os
from pathlib import Path
import shutil
import tempfile

from project_browser import ChromeCheck, button, expect, link, pc, sync_playwright, workflow


class RecordCheck(ChromeCheck):
    def query(self, page, keyword, count):
        page.get_by_label("检索关键词").fill(keyword)
        button(page, "检索").click()
        expect(page.locator(".rb-stats [role=status]")).to_contain_text(count, timeout=15000)

    def run(self):
        a = self.audit
        op = self.login("operator")
        self.go(op, "search")
        button(op, "检验").click()
        self.query(op, "50931", "2,304 条检验 · 246 个事件 · 100 个主索引")
        op.locator(".rb-options summary").click()
        op.get_by_label("检验编码或全名").fill("50931")
        op.get_by_label("原始单位").fill("mg/dL")
        op.get_by_label("检验下限（含）").fill("120")
        button(op, "应用筛选").click()
        expect(op.locator(".rb-stats [role=status]")).to_contain_text("1,209 条检验 · 192 个事件 · 87 个主索引", timeout=15000)
        values = op.locator(".rb-table .rb-excerpt b").all_text_contents()
        assert len(values)==20 and all(float(value.split()[0])>=120 for value in values)
        self.capture(op, "01-search")
        op.locator(".rb-options summary").click()
        button(op, "下一页").first.click()
        expect(op.locator(".rb-stats").last).to_contain_text("第 21", timeout=15000)
        button(op, "查看明细").first.click()
        popup = op.get_by_role("dialog")
        expect(popup.locator(".rb-hit")).to_contain_text("50931", timeout=15000)
        self.capture(op, "02-lab")
        popup.locator(".drawer-header button").last.click()

        self.go(op, "governance")
        button(op, "检验").click()
        expect(button(op, "MIMIC 高频核对 · 50")).to_be_visible()
        op.get_by_label("检索标准映射").fill("50931")
        self.capture(op, "03-candidate")
        link(op, "2,304 条").click()
        expect(op.locator(".rb-stats [role=status]")).to_contain_text("2,304 条检验", timeout=15000)
        self.go(op, "governance")
        op.get_by_label("检索标准映射").fill("50931")
        button(op, "映射").first.click()
        expect(popup.locator(".rb-evidence")).to_contain_text("LOINC@2.83-MIMIC-IV-2.2")
        expect(link(popup, "2345-7 · Glucose [Mass/volume] in Serum or Plasma · 2.83")).to_be_visible()
        button(op, "预览影响").click()
        expect(popup).to_contain_text("涉及 2,304 条")
        button(op, "提交复核").click()
        expect(op.locator(".rb-table")).to_contain_text("待复核", timeout=15000)
        q = {"view":"labs", "query":"2345-7"}
        assert a.query("POST", "/records", q)["total"] == 0
        review = self.login("review_b")
        self.go(review, "governance")
        review.get_by_label("映射状态").select_option("待复核")
        button(review, "复核").click()
        review.get_by_label("复核意见").fill("公开检验数据演示，仅验证软件映射与分组")
        self.capture(review, "04-review")
        button(review, "通过并生效").click()
        review.get_by_role("dialog").wait_for(state="hidden")
        assert a.query("GET","/release")["status"] == "DRAFT"
        assert a.query("POST","/records",q)["total"] == 2304

        self.go(op, "search")
        button(op, "检验").click()
        self.query(op, "2345-7", "2,304 条检验")
        op.locator(".rb-table input[type=checkbox]").first.check()
        op.get_by_role("button",name="保存为数据集").click()
        op.get_by_label("数据集名称").fill("检验命中事件")
        button(op, "确认保存数据集").click()
        link(op, "返回数据集").wait_for()
        expect(op.locator(".rb-stats [role=status]")).to_contain_text("1 条事件", timeout=15000)
        self.capture(op, "05-selected")
        previous = next(d for d in a.query("GET","/datasets") if len(d["episodeIds"])==275)
        ds = a.query("POST","/snapshots/freeze",{"datasetId":previous["datasetId"],"versionTag":"新编码复核",
                     "version":a.query("GET","/release")["version"]})
        if previous["stats"].get("snapshot"):
            diff = a.query("POST","/snapshots/compare",{"datasetId":previous["datasetId"],"targetId":ds["datasetId"]})
            assert diff["changed"]==246 and not diff["splitChanged"]
            assert not a.query("POST","/records",{**q,"datasetId":previous["datasetId"]})["total"]
        a.release()
        viewer = self.login("viewer")
        self.go(viewer, "datasets")
        link(viewer.locator("tr").filter(has_text="新编码复核"), "查看数据").click()
        expect(viewer.locator(".rb-stats [role=status]")).to_contain_text("275 条事件", timeout=15000)
        button(viewer, "检验").click()
        self.query(viewer, "2345-7", "2,304 条检验")
        expect(viewer.locator(".rb-table")).to_contain_text("已复核")
        self.capture(viewer, "06-dataset")
        for group in ["TRAIN","VAL","TEST"]:
            subset = a.query("POST","/records",{**q,"split":group,"datasetId":ds["datasetId"]},client=a.viewer)
            viewer.get_by_label("数据集分组").select_option(group)
            expect(viewer.locator(".rb-stats [role=status]")).to_contain_text(f"{subset['total']:,} 条检验",timeout=15000)
            assert all(row["split"] == group for row in subset["rows"])
        assert not viewer.locator(".rb-table input[type=checkbox]").count()
        viewer.set_viewport_size({"width":390,"height":844})
        self.capture(viewer,"07-mobile")
        raw = a.download(ds["datasetId"],"jsonl")
        items = [r for line in raw.splitlines() for r in json.loads(line)["lis_measurements"]]
        matched = [r for r in items if r["loincCode"]=="2345-7"]
        assert len(items)==79307 and len(matched)==2304
        assert all(r["localCode"]=="50931" and r["unitStd"]=="mg/dL" and r["mappingRevision"]
                   and "batchId" not in r for r in matched)
        assert not self.errors, self.errors[:4]
        print("受控 JSONL 已核对 79,307 条检验，其中 2,304 条生效。")


def exercise(audit, folder):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        test = RecordCheck(audit, browser, folder)
        try:
            test.run()
        except Exception:
            if test.last:
                test.last.screenshot(path=folder/"failure.png")
            print("browser errors", test.errors[:4], flush=True)
            raise
        finally:
            browser.close()


if __name__=="__main__":
    os.umask(0o077)
    pc.prepare(True)
    with tempfile.TemporaryDirectory(prefix="records-browser-") as tmp:
        app = pc.smoke.Server(shutil.which("java"), pc.JAR, Path(tmp))
        try:
            app.start(Path(tmp)/"data")
            audit = pc.Audit(app)
            audit.new("MIMIC-IV Demo")
            audit.upload(workflow.PACK/"mimic-hosp.zip")
            audit.query("POST", "/datasets", {"name":"MIMIC-IV 住院与检验","versionTag":"v1.0.0"})
            exercise(audit, Path("output/records-browser"))
        finally:
            app.stop()
