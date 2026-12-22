"""Run the MIMIC-IV Demo high-frequency LOINC review in a disposable pilot."""
from collections import Counter
import csv
import io
import json
import os
from pathlib import Path
import shutil
import tempfile

from project_browser import ChromeCheck, button, expect, link, pc, sync_playwright, workflow

TAB = "MIMIC 高频核对 · 50"
EDITION = "LOINC@2.83-MIMIC-IV-2.2"


def freeze(q, dataset, label):
    return q("POST", "/snapshots/freeze", {"datasetId": dataset, "versionTag": label,
                                          "version": q("GET", "/release")["version"]})


def labs(body):
    events, rows = {}, {}
    for line in body.splitlines():
        event = json.loads(line)
        labs = event.pop("lis_measurements")
        event.pop("dataset_id")
        event.pop("version_tag")
        key = event["episode_id"]
        assert key not in events
        events[key] = event
        for item in labs:
            ident = item["measurementId"]
            assert ident not in rows
            rows[ident] = (key, item)
    return events, rows


def check_export(a, first, second, catalog):
    q = a.query
    diff = q("POST", "/snapshots/compare", {"datasetId": first, "targetId": second})
    assert (diff["shared"], diff["changed"], diff["splitChanged"]) == (275, 252, 0)
    proof = q("POST", "/snapshots/evidence", {"datasetId": second})["mappings"]
    assert len(proof) == 36 and all(x["editionId"] == EDITION and x.get("reviewHash") for x in proof)
    a.release()
    original, before = labs(a.download(first, "jsonl"))
    current, after = labs(a.download(second, "jsonl"))
    assert original == current and len(current) == 275
    expected = {(t["localCode"], t["rawName"], t["unit"]): t for t in catalog}
    fields = {"loincCode", "loincStdName", "standardEdition", "standardVersion", "mappingRevision"}
    assert len(before) == len(after) == 79307 and before.keys() == after.keys()
    counts = Counter()
    for key, (event, item) in after.items():
        old_event, previous = before[key]
        assert event == old_event
        assert "mappingRevision" not in previous and "batchId" not in item
        term = expected.get((item["localCode"], item["localItemName"], item["unitStd"]))
        if not term or not term.get("candidate"):
            assert item == previous
            continue
        target = term["candidate"]
        assert item["standardEdition"] == EDITION and item["standardVersion"] == "2.83"
        assert item["loincCode"] == target["stdCode"] and item["loincStdName"] == target["stdName"]
        assert item["mappingRevision"] == term["active"]["id"]
        assert all(item[k] == previous[k] for k in (item.keys() | previous.keys()) - fields)
        counts[item["loincCode"]] += 1
    assert counts == {t["candidate"]["stdCode"]: t["count"] for t in catalog if t.get("candidate")}
    a.ok("新旧快照双审回读，逐行核对检验、原值、单位与复核版本", labs=len(after), mapped=sum(counts.values()))


class Check(ChromeCheck):
    def mobile(self, p, label):
        p.set_viewport_size({"width": 390, "height": 844})
        self.capture(p, label)
        assert not p.evaluate("""()=>[...document.querySelectorAll('.rb,.rb-table,.rb-drawer,.drawer-body,.rb-box,.rb-preview')]
            .filter(x=>x.scrollWidth>x.clientWidth+2).map(x=>x.className)""")
        p.set_viewport_size({"width": 1450, "height": 960})

    def run(self):
        a = self.audit
        q = a.query

        def catalog():
            return [t for t in q("GET", "/standards/catalog")["items"] if "assessment" in t]

        def quality():
            return {r["ruleCode"]: r["hits"] for r in q("GET", "/qc/preview")["checks"]}

        items = catalog()
        assert len(items) == 50 and [t["assessment"]["rank"] for t in items] == list(range(1, 51))
        assert sum(t["count"] for t in items) == 65978 and not any(t.get("active") for t in items)
        assert sum(t["count"] for t in items if t.get("candidate")) == 49843
        base = q("GET", "/datasets")[0]["datasetId"]
        before = freeze(q, base, "LOINC 前")
        checks = quality()
        assert checks["STD-LAB"] == 79307
        op = self.login("operator")
        url = self.base + f"/research/governance?tenantId={a.tid}"
        self.go(op, url + "&term=" + items[0]["key"])
        button(op, TAB).click()
        metrics = op.locator(".rb-metrics")
        expect(metrics).to_contain_text("49,843 条源记录")
        expect(metrics).to_contain_text("16,135 条源记录")
        expect(op.locator(".rb-table")).to_contain_text("Potassium [Moles/volume] in Serum or Plasma")
        assert "scope=loinc" in op.url and "term=" not in op.url
        self.capture(op, "01-high-frequency")
        self.mobile(op, "02-mobile")
        with op.expect_download() as download:
            button(op, "下载高频核对清单（前 50 项）").click()
        with download.value.path().open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 50 and sum(bool(r["拟用 LOINC"]) for r in rows) == 36
        assert all(not r["标准码"] and r["核对依据"] for r in rows)

        with op.expect_download() as template:
            button(op, "下载可导入映射").click()
        with template.value.path().open(encoding="utf-8-sig") as f:
            sheet = list(csv.DictReader(f))
        assert len(sheet) == 36 and all(r["标准版本"] == EDITION and r["映射依据"] for r in sheet)
        op.locator(".rb-file input").set_input_files(template.value.path())
        dialog = op.get_by_role("dialog")
        expect(dialog.locator(".rb-preview p")).to_have_count(36)
        button(dialog, "取消").click()
        search = op.get_by_label("检索标准映射")
        search.fill("51249")
        expect(op.locator(".rb-table tbody tr")).to_have_count(2)
        button(op, "核对依据").click()
        expect(dialog).to_contain_text("不能直接当成")
        expect(button(dialog, "预览影响")).to_be_disabled()
        self.mobile(op, "03-unit")
        button(dialog, "关闭").click()
        search.fill("21000-5")
        button(op, "映射").click()
        expect(dialog).to_contain_text("115742-9")
        self.capture(op, "04-replaced")
        button(dialog, "关闭").click()
        search.fill("")
        op.get_by_label("映射状态").select_option("待补证")
        expect(op.locator(".rb-table tbody tr")).to_have_count(14)
        assert not op.get_by_role("button", name="预览映射").count()
        self.capture(op, "05-held")
        op.get_by_label("映射状态").select_option("全部")
        button(op, "预览映射 36 项").click()
        expect(dialog).to_contain_text("涉及 49,843 条")
        expect(dialog.locator(".rb-preview p")).to_have_count(36)
        self.mobile(op, "06-submit")
        button(dialog, "提交复核").click()
        dialog.wait_for(state="hidden")
        assert sum(bool(t.get("pending")) for t in catalog()) == 36
        assert not q("POST", "/records", {"view": "labs", "mappedOnly": True})["total"]
        reviewer = self.login("review_b")
        self.go(reviewer, url + "&scope=loinc")
        button(reviewer, "复核映射 36 项").click()
        reviewer.get_by_label("复核意见").fill("公开样本软件验收，逐项核对原码、单位和术语版本")
        expect(reviewer.locator(".rb-preview p")).to_have_count(36)
        expect(reviewer.locator(".rb-preview p").first).to_contain_text("验收 operator")
        self.capture(reviewer, "07-review")
        self.mobile(reviewer, "07-mobile-review")
        button(reviewer, "通过并生效").click()
        reviewer.get_by_role("dialog").wait_for(state="hidden")

        approved = catalog()
        assert sum(bool(t.get("active")) for t in approved) == 36
        assert all(not t["history"] for t in approved if not t.get("candidate"))
        assert quality() == {**checks, "STD-LAB": 29464}
        expect(reviewer.locator(".rb-metrics button").last).to_contain_text("49,843 条源记录")
        self.capture(reviewer, "07-approved")
        a.ok("50 项核对、缺依据隔离和独立复核", approved=36, held=14)
        after = freeze(q, base, "LOINC 2.83")
        first, second = before["datasetId"], after["datasetId"]
        assert before["splits"] == after["splits"]
        check_export(a, first, second, approved)
        viewer = self.login("viewer")
        self.go(viewer, "datasets")
        link(viewer.locator("tr").filter(has_text="LOINC 2.83"), "查看数据").click()
        button(viewer, "检验").click()
        viewer.locator(".rb-options summary").click()
        viewer.get_by_label("已复核检验").check()
        button(viewer, "应用筛选").click()
        expect(viewer.locator(".rb-stats [role=status]")).to_contain_text("49,843 条检验", timeout=20000)
        self.capture(viewer, "08-dataset")
        viewer.get_by_label("检索关键词").fill("115742-9")
        button(viewer, "检索").click()
        expect(viewer.locator(".rb-stats [role=status]")).to_contain_text("1,170 条检验", timeout=20000)
        def count(code, unit):
            return q("POST", "/records", {"view": "labs", "datasetId": second, "labItem": code, "labUnit": unit,
                                          "mappedOnly": True}, client=a.viewer)["total"]

        assert count("51249", "%") == count("28540-3", "%") == 0
        assert count("28540-3", "g/dL") == 1170
        assert q("GET", "/audit/verify", client=a.review_a)["valid"]
        assert not self.errors, self.errors[:4]
        a.ok("查询账号查看生效检验，审计链有效")
        return first, second


def exercise(a, folder):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        test = Check(a, browser, folder)
        try:
            return test.run()
        except Exception:
            if test.last:
                test.last.screenshot(path=folder/"failure.png")
            print("browser errors", test.errors[:4])
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    os.umask(0o077)
    pc.prepare(True)
    with tempfile.TemporaryDirectory(prefix="loinc-browser-") as tmp:
        server = pc.smoke.Server(shutil.which("java"), pc.JAR, Path(tmp))
        try:
            server.start(Path(tmp)/"data")
            audit = pc.Audit(server)
            audit.new("MIMIC-IV LOINC")
            audit.upload(workflow.PACK/"mimic-hosp.zip")
            audit.query("POST", "/datasets", {"name":"MIMIC-IV 检验", "versionTag":"原版"})
            exercise(audit, Path("output/loinc-browser"))
        finally:
            server.stop()
