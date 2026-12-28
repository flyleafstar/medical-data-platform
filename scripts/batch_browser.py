"""Exercise batch controls through the real UI, using disposable accounts and a private data directory."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright
from oncology_check import pc, REPORT


def run(base, audit, out):
    errors, checked = [], []
    q = audit.query
    audit.new("台账翻页")
    ledger_tid = audit.tid
    with tempfile.TemporaryDirectory() as fixtures:
        for number in range(11):
            item = Path(fixtures) / f"ledger-{number:02d}.txt"
            item.write_text(f"软件验收模拟文书 {number:02d} 号，仅用作台账翻页测试。")
            audit.upload(item)
    audit.new("治理、融合和批次流转")
    tid = audit.tid
    files = [pc.PACK/"report.txt", pc.PACK/"report.pdf", pc.PACK/"mr.dicom",
             pc.SRC/"slides/brain.tiff", pc.SRC/"slides/small2.ndpi"]
    batches = {f.name: audit.upload(f)["batchId"] for f in files}
    initial = q("GET", "/batches")["items"]
    assert len([i for i in initial if i["step"]=="ingest"]) == 5
    print("校验五个不同来源", flush=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        p = browser.new_page(base_url=base, viewport={"width":1450, "height":940})
        p.set_default_timeout(15000)
        p.on("pageerror", lambda e: errors.append(str(e)[:200]))
        p.on("request", lambda r: errors.append("external request") if r.url.startswith("http")
             and not r.url.startswith(base + "/") else None)
        p.on("response", lambda r: errors.append((r.status, r.url.split("?")[0]))
             if r.status>=400 and not (r.status==401 and r.url.endswith("/auth/me")) else None)

        def button(name, parent=p):
            return parent.get_by_role("button", name=name, exact=True)

        def link(name, parent=p):
            return parent.get_by_role("link", name=name, exact=True)

        def go(page, args=""):
            p.goto("/research/"+page+"?tenantId="+tid+args, wait_until="networkidle")

        def capture(label):
            p.wait_for_load_state("networkidle")
            dims = p.locator(".app-content").evaluate("e=>[e.clientWidth,e.scrollWidth]")
            assert dims[0] == dims[1], (label, dims)
            assert p.locator("[role=alert]").count() == 0, label
            p.screenshot(path=out/(label+".png"))
            checked.append(label)

        def check_mobile_ledger(label):
            table = p.locator(".ledger-table")
            table.scroll_into_view_if_needed()
            for node in [table, table.locator(".."), *p.locator(".intake-tabs").all()]:
                assert node.evaluate("e=>e.scrollWidth <= e.clientWidth + 1"), label
            target = link("管理", table)
            target.scroll_into_view_if_needed()
            expect(target).to_be_in_viewport()
            capture(label)

        def submit(label):
            button(label, dialog).click()
            dialog.wait_for(state="hidden")

        dialog = p.locator("dialog[open]")
        detail = p.locator(".batch-detail")
        try:
            p.goto("/", wait_until="networkidle")
            p.get_by_label("账号", exact=True).fill("operator")
            p.get_by_label("密码", exact=True).fill(audit.password)
            button("登录").click()
            button("退出登录").wait_for()
            p.on("console", lambda m: errors.append(m.text[:150]) if m.type=="error" else None)
            p.goto("/research/ingestion?tenantId="+ledger_tid, wait_until="networkidle")
            p.get_by_role("button",name="导入批次台账").click()
            expect(p.locator("tbody tr")).to_have_count(10)
            expect(p.locator("tbody tr").first).to_contain_text("ledger-10.txt")
            button("下一页").click()
            expect(p.locator("tbody tr")).to_have_count(1)
            expect(p.locator("tbody tr")).to_contain_text("ledger-00.txt")
            p.get_by_label("检索接入台账").fill("LEDGER-04 公开软件")
            expect(p.locator("tbody")).to_contain_text("ledger-04.txt")
            button("清空检索").click()
            expect(p.locator("tbody tr")).to_have_count(10)
            expect(button("上一页")).to_be_disabled()
            capture("intake-ledger")
            p.set_viewport_size({"width":390,"height":844})
            button("下一页").click()
            expect(p.locator("tbody tr")).to_have_count(1)
            check_mobile_ledger("intake-ledger-390")
            p.set_viewport_size({"width":1450,"height":940})
            go("batches")
            expect(p.locator(".batch-row")).to_have_count(5)
            p.get_by_label("检索名称或编号").fill("brain")
            expect(p.locator(".batch-row")).to_have_count(1)
            button("编辑管理信息").click()
            dialog.get_by_label("显示名称").fill("头部影像 · 多页")
            dialog.get_by_label("负责人").fill("测试组")
            dialog.get_by_label("备注").fill("公开软件测试")
            submit("保存更改")
            expect(detail.locator("h3")).to_have_text("头部影像 · 多页")
            capture("ingestion")
            p.reload(wait_until="networkidle")
            expect(detail.locator("h3")).to_have_text("头部影像 · 多页")
            link("查看接入清单").click()
            expect(p.locator(".drawer-title")).to_contain_text(batches["brain.tiff"])
            go("batches", "&step=ingest&id="+batches["report.txt"])
            button("建立治理批次").click()
            expect(dialog.locator("input:checked")).to_have_count(1)
            for filename in ("mr.dicom","small2.ndpi"):
                dialog.locator("label").filter(has_text=filename).get_by_role("checkbox").check()
            dialog.get_by_label("批次名称").fill("第一组 · 三类资料")
            capture("govern-create")
            submit("创建并核验")
            expect(detail.locator("h3")).to_have_text("第一组 · 三类资料")
            button("重新核验").click()
            p.wait_for_load_state("networkidle")
            capture("govern")
            gov_url = p.url
            governance = parse_qs(urlsplit(gov_url).query)["id"][0]
            for route in ("evidence", "governance"):
                for batch in (batches["report.txt"], governance):
                    go(route, "&batchId="+batch)
                    for tool in ("质量校验", "隐私保护", "数据融合"):
                        href = link(tool, p.locator(".sidebar-nav")).get_attribute("href")
                        selected = parse_qs(urlsplit(href).query).get("batchId")
                        assert selected == ([governance] if batch == governance else None), (route, tool)
            p.goto(gov_url, wait_until="networkidle")
            for action,page in (("查看脱敏","privacy"),("处理质控","quality"),("查看融合","fusion")):
                link(action).click()
                expect(p.locator(".scope-bar")).to_contain_text("3 个融合事件")
                capture(page)
                p.goto(gov_url, wait_until="networkidle")
            assert not p.get_by_text("标注", exact=False).count()
            button("生成科研数据集").click()
            expect(dialog).to_contain_text("可纳入 3 个完整融合事件")
            dialog.get_by_label("数据集名称").fill("三类原件治理验收")
            submit("冻结数据集")
            expect(detail.locator("h3")).to_have_text("三类原件治理验收")
            ds_url = p.url
            button("流转与记录").click()
            expect(detail.locator(".batch-lineage").first).to_contain_text("第一组 · 三类资料")
            capture("lineage")
            button("成员").click()
            expect(detail.locator(".batch-roster .mono")).to_have_count(3)
            button("概览").click()
            button("归档").click()
            submit("确认归档")
            expect(detail.locator("em")).to_have_text("已归档")
            expect(p.get_by_label("归档范围")).to_have_value("archived")
            button("恢复").click()
            submit("确认恢复")
            expect(detail.locator("em")).to_have_text("已冻结")
            link("查看版本").click()
            rows = p.locator(".rb-table tbody tr")
            expect(p.locator("h1.page-title")).to_contain_text("三类原件治理验收")
            expect(rows).to_have_count(3)
            event = rows.first.locator("button.mono").inner_text()
            rows.first.get_by_role("button", name="查看明细").click()
            expect(p.locator(".drawer-panel")).to_contain_text(event)
            print("浏览器按批次完成接入、核验、冻结与恢复",flush=True)
            p.set_viewport_size({"width":390,"height":844})
            go("datasets")
            p.get_by_label("检索科研数据集版本").fill("无此版本")
            expect(p.locator("tbody")).to_contain_text("没有匹配的版本")
            p.get_by_label("检索科研数据集版本").fill("三类 治理")
            expect(p.locator("tbody")).to_contain_text("三类原件治理验收")
            check_mobile_ledger("datasets-ledger-390")
            for url,label in ((ds_url,"dataset"),(gov_url,"govern")):
                p.goto(url, wait_until="networkidle")
                detail.wait_for()
                capture(label+"-390")
                p.locator(".batch-row[aria-pressed=true]").click()
                expect(button("返回列表")).to_be_in_viewport()
                capture(label+"-detail-390")
            for kind in ("", "/text", "/image", "/pathology"):
                go("annotation"+kind, "&episodeId=old")
                expect(p.locator(".pc-desks article")).to_have_count(3)
                assert "/research/workbench?tenantId="+tid in p.url and "episodeId" not in p.url
                assert not p.get_by_text("标注", exact=False).count()
            capture("workbench-390")
            assert not errors, errors[:5]
        except BaseException:
            p.screenshot(path=out/"failure.png")
            print("浏览器错误", errors[:5],flush=True)
            raise
        finally:
            browser.close()
    ds, = q("GET","/datasets")
    assert len(ds["episodeIds"])==3 and ds["stats"]["crossSplitPatientOverlap"]==0
    selected = next(i for i in q("GET","/batches")["items"] if i["name"]=="第一组 · 三类资料")
    assert selected["counts"]["cases"]==selected["counts"]["eligible"]==3
    assert ds["filterCriteria"]["fromBatch"]==selected["id"]
    q("POST","/batches/queue", {"id":selected["id"]}, expected=410)
    audit.release()
    raw=audit.download(ds["datasetId"],"zip")
    with ZipFile(io.BytesIO(raw)) as f:
        assert f.testzip() is None
        manifest = json.loads(f.read("manifest.json"))
        assert manifest["datasetId"] == ds["datasetId"] and manifest["stats"]["episodeCount"] == 3
        events = [json.loads(line) for line in f.read("episodes.jsonl").splitlines()]
        assert len(events) == 3 and {r["episode_id"] for r in events} == set(ds["episodeIds"])
        assert sum(len(r["emr_notes"]) for r in events) == sum(len(r["pacs_series"]) for r in events) == 1
        assert sum(r["pathology_slide_count"] for r in events) == 1
        assert len(f.namelist()) == 4 and "annotations" not in manifest
    assert q("GET","/audit/verify",client=audit.review_b)["valid"]
    print("独立发布、双审导出和审计链校验通过",flush=True)
    return {"status":"PASS","scope":"isolated","created":datetime.now().astimezone().isoformat(),
            "screens":checked,"errors":errors,"ingestion":len(files),"merged":3,"frozen":3,
            "export":{"format":"zip","sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw),
                      "pages":1,"members":3,"approvals":2,"audit":True}}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--jar",type=Path,default=pc.JAR)
    args=parser.parse_args()
    if not __debug__:
        raise SystemExit("请勿使用 -O 运行验收")
    os.umask(0o077)
    out=REPORT/"batches"
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="research-batches-") as tmp:
        folder=Path(tmp)
        server=pc.smoke.Server(shutil.which("java"),args.jar.resolve(),folder)
        try:
            server.start(folder/"data")
            audit=pc.Audit(server)
            result=run(server.base.removesuffix("/api/pilot/v1"),audit,out)
            (REPORT/"batches.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
        finally:
            server.stop()


if __name__=="__main__":
    main()
