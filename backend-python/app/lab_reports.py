"""从已认证的原件重建检验分组，不把来源编号或患者信息复制到浏览索引。"""
import csv
import hashlib
import io
import json
import math
import re
import stat
import zlib
from datetime import date
from pathlib import Path

from app import file_inputs, mimic_import, mimic_loinc
from app.clinical_labels import SPECIMENS, TITLES, lab_name
from app.batch_index import fingerprint
from app.crypto_utils import normalize_date_str
from app.lab_replay import source_key

LIS_FIELDS = {
    "method": ["method", "test_method", "assay_method", "检测方法", "检验方法"],
    "range_low": ["range_low", "ref_range_lower", "reference_low", "参考下限", "参考值下限"],
    "range_high": ["range_high", "ref_range_upper", "reference_high", "参考上限", "参考值上限"],
    "abnormal_flag": ["abnormal_flag", "flag", "异常标记", "异常标志", "高低标记"],
    "report_id": ["report_id", "report_no", "report_number", "reportid", "reportno", "lab_report_id", "lab_report_no",
                  "报告编号", "检验报告号", "检验报告编号", "检验报告单号", "报告单编号", "报告单号", "报告号"],
    "report_name": ["report_name", "report_title", "panel_name", "reportname", "report_code", "panel_code",
                    "检验报告名称", "检验组合名称", "报告标题", "报告名称"],
    "issued_at": ["issued_at", "issued_time", "report_time", "report_datetime", "report_issued_at", "reporttime",
                  "报告时间", "签发时间", "报告签发时间", "报告出具时间"],
    "specimen_id": ["specimen_id", "specimen_no", "specimen_number", "specimenid", "specimenno",
                    "sample_id", "sample_no", "sample_number", "sampleid", "sampleno",
                    "样本条码", "标本条码", "样本号", "样本编号", "标本编号", "标本号"],
    "specimen_type": ["specimen_type", "sample_type", "specimentype", "sampletype", "specimen_name", "fluid",
                      "specimen", "样本类型", "样本种类", "标本种类", "标本名称", "标本类别", "标本类型"],
}
# 报告名、标本栏可能夹有姓名、条码和备注，只回显完整匹配的已知词汇。
_TITLES = {s.lower(): s for s in (
    *TITLES,
    "血常规", "血常规（五分类）", "血常规(五分类)", "血常规五分类", "尿常规", "大便常规", "粪便常规",
    "生化全套", "血生化", "肝功能", "肾功能", "肝肾功能", "电解质", "血脂", "血脂四项", "血糖",
    "糖化血红蛋白", "血气分析", "凝血功能", "凝血四项", "甲状腺功能", "C反应蛋白", "血沉",
)}
_SPECIMENS = {s.lower(): s for s in (
    *SPECIMENS,
    "全血", "静脉血", "动脉血", "血液", "血清", "血浆", "末梢血", "尿液", "尿", "中段尿", "晨尿",
    "脑脊液", "骨髓", "关节液", "胸水", "腹水", "体液", "粪便", "大便", "痰液", "咽拭子", "鼻拭子",
)}
_CLOCK = re.compile(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}[ T]((?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)", re.ASCII)
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_INVALID = (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error, zlib.error, RuntimeError)


def signature(path):
    """在调用方校验上传目录归属后，检查原件路径、文件类型与缓存版本。"""
    info = path.stat()
    if path.resolve() != path or not stat.S_ISREG(info.st_mode) or info.st_size > file_inputs.MAX_BYTES + 64:
        raise ValueError("原件路径或大小无效")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _sources(ctl):
    for batch, manifest in ctl.conn.execute(
        """SELECT batch_id,manifest_json FROM import_batches
           WHERE tenant_id=? AND instr(manifest_json,'"LIS"') ORDER BY batch_id""", (ctl.tid,)
    ):
        try:
            root = ctl.db.upload_store.root
            folder = root / ctl.tid / batch
            if folder.parts != (*root.parts, ctl.tid, batch):
                continue
            files, seen = [], set()
            for item in json.loads(manifest):
                rel = item["relativePath"]
                name = Path(rel).name.lower().removesuffix(".gz").removesuffix(".csv")
                mimic = name in ("labevents", "d_labitems") and item.get("detail", "").startswith(f"MIMIC-IV {name} ")
                tables = [s for s in item.get("sheets", [item]) if s["modality"] == "LIS" and "tableIndex" in s]
                if not mimic and not tables:
                    continue
                if any(type(t["tableIndex"]) is not int or t["tableIndex"] < 0 or
                       not 1 <= t.get("headerRow", 1) <= 20 for t in tables):
                    continue
                path = folder / rel
                if not path.is_relative_to(folder) or Path(rel).is_absolute():
                    continue
                for key in [path, name] if mimic else [path, *(t["tableIndex"] for t in tables)]:
                    if key in seen:
                        raise ValueError("原件定位重复")
                    seen.add(key)
                try:
                    stamp = signature(path)
                except _INVALID:
                    continue
                files.append((batch, name if mimic else "LIS", path, stamp, item, tables))
            yield from sorted(files, key=lambda f: f[1] != "d_labitems")
        except _INVALID:
            continue


def source_rows(raw, meta, mimic):
    """入库序号跳过空行，追溯保留带换行的 CSV 记录在原件中的起始行。"""
    stream = (io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline="") if mimic
              else io.StringIO(file_inputs.decode_text(raw), newline=""))
    reader = csv.reader(stream, delimiter="\t" if meta["ext"].startswith(".tsv") else ",", strict=True)
    for _ in range(meta.get("headerRow", 1) - 1):
        next(reader, None)
    headers = [key.strip() for key in next(reader, [])]
    if headers != meta["headers"] or len(set(headers)) != len(headers):
        raise ValueError("表头不一致")
    line = reader.line_num + 1
    count = 0
    for values in reader:
        if values:
            if not mimic:
                values = [v.strip() for v in values]
            if mimic or any(values):
                yield line, dict(zip(headers, values, strict=True))
                count += 1
        line = reader.line_num + 1
    if count != meta["rowCount"]:
        raise ValueError("原件记录数不一致")


def reference_bounds(val, ref, lower="", upper="", flag=""):
    """Preserve source limits and flags. Infer a flag only from two ordered numeric limits."""
    def number(s):
        if not s:
            return None
        if not _NUMBER.fullmatch(s) or not math.isfinite(float(s)):
            raise ValueError("检验参考上下限应为数值，请检查映射")
        return float(s)
    pair = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*[-~～]\s*([+-]?\d+(?:\.\d+)?)\s*", ref)
    lo, hi = number(lower), number(upper)
    if pair:
        left, right = map(number, pair.groups())
        if lo not in (None,left) or hi not in (None,right):
            raise ValueError("检验参考范围与上下限列不一致，请核对原表")
        lo, hi = left, right
    if flag:
        flag = flag.upper()
        for label, values in (("HIGH",("H","↑","偏高")), ("LOW",("L","↓","偏低")), ("NORMAL",("N","正常")),
                              ("ABNORMAL",("A","异常")), ("CRITICAL_PANIC",("HH","LL","危急值"))):
            if flag == label or flag in values:
                return lo, hi, label
    elif val is not None and lo is not None and hi is not None and lo <= hi:
        return lo, hi, "HIGH" if val>hi else "LOW" if val<lo else "NORMAL"
    return lo, hi, "UNKNOWN"


def _columns(meta, headers):
    fields = dict(meta["fieldMapping"])
    if not set(fields.values()) <= set(headers) or "exam_date" not in fields:
        raise ValueError("映射与表头不一致")
    # 历史自动映射将 report_id 记入 lab_id。检验号、项目号或申请单号不能替代报告号。
    if fields.get("lab_id", "").lower() == "report_id" and "report_id" not in fields:
        fields["report_id"] = fields.pop("lab_id")
    if sum(h.lower() in LIS_FIELDS["report_id"] for h in headers) > 1:
        fields.pop("report_id", None)
        fields.pop("specimen_id", None)
    for key in ("specimen_id", "specimen_type", "report_name", "issued_at"):
        if sum(h.lower() in LIS_FIELDS[key] for h in headers) > 1:
            fields.pop(key, None)
    return fields


def _identifier(value):
    if value.lower() in ("", "-", "--", "-1", "null", "none", "n/a", "na", "nan", "unknown", "未知", "无", "未提供"):
        return ""
    return value if any(c.isalnum() and c != "0" for c in value) else ""


def standalone_reports(labs, manifest):
    """独立报告必须有明确归属，不用来绕过既有就诊的核对流程。"""
    if not labs or len(manifest) != 1 or manifest[0]["modality"] != "LIS":
        raise ValueError("独立检验报告一次仅接入一张 LIS 表")
    meta = manifest[0]
    fields = _columns(meta, meta["headers"])
    if not {"report_id","pat_id_card","val"} <= fields.keys() or not fields.keys() & {"local_name","local_code"}:
        raise ValueError("独立检验报告需要报告号、患者编号、检验日期、检验项目和结果列")
    owners = {}
    for lab in labs:
        report = _identifier(lab["report"])
        owner = _identifier(lab["pat_id_card"]), lab["exam_date"]
        if lab["syxh"] or not report or not all(owner) or owners.setdefault(report, owner) != owner:
            raise ValueError("请核对报告号、唯一患者和检验日期。有就诊号的记录请使用通用接入。")


def _report_details(info, row, day):
    if title := _TITLES.get(row.get("report_name", "").lower()):
        info["title"] = title
    issued = row.get("issued_at", "")
    if (clock := _CLOCK.fullmatch(issued)) and (issued_day := normalize_date_str(issued, "")):
        if issued_day == day:
            info["issuedClock"] = clock[1]
        elif issued_day > day:
            info["offsetDays"] = (date.fromisoformat(issued_day) - date.fromisoformat(day)).days


def _index(ctl, batch, source, meta, rows, labels, headers=None, public=False):
    mimic = headers is None
    fields = {} if mimic else _columns(meta, headers)
    timed = mimic or fields["exam_date"].lower() in ("exam_date", "exam_time", "test_date", "检验时间", "检验日期")
    prefix = batch + ("_ML" if mimic else f"_L{meta['tableIndex']}_")
    # 按导入序号同步扫描。未关联、被隔离或经人工改挂的原始行不会使后续行错位。
    labs = iter(ctl.conn.execute("""SELECT lab_id,source_record_id,syxh,pat_id_card,exam_date,
        local_code,local_name,val,val_text,unit,ref_range,range_low,range_high,abnormal_flag
        FROM raw_labs WHERE tenant_id=? AND batch_id=? AND lab_id>=? AND lab_id<?
        ORDER BY length(lab_id),lab_id""", (ctl.tid, batch, prefix + "0", prefix + ":")))
    lab = next(labs, None)
    result, groups = {}, {}
    for i, (line, row) in enumerate(rows):
        rid = prefix + (str(i) if mimic else f"{i+1:03d}")
        if lab is None or lab[0] != rid:
            continue
        (_, original, visit_id, owner, day, item_code, item_name, number, text, unit,
         reference, low, high, flag) = lab
        lab = next(labs, None)
        if mimic:
            code = row["itemid"].strip()
            visit = "MIMIC_H_" + row["hadm_id"].strip()
            patient = "MIMIC_P_" + row["subject_id"].strip()
            observed = row["charttime"].strip()
            name, specimen = labels.get(code, ("MIMIC 项目 " + code, ""))
            if (original != "MIMIC_IV:" + row["labevent_id"].strip()
                    or number != mimic_import._numeric(row["valuenum"]) or text != row["value"]
                    or unit != row["valueuom"] or low != mimic_import._numeric(row.get("ref_range_lower", ""))
                    or high != mimic_import._numeric(row.get("ref_range_upper", ""))
                    or flag != (row.get("flag", "").strip().upper() or "UNKNOWN")):
                continue
            report, sample = "", row.get("specimen_id", "").strip()
            if not sample.isdecimal() or not sample.strip("0"):
                sample = ""
        else:
            r = {key: row[col] for key, col in fields.items()}
            visit, patient = r.get("syxh", ""), r.get("pat_id_card", "")
            code, observed = r.get("local_code", ""), r["exam_date"]
            name = r.get("local_name") or r.get("loinc_std_name") or "未命名检验项"
            value = r.get("val", "")
            if (original != source_key(ctl.tid, r) or text != value or unit != r.get("unit", "") or reference != r.get("ref_range", "-")
                    or number != (float(value) if _NUMBER.fullmatch(value) else None)):
                continue
            report, sample = _identifier(r.get("report_id", "")), _identifier(r.get("specimen_id", ""))
            specimen = r.get("specimen_type", "")
        if ((not visit and not patient) or visit and visit != visit_id or patient and patient != owner
                or day != normalize_date_str(observed, "") or item_code != code or item_name != name):
            continue
        # 一张报告可含多个标本。缺报告号时只能按明确标本号归组，日期本身不构成归组依据。
        kind = "report" if report else "specimen" if sample else "single"
        key = (visit_id, owner, day, kind, report or sample) if report or sample else rid
        if key not in groups:
            groups[key] = fingerprint([ctl.tid, batch, source, kind, rid])[:32]
        info = dict(kind=kind, group=groups[key], batch=batch, source=source, line=line)
        if public and (label := lab_name(code, name, mimic=True)) != name:
            info["publicLabel"] = label
        if not mimic:
            _report_details(info, r, day)
        if flag and flag != "UNKNOWN":
            info["flagSource"] = "source" if mimic or r.get("abnormal_flag") else "range"
        if timed and (clock := _CLOCK.fullmatch(observed)):
            info["clock"] = clock[1]
        if safe := _SPECIMENS.get(specimen.strip().lower()):
            info["specimen"] = safe
        result[rid] = info
    return result


def provenance(ctl) -> dict[str, dict]:
    """沿用请求事务与各授权视图的缓存边界。每次检查原件状态，变化后重新验签。"""
    if getattr(ctl, "stage", None):
        return ctl.clinical_state()["reports"]
    view = ctl.view
    files = list(_sources(ctl))
    stamps = fingerprint([(batch, sig, item) for batch, _, _, sig, item, _ in files])
    cached = view.get("labReports")
    if cached and cached[0] == stamps:
        return cached[1]
    result, labels, verified = {}, {}, set()
    for batch, table, path, stamp, item, tables in files:
        try:
            raw = ctl.db.upload_store.read(path)
            if len(raw) != item["size"] or signature(path) != stamp:
                continue
            data = {"relative_path": item["relativePath"], "size": len(raw), "bytes": raw}
            file_inputs.expand_tables([data])
            source = [batch, item["relativePath"]]
            if table == "d_labitems":
                catalog = {}
                for _, r in source_rows(data["bytes"], item, True):
                    code = r["itemid"].strip()
                    if code in catalog:
                        raise ValueError("标本字典存在重复项目")
                    catalog[code] = r["label"] or "MIMIC 项目 " + code, r["fluid"]
                labels[batch] = catalog
                if hashlib.sha256(raw).hexdigest() == mimic_loinc.ORIGINALS["d_labitems.csv.gz"]:
                    verified.add(batch)
            elif "sheets" in item:
                lines = {}
                sheets = {s["name"]: s for s in tables}
                if len(sheets) != len(tables):
                    continue
                for title, headers, records in file_inputs.read_workbook(
                        raw, item["ext"], header=tables[0]["headerRow"], line_numbers=lines):
                    if title in sheets and len(records) == sheets[title]["rowCount"]:
                        rows = zip(lines.get(title, []), records, strict=True)
                        result.update(_index(ctl, batch, fingerprint(source + [title])[:12],
                                             sheets[title], rows, {}, headers))
            else:
                rows = source_rows(data["bytes"], item, table == "labevents")
                result.update(_index(ctl, batch, fingerprint(source)[:12], item, rows, labels.get(batch, {}),
                                     item["headers"] if table == "LIS" else None,
                                     public=table == "labevents" and batch in verified and
                                     hashlib.sha256(raw).hexdigest() == mimic_loinc.ORIGINALS["labevents.csv.gz"]))
        except _INVALID:
            continue
    view["labReports"] = stamps, result
    return result
