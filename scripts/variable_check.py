"""Rebuild the public MIMIC-IV Demo table from the source CSVs and compare every exported cell."""
import argparse
import csv
import datetime as dt
import hashlib
import io
import gzip
import json
import os
import shutil
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile

import project_spaces_check as flow
import public_fixtures as fixtures

EMAR = {"path":"variables/emar.csv.gz","size":734347,
    "sha256":"f14a4b5597abcc2e8d62d291c7839347ef6260d4c548ea534ab62df6b2f49adc",
    "url":"https://physionet.org/files/mimic-iv-demo/2.2/hosp/emar.csv.gz"}
SCOPE = dict(fields=dict(**flow.SCOPE["fields"],visits=["personId","episodeId","anchorEventDate"]),
             variables=["treatment","diagnosis","followup"])
PLAN = dict(firstHours=24,beforeHours=24,afterHours=24,days=30,treatment="Insulin",diagnosis=True,
            outcome="readmission",labs=[dict(code=code,unit="mg/dL",key=prefix,
                metrics=["first","baseline","after","delta","pct"]) for code,prefix in (("50931","glu"),("50912","cr"))])


def package(offline=True):
    root = fixtures.OUT
    fixtures.acquire(EMAR, root, offline)
    if not flow.SOURCE.exists():
        names = [r for r in json.loads(fixtures.LOCK.read_text()) if r["path"].startswith("mimic/hosp/")]
        assert len(names)==7
        for r in names:
            fixtures.acquire(r,fixtures.SRC,offline)
        fixtures.PACK.mkdir(parents=True,exist_ok=True)
        fixtures.write_zip(flow.SOURCE.name,{r["path"][6:]:(fixtures.SRC/r["path"]).read_bytes() for r in names})
    with ZipFile(flow.SOURCE) as z:
        sources = {f:z.read(f) for f in z.namelist()}
    assert len(sources)==7
    pinned = {r["path"]:r["sha256"] for r in json.loads(fixtures.LOCK.read_text())}
    for name,data in sources.items():
        assert hashlib.sha256(data).hexdigest()==pinned["mimic/"+name]
    sources["hosp/emar.csv.gz"] = (root/EMAR["path"]).read_bytes()
    fixtures.write_zip("mimic-variables.zip", sources)
    return sources


def reference(sources, tid, medication):
    sys.path.insert(0, str(flow.SOURCE.parents[3]/"backend-python"))
    from app.identity import episode_id
    def source(table):
        data = gzip.decompress(sources["hosp/"+table+".csv.gz"]).decode()
        return enumerate(csv.DictReader(io.StringIO(data)),2)
    clock = dt.datetime.fromisoformat
    def pair(r):
        return r["subject_id"],r["hadm_id"]
    visits = {pair(r):(clock(r["admittime"]),clock(r["dischtime"]),n) for n,r in source("admissions")}
    dx = {pair(r):("ICD"+r["icd_version"],r["icd_code"].strip(),n)
          for n,r in source("diagnoses_icd") if r["seq_num"]=="1"}
    meds, labs = defaultdict(list), defaultdict(list)
    for n,r in source("emar"):
        if r["medication"].strip()==medication and r["event_txt"]=="Administered":
            meds[pair(r)].append((clock(r["charttime"]),n))
    for n,r in source("labevents"):
        if r["itemid"] in ("50931","50912") and r["valueuom"]=="mg/dL" and r["valuenum"]:
            labs[pair(r),r["itemid"]].append((clock(r["charttime"]),n,float(r["valuenum"])))
    expected = {}
    day = dt.timedelta(hours=24)
    def unique(candidates, last=False):
        ranked = sorted(candidates, reverse=last)
        return ranked[0] if ranked and (len(ranked)==1 or ranked[0][0]!=ranked[1][0]) else None
    for k,(start,end,number) in visits.items():
        ident = episode_id(tid,"MIMIC_H_"+k[1])
        given = unique(r for r in meds[k] if start<=r[0]<=end)
        later = unique((when,seq) for (person,_),(when,_,seq) in visits.items() if person==k[0] and end<when<=end+30*day)
        row = dict(episodeId=ident,tx_hours=round((given[0]-start).total_seconds()/3600,6) if given else None)
        refs = {"episodeId":[number],"personId":[number],"tx_hours":[given[1]] if given else []}
        for item,name in (("50931","glu"),("50912","cr")):
            times = [r for r in labs[k,item] if start<=r[0]<=end]
            first = unique(r for r in times if r[0]<start+day)
            pre = given and unique((r for r in times if given[0]-day<=r[0]<given[0]),True)
            post = given and unique(r for r in times if given[0]<r[0]<=given[0]+day)
            diff = round(post[2]-pre[2],10) if pre and post else None
            pct = round(100*diff/pre[2],6) if diff is not None and pre[2] else None
            for metric,record in [("first",first),("baseline",pre),("after",post)]:
                field = name+"_"+metric
                row[field] = record[2] if record else None
                refs[field] = ([given[1]] if given and metric!="first" else [])+([record[1]] if record else [])
            for metric,val in (("delta",diff),("pct",pct)):
                field = name+"_"+metric
                row[field] = val
                refs[field] = [x[1] for x in (pre,given,post) if x]
        row["dx_system"],row["dx_code"],line = dx.get(k,(None,None,None))
        refs["dx_system"] = refs["dx_code"] = [line] if line else []
        row.update(followup=1 if later else None,
                   followup_days=round((later[0]-end).total_seconds()/86400,6) if later else None)
        refs["followup"] = refs["followup_days"] = [later[1]] if later else []
        expected[ident] = (row,refs,k[0])
    assert len(expected)==275
    return expected


def exercise(a, folder, actor, doctor, medication, name, sources):
    q = a.query
    a.tid = q("POST","/projects",dict(title=name,goal=flow.PURPOSE,scope=SCOPE))["tenantId"]
    flow.authorize(a,{"review_a":"REVIEW","review_b":"REVIEW","viewer":"READ","steward":"GOVERN",doctor[0]:"RESEARCH"})
    flow.upload(a,folder)
    p = flow.govern(a,actor)
    def act(api, **kw):
        return flow.action(a,p,api,doctor[1],**kw)
    catalog = act("preview-cohort",view="variable-options")
    assert medication in {t["code"] for t in catalog["treatment"]}
    cohort = act("cohort",name="住院全集",criteria=dict(domain="visits"))
    assert cohort["events"]==275
    selection = dict(domain="analysis",plan=dict(PLAN,treatment=medication))
    args = dict(cohortId=cohort["id"],selection=selection)
    sample = act("preview-extract",**args)
    assert sample["total"]==275 and sample["patients"]==100 and len(sample["fields"])==17
    key = act("freeze",**args,preview=sample["proof"],confirm=True,name=name,versionTag="v1")["datasetId"]
    grant, rows = flow.receipt(a,key,sample,"zip",sample["fields"])
    expected = reference(sources,a.tid,medication)
    assert set(expected)=={r["episodeId"] for r in rows}
    identities = {}
    for r in rows:
        values,_,person = expected[r["episodeId"]]
        assert {k:v for k,v in r.items() if k!="personId"}==values, [f for f,v in values.items() if r[f]!=v]
        assert identities.setdefault(person,r["personId"])==r["personId"]
    assert len(set(identities.values()))==100
    assert sample["missing"]=={f:sum(r[f] is None for r in rows) for f in sample["fields"]}
    assert sample["complete"]==sum(None not in r.values() for r in rows)
    import sqlite3,zlib
    from contextlib import closing
    database = folder/"data/research/research.sqlite3"
    with closing(sqlite3.connect(database.as_uri()+"?mode=ro",uri=True)) as db:
        raw, = db.execute("SELECT content FROM dataset_snapshots WHERE tenant_id=? AND dataset_id=?",(a.tid,key)).fetchone()
    entries = json.loads(zlib.decompress(raw))
    for entry in entries:
        ep = entry["episodeId"]
        found = {k:[r["line"] for r in item["sources"]] for k,item in entry["_trace"].items()}
        assert found==expected[ep][1], [k for k in found if found[k]!=expected[ep][1][k]]
    path = "/exports/"+grant["id"]+"/download"
    payload = q("POST",path,{},client=a.viewer)
    with ZipFile(io.BytesIO(payload)) as z:
        manifest = json.loads(z.read("manifest.json"))
        for member in ("dictionary.json","lineage.jsonl"):
            assert hashlib.sha256(z.read(member)).hexdigest()==manifest[member]
        assert json.loads(z.read("dictionary.json"))["fields"]==sample["dictionary"]
        lines = [json.loads(r) for r in z.read("lineage.jsonl").splitlines()]
        table = csv.DictReader(io.StringIO(z.read("records.csv").decode("utf-8-sig")))
        assert len(lines)==len(rows)
        for row,record,line,entry in zip(rows,table,lines,entries,strict=True):
            ep = row["episodeId"]
            assert entry["episodeId"]==line["episodeId"]==ep
            assert record=={k:"" if v is None else str(v) for k,v in row.items()}
            assert set(line["cells"])==set(row)
            for field, cell in line["cells"].items():
                trace = entry["_trace"][field]
                raw = json.dumps([key,ep,field,trace],sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()
                assert cell==dict(reason=trace["reason"],traceId=hashlib.sha256(raw).hexdigest()[:20])
                assert bool(cell["reason"])==(row[field] is None)
    row = min(rows,key=lambda r:sum(v is None for v in r.values()))
    lineage = next(l["cells"] for l in lines if l["episodeId"]==row["episodeId"])
    for field in sample["fields"]:
        check = dict(datasetId=key,episodeId=row["episodeId"],field=field)
        evidence = q("POST","/projects/content",check,client=doctor[1])
        assert evidence["value"]==row[field] and lineage[field]["traceId"]==evidence["traceId"]
    q("POST","/projects/content",check,client=a.viewer,expected=403)
    print("逐单元格复算、来源定位、发布、双审下载通过",medication,len(rows),len(sample["fields"]),sample["complete"],sample["missing"],flush=True)
    return dict(tid=a.tid,dataset=key,download=path,sha256=grant["fileHash"],rows=rows,sample=sample,entries=entries)


def browser_check(a, result):
    from playwright.sync_api import sync_playwright, expect
    from project_browser import ChromeCheck, button
    from project_spaces_browser import ready
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome",headless=True)
        try:
            ui = ChromeCheck(a,browser,flow.OUT/"variables")
            page = ui.login("study_a")
            page.goto("/research/flow?tenantId="+a.tid+"&step=extract&mode=variables")
            button(page,"填入公开样本示例").click()
            button(page,"预览研究表").click()
            expect(page.locator(".vr-grid th")).to_have_count(17,timeout=25000)
            ui.capture(page,"preview")
            page.get_by_label("按变量完整度筛选").select_option("+*")
            ready(page)
            expect(page.locator(".vr-grid tbody tr")).to_have_count(result["sample"]["complete"])
            page.locator('td[data-field="glu_delta"] button').first.click()
            expect(page.locator(".vr-evidence .vr-source")).to_have_count(4,timeout=15000)
            ui.capture(page,"trace")
            page.keyboard.press("Escape")
            page.set_viewport_size(dict(width=390,height=844))
            expect(page.locator(".vr-visit>div")).to_have_count(17)
            ui.capture(page,"mobile")
            page.get_by_label("按变量完整度筛选").select_option("followup")
            ready(page)
            page.locator('.vr-visit [data-field="followup"] button').click()
            expect(page.locator(".vr-evidence")).to_contain_text("结局未知",timeout=15000)
            assert not ui.errors,ui.errors
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--download",action="store_true",help="取回公开的 eMAR 补充表")
    parser.add_argument("--prepare-only",action="store_true")
    parser.add_argument("--browser",action="store_true",help="使用 Chrome 验证研究表和逐格追溯")
    opts = parser.parse_args()
    os.umask(0o077)
    sources = package(not opts.download)
    if opts.prepare_only:
        return
    with tempfile.TemporaryDirectory(prefix="variable-acceptance-") as tmp:
        folder = Path(tmp)
        flow.prepare(folder)
        with ZipFile(folder/"stays.zip","a") as stays:
            stays.writestr("hosp/emar.csv.gz",sources["hosp/emar.csv.gz"])
        pc = flow.pc
        server = pc.smoke.Server(shutil.which("java"),os.getenv("PILOT_QA_JAR") or pc.JAR,folder)
        try:
            server.start(folder/"data")
            a = pc.Audit(server)
            admin = pc.smoke.Client(server.base)
            admin.call("POST","/auth/login",dict(username="bootstrap",password=a.password))
            ca,cb,operator = [flow.new_account(a,admin,n) for n in ("study_a","study_b","steward")]
            a.query("GET","/workspaces",client=ca)
            first = exercise(a,folder,operator,("study_a",ca),"Insulin","演示 · 治疗前后检验 A",sources)
            if opts.browser:
                browser_check(a,first)
            second = exercise(a,folder,operator,("study_b",cb),"Heparin","演示 · 治疗前后检验 B",sources)
            assert not {r["episodeId"] for r in first["rows"]}&{r["episodeId"] for r in second["rows"]}
            a.query("POST","/projects/content",dict(datasetId=first["dataset"]),client=cb,expected=404)
            server.stop()
            server.start(folder/"data")
            a.login()
            for run in [first,second]:
                a.tid = run["tid"]
                assert hashlib.sha256(a.query("POST",run["download"],{},client=a.viewer)).hexdigest()==run["sha256"]
                assert a.query("GET","/audit/verify",client=a.review_a)["valid"]
            a.query("POST","/release/revoke",dict(datasetId=second["dataset"],revision=2,comment=flow.PURPOSE),client=a.review_a)
            a.query("POST",second["download"],{},client=a.viewer,expected=409)
            a.tid = first["tid"]
            assert hashlib.sha256(a.query("POST",first["download"],{},client=a.viewer)).hexdigest()==first["sha256"]
            print("项目隔离、重启、撤回和另一版独立下载通过",flush=True)
        finally:
            server.stop()


if __name__=="__main__":
    main()
