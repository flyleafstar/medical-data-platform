"""接入时按来源核对。摘要只保留预设文案、数量和少量原表行号。"""
from datetime import datetime
import re

from app.crypto_utils import normalize_date_str


NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_EMPTY = {"", "null", "nan", "n/a", "unknown", "empty", "withheld", "未知", "未提供", "缺失",
          "未上报", "空", "--", "—", "–"}
_PLACEHOLDERS = {"none", "无", "-", "未命名检验项"}


def is_missing(text, field="key"):
    value = "" if text is None else str(text).strip().casefold()
    if value in _EMPTY or not value.strip("_") or value == "na" and field != "item":
        return True
    if field == "text":
        return False  # NONE 和 - 可以是有效定性结果。
    return value in _PLACEHOLDERS or field == "key" and value.startswith("unlinked_")


def _moment(raw):
    day = normalize_date_str(raw, "")
    if not day:
        return None
    if re.fullmatch(r"\d{8}",raw):
        return datetime.fromisoformat(day)
    match = re.fullmatch(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}([ T]\d\d:\d\d.*)?",raw)
    if not match:
        return None
    try:
        return datetime.fromisoformat(day + (match[1] or ""))
    except ValueError:
        return None


def exact_moment(raw):
    raw = (raw or "").strip()
    if re.search(r"[ T]\d\d:\d\d:\d\d(?:[.,]\d{1,6})?$",raw):
        stamp = _moment(raw)
        if stamp and stamp.tzinfo is None:
            return stamp


def date_value(raw):
    stamp = _moment(raw)
    return stamp.date().isoformat() if stamp else ""


def document_date(raw, label, line):
    value = date_value(raw)
    if not value:
        raise ValueError(f"{label}第 {line} 行日期缺失或格式无效，请核对日期和时间")
    return value


def earlier(first, second):
    """仅在双方都提供了时刻时比较同一天内的先后。"""
    a, b = _moment(first), _moment(second)
    if not a or not b:
        return False
    if ":" in first and ":" in second and bool(a.tzinfo) == bool(b.tzinfo):
        return a < b
    return a.date() < b.date()


def visit_dates(admitted, discharged, birth, line):
    admit = date_value(admitted)
    end = date_value(discharged) if discharged else ""
    born = date_value(birth) if birth else ""
    if not admit or (discharged and not end) or (birth and not born):
        raise ValueError(f"就诊表第 {line} 行缺少就诊日期或日期格式无效，请核对原表")
    if earlier(discharged, admitted) or born > admit:
        raise ValueError(f"就诊表第 {line} 行出院早于入院或出生晚于就诊，请核对日期和时间")
    return admit, end, born


# 以下问题不能通过补入就诊记录解决，仅允许排除。
INVALID = {
    "PATIENT": ("患者标识缺失或无效", "关键字段", "核对原表患者编号或有效的就诊归属"),
    "DATE": ("检验日期缺失或无效", "关键字段", "核对检验日期及时间格式"),
    "ITEM": ("缺少检验项目标识", "关键字段", "核对项目编码、项目名称或来源标准码"),
    "LOINC": ("来源 LOINC 格式无效", "一致性", "核对标准编码，本地编码请映射至项目原码"),
    "RESULT": ("检验结果列均为空或占位", "完整性", "核对来源和字段映射，不从备注推算或补填结果"),
    "NUMBER": ("检验数值无效或与结果文本矛盾", "一致性", "核对数值列及原始结果"),
    "RANGE": ("检验参考下限高于上限", "一致性", "核对参考区间和上下限映射"),
    "REFERENCE": ("参考界限无效或与参考范围矛盾", "一致性", "核对原表参考范围与单列上下限"),
    "CONFLICT": ("患者与就诊归属冲突", "一致性", "核对就诊号与患者编号的对应关系"),
}
OTHER = {
    "VISIT": ("未匹配对应就诊", "一致性", "补入对应就诊后复核归属"),
    "WINDOW": ("缺少就诊号", "完整性", "核对患者及采样时间，逐项复核归属"),
    "SUMMARY": ("汇总值缺少逐项依据", "完整性", "核对原表，不能当作逐项检验结果"),
    "DUPLICATE": ("重复测量列与原列相同", "一致性", "核对来源并复核排除"),
}
WARNINGS = {
    "WITHHELD": ("来源已遮蔽结果且无数值", "完整性", "保留遮蔽状态，不推断或补填结果"),
    "OUTSIDE_STAY": ("检验时间在已关联的住院区间外", "一致性", "保留明确关联，核对采样和住院时间"),
}


def hold_guidance(origin):
    reason, _, action = INVALID.get(origin) or OTHER.get(origin) or ("需核对原件", "", "请核对原批次接入清单")
    return dict(reason=reason, advice=("检验内容已隐藏。" if origin in INVALID else "") + action)


def replay_limited(ctl):
    if not ctl.space:
        return False
    from app.qc_origin import scope_for
    from app.unlinked_labs import row_limited
    return row_limited(ctl) or not scope_for(ctl).get("fields",{}).get("labs")


def limited_receipt(batch, *, rows=True):
    """保留整批准入决定和数量，隔离原因及行号只在可核实归属的范围内显示。"""
    out = dict(batch)
    if out.get("labReplay"):
        out["labReplay"] = dict(out["labReplay"], restricted=True, positions=[], batches=[], examples=[])
    if rows and "gate" in out:
        out["gate"] = dict(out["gate"], restricted=True, issues=[])
    if rows and "manifest" in out:
        out["manifest"] = [{k:v for k,v in f.items() if k not in ("gate","detail")} for f in out["manifest"]]
    return out


def lab_issue(lab):
    if not lab["exam_date"]:
        return "DATE"
    if lab["loinc_code"] in ("", "LOINC-UNMAPPED") and all(
            is_missing(lab[key], "item") for key in ("local_code", "local_name")):
        return "ITEM"
    if lab.get("invalid"):
        return lab["invalid"]
    text = lab["val_text"].strip()
    if lab["val"] is None and text != "___" and is_missing(text, "text"):
        return "RESULT"
    if lab["val"] is not None and NUMBER.fullmatch(text) and float(text) != lab["val"]:
        return "NUMBER"
    lo, hi = lab["range_low"], lab["range_high"]
    if lo is not None and hi is not None and lo > hi:
        return "RANGE"


def summary(mode, accepted, holds, labs, visits):
    issues = {}

    def add(code, line, lab):
        if code not in issues:
            label, category, action = (WARNINGS.get(code) or INVALID.get(code) or OTHER[code])
            level = "warn" if code in WARNINGS else "block" if mode == "reject" else "hold"
            issues[code] = dict(code=code, label=label, category=category, level=level, count=0,
                                lines=[], tables=[], action=action)
        issue = issues[code]
        issue["count"] += 1
        if len(issue["lines"]) < 20:
            issue["lines"].append(line)
            issue["tables"].append(lab.get("source_table"))

    for _, reason, line, _, _, lab in holds:
        add(reason, line, lab)
        if lab.get("val") is None and lab.get("val_text", "").strip() == "___":
            add("WITHHELD", line, lab)
    for lab in labs:
        if lab["val"] is None and lab["val_text"].strip() == "___":
            add("WITHHELD", lab["source_row"], lab)
        stay = visits.get(lab["syxh"])
        if stay and stay["visit_type"] == "INPATIENT" and stay["admitted"] and stay["discharged"]:
            at = lab["observed"]
            if earlier(at, stay["admitted"]) or earlier(stay["discharged"], at):
                add("OUTSIDE_STAY", lab["source_row"], lab)
    return dict(mode=mode, blocked=bool(holds) and mode == "reject", accepted=accepted, held=len(holds),
                issues=list(issues.values()))
