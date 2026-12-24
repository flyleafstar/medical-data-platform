"""Versioned hints. The source unit, value, modality and local protocol stay separate."""
from collections import defaultdict
import json
import re

from app import lab_reference, mimic_loinc, terminology
from app.governance import RequestError

EDITION = "LOINC@2.83-LIS"
DIGEST = "719f3a2e3ef215638e31311195f37a8bc94bad173a727246dcfb59e766418c1d"

# UCUM is case sensitive. No magnitudes, analytes or specimen types are converted.
UNITS = {x: x for x in (
    "% 1 s min h d mg/dL g/dL mg/L g/L ng/L pg/mL ng/mL ug/mL ug/L mg/mL g mg kg pg "
    "L dL mL uL fL mmol/L mol/L umol/L nmol/L pmol/L meq/L U/L [IU]/L [IU]/mL "
    "m[IU]/L 10*3/uL 10*6/uL 10*9/L 10*12/L /uL /mL mm[Hg] [pH] Cel mm cm m kg/m2 "
    "mL/min mg/g{creat} mg/mmol kPa ng/dL"
).split()}
UNITS.update({"mEq/L": "meq/L", "mm Hg": "mm[Hg]", "mmHg": "mm[Hg]", "sec": "s", "℃": "Cel",
              "°C": "Cel", "IU/L": "[IU]/L", "IU/mL": "[IU]/mL", "mIU/L": "m[IU]/L",
              "10^9/L": "10*9/L", "10^12/L": "10*12/L", "10^3/uL": "10*3/uL", "10^6/uL": "10*6/uL"})
SPECIMEN = {"血清": "Ser/Plas", "血浆": "Ser/Plas", "serum": "Ser/Plas", "plasma": "Ser/Plas",
            "ser": "Ser/Plas", "plas": "Ser/Plas", "ser/plas": "Ser/Plas",
            "全血": "Bld", "whole blood": "Bld", "bld": "Bld", "尿液": "Urine", "尿": "Urine", "urine": "Urine"}
# DICOM PS3.16 CID 29. The Chinese labels are local display names.
MODALITIES = dict(CT="计算机断层扫描", MR="磁共振", PT="正电子发射断层成像", US="超声",
                  CR="计算机摄影", DX="数字摄影", MG="乳腺摄影", NM="核医学",
                  RF="透视", XA="X 线血管造影", ES="内镜", SM="显微切片", GM="普通显微成像",
                  XC="外部相机摄影", IO="口内摄影", PX="全景摄影", OCT="光学相干断层成像",
                  OP="眼科摄影", IVUS="血管内超声", BMD="骨密度测量")


def ucum(unit):
    return UNITS.get(unit.strip().replace("μ", "u").replace("µ", "u"), "")


def dictionary():
    aliases = defaultdict(list)
    for row in mimic_loinc.read("common_labs.csv", DIGEST):
        for alias in row["aliases"].split("|"):
            aliases[alias.casefold()].append(row)
    return aliases


def match_lab(t, options):
    if t.get("mixed"):
        return None, "标本或方法混用，须拆开核实"
    specimen = SPECIMEN.get(t.get("sourceSpecimen", "").casefold())
    if not specimen:
        return None, "缺少明确标本，不能仅凭名称推断"
    group = [r for r in options if r["specimen"] == specimen]
    if not group:
        return None, "标本与候选不匹配"
    same = [r for r in group if r["unit"] == ucum(t["unit"])]
    if len(same) != 1:
        return None, "单位不明或与候选不匹配，保留原值"
    r = same[0]
    method = t.get("sourceMethod", "")
    if r["method"].casefold() != method.casefold():
        return None, "方法未核实，请确认是否需要方法专码"
    if t.get("warning") or t.get("mimic"):
        return None, "有来源冲突或历史对照，须单独核对"
    return {**value_for(r), "basis": "LIS 常用选编 · 别名、标本、单位和方法核对"}, ""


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
    if (t.get("mixed") or t.get("warning") or t.get("native") or t.get("mimic") or name.casefold() in aliases
            or not re.fullmatch(r"[\w ()（）.\-]{2,40}", name)
            or re.search(r"\d{3}|空腹|餐后|负荷|随机|床旁|末梢|动脉|静脉|高敏|小时|fasting|postprandial|POCT", name, re.I)):
        return {}
    spec = SPECIMEN.get(t.get("sourceSpecimen", "").casefold())
    pool = similar(aliases, spec, t["ucum"], t.get("sourceMethod", ""))
    allowed = anchors(name, spec, aliases).intersection(pool)
    return pool if len(allowed) == 1 else {}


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
        t["ucum"] = ucum(t["unit"])
        if t.get("mimic"):
            ref = omop.get((t["localCode"], t["rawName"], t["unit"]))
            if ref:
                t["omop"] = ref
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
    if (c.get("editionId") != EDITION or
            any(entry.get(k) != c[k] for k in ("stdCode", "sha256", "editionId"))):
        raise RequestError(409, "检验项目或核对依据已变化，请重新核对")
    return {k: v for k, v in c.items() if k != "basis"}


def exact_icd(terms, edition_id):
    """Only suggest exact single codes with matching names in the explicitly selected edition."""
    with terminology.catalog() as db:
        meta = terminology.edition(db, edition_id)
        if not meta["available"] or meta["domain"] not in ("CONDITION", "PROCEDURE"):
            raise RequestError(400, "请选择可用的诊断或手术版本")
        for t in terms:
            if t["domain"] != meta["domain"] or any(x in t["localCode"] for x in "*†"):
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
