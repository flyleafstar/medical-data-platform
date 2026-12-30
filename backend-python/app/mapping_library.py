"""Versioned hints. The source unit, value, modality and local protocol stay separate."""
from collections import defaultdict
import json
import re

from app import lab_reference, mimic_loinc, terminology
from app.governance import RequestError
from app.lab_units import UNITS, assess, ucum

EDITION = "LOINC@2.83-LIS"
DIGEST = "719f3a2e3ef215638e31311195f37a8bc94bad173a727246dcfb59e766418c1d"

SPECIMEN = {"血清": "Ser/Plas", "血浆": "Ser/Plas", "serum": "Ser/Plas", "plasma": "Ser/Plas",
            "ser": "Ser/Plas", "plas": "Ser/Plas", "ser/plas": "Ser/Plas",
            "全血": "Bld", "whole blood": "Bld", "bld": "Bld", "尿液": "Urine", "尿": "Urine", "urine": "Urine"}
# DICOM PS3.16 CID 29. The Chinese labels are local display names.
MODALITIES = dict(CT="计算机断层扫描", MR="磁共振", PT="正电子发射断层成像", US="超声",
                  CR="计算机摄影", DX="数字摄影", MG="乳腺摄影", NM="核医学",
                  RF="透视", XA="X 线血管造影", ES="内镜", SM="显微切片", GM="普通显微成像",
                  XC="外部相机摄影", IO="口内摄影", PX="全景摄影", OCT="光学相干断层成像",
                  OP="眼科摄影", IVUS="血管内超声", BMD="骨密度测量")


# 本地保守候选规则，仅允许明确的分析物、量纲和来源方法组合。
# 目标 METHOD_TYP 为空表示通用条目，不能把来源方法写成标准方法。
GENERAL_METHODS = {
    ("Creatinine", "MCnc"): {"酶法"},
    ("Glucose", "MCnc"): {"己糖激酶法", "葡萄糖氧化酶法"},
    ("Potassium", "SCnc"): {"电极法"},
    ("Sodium", "SCnc"): {"电极法"},
    ("Hemoglobin", "MCnc"): {"比色法"},
}


def dictionary():
    aliases = defaultdict(list)
    terms = {r["LOINC_NUM"]: r for r in mimic_loinc.read("loinc_2_83.csv", mimic_loinc.TERMS)}
    for row in mimic_loinc.read("common_labs.csv", DIGEST):
        ref = terms.get(row["code"])
        if ref and (ref["STATUS"] == "ACTIVE" and ref["TIME_ASPCT"] == "Pt" and ref["SCALE_TYP"] == "Qn"
                    and ref["LONG_COMMON_NAME"] == row["name"] and ref["SYSTEM"] == row["specimen"]
                    and ref["METHOD_TYP"] == row["method"] and ref["EXAMPLE_UCUM_UNITS"] == row["unit"]):
            row["definition"] = ref
        for alias in row["aliases"].split("|"):
            aliases[alias.casefold()].append(row)
    return aliases


def match_lab(t, options):
    if t.get("mixed") or t.get("warning") or t.get("mimic") or t.get("native"):
        return None, t.get("warning") or "已有来源声明或历史对照，须单独核对"
    if not t.get("localCode") or not t.get("rawName"):
        return None, "缺少原码或检验名称"
    source = t.get("sourceSpecimen", "")
    specimen = SPECIMEN.get(source.casefold())
    if not specimen:
        return None, "缺少明确标本，不能仅凭名称推断"
    for marker, accepted in ((r"血清|\bser(?:um)?\b", ("血清", "serum", "ser")),
                             (r"血浆|\bplas(?:ma)?\b", ("血浆", "plasma", "plas"))):
        if re.search(marker, t["rawName"], re.I) and source.casefold() not in accepted:
            return None, "名称中的标本与来源标本不一致"
    group = [r for r in options if r["specimen"] == specimen]
    if not group:
        return None, "标本与候选不匹配"
    same = [r for r in group if r["unit"] == ucum(t["unit"])]
    if len(same) != 1:
        return None, "单位不明或与候选不匹配，保留原值"
    r = same[0]
    ref = r.get("definition")
    if not ref:
        return None, "本地 LOINC 版本缺有效原词条或定义不一致"
    method = t.get("sourceMethod", "")
    if not method or method.startswith("待核方法"):
        return None, "来源方法缺失或未核实，请补充方法依据"
    if r["method"]:
        if r["method"].casefold() != method.casefold():
            return None, "来源与标准方法不一致"
        mode, scope = "EXACT", "标准方法一致"
    elif method in GENERAL_METHODS.get((ref["COMPONENT"], ref["PROPERTY"]), ()):
        mode, scope = "GENERAL", "通用条目未限定方法，须独立复核适用性"
    else:
        return None, "来源方法与该项目缺少已核对的对应依据"
    return dict(value_for(r), sourceSpecimen=source, sourceMethod=method, methodMatch=mode,
                termsSha256=mimic_loinc.TERMS, property=ref["PROPERTY"],
                basis=f"LOINC 2.83 · 原名或已核别名 · {source} · {r['unit']} · {method} · {scope}"), ""


def value_for(r):
    return dict(editionId=EDITION, version="2.83", sha256=DIGEST, issuer="Regenstrief · NLM 选编",
                stdCode=r["code"], stdName=r["name"], specimen=r["specimen"], method=r["method"],
                standardUnit=r["unit"], system="LOINC")


def similar(aliases, specimen, unit, method):
    return {r["code"]: r for rows in aliases.values() for r in rows if
            (r["specimen"], r["unit"], r["method"].casefold()) == (specimen, unit, method.casefold())}


def anchors(name, specimen, aliases):
    # Remove only non-clinical affixes. Unrecognized qualifiers, mixtures and methods stay unresolved.
    names = {k for k, v in SPECIMEN.items() if v == specimen and k != "尿"}
    words = re.split(r"[ .()（）-]+", name.casefold())
    compact = "".join(w for w in words if w not in names)
    compact = re.sub(r"(测定值|测定|测量|检测|定量|浓度|含量)$", "", compact)
    for part in sorted(names, key=len, reverse=True):
        if not part.isascii():
            compact = compact.removeprefix(part).removesuffix(part)
    return {r["code"] for k, rows in aliases.items() if re.sub(r"[ .()（）-]+", "", k) == compact for r in rows}


def alternatives(t, aliases):
    """Only for locally named lab tests with explicit, unambiguous source metadata."""
    name = t["rawName"].strip()
    if (not t.get("sourceMethod") or not t.get("localCode") or
            t.get("mixed") or t.get("warning") or t.get("native") or t.get("mimic") or name.casefold() in aliases
            or not re.fullmatch(r"[\w ()（）.\-]{2,40}", name)
            or re.search(r"\d{3}|空腹|餐后|负荷|随机|床旁|末梢|动脉|静脉|高敏|小时|fasting|postprandial|POCT", name, re.I)):
        return {}
    spec = SPECIMEN.get(t.get("sourceSpecimen", "").casefold())
    # 别名与正式名称共用同一资格校验。仅在通过后按标准方法组织本机比对选项。
    codes = anchors(name, spec, aliases)
    options = {r["code"]: r for rows in aliases.values() for r in rows if r["code"] in codes}
    candidate, _ = match_lab(t, options.values())
    if not candidate:
        return {}
    pool = similar(aliases, spec, t["ucum"], candidate["method"])
    return {code: r for code, r in pool.items() if r.get("definition")}


def annotate(terms):
    omop = lab_reference.omop()
    try:
        aliases = dictionary()
    except (ValueError, OSError):
        aliases = {}
    for t in terms.values():
        if t["domain"] == "PACS_PROTOCOL":
            code = t["localCode"]
            if code in MODALITIES:
                t["modality"] = MODALITIES[code]
        if t["domain"] != "MEASUREMENT_LIS":
            continue
        check = t["unitAssessment"] = assess(t)
        t["ucum"] = check["code"] if check["state"] in ("exact", "alias") else ""
        if t.get("mimic"):
            ref = omop.get((t["localCode"], t["rawName"], t["unit"]))
            if ref:
                t["omop"] = ref
            continue
        if t.get("mixed") or t.get("scopePartial"):
            t["caution"] = t["warning"]
            continue
        if not aliases:
            t["caution"] = "本地 LOINC 词表或别名表校验失败，暂停候选"
            continue
        options = aliases.get(t["rawName"].strip().casefold())
        if not options:
            t["alternatives"] = len(alternatives(t, aliases))
            if not t["alternatives"] and not t.get("native"):
                t["caution"] = "名称、标本、单位或方法缺少唯一依据，需核对院内词典"
            continue
        t["options"] = [r["code"] for r in options]
        candidate, reason = match_lab(t, options)
        if reason:
            t["caution"] = reason
        elif not t.get("native"):
            if t.get("conditionProof"):
                candidate["conditionProof"] = t["conditionProof"]
            t["candidate"] = candidate
    return {"aliases": len(aliases), "units": len(set(UNITS.values())), "modalities": len(MODALITIES), "omop": len(omop)}


def alias_match(t, code):
    aliases = dictionary()
    option = alternatives(t, aliases).get(code)
    return option if option and code in anchors(t["rawName"], option["specimen"], aliases) else None


def lookup(t, entry, ctl=None):
    c = t.get("candidate") or {}
    if "adviceId" in entry:
        if type(entry["adviceId"]) is not int or not t.get("alternatives"):
            raise RequestError(409, "请重新核对别名和候选")
        if ctl:
            row = ctl.conn.execute("""SELECT diff_summary_json FROM audit_chain WHERE tenant_id=?
                AND target_biz_id=? AND action_code='MAPPING_ASSIST' AND audit_id=?""",
                (ctl.tid, t["key"], entry["adviceId"])).fetchone()
            advice = json.loads(row[0]) if row else {}
            if (advice.get("status") != "SUGGEST" or advice.get("actorId") != ctl.actor.id
                    or advice.get("revision") != t["revision"] or advice.get("code") != entry.get("stdCode")
                    or advice.get("conditionProof") != t.get("conditionProof") or advice.get("reviewRows") != t["count"]
                    or advice.get("mappingRunId") != entry.get("mappingRunId")):
                raise RequestError(409, "仅可选择当前账号在本词条核对过的候选")
            if len(entry.get("basis", "").strip()) < 8:
                raise RequestError(400, "请填写独立于模型建议的核对依据，至少 8 字")
        option = alias_match(t, entry.get("stdCode"))
        if not option:
            raise RequestError(409, "标本、单位或方法不再支持该候选")
        c = dict(value_for(option), adviceId=entry["adviceId"])
    elif "priorId" in entry and not c and t.get("alternatives"):
        option = alias_match(t, entry.get("stdCode"))
        if option:
            c = value_for(option)
    evidence = ("stdCode", "sha256", "editionId")
    optional = ("termsSha256", "sourceMethod", "sourceSpecimen", "method", "methodMatch",
                "specimen", "standardUnit", "property")
    if (c.get("editionId") != EDITION or any(entry.get(k) != c[k] for k in evidence)
            or any(k in entry and entry[k] != c.get(k) for k in optional)
            or entry.get("version", c["version"]) not in (c["version"], EDITION)
            or entry.get("stdName") and entry["stdName"] != c["stdName"]):
        raise RequestError(409, "检验项目或核对依据已变化，请重新核对")
    return {k: v for k, v in c.items() if k != "basis"}


def exact_icd(terms, edition_id):
    """Only suggest exact single codes with matching names in the explicitly selected edition."""
    with terminology.catalog() as db:
        meta = terminology.edition(db, edition_id)
        if not meta["available"] or meta["domain"] not in ("CONDITION", "PROCEDURE"):
            raise RequestError(400, "请选择可用的诊断或手术版本")
        for t in terms:
            if t.get("scopePartial") or t["domain"] != meta["domain"] or any(x in t["localCode"] for x in "*†"):
                continue
            code = terminology.normalized(t["localCode"])
            r = db.execute("SELECT * FROM terms WHERE edition=? AND normalized=? AND status='ACTIVE'",
                           (edition_id, code)).fetchone()
            if not r:
                continue
            if not t["rawName"] or t["rawName"].casefold() not in (r["name"].casefold(), r["english"].casefold()):
                t["caution"] = "同码但名称不同或缺失，请确认版本和临床含义"
                continue
            t["candidate"] = dict(editionId=edition_id, sha256=meta["sha256"], stdCode=r["code"],
                                  stdName=r["name"], version=meta["version"], basis="指定词典中的单码和原名均一致")
        return meta["domain"]
