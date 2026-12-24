"""Synthetic incremental dictionary fixtures. The labels are not observations or clinical validation."""
import json

CASES = [
    ("葡萄糖测定", "mg/dL", "2345-7"),
    ("空腹葡萄糖测定", "mg/dL", ""),
    ("血清肌酐测定", "umol/L", "14682-9"),
    ("Sodium Serum", "mmol/L", "2951-2"),
    ("血清钾测定", "mmol/L", "2823-3"),
    ("总胆固醇测定", "mmol/L", "14647-2"),
    ("尿酸定量", "umol/L", "14933-6"),
    ("血清甘油三酯", "mmol/L", "14927-8"),
    ("血清铁定量", "umol/L", "14798-3"),
    ("葡萄糖浓度", "mmol/L", "14749-6"),
    ("尿素氮测定", "mg/dL", "3094-0"),
    ("未知生化项目", "mmol/L", ""),
    ("实验室甲", "mg/dL", ""),
    ("肌酐-酶法", "mg/dL", ""),
    ("餐后2小时血糖", "mmol/L", ""),
    ("尿液葡萄糖", "mg/dL", ""),
    ("血清乳酸", "mmol/L", ""),
    ("血清钠和钾", "mmol/L", ""),
    ("血清铁蛋白检测", "ng/mL", "2276-4"),
    ("氯离子浓度", "mmol/L", "2075-0"),
    ("血清镁含量", "mg/dL", "19123-9"),
    ("尿素测定", "mmol/L", "22664-7"),
    ("总胆红素测定", "mg/dL", "1975-2"),
    ("血钾定量", "mmol/L", "2823-3"),
    ("血气葡萄糖", "mg/dL", ""),
    ("高敏C反应蛋白", "mg/L", ""),
    ("肌酐测定", "mg/L", ""),
    ("葡萄糖测定二号", "MG/DL", ""),
    ("餐后血糖", "mg/dL", ""),
    ("总胆固醇及HDL", "mmol/L", ""),
]


def ingest(audit):
    q = audit.query
    header = q("GET", "/feeds")["extended"]
    lines = [",".join(header), "1,HIS,UPSERT,H1,H1,P1,2026-04-04,测试科室,T1,合成诊断,,,2026-04-04T08:00:00Z,,,,,,,"]
    for i,(name,unit,_) in enumerate(CASES, 2):
        lines.append(f"{i},LIS,UPSERT,L{i},H1,P1,2026-04-04,,S{i},{name},10,{unit},2026-04-04T08:30:00Z,血清,,,,,,")
    body = dict(source="CSV",csv="\n".join(lines))
    preview = q("POST", "/feeds/preview", body)
    assert preview["status"] == "PREVIEW", preview
    q("POST", "/feeds/run", dict(body, token=preview["token"]))


def evaluate(audit, path):
    q = audit.query
    ingest(audit)
    catalog = q("GET", "/standards/catalog")
    assert catalog["features"]["model"]["mode"] == "local"
    terms = {t["localCode"]: t for t in catalog["items"]}
    keys=[terms[f"S{i}"]["key"] for i in range(2,len(CASES)+2)]
    run=q("POST","/standards/batch",dict(keys=keys,aliases=True))
    while run["waiting"]:
        term=next(t for t in run["items"] if t["status"]=="WAIT")
        run=q("POST","/standards/batch/next",dict(id=run["id"],key=term["key"]))
        assert not run.get("paused"),run.get("paused")
    results = []
    for i,(label,unit,expected) in enumerate(CASES, 2):
        t = terms[f"S{i}"]
        v = q("POST", "/standards/assist", dict(key=t["key"], revision=0, confirmed=True))
        code = v.get("suggestion",{}).get("stdCode","")
        item=run["items"][i-2]
        assert item["key"]==t["key"] and item.get("code","")==code and item["called"]==v["called"]
        if not expected:
            assert item["status"] in ("SKIP","HOLD") and not code
        results.append(dict(label=label, unit=unit, expected=expected, suggestion=code, called=v["called"],
                            decisions=v["status"], batch=item["status"], options=v.get("options",0), note=v["message"]))
        assert not code or code == expected, results[-1]
        if not expected:
            assert v["status"] == "HOLD" and not code
    assert not any(t.get("history") for t in q("GET", "/standards/catalog")["items"])
    path.write_text(json.dumps(results,ensure_ascii=False,indent=2))
    audit.ok("合成别名，逐条与批量复算一致", positive=sum(bool(r["expected"]) for r in results),
             held=sum(not r["expected"] for r in results), suggested=sum(bool(r["suggestion"]) for r in results),
             calls=sum(r["called"] for r in results))


def evaluate_drafts(audit,path):
    cases=[
        ("如果检验原码 50868 缺少 LOINC 编码，就提示","STD-LAB@50868"),
        ("检验结果为空时提示我","LAB-VALUE"),
        ("数值型检验无单位时提示","LAB-UNIT"),
        ("数值型检验缺少单位时提示","LAB-UNIT"),
        ("检验参考下限大于上限时提醒我","LAB-RANGE"),
        ("主诊断缺少 ICD-10 时提示","STD-DIAG"),
        ("影像序列缺少协议编码时提示","STD-PACS"),
        ("设备类型未收录于本地 DICOM 对照时提示","PACS-TYPE"),
        ("检验单位不在 UCUM 表中就提醒我","LAB-UCUM"),
        ("文书去标识正文为空时提示","EMR-TEXT"),
        ("原码 51221 的检验没有 LOINC 时提示","STD-LAB@51221"),
        ("检验原码 50931 没有单位时提示","LAB-UNIT@50931"),
        ("检查影像缺少协议码","STD-PACS"),
        ("当 PACS 协议编码为空时提醒我","STD-PACS"),
        ("化验的结果缺少报告单位时提醒我","LAB-UNIT"),
        ("如果影像设备类型不在 DICOM 表中就提示","PACS-TYPE"),
        ("检验参考上限低于下限时给出提示","LAB-RANGE"),
        ("当病历正文为空，提醒我","EMR-TEXT"),
    ]
    rejected=["主诊断和检验都缺编码时提示","检验缺少单位时自动阻断","不要提示检验结果为空",
              "原码 50868 或原码 51221 缺单位时提示","如果检验值超过 10 就提醒","影像缺协议时自动补齐"]
    reports=[]
    for phrase,expected in cases:
        result=audit.query("POST","/qc/draft",dict(instruction=phrase))
        assert result.get("code") in (expected,None)
        reports.append(dict(phrase=phrase,expected=expected,code=result.get("code",""),
                            source=result.get("source","未生成"),model=result.get("model","")))
    for phrase in rejected:
        audit.query("POST","/qc/draft",dict(instruction=phrase),expected=400)
    path.write_text(json.dumps(dict(cases=reports,rejected=rejected),ensure_ascii=False,indent=2))
    audit.ok("中文规则起草",examples=len(cases),local=sum(bool(r["model"]) for r in reports),
             accepted=sum(bool(r["code"]) for r in reports),rejected=len(rejected))
