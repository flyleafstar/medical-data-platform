"""用同一组条件核对检验趋势、筛选、变量和数值交付。"""
from collections import Counter, defaultdict

from app.batch_index import fingerprint
from app.clinical_labels import lab_name, mimic_id
from app.governance import RequestError
from app.lab_reference import missing_unit

FIELDS = ("localCode", "localItemName", "unitStd", "specimen", "method", "loincCode")
METHODS = {"酶法", "比色法", "电极法", "己糖激酶法", "葡萄糖氧化酶法", "免疫比浊法", "化学发光法", "液相色谱法", "HPLC", "Detection limit <= 20 mg/L"}


def source_conditions(tid, specimen, method):
    """文件与增量共用受控词汇，未核实描述只保留项目内分组代号。"""
    from app.lab_reports import _SPECIMENS
    spec, method = (specimen or "").strip(), (method or "").strip()
    result = {}
    if spec:
        aliases = {"ser": "Serum", "plas": "Plasma", "ser/plas": "Ser/Plas", "bld": "Whole Blood"}
        result["specimen"] = (_SPECIMENS.get(spec.lower()) or aliases.get(spec.lower())
                              or "待核标本·" + fingerprint([tid, "specimen", spec])[:12])
    if method:
        result["method"] = method if method in METHODS else "待核方法·" + fingerprint([tid, "method", method])[:12]
    return result


def visible_conditions(row, fields):
    """完整条件用于内部区分同名检验，患者明细和趋势只返回获准字段。"""
    result = dict(row)
    result.pop("_sourceLoinc", None)
    for name in ("specimen", "method", "loincStdName"):
        if name not in fields:
            result.pop(name, None)
    if "loincCode" not in fields:
        for name in ("loincCode", "loinc", "mappingRevision", "standardEdition", "standardVersion"):
            result.pop(name, None)
    return result


def scoped_labs(ep, scope):
    from app.stay_cohort import in_window
    if not scope.get("fields", {}).get("labs") or scope.get("department") and scope["department"] != ep.get("deptName"):
        return []
    return [r for r in ep["lisDetails"] if in_window(r["measureTimeShifted"], scope)]


def project_episode(ep, scope):
    from app.stage_fields import project_labs
    fields = set(scope.get("fields", {}).get("labs", ()))
    result = dict(ep)
    result.pop("rawSyxh", None)
    if "lineageTrace" in ep:
        detail = {"STAGED":"接入批次 " + ep.get("batchId",""), "DEIDENTIFIED":"患者已去标识，日期已平移",
                  "FUSED":"已关联 " + "、".join(ep.get("modalitiesBitmap",()))}
        result["lineageTrace"] = [dict(stage=r["stage"],timestamp=r["timestamp"],operator="平台",
                                      detail=detail[r["stage"]],sm3Digest="")
                                  for r in ep["lineageTrace"] if r["stage"] in detail]
    if "valueAsNumber" not in fields or any(scope.get(k) for k in ("department", "start", "end")):
        result.pop("hba1cValue", None)
    if ep.get("lisDetails"):
        rows = ep["lisDetails"]
        if "_hasVisit" not in ep:
            rows = project_labs(scoped_labs(ep, scope), fields, {}, "detail", "service" in scope.get("variables", ()))
        result["lisDetails"] = [visible_conditions(r, fields) for r in rows]
        result["lisMetricCount"] = len(result["lisDetails"])
    return result


def file_context(tid, fields):
    result = source_conditions(tid, fields.get("specimen_type"), fields.get("method"))
    if source := fields.get("source_system"):
        result["labSource"] = "来源·"+fingerprint([tid, source])[:12]
    return result


def profile(row):
    source = "MIMIC-IV" if mimic_id(row["measurementId"]) else row.get("labSource", "")
    return (*(row.get(k) or "" for k in FIELDS), source, row.get("standardEdition") or "")


def profile_id(key):
    return fingerprint(key)[:20]


def same_test(row, criteria):
    return (row["localCode"] == criteria["code"] and row["unitStd"] == criteria["unit"]
            and (not criteria.get("profile") or profile_id(profile(row)) == criteria["profile"]))


def check_profile(items, code, unit, selected=""):
    if missing_unit(unit):
        raise ValueError("单位为空或为占位符，不能用于数值比较，请先核对原件")
    if not isinstance(selected, str):
        raise ValueError("请重新选择检测条件")
    item = items.get((code, unit, selected))
    if not item and (selected or any(k[:2] == (code, unit) for k in items)):
        raise RequestError(409, "同一编码和单位的检测条件不一致或已变化，请按住院筛选，选择一组条件后再试")
    return item


def delivery(entries, cases, spec, scope):
    """只核对实际选中的行。未获批的条件只参与防混判断，不展开明细。"""
    fields = set(spec["fields"])
    allowed = scope["fields"]["labs"]
    if not fields.intersection(("valueAsNumber", "valueAsConcept", "rangeLow", "rangeHigh")):
        return dict(purpose="仅供索引和关联核对，未交付检验数值，不能用于定量汇总。")
    counts, units, conditions, keys = Counter(), defaultdict(set), defaultdict(set), defaultdict(set)
    for entry in entries:
        selected = entry["_selected"]
        for raw in cases[entry["episodeId"]]["lisDetails"]:
            row = selected.get(raw["measurementId"])
            if row is None:
                continue
            if not (any(row.get(f) is not None for f in ("valueAsNumber", "rangeLow", "rangeHigh"))
                    or row.get("valueAsConcept") and any(c.isdigit() for c in str(row["valueAsConcept"]))):
                continue
            key = profile(raw)
            counts[key] += 1
            units[key[0]].add(key[2])
            conditions[key[0], key[2]].add(key)
            keys[tuple(key[i] for i, f in enumerate(FIELDS) if f in fields)].add(key)
    missing = sum(n for key, n in counts.items() if missing_unit(key[2]))
    mixed = sum(len(s)>1 for s in units.values())
    variants = sum(len(s)>1 for s in conditions.values())
    conflicts = [s for s in keys.values() if len(s)>1]
    blocked, notes = [], []
    if "unitStd" not in fields and (missing or len({k[2] for k in counts})>1):
        blocked.append("所选数值含多种单位或单位缺失。请补选单位、限定到同项同单位，或申请相应字段授权。")
    elif conflicts:
        blocked.append("所选列无法区分不同检验、来源、标本、方法或标准码。请补选区分字段，或按检测条件拆分取数。")
    if missing:
        notes.append("单位为空的记录单独复核，不能推定为无量纲。")
    if mixed or variants:
        notes.append("保留原值和原单位，按检测条件分组，未自动换算。")
    if counts and "unitStd" not in fields and not blocked:
        notes.append("当前数值仅有一种单位，建议将单位一同交付。")
    groups = []
    for key, n in counts.most_common():
        if len(units[key[0]])<2 and len(conditions[key[0],key[2]])<2 and not missing_unit(key[2]) and not blocked:
            continue
        visible = {f:key[i] for i,f in enumerate(FIELDS) if f in allowed and key[i]}
        if "localItemName" in visible and "localCode" in visible:
            visible["localItemName"] = lab_name(*key[:2], mimic=key[6]=="MIMIC-IV")
        groups.append(dict(visible, count=n))
    return dict(numeric=sum(counts.values()), mixed=mixed, variants=variants, missing=missing, groups=groups,
                blocked=blocked, notes=notes, purpose="数值交付核对" if counts else "所选列中没有可交付的定量结果。")
