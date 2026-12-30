"""MIMIC-IV hospital CSV adapter. No inferred visit links, procedures, ages or LOINC codes."""
from __future__ import annotations

import csv
import datetime as dt
import io
import math
import re
from pathlib import Path

from app import intake_gate

COLUMNS = {
    "admissions": {"subject_id", "hadm_id", "admittime", "dischtime"},
    "patients": {"subject_id", "gender", "anchor_year"},
    "emar": {"subject_id", "hadm_id", "emar_id", "charttime", "medication", "event_txt"},
    "services": {"subject_id", "hadm_id", "transfertime", "curr_service"},
    "diagnoses_icd": {"subject_id", "hadm_id", "seq_num", "icd_code", "icd_version"},
    "d_icd_diagnoses": {"icd_code", "icd_version", "long_title"},
    "d_labitems": {"itemid", "label", "fluid"},
    "labevents": {"labevent_id", "subject_id", "hadm_id", "itemid", "value", "valuenum", "charttime", "valueuom"},
}


def _date(value):
    try:
        return dt.datetime.fromisoformat(value.strip()).date().isoformat()
    except ValueError as exc:
        raise ValueError("MIMIC-IV 日期缺失或格式错误，未保存此批次") from exc


def _numeric(value):
    if not value.strip():
        return None
    try:
        result = float(value)
        if math.isfinite(result):
            return result
    except ValueError:
        pass
    raise ValueError("MIMIC-IV 数值或参考区间格式错误")


def _reader(item):
    return csv.DictReader(io.TextIOWrapper(io.BytesIO(item["bytes"]), encoding="utf-8-sig", newline=""), strict=True)


def collect(staged, batch, visits, labs, manifest, visit_patients, modalities, existing_mimic, holds=None, *, registered=None):
    """Recognize a named set only with matching headers. Return the other files unchanged."""
    by_name = {}
    remaining = []
    for item in staged:
        filename = Path(item["relative_path"]).name.lower().removesuffix(".gz")
        table = filename.removesuffix(".csv")
        if not filename.endswith(".csv") or table not in COLUMNS:
            remaining.append(item)
            continue
        try:
            fields = _reader(item).fieldnames or []
        except (UnicodeDecodeError, csv.Error):
            remaining.append(item)
            continue
        if not COLUMNS[table].issubset(fields):
            remaining.append(item)
            continue
        if table in by_name:
            raise ValueError(f"MIMIC-IV 同批不能重复提供 {table}")
        by_name[table] = item

    if not ("admissions" in by_name or "labevents" in by_name):
        return staged, {}
    counts = {"admissions": 0, "labRows": 0, "linkedLabs": 0, "noAdmissionId": 0, "unmatchedVisit": 0}
    table_counts = {}

    def rows(table, with_lines=False):
        table_counts[table] = 0
        if table not in by_name:
            return
        reader = _reader(by_name[table])
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError(f"{table} 列名重复")
        start = reader.line_num + 1
        for values in reader.reader:
            line, start = start, reader.reader.line_num + 1
            if not values:
                continue
            if len(values) != len(reader.fieldnames):
                raise ValueError(f"{table} 第 {line} 行数据和表头列数不同")
            row = dict(zip(reader.fieldnames, values))
            table_counts[table] += 1
            for field in ("subject_id", "hadm_id", "labevent_id", "itemid"):
                if field in row:
                    row[field] = row[field].strip()
                    if table == "labevents" and holds is not None and field != "labevent_id":
                        continue
                    if (field != "hadm_id" or row[field]) and not row[field].isdecimal():
                        raise ValueError(f"{table} 第 {line} 行编号字段 {field} 缺失或非数字")
            yield (line, row) if with_lines else row

    patients = {r["subject_id"]: r["gender"] for r in rows("patients")}
    label = {r["itemid"]: r["label"] for r in rows("d_labitems")}
    services = {}
    for row in rows("services"):
        key = (row["subject_id"], row["hadm_id"])
        if key not in services or row["transfertime"] < services[key][0]:
            services[key] = (row["transfertime"], row["curr_service"])
    primary = {(r["subject_id"], r["hadm_id"]): (r["icd_version"], r["icd_code"].strip())
               for r in rows("diagnoses_icd") if r["seq_num"] == "1"}
    needed = set(primary.values())
    titles = {}
    for row in rows("d_icd_diagnoses"):
        key = (row["icd_version"], row["icd_code"].strip())
        if key in needed:
            titles[key] = row["long_title"]

    for index, (line, row) in enumerate(rows("admissions", True)):
        subject, admission = row["subject_id"], row["hadm_id"]
        if not subject.isdecimal() or not admission.isdecimal():
            raise ValueError(f"MIMIC-IV 住院表第 {line} 行缺少明确的患者或住院号")
        visit, patient = "MIMIC_H_" + admission, "MIMIC_P_" + subject
        if visit in visit_patients:
            raise ValueError(f"MIMIC-IV 住院表第 {line} 行住院号重复，请勿重复导入")
        visit_patients[visit] = patient
        existing_mimic.add(visit)
        icd = primary.get((subject, admission))
        try:
            admit, discharge = _date(row["admittime"]), _date(row["dischtime"])
        except ValueError as exc:
            raise ValueError(f"MIMIC-IV 住院表第 {line} 行日期缺失或无效") from exc
        if discharge < admit or holds is not None and intake_gate.earlier(row["dischtime"].strip(),row["admittime"].strip()):
            raise ValueError(f"MIMIC-IV 住院表第 {line} 行出院时间早于入院时间")
        visits.append({
            "id": f"{batch}_M{index}", "syxh": visit, "channel": "MIMIC_IV",
            "source_table": "admissions", "visit_type": "INPATIENT", "zyhm": "",
            "pat_name": "", "id_card": patient,
            "sex_name": {"F": "女", "M": "男"}.get(patients.get(subject), "未知"),
            "birth_date": "", "age": -1, "phone": "", "address": "",
            "dept_name": services.get((subject, admission), ("", "未提供"))[1],
            "admit_date": admit, "discharge_date": discharge,
            "admitted": row["admittime"], "discharged": row["dischtime"],
            "local_diag_code": icd[1] if icd and icd[0] == "10" else "",
            "local_diag_name": titles.get(icd, ""), "diag_laterality": "UNPAIRED",
            "local_proc_code": "", "local_proc_name": "",
        })
        counts["admissions"] += 1
    if counts["admissions"]:
        modalities.add("HIS")

    if "emar" in by_name:
        if "admissions" not in by_name:
            raise ValueError("请将 emar 与对应 admissions 同批接入")
        valid = {v["syxh"] for v in visits}
        given = set()
        for row in rows("emar"):
            visit = "MIMIC_H_" + row["hadm_id"]
            if visit not in valid:
                continue
            if visit_patients[visit] != "MIMIC_P_" + row["subject_id"]:
                raise ValueError("给药记录与住院患者不一致")
            if row["event_txt"] == "Administered" and row["medication"].strip():
                if not row["emar_id"] or row["emar_id"] in given:
                    raise ValueError("已执行给药缺少唯一记录号")
                given.add(row["emar_id"])
        counts["linkedAdministrations"] = len(given)

    seen = set()
    table_number = list(by_name).index("labevents") + 1 if "labevents" in by_name else 0
    for index, (line, row) in enumerate(rows("labevents", True)):
        counts["labRows"] += 1
        if not row["labevent_id"] or row["labevent_id"] in seen:
            raise ValueError(f"MIMIC-IV 检验表第 {line} 行记录编号缺失或重复")
        seen.add(row["labevent_id"])
        if registered is not None and (key:="MIMIC_IV:"+row["labevent_id"]) in registered:
            if registered[key]!=f"{batch}_ML{index}" or not row["hadm_id"]:
                raise ValueError("历史原件与检验记录顺序不一致")
            counts["linkedLabs"] += 1
            continue
        visit = "MIMIC_H_" + row["hadm_id"] if row["hadm_id"] else ""
        patient = "MIMIC_P_" + row["subject_id"] if row["subject_id"].isdecimal() else ""
        unmatched = visit not in existing_mimic
        if unmatched:
            counts["unmatchedVisit" if visit else "noAdmissionId"] += 1
            if holds is None:
                continue
        conflict = not row["subject_id"] or (not unmatched and visit_patients[visit] != patient)
        if conflict and holds is None:
            raise ValueError("MIMIC-IV 检验患者与住院记录冲突，已取消整批导入")
        try:
            when = _date(row["charttime"])
        except ValueError:
            if holds is None:
                raise
            when = ""
        code = row["itemid"]
        name = label.get(code) or "MIMIC 项目 " + code
        invalid = ""
        try:
            number = _numeric(row["valuenum"])
        except ValueError:
            if holds is None:
                raise
            number, invalid = None, "NUMBER"
        try:
            lo, hi = _numeric(row.get("ref_range_lower", "")), _numeric(row.get("ref_range_upper", ""))
        except ValueError:
            if holds is None:
                raise
            lo, hi, invalid = None, None, "REFERENCE"
        lab = {
            "source_record_id": "MIMIC_IV:" + row["labevent_id"],
            "lab_id": f"{batch}_ML{index}", "syxh": visit, "pat_id_card": patient,
            "exam_date": when, "local_code": code, "local_name": name,
            "loinc_code": "", "loinc_std_name": "", "val": number,
            "val_text": row["value"], "unit": row["valueuom"], "ref_range": "",
            "range_low": lo, "range_high": hi,
            "abnormal_flag": row.get("flag", "").strip().upper() or "UNKNOWN",
        }
        if holds is not None:
            if not patient:
                invalid = "PATIENT"
            elif not re.fullmatch("[0-9]{1,6}", code):
                invalid = "ITEM"
            elif visit and not row["hadm_id"].isdecimal() or unmatched and visit in visit_patients:
                invalid = "CONFLICT"
            lab.update(source_table=table_number, source_row=line, observed=row["charttime"].strip(), invalid=invalid)
            kind = intake_gate.lab_issue(lab)
            if not kind and (conflict or unmatched):
                kind = "CONFLICT" if conflict else "VISIT" if visit else "WINDOW"
            if kind:
                holds.append((lab["source_record_id"],kind,line,patient,row["charttime"],lab))
                if unmatched and kind in intake_gate.INVALID:
                    counts["unmatchedInvalid"] = counts.get("unmatchedInvalid", 0) + 1
                continue
        labs.append(lab)
        counts["linkedLabs"] += 1
    if counts["linkedLabs"]:
        modalities.add("LIS")
    if holds is None and counts["labRows"] and not counts["linkedLabs"] and not counts["admissions"]:
        raise ValueError("没有可匹配的 MIMIC-IV 住院，请同时提供 admissions.csv 和对应检验表")

    for table, item in by_name.items():
        rows_count = table_counts[table]
        domain = "LIS" if table in ("labevents", "d_labitems") else "HIS"
        note = f"MIMIC-IV {table} · 读取 {rows_count} 行"
        partial = False
        if table == "labevents":
            partial = counts["linkedLabs"] < rows_count
            note += (f"，已关联 {counts['linkedLabs']} 行，缺少住院号 {counts['noAdmissionId']} 行，"
                     f"无对应住院 {counts['unmatchedVisit']} 行。未关联行" +
                     ("进入异常复核" if holds is not None else "仅保留在原件中"))
        elif table == "emar":
            note += f"，住院关联且状态为 Administered 的具名记录 {len(given)} 行，取数时核验时间"
        elif table not in ("admissions",):
            note += "，仅用于匹配本批次记录"
        manifest.append({
            "relativePath": item["relative_path"], "ext": ".csv.gz" if item.get("table_ext") else ".csv",
            **({"sourceLines": True} if table == "labevents" and holds is not None else {}),
            "size": item["size"], "modality": domain, "mappingStatus": "PARTIAL_MAPPED" if partial else "MAPPED",
            "headers": _reader(item).fieldnames, "unmappedColumns": [], "rowCount": rows_count, "detail": note,
        })
    return remaining, counts
