"""质控预检和实际运行共用同一组检查，不执行上传的脚本或 SQL。"""
import re

from app.lab_reference import valid_loinc

ADVISORY = {"LAB-UCUM", "PACS-TYPE"}
BUILTIN = {"CROSS-LATERALITY-001", "WS445-TIME-001", "DQD-GENDER-014", "LOINC-UNIT-008", "DQD-PLAUS-029"}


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
    base, _, local = code.partition("@")
    domain, name, _ = CHECKS[base]
    return domain, f"{name} · 原码 {local}" if local else name


def evaluate(code, ep):
    base, _, local = code.partition("@")
    domain, _, fails = CHECKS[base]
    rows = ep[DETAILS[domain]] if domain in DETAILS else [ep] if domain in ep["modalitiesBitmap"] else []
    if local:
        rows = [r for r in rows if r["localCode"] == local]
    return len(rows), [row for row in rows if fails(row)]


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
