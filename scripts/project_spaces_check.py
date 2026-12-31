"""Offline acceptance of isolated projects against the original MIMIC-IV Demo tables."""
from collections import Counter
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

import stay_check
from project_check import pc, pointer
from public_workflow import masked, PURPOSE

SOURCE = pc.PACK / "mimic-hosp.zip"
SCOPE = {"fields": {"labs": ["personId", "episodeId", "measureTimeShifted", "localCode", "unitStd", "valueAsNumber", "loincCode"]}}
FIELDS = ["episodeId", "localCode", "unitStd", "valueAsNumber", "loincCode"]
OUT = pc.ROOT / "output/project-workflow"


def prepare(folder):
    """Split source tables, never split patients or link lab rows without a stay."""
    with ZipFile(SOURCE) as z, ZipFile(folder/"stays.zip", "w") as stays, ZipFile(folder/"labs.zip", "w") as labs:
        for file in z.namelist():
            target = labs if Path(file).name in ("d_labitems.csv.gz", "labevents.csv.gz") else stays
            target.writestr(file, z.read(file))
        def rows(table):
            return csv.DictReader(io.StringIO(gzip.decompress(z.read("hosp/" + table + ".csv.gz")).decode()))
        visits = {r["hadm_id"]: r["subject_id"] for r in rows("admissions")}
        events = []
        unlinked = empty = missing_both = 0
        for r in rows("labevents"):
            stay = r["hadm_id"]
            blank = not (r["value"].strip() or r["valuenum"].strip())
            if not stay:
                unlinked += 1
                missing_both += blank
                continue
            assert visits[stay] == r["subject_id"]
            if blank:
                empty += 1
                continue
            events.append((stay, r["itemid"], r["valueuom"], float(r["valuenum"]) if r["valuenum"] else None))
    assert (len(set(visits.values())), len(visits), len({r[0] for r in events}), len(events), unlinked) == (
        100, 275, 252, 73883, 28420)
    assert (len(events) + empty, empty, missing_both) == (79_307, 5_424, 4_164)
    return visits, events


def authorize(audit, members):
    q = audit.query
    users = {p["name"].split()[-1]:p["id"] for p in q("GET", "/projects/directory")}
    space = q("GET", "/projects")["space"]
    args = dict(projectId=space["id"], revision=space["revision"])
    for user, duty in members.items():
        uid = users[user]
        q("POST", "/projects/member", dict(args, userId=uid, duty=duty), headers={"X-Project-Target":uid})
        args["revision"] += 1
    q("POST", "/projects/authorize", dict(args, decision="APPROVED", comment=PURPOSE), client=audit.review_a)


def upload(audit, folder):
    stays = audit.upload(folder/"stays.zip")
    labs = audit.upload(folder/"labs.zip")
    assert stays["mimic"]["admissions"] == 275
    assert labs["mimic"] == dict(admissions=0, labRows=107727, linkedLabs=73883, noAdmissionId=28420, unmatchedVisit=0, unmatchedInvalid=4164)
    gate = labs["gate"]
    assert (gate["accepted"],gate["held"],gate["mode"],gate["blocked"]) == (73883,33844,"isolate",False)
    exclude(audit, {"OUTSIDE":23589,"UNIQUE":667,"RESULT":9588})
    return [stays["batchId"], labs["batchId"]]


def exclude(audit, expected):
    groups = audit.query("GET","/intake/issues")["groups"]
    assert {g["kind"]:g["count"] for g in groups}==expected
    for group in groups:
        preview = audit.query("POST","/intake/inspect",group)
        req = audit.query("POST","/intake/propose",dict(group,proof=preview["proof"],action="EXCLUDE",
                                                        reason="本次仅核对原表有住院号且结果列非空的记录"))
        data = dict(decisionId=req["id"])
        check = audit.query("POST","/intake/inspect",data,client=audit.review_a)
        decision = audit.query("POST","/intake/review",dict(data,proof=check["proof"],decision="APPROVE",
                                                            comment=PURPOSE),client=audit.review_a)
        assert decision["status"]=="EXCLUDED" and decision["count"]==group["count"]


def compare_model(audit, actor, assessed):
    def ask(**params):
        return audit.query("POST", "/standards/assist", params, client=actor)
    sample = "葡萄糖" if "葡萄糖" in audit.query("GET", "/projects")["space"]["title"] else "肌酐"
    trial = ask(instruction=f"只看{sample}，单位 mg/dL，找能映射的项目")
    assert trial["status"] == "DRAFT" and trial["mode"] == "local", trial
    assert trial["rule"] == dict(action="MAP", concept=sample, unit="mg/dL", specimen="", editionId="")
    single = audit.query("POST", "/standards/trial", {"keys":[t["key"] for t in assessed],
                         "rule":trial["rule"]}, client=actor)
    assert single["ready"] == 1 and single["matched"] == (2304 if sample=="葡萄糖" else 2366)
    q = audit.query
    run = q("POST", "/standards/batch", dict(keys=[t["key"] for t in assessed],aliases=False),client=actor)
    assert run["waiting"]==36
    for remaining in range(36,0,-1):
        row = next(t for t in run["items"] if t["status"]=="WAIT")
        args = dict(id=run["id"],key=row["key"])
        run = q("POST","/standards/batch/next",args,client=actor)
        assert run["waiting"]==remaining-1,run.get("paused")
        if remaining==36:
            q("POST","/standards/batch/next",args,client=actor,expected=409)
            run = q("POST","/standards/batch/view",{"id":run["id"]},client=actor)
    results = []
    for t,v in zip(assessed,run["items"]):
        assert t["key"]==v["key"]
        c = (t.get("candidate") or {}).get("stdCode")
        if not c:
            assert not v["called"] and v["status"] == "SKIP", v
        if v["status"] == "AGREE":
            assert c and c == v["code"]
        results.append(dict(rank=t["assessment"]["rank"], item=t["localCode"], unit=t["unit"], expected=c,
                            decision=v["status"], called=v["called"], options=v.get("options",0), note=v["message"]))
    agree = sum(x["decision"] == "AGREE" for x in results)
    called = sum(x["called"] for x in results)
    (OUT/f"model-{sample}.json").write_text(json.dumps({"name":trial["model"],"results":results},ensure_ascii=False,indent=2))
    assert called == 36, (called, agree)
    audit.ok("本机模型批量比对 · "+sample, answers=called, agreed=agree, mixedChoices=sum(x["options"]>1 for x in results), precheckHeld=13, draftRows=single["matched"])
    return run


def mapping(audit, actor):
    q = audit.query
    def terms():
        return [t for t in q("GET", "/standards/catalog", client=actor)["items"] if t.get("assessment")]
    assessed = terms()
    keys = [t["key"] for t in assessed if t.get("candidate")]
    assert (len(assessed),len(keys)) == (49,36)
    assert sum(t["assessment"].get("isolated",0) for t in assessed if t.get("candidate")) == 109
    before = q("POST","/qc/effects",{},client=actor)
    baseline = q("POST","/qc/baseline",dict(proof=before["proof"]),client=actor)["id"]
    run = None
    if os.getenv("CHECK_LOCAL_MODEL") == "1":
        run = compare_model(audit, actor, assessed)
        assert not any(t["history"] for t in terms())
    rule = dict(action="MAP",concept="",unit="",specimen="",editionId="")
    plan = {"rule":rule,"keys":[t["key"] for t in assessed]}
    result = q("POST", "/standards/trial", plan, client=actor)
    assert result["totals"] == dict(READY=49734,HOLD=15819) and result["ready"] == 36
    existing = q("GET","/standards/catalog",client=actor)["features"]
    assert not existing["presets"] and not existing["vocabulary"]
    params = dict(name="高频检验核对", proof=result["proof"])
    q("POST","/standards/presets",params,expected=409)
    preset, = q("POST","/standards/presets",params,client=actor)
    plan["presetId"] = preset["id"]
    trial = q("POST","/standards/trial",plan,client=actor)
    assert result["proof"] != trial["proof"] and result["totals"] == trial["totals"]
    plan["proof"] = trial["proof"]
    q("POST", "/standards/trial", plan, client=audit.viewer, expected=403)
    audit.ok("项目映射条件复用、范围重算与账号隔离", ready=trial["ready"], records=trial["matched"])
    csv_data = q("POST", "/standards/template", dict(keys=keys, prepared=True), client=actor)["text"]
    preview = q("POST", "/standards/preview", {"csv": csv_data}, client=actor)
    assert (preview["terms"],preview["rows"]) == (36,49734)
    def approve(n):
        entries = [dict(key=t["key"], revision=t["revision"]) for t in terms() if t.get("pending")]
        assert len(entries)==n
        q("POST","/standards/review",dict(entries=entries,decision="APPROVED",reason=PURPOSE),client=audit.review_b)
    batch_rows = chosen = 0
    if run:
        selected = [dict(key=i["key"]) for i in run["items"] if i["status"]=="AGREE"]
        chosen=len(selected)
        assert chosen>0
        payload = {"batch":dict(id=run["id"],selected=selected)}
        trial = q("POST","/standards/preview",payload,client=actor)
        batch_rows=sum(i["count"] for i in run["items"] if i["status"]=="AGREE")
        assert (trial["terms"],trial["rows"])==(chosen,batch_rows)
        q("POST","/standards/submit",payload,client=actor)
        q("POST","/standards/submit",payload,client=actor,expected=409)
        approve(chosen)
        report=q("POST","/qc/effects",{"baselineId":baseline},client=actor)
        assert report["activity"]["rows"]==batch_rows and report["activity"]["applied"]==chosen
        assert next(i for i in report["rows"] if i["code"]=="STD-LAB")["reduction"]==batch_rows
        # The independent, pre-reviewed public reference is tested separately from model agreement.
        remaining=q("POST","/standards/trial",plan,client=actor)
        assert remaining["ready"]==36-chosen
        plan["proof"]=remaining["proof"]
    if chosen<36:
        q("POST", "/standards/submit", {"plan":plan}, client=actor)
        q("POST", "/standards/submit", {"plan":plan}, client=actor, expected=409)
        approve(36-chosen)
    report=q("POST","/qc/effects",{"baselineId":baseline},client=audit.review_a)
    against=q("POST","/qc/effects",{},client=actor)
    assert report["rows"]==against["rows"]
    result=next(i for i in report["rows"] if i["code"]=="STD-LAB")
    assert (result["before"]["hits"],result["after"]["hits"],result["reduction"])==(73883,24149,49734)
    assert all(i["comparable"] for i in report["rows"])
    audit.ok("同源复算与治理前基线一致",before=73883,after=24149,batchRows=batch_rows,
             independentRows=49734-batch_rows, activity=report["activity"])
    checks = q("GET", "/qc/preview", client=actor)["checks"]
    assert checks and all("hits" in c for c in checks)
    audit.ok("高频检验与质控", assessed=49, approved=36, pending=13, mapped=49734, rules=len(checks))


def quality(audit, actor):
    q = audit.query
    q("GET", "/qc/scan", client=audit.viewer, expected=403)
    scan = q("GET", "/qc/scan", client=actor)
    items = {r["code"]: r for r in scan["items"]}
    assert scan["events"] == 275
    labs = items["STD-LAB"]["stats"]
    assert labs["records"] == 73883 and labs["hits"] == 73883 - 49734, labs
    values = {t["ruleCode"]:t for t in q("GET", "/qc/preview", client=actor)["checks"]}
    for code, item in items.items():
        assert all(values[code][k] == item["stats"][k] for k in ("records","hits","events"))
    catalog = q("GET","/standards/catalog",client=actor)["items"]
    request = dict(code="STD-LAB", proof=items["STD-LAB"]["proof"])
    q("POST", "/qc/terms", request, client=audit.viewer, expected=403)
    terms = q("POST", "/qc/terms", request, client=actor)
    assert items["STD-LAB"]["termCount"] == len(terms) == 351 and terms[:5] == items["STD-LAB"]["top"]
    assert sum(t["hits"] for t in terms) == labs["hits"] and sum(t["hits"] for t in terms[:3]) == 6766
    assert {t["key"]:t["hits"] for t in terms} == {t["key"]:t["count"] for t in catalog
        if t["domain"]=="MEASUREMENT_LIS" and not t.get("active")}
    knowledge = [t for t in catalog if t.get("active")]
    assert len(knowledge)==36 and all(t["knowledge"]["state"]=="SAMPLE" and not t.get("prior") for t in knowledge)
    args = {"basis":"核实命中范围，仅提示核对，不改原始值"}
    code = "LAB-UCUM"
    if os.getenv("CHECK_LOCAL_MODEL") == "1":
        advice = q("POST", "/qc/assist", {"aim":"STANDARD"},client=actor)
        code = advice["code"]
        assert advice["proof"] == items[code]["proof"] and advice["rationale"]
        args.update(adviceId=advice["id"])
    args.update(code=code, proof=items[code]["proof"])
    request = q("POST","/qc/propose",args,client=actor)
    q("POST","/qc/propose",args,client=actor,expected=409)
    decision = dict(request, decision="APPROVED", reason="独立核对来源和范围")
    q("POST","/qc/review",decision,client=actor,expected=403)
    assert not any(r["ruleCode"]==code for r in q("GET","/qc/catalog",client=actor)["qcRules"])
    q("POST","/qc/review",decision,client=audit.review_b)
    issues = [i for i in q("GET","/qc/catalog",client=actor)["qcIssues"] if i["ruleCode"]==code]
    stats = items[code]["stats"]
    assert stats["events"]==len(issues)>0 and all(i["severity"]=="WARNING" for i in issues)
    assert stats["people"]==len({i["personId"] for i in issues})
    assert stats["hits"]==sum(int(i["rawConflictSnapshot"].split()[1]) for i in issues)
    scoped_check(audit,actor)
    b = q("GET","/projects",client=actor)
    gov = next(a for a in b["assets"] if a["id"]==b["projects"][0]["governanceId"])
    if gov["stale"]:
        q("POST","/batches/change",dict(pointer(gov),action="check"),client=actor)
    audit.ok("项目质控预检与工单对账",rule=code,model=scan["model"] if "adviceId" in args else "",
             stats=stats, knowledge=len(knowledge), labTerms=len(terms), checks={k:v["stats"] for k,v in items.items()})


def scoped_check(audit,actor):
    q=audit.query
    draft=q("POST","/qc/draft",{"instruction":"原码 50955 的检验结果为空时提示"},client=actor)
    assert draft["code"]=="LAB-VALUE@50955" and bool(draft["model"])==(os.getenv("CHECK_LOCAL_MODEL")=="1")
    trial=q("POST","/qc/trial",dict(base=draft["base"],local=draft["local"],draftId=draft["id"]),client=actor)
    item=trial["item"]
    assert item["stats"]["records"]==item["stats"]["hits"]==17
    body=dict(code=item["code"],proof=item["proof"],trialId=trial["trialId"],basis="核实公开数据中空白或隐藏的检验结果")
    key=q("POST","/qc/propose",body,client=actor)["id"]
    q("POST","/qc/review",dict(id=key,decision="APPROVED",reason=PURPOSE),client=audit.review_b)
    issues=[i for i in q("GET","/qc/catalog",client=actor)["qcIssues"] if i["ruleCode"]==draft["code"]]
    assert len(issues)==item["stats"]["events"] and all(i["severity"]=="WARNING" for i in issues)
    assert sum(int(i["rawConflictSnapshot"].split()[1]) for i in issues)==17
    audit.ok("中文起草、试跑、独立复核与执行",source=draft["source"],code=draft["code"],stats=item["stats"])
    origin, = q("GET","/qc/scan", client=actor)["reusable"]
    assert origin["code"]==draft["code"] and origin["id"]==key
    copied=q("POST","/qc/trial",dict(base="LAB-VALUE",local="50873",origin=origin),client=actor)
    item=copied["item"]
    assert item["code"]=="LAB-VALUE@50873" and item["stats"]["hits"]==item["stats"]["records"]==7
    proposal=dict(code=item["code"],trialId=copied["trialId"],proof=item["proof"],basis="复算第二个检验原码的遮蔽结果")
    sent=q("POST","/qc/propose",proposal,client=actor)
    q("POST","/qc/review",dict(**sent,decision="APPROVED",reason=PURPOSE),client=audit.review_b)
    issues=[i for i in q("GET","/qc/catalog",client=actor)["qcIssues"] if i["ruleCode"]==item["code"]]
    assert sum(int(i["rawConflictSnapshot"].split()[1]) for i in issues)==7 and len(issues)==item["stats"]["events"]
    audit.ok("复用原码规则、独立复核与工单复算", origin=origin["code"], code=item["code"], stats=item["stats"])


def govern(audit, actor=None):
    q = audit.query
    board = q("GET", "/projects")
    sources = [pointer(row) for row in board["assets"] if row["step"] == "ingest"]
    project = board["projects"][0]
    key = q("POST", "/projects/bind", dict(sources=sources, projectId=project["id"],
            token=project["token"], version=board["version"]))["taskId"]
    def step(action, who=None, **kw):
        p = q("GET", "/projects")["projects"][0]
        assert p["tasks"][0]["batchId"] == p["governanceId"]
        args = dict(projectId=p["id"], token=p["token"], taskId=key, action=action, comment=PURPOSE, **kw)
        headers = {"X-Project-Target":kw["assigneeId"]} if "assigneeId" in kw else {}
        return q("POST", "/projects/task", args, client=who, headers=headers)
    if actor:
        step("assign", assigneeId=actor.id)
    step("start", actor)
    mapping(audit, actor)
    quality(audit, actor)
    step("govern", actor)
    fused = q("POST", "/fusion/execute", {}, client=actor)
    assert len(fused)==275 and sum(len(e["lisDetails"]) for e in fused)==73883
    assert len({e["personId"] for e in fused})==100
    assert sum(bool(e["lisDetails"]) for e in fused)==252
    del fused
    step("submit", actor)
    step("approve", audit.review_a)
    p = q("GET", "/projects")["projects"][0]
    assert p["ready"] and not p["errors"]
    return p


def evidence(audit, key, actor, doctor):
    def read(who=actor, status=200, **filters):
        return audit.query("POST", "/batches/evidence", dict(id=key, **filters), client=who, expected=status)
    read(doctor, 403)
    read(audit.viewer, 403)
    report = read(audit.review_a)
    ledger = report["balance"]
    source, = ledger["labs"].values()
    assert (source["input"],source["linked"],source["excluded"],source["difference"]) == (107727,73883,33844,0)
    for group,n in (("withLabs",252), ("withoutLabs",23), ("excluded",33844)):
        assert read(view="rows",group=group,size=1)["total"] == n
    assert read(view="terms",group="assessedMissing")["total"] == 13
    for query in ("血钾","Potassium"):
        item = next(r for r in read(view="terms",query=query)["rows"] if r["code"]=="50971")
        assert (item["displayName"],item["name"],item["count"])==("血钾","Potassium",2458)
    saved = report["history"][0]
    assert saved["action"]=="复核通过" and saved["digest"] == report["proof"]
    code = "STD-LAB"
    lab = next(r for r in report["rules"] if r["code"]==code)
    assert (lab["beforeHits"], lab["resolved"], lab["hits"]) == (73883, 49734, 24149)
    for group, total in (("before",73883), ("resolved",49734), ("hits",24149), ("missed",49734), ("introduced",0)):
        page = read(view="rows", rule=code, group=group, size=1, proof=report["proof"])
        assert page["total"] == total
    past = read(runId=saved["id"], view="rows", rule=code, group="missed", size=10)
    assert past["total"] == 49734 and all(code in r["checked"] and code not in r["hits"] for r in past["rows"])
    terms = read(view="terms", domain="MEASUREMENT_LIS", group="mapped")
    assert (terms["total"],terms["records"]) == (36,49734)
    glucose, = read(view="terms", query="50931")["rows"]
    assert (glucose["target"],glucose["count"]) == ("2345-7",2304)
    live = read(view="rows", term=glucose["key"], size=1)
    past = read(audit.review_b, runId=saved["id"], view="rows", term=glucose["key"], size=1)
    assert live["total"] == past["total"] == 2304
    assert live["rows"][0]["id"] == past["rows"][0]["id"]
    assert live["rows"][0]["current"]["recordId"] and not past["rows"][0]["current"]
    plan = next(p for p in report["trials"] if p["presetId"] and p["matched"]==49)
    scope = read(view="terms",trialId=plan["id"])
    assert scope["records"] == plan["rows"] == 65553
    audit.ok("批次规则、对比与复核留存逐条核对", before=lab["beforeHits"], after=lab["hits"],
             mapped=terms["records"], glucose=live["total"], matched=scope["records"])


def action(audit, project, endpoint, actor=None, **params):
    body = dict(projectId=project["id"], token=project["token"], **params)
    return audit.query("POST", "/projects/" + endpoint, body, client=actor)


def choose(audit, project, code, minimum, actor=None):
    criteria = dict(domain="labs", code=code, unit="mg/dL", minimum=minimum)
    return action(audit, project, "cohort", actor, name=f"检验 {code} · 至少 {minimum} mg/dL", criteria=criteria)


def mixed_units(a, p, actor):
    cohort = action(a,p,"cohort",actor,name="核对同码多单位",criteria=dict(domain="labs",code="51249"))
    p = a.query("GET","/projects",client=actor)["projects"][0]
    selection = dict(fields=["localCode","valueAsNumber"],domain="labs",rows="hit",period="event",start="",end="")
    spec = dict(cohortId=cohort["id"],selection=selection)
    preview = action(a,p,"preview-extract",actor,**spec)
    risk = preview["delivery"]
    assert preview["total"]==2137 and risk["blocked"] and risk["mixed"]==1
    assert {g["unitStd"]:g["count"] for g in risk["groups"]} == {"g/dL":1158,"%":979}
    body = dict(projectId=p["id"],token=p["token"],preview=preview["proof"],confirm=True,
                name="缺单位的检验",versionTag="test",**spec)
    a.query("POST","/projects/freeze",body,client=actor,expected=409)
    selection["fields"].append("unitStd")
    safe = action(a,p,"preview-extract",actor,**spec)["delivery"]
    assert safe["numeric"]==2137 and not safe["blocked"]
    a.ok("51249 混合单位阻止冻结，明确单位后保留两组原值",numeric=safe["numeric"])


def freeze(audit, project, cohort, mode, tag, actor=None):
    selection = dict(fields=FIELDS, domain="labs", rows=mode, period="event", start="", end="")
    spec = dict(cohortId=cohort["id"], selection=selection)
    preview = action(audit, project, "preview-extract", actor, **spec)
    data = action(audit, project, "freeze", actor, preview=preview["proof"], confirm=True,
                  name="住院检验明细", versionTag=tag, **spec)
    assert data["total"] == preview["total"]
    return data["datasetId"], preview

def receipt(audit, key, preview, fmt, fields=FIELDS):
    q = audit.query
    info = dict(datasetId=key, comment=PURPOSE, revision=1)
    q("POST", "/projects/content", {"datasetId": key}, client=audit.viewer, expected=404)
    q("POST", "/release/publish", info, expected=403)
    result = q("POST", "/release/publish", info, client=audit.review_a)
    assert result["status"] == "PUBLISHED" and result["revision"] == 2
    first = q("POST", "/projects/content", dict(datasetId=key, size=10), client=audit.viewer)
    assert first["fields"] == fields and first["total"] == preview["total"] and first["rows"] == preview["rows"]
    request = q("POST", "/exports", dict(datasetId=key, revision=2, purpose=PURPOSE, format=fmt,
                expiresInHours=2, maxDownloads=4), client=audit.viewer)
    path = "/exports/" + request["id"]
    q("POST", path+"/download", {}, expected=403, client=audit.viewer)
    for who, status in ((audit.review_a, "PENDING_SECOND"), (audit.review_b, "APPROVED")):
        assert q("POST", path+"/review", pc.APPROVE, client=who)["status"] == status
    raw = q("POST", path+"/download", {}, client=audit.viewer)
    assert hashlib.sha256(raw).hexdigest() == request["fileHash"]
    if fmt == "zip":
        with ZipFile(io.BytesIO(raw)) as z:
            meta = json.loads(z.read("manifest.json"))
            assert meta["datasetId"] == key and meta["snapshot"] == result["sha256"]
            for ext in ("csv", "jsonl"):
                assert hashlib.sha256(z.read("records."+ext)).hexdigest() == meta[ext]
            table = list(csv.DictReader(io.StringIO(z.read("records.csv").decode("utf-8-sig"))))
            assert list(table[0]) == fields and len(table) == preview["total"]
            raw = z.read("records.jsonl")
    masked(raw)
    rows = [json.loads(line) for line in raw.splitlines()]
    assert rows[:10] == first["rows"] and len(rows) == preview["total"]
    assert all(set(row) == set(fields) for row in rows)
    return request, rows


def grouped(records):
    """Match multisets of values per stay, including duplicates, without reversing any pseudonym."""
    groups = {}
    for stay, *rest in records:
        groups.setdefault(stay, Counter())[tuple(rest)] += 1
    return Counter(frozenset(values.items()) for values in groups.values())


def reconcile(original, cohort, mode, rows):
    visits, labs = original
    rule = cohort["criteria"]
    item = [r for r in labs if r[1:3] == (rule["code"], rule["unit"])]
    hits = [r for r in item if r[3] is not None and r[3] >= rule["minimum"]]
    stays = {r[0] for r in hits}
    assert (len({visits[k] for k in stays}), len(stays), len(hits)) == (
        cohort["patients"], cohort["events"], cohort["hits"])
    expected = [r for r in {"hit":hits, "item":item, "all":labs}[mode] if r[0] in stays]
    expected_loinc = {"50931":"2345-7", "50912":"2160-0"}[rule["code"]]
    assert {r["loincCode"] for r in rows} == {expected_loinc}
    assert grouped(expected) == grouped([[row[k] for k in FIELDS[:-1]] for row in rows])
    return len(expected)


def new_account(audit, admin, username):
    user = admin.call("POST", "/users", dict(username=username, displayName="验收 " + username,
                      role="OPERATOR", password=audit.password))
    client = pc.smoke.Client(audit.server.base)
    client.call("POST", "/auth/login", dict(username=username, password=audit.password))
    client.id = user["id"]
    return client


def exercise(a, folder, raw, code, minimum, actor, scientist, other=None):
    q = a.query
    name = "MIMIC-IV Demo · " + ("葡萄糖检验" if code == "50931" else "肌酐检验")
    a.tid = q("POST", "/projects", dict(title=name, goal=PURPOSE, scope=SCOPE))["tenantId"]
    assert not q("GET", "/projects")["assets"]
    q("GET", "/bootstrap", expected=403)
    authorize(a, {"review_a":"REVIEW", "review_b":"REVIEW", "viewer":"READ", "steward":"GOVERN",
                  scientist[0]:"RESEARCH"})
    a.ok(name + " · 立项和授权")
    ids = upload(a, folder)
    p = govern(a, actor)
    assert (p["passed"], p["inventory"]["linked"], p["inventory"]["labs"]) == (275, 252, 73883)
    a.ok(name + " · 统一复核", admissions=p["passed"], linked=p["inventory"]["linked"], labs=p["inventory"]["labs"])
    doctor = scientist[1]
    evidence(a, p["governanceId"], actor, doctor)
    if other:
        assert not set(ids).intersection(other["sources"])
        assert other["tid"] not in {w["tenantId"] for w in q("GET", "/workspaces", client=doctor)}
        for path in ("/projects", "/datasets", "/exports", "/bootstrap"):
            doctor.study("GET", path, workspace=other["tid"], expected=403)
        q("POST", "/projects/content", {"datasetId":other["versions"][0]["id"]}, client=a.viewer, expected=404)
        q("POST", other["versions"][0]["download"], {}, client=a.viewer, expected=404)
    if not other:
        mixed_units(a,p,doctor)
        p = q("GET", "/projects")["projects"][0]
    x = choose(a, p, code, minimum, doctor)
    result = {"tid":a.tid, "name":name, "sources":ids, "governance":p["governanceId"],
              "cohort":x["id"], "patients":x["patients"], "events":x["events"], "hits":x["hits"], "versions":[]}
    modes = ["hit"] if other else ["hit", "item"]
    stays = set()
    for i, mode in enumerate(modes, 1):
        p = q("GET", "/projects", client=doctor)["projects"][0]
        key, preview = freeze(a, p, x, mode, f"v{i}", doctor)
        # Only these clinical projects had their source mappings changed by reviewer B.
        q("POST", "/release/publish", dict(datasetId=key,comment=PURPOSE,revision=1),client=a.review_b,expected=403)
        request, records = receipt(a, key, preview, "jsonl" if other else "zip")
        count = reconcile(raw, x, mode, records)
        stays.update(row["episodeId"] for row in records)
        result["versions"].append({"id":key, "rows":count, "mode":mode, "sha256":request["fileHash"],
                                   "download":"/exports/"+request["id"]+"/download"})
        a.ok(name + " · " + mode, patients=x["patients"], events=x["events"], hits=x["hits"], rows=count)
    p = q("GET", "/projects", client=doctor)["projects"][0]
    def preview(**params):
        return action(a, p, "preview-cohort", doctor, **params)
    spec, expected, result["screens"] = stay_check.compare(preview, SOURCE, a.tid, code, minimum)
    first = action(a, p, "cohort", doctor, name="入院 24 小时首次检验", **spec)
    key, table = freeze(a, p, first, "hit", "first-24h", doctor)
    request, records = receipt(a, key, table, "zip")
    stay_check.frozen(a.server.folder/"data/research/research.sqlite3", a.tid, key, expected, records)
    result["first"] = dict(id=key, rows=len(records), sha256=request["fileHash"], download="/exports/"+request["id"]+"/download")
    a.ok(name+" · 逐次住院与原表 SQL 核对、首值冻结、发布、双审和下载", checks=len(result["screens"]), rows=len(records))
    return result, stays

def main():
    os.umask(0o077)
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="project-acceptance-") as tmp:
        folder = Path(tmp)
        raw = prepare(folder)
        server = pc.smoke.Server(shutil.which("java"), os.getenv("PILOT_QA_JAR") or pc.JAR, folder)
        try:
            server.start(folder/"data")
            a = pc.Audit(server)
            admin = pc.smoke.Client(server.base)
            admin.call("POST", "/auth/login", dict(username="bootstrap", password=a.password))
            doctor_a, doctor_b, steward = [new_account(a, admin, k) for k in ("study_a", "study_b", "steward")]
            a.query("GET", "/workspaces", client=doctor_a)
            first, stays = exercise(a, folder, raw, "50931", 120, steward, ("study_a", doctor_a))
            second, other = exercise(a, folder, raw, "50912", 1.5, steward, ("study_b", doctor_b), first)
            assert not stays.intersection(other)
            assert second["tid"] not in {w["tenantId"] for w in a.query("GET", "/workspaces", client=doctor_a)}
            a.tid = first["tid"]
            two = first["versions"][-1]
            a.query("POST", "/release/revoke", dict(datasetId=two["id"], revision=2, comment=PURPOSE), client=a.review_a)
            a.query("POST", two["download"], {}, client=a.viewer, expected=409)
            server.stop()
            server.start(folder/"data")
            a.login()
            for info in (first, second):
                a.tid = info["tid"]
                versions = (info["versions"][0], info["first"])
                assert {v["datasetId"] for v in a.query("GET", "/datasets", client=a.viewer)} == {v["id"] for v in versions}
                for version in versions:
                    data = a.query("POST", version["download"], {}, client=a.viewer)
                    assert hashlib.sha256(data).hexdigest() == version["sha256"]
                assert a.query("GET", "/audit/verify", client=a.review_a)["valid"]
                catalog = a.query("GET","/standards/catalog")
                assert not catalog["features"]["vocabulary"]
                preset, = catalog["features"]["presets"]
                assert preset["name"] == "高频检验核对"
                reused = next(t for t in a.query("GET","/qc/scan")["items"] if t["code"]=="LAB-VALUE@50873")
                assert reused["enabled"] and reused["history"][0]["origin"]["code"]=="LAB-VALUE@50955"
            a.ok("跨项目访问拒绝、单版撤回、重启后原版和另一项目仍可交付、审计链完整")
            if os.getenv("CHECK_LOCAL_MODEL") == "1":
                from mapping_cases import evaluate, evaluate_drafts
                evaluate_drafts(a, OUT/"model-drafts.json")
                assert a.query("GET","/audit/verify",client=a.review_b)["valid"]
                a.tid = a.query("POST", "/projects", dict(title="合成别名测试", goal=PURPOSE, scope=SCOPE))["tenantId"]
                authorize(a, {"review_a":"REVIEW"})
                evaluate(a, OUT/"model-aliases.json")
            report = {"source":hashlib.sha256(SOURCE.read_bytes()).hexdigest(), "projects":[first,second],
                      "checks":a.results}
            (OUT/"project-spaces.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            server.stop()


if __name__ == "__main__":
    main()
