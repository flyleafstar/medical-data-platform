"""中文仅供核对。按页与投影行对齐，不查当前病历，也不写入取数清单。"""
from itertools import islice

from app import clinical_labels as names, mimic_loinc

DICTIONARIES = {
    "modalityCode": names.DEVICES, "bodyPartStdName": names.SITES, "specimen": names.SPECIMENS,
    "lateralityStd": {"LEFT": "左侧", "RIGHT": "右侧", "BILATERAL": "双侧", "UNPAIRED": "无侧别"},
    "abnormalFlag": {"HIGH": "偏高", "LOW": "偏低", "NORMAL": "正常", "ABNORMAL": "异常",
                     "CRITICAL_PANIC": "危急值", "UNKNOWN": "未标记"},
    "loincCode": {"LOINC-UNMAPPED": "未映射"},
    "noteDomain": names.DOCUMENTS,
    "sex": {"Female": "女", "Male": "男", "Unknown": "未知"},
    "outcome": {"LIVING": "随访时存活", "DECEASED": "死亡", "LOST": "失访", "UNKNOWN": "未知"},
}
REVIEW_FIELDS = {"localCode", "unitStd", "loincCode"}


def _reviewed(basis):
    revisions = {m["id"]: m["stdCode"] for m in basis.get("mappings", ())
                 if m.get("system") == "LOINC" and m.get("version") == "2.83"
                 and m.get("editionId") == mimic_loinc.EDITION and m.get("sha256") == mimic_loinc.TERMS
                 and m.get("reviewHash") == mimic_loinc.DECISIONS and m.get("id") and m.get("stdCode")}
    if not revisions:
        return {}
    try:
        terms = {r["LOINC_NUM"]: r["LONG_COMMON_NAME"] for r in mimic_loinc.read("loinc_2_83.csv", mimic_loinc.TERMS)
                 if r["STATUS"] == "ACTIVE"}
        decisions = mimic_loinc.read("mimic_loinc.csv", mimic_loinc.DECISIONS)
        return {(rev, r["itemid"], r["unit"], code): (r["label"], terms[code])
                for r in decisions for rev, code in revisions.items() if r["target"] == code and code in terms}
    except (OSError, ValueError):
        return {}


def _lab(ep, key, row, batches, reviewed):
    code = row.get("localCode")
    batch = key.rpartition("_ML")[0]
    mimic = names.mimic_id(key) and batch in batches
    if "localItemName" in row:
        shown = names.lab_display(dict(row, measurementId=key if mimic else ""))
        result = {"localItemName": shown["displayName"]} if "displayName" in shown else {}
        if "displayValue" in shown:
            result["valueAsConcept"] = shown["displayValue"].removesuffix(f"（{row['valueAsConcept']}）")
        return result
    # 修订号按事件保存。没有原名时只认同批、同项目、唯一复核映射的投影。
    revisions = ep.get("_mappingRevisions", ())
    if not mimic or len(revisions) != 1 or not reviewed:
        return {}
    unit, loinc = row.get("unitStd"), row.get("loincCode")
    pair = reviewed.get((revisions[0], code, unit, loinc))
    if not pair or names.MIMIC.get(code, (None,))[0] != pair[0]:
        return {}
    if any(not names.mimic_id(k) or k.rpartition("_ML")[0] != batch or r.get("loincStdName", pair[1]) != pair[1]
           or any(r.get(f) != row[f] for f in REVIEW_FIELDS) for k, r in ep["_selected"].items()):
        return {}
    return {"localCode": names.MIMIC[code][1]}


def page(spec, data, entries=(), basis=None):
    fields = spec["fields"]
    labels = [{f: DICTIONARIES[f][row[f]] for f in fields if f in DICTIONARIES and row.get(f) in DICTIONARIES[f]}
              for row in data["rows"]]
    if spec["domain"] == "visits" and "primaryIcd10Name" in fields:
        for label, row in zip(labels, data["rows"]):
            if title := names.visit_labels({"primaryIcd10Name": row.get("primaryIcd10Name")}).get("diagnosisLabel"):
                label["primaryIcd10Name"] = title
    if spec["domain"] == "labs" and "localCode" in fields and basis:
        reviewed = _reviewed(basis) if REVIEW_FIELDS.issubset(fields) else {}
        keys = ((ep, k) for ep in entries for k in ep["_selected"])
        start = (data.get("page", 1) - 1) * data.get("size", 0)
        for label, row, (ep, key) in zip(labels, data["rows"], islice(keys, start, start + len(labels))):
            if row.keys() == set(fields) and row == ep["_selected"][key]:
                label.update(_lab(ep, key, row, basis.get("batches", ()), reviewed))
    return {"labels": labels} if any(labels) else {}
