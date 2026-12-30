"""MIMIC-IV Demo → 只读视图 → 复核、快照与双审。只在临时目录和独立 JVM 中运行。"""
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from unittest.mock import patch

from project_browser import ChromeCheck, button, expect, link, pc, sync_playwright, workflow

SOURCE = "MIMIC"
FEED = {"source": SOURCE}
REASON = "公开样本模拟更正，仅验收软件流转"
DESKTOP = {"width": 1450, "height": 960}
PHONE = {"width": 390, "height": 844}


def view(db, original, tid):
    with closing(sqlite3.connect(original.resolve().as_uri() + "?mode=ro", uri=True)) as src:
        visits = src.execute("""SELECT 'HIS','UPSERT',syxh,syxh,id_card,admit_date,dept_name,
            local_diag_code,local_diag_name,'','' FROM raw_visits WHERE tenant_id=? ORDER BY rowid""", (tid,)).fetchall()
        labs = src.execute("""SELECT 'LIS','UPSERT',lab_id,syxh,pat_id_card,exam_date,'',
            local_code,local_name,val,unit FROM raw_labs WHERE tenant_id=? AND local_code='50931'
            ORDER BY rowid""", (tid,)).fetchall()
    assert (len(visits), len(labs), len({v[4] for v in visits})) == (275, 2304, 100)
    db.execute("""CREATE TABLE changes(change_no INTEGER PRIMARY KEY, domain,operation,record_key,visit_key,
               patient_key,event_date,department,item_code,item_name,result_value,unit)""")
    db.execute("CREATE VIEW hospital_changes AS SELECT * FROM changes")
    db.executemany("INSERT INTO changes VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)", visits + labs)
    db.commit()


class Check(ChromeCheck):
    def mobile(self, p, label):
        p.set_viewport_size(PHONE)
        if label.endswith("-feed"):
            p.locator(".rb-box").scroll_into_view_if_needed()
        self.capture(p, label)
        assert not p.evaluate("""()=>[...document.querySelectorAll('.rb,.drawer-body,.rb-form,.snapshot-tools')]
          .filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+2).map(e=>[e.className,e.scrollWidth,e.clientWidth])""")
        p.set_viewport_size(DESKTOP)

    def ingest(self, op, source):
        before = hashlib.sha256(source.read_bytes()).digest()
        self.go(op, "ingestion")
        op.get_by_role("button", name="院内增量").click()
        op.get_by_label("增量来源").select_option(SOURCE)
        button(op, "预检增量").click()
        expect(op.locator(".rb-box")).to_contain_text("新增 2579")
        self.capture(op, "01-feed")
        self.mobile(op, "02-mobile-feed")
        button(op, "确认接入").click()
        expect(op.locator(".rb-box")).to_contain_text("已接入", timeout=20000)
        button(op, "预检增量").click()
        expect(op.locator(".rb-box")).to_contain_text("已是最新进度")
        link(op, "已接入 · 批次").first.click()
        expect(op.locator(".rb-box").filter(has_text="新增 2579")).to_contain_text("更正 0 · 撤回 0 · 跳过 0")
        assert hashlib.sha256(source.read_bytes()).digest() == before
        q = self.audit.query
        result = q("POST", "/records", {"view": "labs", "query": "50931"})
        assert (result["total"], result["episodes"], result["patients"]) == (2304, 246, 100)
        state = q("GET", "/bootstrap")
        assert not state["orphanRecords"] and not state["qcIssues"]
        assert len(state["episodes"]) == 275 and len(state["importBatches"]) == 1
        assert len(state["empiRecords"]) == 100
        assert all(e["personId"].startswith("EMPI_") and e["rawSyxh"].startswith("INC_") for e in state["episodes"])
        self.audit.ok("全量、只读、重放、去标识和融合", visits=275, labs=2304, patients=100)

    def dictionary(self, op, reviewer):
        self.go(op, "governance")
        button(op, "医学术语库").click()
        popup = op.get_by_role("dialog")
        popup.get_by_label("离线词库").select_option("ICD-11-MMS-zh@2026-01")
        popup.get_by_label("检索医学术语").fill("霍乱")
        button(popup, "查词").click()
        expect(popup.locator(".rb-history").first).to_contain_text("霍乱")
        assert not button(popup, "选用此码").count()
        self.mobile(op, "03-mobile-dictionary")
        def lookup(system, query, expected):
            popup.get_by_label("离线词库").select_option(system)
            popup.get_by_label("检索医学术语").fill(query)
            button(popup, "查词").click()
            expect(popup.locator(".rb-history").first).to_contain_text(expected)
        cn = "ICD-10-CN@国家临床版2.0-20221125"
        lookup(cn, "A01.001", "K77.0*")
        expect(popup).to_contain_text("组合编码")
        lookup(cn, "B95.000", "附加码")
        lookup(cn, "A16.200x001", "替代码 A16.206")
        self.mobile(op, "03-mobile-retired")
        lookup("ICD-9-CM-3-CN@国家临床版3.0-20221125", "00.6501", "替代码 00.6500x014")
        button(popup, "关闭").click()
        op.get_by_label("检索标准映射").fill("N179")
        button(op, "映射").click()
        button(op, "从词库选码").click()
        lookup(cn, "A01.001", "组合编码")
        assert not button(popup.locator(".rb-history").first, "选用此码").count()
        lookup(cn, "N17900", "N17.900")
        assert button(popup.locator(".rb-history").first, "选用此码").count() == 1
        self.capture(op, "04-chinese")
        lookup("ICD-10-CM@FY2027", "N179", "N17.9")
        self.capture(op, "04-authority")
        button(op, "选用此码").first.click()
        popup.get_by_label("映射依据").fill(REASON)
        button(op, "预览影响").click()
        expect(popup).to_contain_text("涉及 4 条")
        button(op, "提交复核").click()
        popup.wait_for(state="hidden")
        self.go(reviewer, "governance")
        reviewer.get_by_label("映射状态").select_option("待复核")
        button(reviewer, "复核").click()
        popup = reviewer.get_by_role("dialog")
        expect(popup).to_contain_text("CDC/NCHS")
        self.mobile(reviewer, "05-mobile-dictionary-review")
        popup.get_by_label("复核意见").fill(REASON)
        button(reviewer, "通过并生效").click()
        popup.wait_for(state="hidden")
        self.audit.ok("国家临床版组合码、停用项、ICD-11 中文与 ICD-10-CM 复核", rows=4)

    def snapshots(self, op, first):
        self.go(op, "datasets")
        link(op, "查看数据").click()
        button(op, "另存当前快照").click()
        op.get_by_label("新版本号").fill("v2")
        self.mobile(op, "06-mobile-snapshot")
        button(op, "确认保存快照").click()
        expect(op.locator("h1")).to_contain_text("v2")
        op.get_by_label("选择对照快照").select_option(first["datasetId"])
        button(op, "比较快照").click()
        expect(op.locator(".snapshot-tools")).to_contain_text("内容变化 4 · 分组变化 0")
        self.capture(op, "07-snapshot-diff")
        self.mobile(op, "08-mobile-diff")
        button(op, "查看冻结依据").click()
        expect(op.get_by_role("dialog")).to_contain_text("ICD-10-CM@FY2027")
        self.capture(op, "08-evidence")
        button(op, "关闭").click()
        button(op, "查看明细").first.click()
        op.get_by_role("dialog").wait_for()
        assert not button(op, "原件核对").count()
        self.capture(op, "09-frozen-detail")
        version = first["datasetId"]
        self.go(op, self.base + "/research/batches?tenantId=" + self.tid + "&step=dataset&id=" + version)
        button(op, "成员").click()
        with op.expect_response(lambda r: r.url.split("?")[0].endswith("/records/episode")) as res:
            button(op, "查看档案").first.click()
        assert res.value.ok and res.value.request.post_data_json["datasetId"] == version
        op.get_by_role("dialog").first.wait_for()
        assert not button(op, "原件核对").count()
        self.capture(op, "09-batch-version")
        self.audit.ok("固定成员、版本差异和只读明细", common=275, changed=4, split=0)
        return next(d for d in self.audit.query("GET", "/datasets") if d["versionTag"] == "v2")

    def correction(self, op, reviewer, ds):
        q = self.audit.query
        def approve():
            self.go(reviewer, "identity")
            button(reviewer, "复核").first.click()
            dialog = reviewer.get_by_role("dialog")
            dialog.get_by_label("复核意见").fill(REASON)
            if dialog.get_by_role("checkbox").count():
                dialog.get_by_role("checkbox").check()
            button(dialog, "通过并生效").click()
            dialog.wait_for(state="hidden")
        rows = q("GET", "/catalog")["episodes"]
        groups = {e["personId"]: ds["splits"][e["episodeId"]] for e in rows}
        first = next(iter(groups))
        other = next(k for k, v in groups.items() if v != groups[first])
        self.go(op, "identity")
        op.get_by_label("检索主索引").fill(first)
        button(op, "核对归属").click()
        dialog = op.get_by_role("dialog")
        dialog.get_by_label("保留的主索引").select_option(other)
        button(dialog, "预览纠错影响").click()
        expect(dialog).to_contain_text("2 个版本将出现患者跨组")
        dialog.get_by_label("纠错原因").fill(REASON)
        self.capture(op, "10-identity")
        self.mobile(op, "11-mobile-identity")
        button(dialog, "提交纠错").click()
        dialog.wait_for(state="hidden")
        approve()
        assert q("POST", "/records", {"view": "labs"})["patients"] == 99
        q("POST", "/records", {"datasetId": ds["datasetId"]}, expected=409)
        def reverse():
            self.go(op, "identity")
            op.get_by_role("button", name="纠错记录").click()
            button(op, "详情").first.click()
            button(dialog, "申请撤销").click()
            dialog.get_by_label("纠错原因").fill(REASON)
            button(dialog, "提交纠错").click()
            dialog.wait_for(state="hidden")
            approve()
            assert q("POST", "/records", {"datasetId": ds["datasetId"]})["patients"] == 100
            assert rows == q("GET", "/catalog")["episodes"]
        reverse()
        many = Counter(e["personId"] for e in rows).most_common(1)[0][0]
        self.go(op, "identity")
        op.get_by_label("检索主索引").fill(many)
        button(op, "核对归属").click()
        button(dialog, "拆出部分就诊").click()
        dialog.get_by_role("checkbox").first.check()
        button(dialog, "预览纠错影响").click()
        dialog.get_by_label("纠错原因").fill(REASON)
        self.mobile(op, "12-mobile-split")
        button(dialog, "提交纠错").click()
        dialog.wait_for(state="hidden")
        approve()
        assert len({e["personId"] for e in q("GET", "/catalog")["episodes"]}) == 101
        reverse()
        self.audit.ok("跨组告警、合并、拆分、快照拦截和逐事件撤销", counts=[100, 99, 100, 101, 100])

    def changes(self, db, first, second):
        a = self.audit
        q = a.query
        def sync():
            db.commit()
            check = q("POST", "/feeds/preview", FEED)
            assert check["status"] == "PREVIEW", check.get("error")
            return q("POST", "/feeds/run", {**FEED, "token": check["token"]})
        a.release()
        def exported(ds):
            data = a.download(ds["datasetId"], "jsonl")
            return [json.loads(line) for line in data.splitlines()]
        before = exported(first)
        assert len(before) == 275 and not any(r.get("diagnosis_edition") for r in before)
        # All simulated mutations are restricted to the disposable source.
        db.execute("""INSERT INTO changes SELECT NULL,domain,operation,record_key,visit_key,patient_key,event_date,
                  department,item_code,item_name,result_value+1,unit FROM changes WHERE change_no=276""")
        db.execute("""INSERT INTO changes SELECT NULL,domain,operation,'simulate-delay',visit_key,'bad',event_date,
                  department,item_code,item_name,result_value,unit FROM changes WHERE change_no=277""")
        db.commit()
        broken = q("POST", "/feeds/preview", FEED)
        assert (broken["status"], broken["end"]) == ("BLOCKED", 2579)
        assert q("GET", "/release")["status"] == "PUBLISHED"
        db.execute("UPDATE changes SET patient_key=(SELECT patient_key FROM changes WHERE change_no=277) WHERE change_no=2581")
        result = sync()
        assert (result["end"], result["updated"], result["added"]) == (2581, 1, 1)
        assert q("GET", "/release")["status"] == "DRAFT"
        assert sync()["status"] == "UNCHANGED"
        assert q("POST", "/records", {"view": "labs"})["total"] == 2305
        assert q("POST", "/records", {"view": "labs", "datasetId": first["datasetId"]})["total"] == 2304
        a.release()
        # Approved downloads have independent ledgers. Frozen rows must be identical.
        assert before == exported(first)
        after = exported(second)
        assert len(after) == 275 and sum(len(r["lis_measurements"]) for r in after) == 2304
        assert sum(r.get("diagnosis_edition", "").startswith("ICD-10-CM@") and r["primary_icd10_code"] == "N17.9"
                   for r in after) == 4
        a.ok("迟到补录、阻断重试、原快照复现和双审下载", old=2304, current=2305)
        db.execute("INSERT INTO changes(change_no,domain,operation,record_key) SELECT NULL,'LIS','DELETE',record_key FROM changes WHERE change_no=276")
        assert sync()["deleted"] == 1
        assert q("POST", "/records", {"view": "labs"})["total"] == 2304
        a.release()
        for ds in (first, second):
            q("POST", "/records", {"datasetId": ds["datasetId"]}, client=a.viewer, expected=409)
            q("POST", "/exports", {"datasetId": ds["datasetId"], "format": "jsonl", "purpose": REASON,
              "expiresInHours": 1, "maxDownloads": 1}, client=a.viewer, expected=409)
        assert q("GET", "/feeds")["sources"][1]["watermark"] == 2582
        a.ok("第二次增量撤回、已发布查询及再次申请拦截", checkpoint=2582)

    def run(self, db, source):
        op, reviewer = self.login("operator"), self.login("review_b")
        self.ingest(op, source)
        first = self.audit.query("POST", "/datasets", {"name": "院内只读回放", "versionTag": "v1"})
        self.dictionary(op, reviewer)
        second = self.snapshots(op, first)
        self.correction(op, reviewer, second)
        self.changes(db, first, second)
        assert not self.errors, self.errors[:3]


def connection(audit, directory, contract):
    audit.new(f"院内增量核验 {contract}")
    folder = directory / audit.tid
    folder.mkdir(parents=True)
    source = folder / "source.db"
    spec = {"engine": "sqlite", "database": str(source), "contract": contract}
    (folder / (SOURCE + ".json")).write_text(json.dumps(spec))
    return source


def all_results(audit, directory, data, tid):
    """Full result contract. Zero, qualitative, unavailable, hidden and unitless values stay distinct."""
    source = connection(audit, directory, 3)
    q = audit.query
    columns = q("GET", "/feeds")["typed"]
    with closing(sqlite3.connect(source.as_uri(), uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS src", ((data / "research/research.sqlite3").as_uri() + "?mode=ro",))
        db.execute(f"CREATE TABLE hospital_changes(change_no INTEGER PRIMARY KEY,{','.join(columns[1:])})")
        db.execute("""INSERT INTO hospital_changes SELECT NULL,'HIS','UPSERT',syxh,syxh,id_card,admit_date,
            dept_name,local_diag_code,local_diag_name,'','','2026-04-01T01:00:00Z','','','','','','','','',''
            FROM src.raw_visits WHERE tenant_id=? ORDER BY rowid""", (tid,))
        db.execute("""INSERT INTO hospital_changes SELECT NULL,'LIS','UPSERT',lab_id,syxh,pat_id_card,exam_date,
            '',local_code,local_name,val,unit,'2026-04-01T01:00:00Z','','',range_low,range_high,'','','',
            CASE WHEN val IS NOT NULL THEN CASE WHEN trim(unit)='' THEN 'NO_UNIT' ELSE 'NUMBER' END
                 WHEN val_text='___' THEN 'WITHHELD' WHEN val_text='' THEN 'EMPTY' ELSE 'TEXT' END,
            CASE WHEN val IS NULL AND val_text='___' THEN '' ELSE val_text END
            FROM src.raw_labs WHERE tenant_id=? ORDER BY rowid""", (tid,))
        expected = Counter(db.execute("""SELECT local_code,local_name,val,trim(unit),range_low,range_high
                                      FROM src.raw_labs WHERE tenant_id=?""", (tid,)))
        db.commit()
    progress, totals = 0, Counter()
    for batch in range(16):
        plan = q("POST", "/feeds/preview", FEED)
        assert plan["start"] == progress and plan["status"] == "PREVIEW"
        done = q("POST", "/feeds/run", {**FEED, "token": plan["token"]})
        assert done["added"] == done["end"] - progress and done["more"] == (batch < 15)
        progress = done["end"]
        totals.update(done.get("review", {}))
        if batch == 4:
            audit.server.stop()
            audit.server.start(data)
            audit.login()
            assert progress == 25000
    assert progress == 79582 and q("POST", "/feeds/preview", FEED)["total"] == 0
    assert totals == {"NO_UNIT": 4512, "EMPTY": 5424, "WITHHELD": 45}
    checks = {r["ruleCode"]: r for r in q("GET", "/qc/preview")["checks"]}
    # The hospital feed carries no MIMIC provenance. Do not infer units from matching numbers.
    unit = checks["LAB-UNIT"]
    assert (unit["hits"], unit["reasons"]["uncertain"]["count"], checks["LAB-VALUE"]["hits"]) == (0, 4512, 5469)
    ds = q("POST", "/datasets", {"name": "全量检验"})
    audit.release()
    result = [json.loads(line) for line in audit.download(ds["datasetId"], "jsonl").splitlines()]
    labs = [lab for ep in result for lab in ep["lis_measurements"]]
    assert (len(result), len(labs)) == (275, 79307)
    assert Counter((r["localCode"], r["localItemName"], r["valueAsNumber"], r["unitStd"],
                    r["rangeLow"], r["rangeHigh"]) for r in labs) == expected
    audit.ok("完整检验、质控、重启续接和双审回读", batches=16, labs=len(labs), **totals)


def exercise(audit, directory, original, tid, out):
    source = connection(audit, directory, 1)
    with closing(sqlite3.connect(source)) as db, sync_playwright() as pw:
        view(db, original, tid)
        browser = pw.chromium.launch(channel="chrome", headless=True)
        test = Check(audit, browser, out)
        try:
            test.run(db, source)
        except Exception:
            if test.last:
                test.last.screenshot(path=out / "failure.png")
            print("browser errors", test.errors[:3])
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    os.umask(0o077)
    pc.prepare(True)
    with tempfile.TemporaryDirectory(prefix="continuity-qa-") as tmp:
        directory = Path(tmp) / "connections"
        app = pc.smoke.Server(shutil.which("java"), pc.JAR, Path(tmp))
        with patch.dict(os.environ, PILOT_FEED_DIR=str(directory)):
            try:
                data = Path(tmp) / "data"
                app.start(data)
                audit = pc.Audit(app)
                audit.new("MIMIC-IV Demo")
                audit.upload(workflow.PACK / "mimic-hosp.zip")
                tid = audit.tid
                exercise(audit, directory, data / "research/research.sqlite3", tid, Path("output/continuity-browser"))
                all_results(audit, directory, data, tid)
            finally:
                app.stop()
