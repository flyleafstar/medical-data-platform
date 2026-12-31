"""质控预检、试跑和实际运行共用同一组检查，不执行上传的脚本或 SQL。"""
import csv
import re
from functools import lru_cache

from app.lab_reference import missing_unit, valid_loinc
from app.lab_units import assess
from app.quality_library import GENERAL, classify as general_result
from app.quality_reasons import explanation

EDITION = "QC-3"
ADVISORY = {"LAB-UCUM", "PACS-TYPE"}
BUILTIN = {
    "WS445-TIME-001": ("HIS", "入出院时间顺序", "入院、出院日期齐全时，出院日期早于入院日期。"),
    "DQD-GENDER-014": ("HIS", "性别与诊断词核对", "来源性别为男且诊断名称含“妊娠”。需人工核实源记录。"),
    "LOINC-UNIT-008": ("LIS", "空腹血糖单位", "原码 JY_FPG 的单位为 mg/dL。普通葡萄糖不适用，不自动换算。"),
    "DQD-PLAUS-029": ("LIS", "糖化血红蛋白范围", "仅原码 JY_HBA1C、单位 % 且有数值时，检查是否小于 2.5 或大于 25。按原规则提示核对，不换算或判定临床异常。"),
    "CROSS-LATERALITY-001": ("PACS", "诊断与影像侧别", "诊断和影像都标明左右侧，且两者不一致。"),
}


CHECKS = {
    "STD-DIAG": ("HIS", "诊断缺少 ICD-10 目标码", "核对目标码是否填写。保留原码及版本，不自动转码。"),
    "STD-LAB": ("LIS", "检验缺少有效格式的 LOINC 编码", "检查 LOINC 有无缺失、格式和校验位。医学含义须另行核实。"),
    "LAB-UNIT": ("LIS", "数值型检验缺少必要单位", "有数值且确认需要单位时才判缺失。空单位中，无量纲项目不适用，性质未确认的列为证据不足。"),
    "LAB-UCUM": ("LIS", "数值型检验单位未收录于本地 UCUM 对照", "对有数值和单位的记录核对原写法与规范码。空单位另按项目性质分组，不填值、不换算。"),
    "LAB-VALUE": ("LIS", "检验结果为空或原表已隐藏", "无数值且文本为空或已遮蔽时命中。保留可用数值，不推测遮蔽内容。"),
    "LAB-RANGE": ("LIS", "检验参考下限大于上限", "参考上下限齐全时比较是否倒置。任一端缺失时证据不足。"),
    "STD-PACS": ("PACS", "影像序列缺少协议编码", "检查已关联序列的检查协议编码是否为空。"),
    "PACS-TYPE": ("PACS", "设备类型未收录于本地 DICOM 对照", "检查设备类型是否收录，不能据此判断协议。"),
    "EMR-TEXT": ("EMR", "文书去标识正文为空", "检查文书经过去标识后是否留有可用正文。"),
}
DETAILS = {"LIS": "lisDetails", "PACS": "pacsSeriesList", "EMR": "emrNotes"}
IDENTIFIER = {"LIS": "measurementId", "PACS": "imageOccurrenceId", "EMR": "noteChunkId", "HIS": "episodeId", "PATH": "slideId"}


def blocking_events(issues):
    """调用方先限定工单范围。按完整规则编码去重，隔离不受当前规则级别影响。"""
    result = {}
    for issue in issues:
        code, status = issue["ruleCode"], issue["status"]
        # 融合对未核对的扫描文书单独阻断，虽然工单级别是 WARNING。
        if status == "QUARANTINED" or (status == "OPEN" and (
                code == "EMR-OCR-REVIEW" or issue["severity"] in ("BLOCKER", "CRITICAL"))):
            result.setdefault(code, set()).add(issue["episodeId"])
    return result


def records(domain, ep, context):
    if domain == "PATH":
        return context.get("slides", ())
    if domain == "HIS":
        return [ep] if "HIS" in ep["modalitiesBitmap"] else ()
    return ep[DETAILS[domain]]


def templates(project):
    yield from (code for code in CHECKS if project or code not in ADVISORY)
    if project:
        yield from GENERAL


def condition(code):
    if code in GENERAL:
        return GENERAL[code].condition
    return BUILTIN[code][2] if code in BUILTIN else CHECKS[code.partition("@")[0]][2]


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
    if code in GENERAL:
        return True
    base, mark, local = code.partition("@")
    return base in CHECKS and (not mark or CHECKS[base][0] == "LIS" and bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", local)))


def definition(code):
    if code in GENERAL:
        return GENERAL[code].domain, GENERAL[code].name
    if code in BUILTIN:
        return BUILTIN[code][:2]
    base, _, local = code.partition("@")
    domain, name, _ = CHECKS[base]
    return domain, f"{name} · 原码 {local}" if local else name


def source_diagnoses(ctl, sources=None):
    """旧 MIMIC 投影只存 ICD-10。按批次、住院和患者核验原件，首位不唯一时不补码。"""
    from app import lab_timing
    from app.identity import episode_id
    visits = {(b, v, p): code for b, v, p, code in ctl.conn.execute(
        "SELECT batch_id,syxh,id_card,local_diag_code FROM raw_visits WHERE tenant_id=? AND channel='MIMIC_IV'",
        (ctl.tid,)) if sources is None or b in sources}
    found = {}
    tables = {"diagnoses_icd"}
    for batch in {key[0] for key in visits}:
        try:
            primary = {}
            for _, table, meta, data in lab_timing.originals(ctl, {batch}, tables, only=tables):
                for r in lab_timing.rows(table, meta, data):
                    if r["seq_num"] != "1":
                        continue
                    key = batch, "MIMIC_H_" + r["hadm_id"].strip(), "MIMIC_P_" + r["subject_id"].strip()
                    if key in visits:
                        primary[key] = None if key in primary else (r["icd_version"], r["icd_code"].strip())
            for key, pair in primary.items():
                if pair and pair[0] in ("9", "10") and pair[1] and visits[key] == (pair[1] if pair[0] == "10" else ""):
                    found[episode_id(ctl.tid, key[1])] = pair
        except (OSError, ValueError, KeyError, csv.Error):
            continue
    return found


LOCAL = {"LOINC-UNIT-008": "JY_FPG", "DQD-PLAUS-029": "JY_HBA1C"}
UNIT_RULES = {"LAB-UNIT", "LAB-UCUM", *LOCAL}


def unit_hold(code, severity, rows, context, resolution):
    """命中与待核分开。仅强制规则对证据不足继续阻断，已隔离工单不靠重算解除。"""
    base, _, local = code.partition("@")
    if base not in UNIT_RULES:
        return
    quarantine = resolution.get("status") == "QUARANTINED"
    mandatory = severity in ("BLOCKER", "CRITICAL")
    if not quarantine and not mandatory:
        return
    prior = None
    for row in rows:
        if local and row["localCode"] != local:
            continue
        if mandatory and base == "LAB-UNIT" and classify(code, row, context)[0] == "insufficient":
            return row, "检验单位证据不足，强制规则待核对原始报告"
        if quarantine and missing_unit(row["unitStd"]) and not prior:
            prior = row
    if prior or quarantine:
        return prior, "原单位质控工单待独立复核，当前规则未判定为异常"


def outcome(hit, yes, no):
    return ("hits", yes) if hit else ("missed", no)


@lru_cache(maxsize=2048)
def mimic_unit_state(code, name, unit):
    # 只复用 MIMIC 字典项与单位的判定，不缓存检验记录或结果。
    return assess(dict(localCode=code, localItemName=name, unitStd=unit, mimic=True))["state"]


def classify(code, row, context=None):
    if code in GENERAL:
        return general_result(code, row, context or {})
    base, _, local = code.partition("@")
    local = LOCAL.get(base, local)
    if local and row["localCode"] != local:
        return ("inapplicable", "otherCode") if row["localCode"] else ("insufficient", "noCode")
    if base in ("LAB-UNIT", "LAB-UCUM", "LAB-VALUE"):
        if row["valueAsNumber"] is None:
            text = (row.get("valueAsConcept") or "").strip()
            reason = "withheld" if row.get("resultTextWithheld") else "textOnly" if text else "empty"
            if base == "LAB-VALUE":
                return ("missed", "text") if reason == "textOnly" else ("hits", reason)
            return "inapplicable", reason
        if base == "LAB-VALUE":
            return "missed", "number"
        if context and row.get("measurementId") in context.get("mimicLabs", ()) and not row.get("mixed"):
            state = mimic_unit_state(row.get("localCode"), row.get("localItemName", row.get("rawName")),
                                     row.get("unitStd", row.get("unit")))
        else:
            state = assess(row)["state"]
        if state == "dimensionless":
            return "inapplicable", state
        if state == "uncertain":
            return "insufficient", state
        if base == "LAB-UNIT":
            return outcome(state == "missing", "missing", "provided")
        if state == "missing":
            return "insufficient", state
        return ("hits" if state == "unmapped" else "missed"), state
    if base in LOCAL and missing_unit(row["unitStd"]):
        return "insufficient", "noUnit"
    if base == "LOINC-UNIT-008":
        return outcome(row["unitStd"].strip() == "mg/dL", "fpgMass", "fpgOther")
    if base == "DQD-PLAUS-029":
        if row["unitStd"].strip() != "%":
            return "inapplicable", "otherUnit"
        n = row["valueAsNumber"]
        if n is None:
            return "insufficient", "noNumber"
        return outcome(not 2.5 <= n <= 25, "a1cLow" if n < 2.5 else "a1cHigh", "a1cWithin")
    if base == "CROSS-LATERALITY-001":
        source, side = context["side"], row["lateralityStd"]
        if source not in ("LEFT", "RIGHT") or side not in ("LEFT", "RIGHT"):
            return "insufficient", "noSide"
        return outcome(source != side, "differentSide", "sameSide")
    if base in BUILTIN:
        hit = context[code]
        if base == "WS445-TIME-001":
            return ("insufficient", "noDates") if hit is None else outcome(hit, "reversed", "ordered")
        return ("insufficient", "noSexDiagnosis") if hit is None else outcome(hit, "genderFlag", "genderClear")
    if base == "LAB-RANGE":
        low, high = row["rangeLow"], row["rangeHigh"]
        if low is None:
            return "insufficient", "noRange" if high is None else "noLow"
        if high is None:
            return "insufficient", "noHigh"
        return outcome(low > high, "rangeInverted", "rangeOrdered")
    if base == "STD-LAB":
        text = row["loincCode"]
        if not text.strip() or text == "LOINC-UNMAPPED":
            return "hits", "loincAbsent"
        return outcome(not valid_loinc(text), "loincInvalid", "loincValid")
    if base == "STD-DIAG":
        if row["primaryIcd10Code"].strip():
            return "missed", "coded"
        if row.get("sourceIcd") and row["sourceIcd"][0] == "9":
            return "hits", "icd9"
        return "hits", "local" if row.get("localDiagCode") else "noDiagnosisCode"
    if base == "STD-PACS":
        return outcome(not row["stdProtocolCode"].strip(), "protocolAbsent", "protocolPresent")
    if base == "PACS-TYPE":
        from app.mapping_library import MODALITIES
        return outcome(row["modalityCode"] not in MODALITIES, "modalityUnknown", "modalityKnown")
    if base == "EMR-TEXT":
        return outcome(not row["deidCleanText"].strip(), "noteEmpty", "notePresent")
    raise KeyError(code)


def builtin_result(code, row, context=None):
    group, _ = classify(code, row, context)
    return group == "hits" if group in ("hits", "missed") else None


def coverage():
    groups = dict(hits=0, missed=0, inapplicable=0, insufficient=0)
    return dict(inputs=0, checked=0, **groups, eventsByGroup=groups, reasons={})


def count(stats, group, reason, seen, code=None):
    if group not in seen:
        stats["eventsByGroup"][group] += 1
        seen.add(group)
    stats["inputs"] += 1
    stats[group] += 1
    if group in ("hits", "missed"):
        stats["checked"] += 1
    if reason:
        reasons = stats["reasons"]
        if reason not in reasons:
            label, action = explanation(code or stats.get("code"), reason)
            reasons[reason] = dict(label=label, action=action, group=group, count=0)
        reasons[reason]["count"] += 1


def evaluate(code, ep, stats=None):
    domain, _ = definition(code)
    context = ep.get("qcContext", {})
    checked, bad, seen = 0, [], set()
    for row in records(domain, ep, context):
        group, reason = classify(code, row, context)
        if stats is not None:
            count(stats, group, reason, seen, code)
        if group in ("hits", "missed"):
            checked += 1
        if group == "hits":
            bad.append(row)
    return checked, bad


def inspect(code, ep):
    n, bad = evaluate(code, ep)
    return n, len(bad), bad[0] if bad else None


def separate(ctl, ep):
    from app.journey import independent
    if ep.get("identityPending"):
        return "归属待核"
    return "独立资料" if independent(ctl, ep) else ""


def enriched(ctl, state):
    diagnoses = source_diagnoses(ctl)
    return [dict(ep, qcContext=state["qcContext"][ep["episodeId"]], sourceIcd=diagnoses.get(ep["episodeId"]),
                 separate=separate(ctl, ep))
            for ep in state["episodes"]]


def preview(episodes, *, project=False, scoped=(), codes=None):
    result = []
    for code in codes if codes is not None else (*templates(project), *scoped):
        domain, label = definition(code)
        if (code in ADVISORY or code in GENERAL) and not project:
            continue
        stats = coverage()
        for ep in episodes:
            evaluate(code, ep, stats)
        result.append(dict(ruleCode=code, ruleName=label, targetDomain=domain, edition=EDITION,
                           records=stats["checked"], events=stats["eventsByGroup"]["hits"], **stats,
                           condition=condition(code)))
    return result
