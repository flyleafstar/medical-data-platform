"""质控预检和实际运行共用同一组检查，不执行上传的脚本或 SQL。"""
from app.lab_reference import valid_loinc

BUILTIN = {"CROSS-LATERALITY-001", "WS445-TIME-001", "DQD-GENDER-014", "LOINC-UNIT-008", "DQD-PLAUS-029"}
CHECKS = {
    "STD-DIAG": ("HIS", "诊断缺少 ICD-10 标准码", lambda r: not r["primaryIcd10Code"]),
    "STD-LAB": ("LIS", "检验缺少有效格式的 LOINC 编码",
                lambda r: not valid_loinc(r["loincCode"])),
    "LAB-UNIT": ("LIS", "数值型检验缺少单位", lambda r: r["valueAsNumber"] is not None and r["unitStd"].strip() in ("","-")),
    "LAB-VALUE": ("LIS", "检验结果为空或原表已隐藏",
                  lambda r: r["valueAsNumber"] is None and not (r.get("valueAsConcept") or "").strip()),
    "LAB-RANGE": ("LIS", "检验参考下限大于上限", lambda r: r["rangeLow"] is not None
                  and r["rangeHigh"] is not None and r["rangeLow"] > r["rangeHigh"]),
    "STD-PACS": ("PACS", "影像序列缺少协议编码", lambda r: not r["stdProtocolCode"].strip()),
    "EMR-TEXT": ("EMR", "文书去标识正文为空", lambda r: not r["deidCleanText"].strip()),
}
DETAILS = {"LIS": "lisDetails", "PACS": "pacsSeriesList", "EMR": "emrNotes"}


def inspect(code, ep):
    domain, _, fails = CHECKS[code]
    rows = ep[DETAILS[domain]] if domain in DETAILS else [ep] if domain in ep["modalitiesBitmap"] else []
    bad = [row for row in rows if fails(row)]
    return len(rows), len(bad), bad[0] if bad else None


def preview(episodes):
    result = []
    for code, (domain, label, _) in CHECKS.items():
        counts = [inspect(code, ep)[:2] for ep in episodes]
        result.append({"ruleCode":code, "ruleName":label, "targetDomain":domain,
                       "records":sum(n for n, _ in counts), "hits":sum(n for _, n in counts),
                       "events":sum(n > 0 for _, n in counts)})
    return result
