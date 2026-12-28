"""质控预检和实际运行共用同一组检查，不执行上传的脚本或 SQL。"""
import re

from app.lab_reference import valid_loinc

ADVISORY = {"LAB-UCUM", "PACS-TYPE"}
BUILTIN = {
    "WS445-TIME-001": ("HIS", "入出院时间顺序", "入院、出院日期齐全时，出院日期早于入院日期。"),
    "DQD-GENDER-014": ("HIS", "性别与诊断词核对", "来源性别为男且诊断名称含“妊娠”。需人工核实源记录。"),
    "LOINC-UNIT-008": ("LIS", "空腹血糖单位", "原码 JY_FPG 的单位为 mg/dL。普通葡萄糖不适用，不自动换算。"),
    "DQD-PLAUS-029": ("LIS", "糖化血红蛋白范围", "原码 JY_HBA1C 的数值小于 2.5 或大于 25。旧规则未区分单位，需人工核实。"),
    "CROSS-LATERALITY-001": ("PACS", "诊断与影像侧别", "诊断和影像都标明左右侧，且两者不一致。"),
}


def builtin_result(code, row, context=None):
    """None means no applicable input. Share these predicates with the formal issue engine."""
    if code == "LOINC-UNIT-008":
        return row["unitStd"] == "mg/dL" if row["localCode"] == "JY_FPG" else None
    if code == "DQD-PLAUS-029":
        val = row["valueAsNumber"]
        return not 2.5 <= val <= 25 if row["localCode"] == "JY_HBA1C" and val is not None else None
    if code == "CROSS-LATERALITY-001":
        source, side = context["side"], row["lateralityStd"]
        return source != side if source in ("LEFT", "RIGHT") and side in ("LEFT", "RIGHT") else None
    return context[code]


def unknown_unit(r):
    from app.mapping_library import ucum
    unit = r["unitStd"].strip()
    return r["valueAsNumber"] is not None and unit not in ("", "-") and not ucum(unit)


def unknown_modality(r):
    from app.mapping_library import MODALITIES
    return r["modalityCode"] not in MODALITIES


CHECKS = {
    "STD-DIAG": ("HIS", "诊断缺少 ICD-10 标准码", lambda r: not r["primaryIcd10Code"]),
    "STD-LAB": ("LIS", "检验缺少有效格式的 LOINC 编码",
                lambda r: not valid_loinc(r["loincCode"])),
    "LAB-UNIT": ("LIS", "数值型检验缺少单位", lambda r: r["valueAsNumber"] is not None and r["unitStd"].strip() in ("","-")),
    "LAB-UCUM": ("LIS", "数值型检验单位未收录于本地 UCUM 对照", unknown_unit),
    "PACS-TYPE": ("PACS", "设备类型未收录于本地 DICOM 对照", unknown_modality),
    "LAB-VALUE": ("LIS", "检验结果为空或原表已隐藏",
                  lambda r: r["valueAsNumber"] is None and not (r.get("valueAsConcept") or "").strip()),
    "LAB-RANGE": ("LIS", "检验参考下限大于上限", lambda r: r["rangeLow"] is not None
                  and r["rangeHigh"] is not None and r["rangeLow"] > r["rangeHigh"]),
    "STD-PACS": ("PACS", "影像序列缺少协议编码", lambda r: not r["stdProtocolCode"].strip()),
    "EMR-TEXT": ("EMR", "文书去标识正文为空", lambda r: not r["deidCleanText"].strip()),
}
DETAILS = {"LIS": "lisDetails", "PACS": "pacsSeriesList", "EMR": "emrNotes"}
IDENTIFIER = {"LIS": "measurementId", "PACS": "imageOccurrenceId", "EMR": "noteChunkId", "HIS": "episodeId"}


def source_item(domain, row):
    batch = row["batchId"]
    if domain == "LIS":
        return "MEASUREMENT_LIS", batch, row["localCode"], row["localItemName"], row["unitStd"]
    if domain == "PACS":
        return "PACS_PROTOCOL", batch, row["modalityCode"], row["rawSeriesDesc"], ""
    if domain == "HIS":
        return "CONDITION", batch, row["localDiagCode"], row["localDiagName"], ""


def supported(code):
    if not isinstance(code, str):
        return False
    base, mark, local = code.partition("@")
    return base in CHECKS and (not mark or CHECKS[base][0] == "LIS" and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", local)))


def definition(code):
    if code in BUILTIN:
        return BUILTIN[code][:2]
    base, _, local = code.partition("@")
    domain, name, _ = CHECKS[base]
    return domain, f"{name} · 原码 {local}" if local else name


def evaluate(code, ep):
    base, _, local = code.partition("@")
    domain, _ = definition(code)
    rows = ep[DETAILS[domain]] if domain in DETAILS else [ep] if domain in ep["modalitiesBitmap"] else []
    if local:
        rows = [r for r in rows if r["localCode"] == local]
    if code in BUILTIN:
        results = [(row, builtin_result(code, row, ep["qcContext"])) for row in rows]
        return sum(result is not None for _, result in results), [row for row, result in results if result]
    return len(rows), [row for row in rows if CHECKS[base][2](row)]


def inspect(code, ep):
    n, bad = evaluate(code, ep)
    return n, len(bad), bad[0] if bad else None


def preview(episodes, *, project=False, scoped=()):
    result = []
    for code in (*CHECKS, *scoped):
        domain, label = definition(code)
        if code in ADVISORY and not project:
            continue
        counts = [inspect(code, ep)[:2] for ep in episodes]
        result.append({"ruleCode":code, "ruleName":label, "targetDomain":domain,
                       "records":sum(n for n, _ in counts), "hits":sum(n for _, n in counts),
                       "events":sum(n > 0 for _, n in counts)})
    return result
