"""Controlled exports for patient-level oncology datasets. Never expose original IDs, paths or DICOM."""
from __future__ import annotations

import csv
import io
import json
from zipfile import ZipFile, ZIP_DEFLATED
import zlib

from app.dataset_service import list_research_datasets
from app.oncology_schema import STUDIES, schema_for
from app.oncology_service import ISSUES, patient_info


def checked_dataset(ctl, ds_id):
    from app.governance import RequestError
    ds = next((d for d in list_research_datasets(ctl.db, ctl.tid) if d["datasetId"] == ds_id), None)
    if not ds:
        raise RequestError(404, "当前专题库没有此数据集")
    ids = set(ds["episodeIds"])
    if (not ids or len(ids) != len(ds["episodeIds"]) or set(ds["splits"]) != ids
            or not set(ds["splits"].values()) <= {"TRAIN", "VAL", "TEST"}):
        raise RequestError(409, "患者队列或分组已失效")
    members = ctl.conn.execute("""SELECT ref,partition FROM oncology_members JOIN oncology_patients USING(tenant_id,ref)
                                  WHERE tenant_id=? AND cohort=?""", (ctl.tid, ds["filterCriteria"].get("cohort")))
    if not set(ds["splits"].items()) <= {tuple(m) for m in members}:
        raise RequestError(409, "存在未通过关联核对的患者")
    return ds


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "-", "+", "@")):
        return "'" + value
    return value


def artifact(ctl, ds, fmt):
    from app.snapshots import study_connection
    with study_connection(ctl, ds) as conn:
        return _artifact(conn, ctl, ds, fmt)


def _artifact(conn, ctl, ds, fmt):
    from app.governance import RequestError
    study = ctl.oncology["study"]
    summary = io.StringIO(newline="")
    writer = csv.writer(summary)
    writer.writerow(["study", "patient", "cohort", "split", "sex", "ageBand", "stage", "outcome",
                     "osMonths", "rfsDays", "rfsEvent", "pcr", "events", "linkedPath", "definiteFollowupDays",
                     "sourceLabels", "series", "qcWarnings", "diagnosisDay", "drugDay",
                     "assessmentDay", "firstDefiniteDay", "lastDefiniteDay", "firstProgressionDay"])
    lines = io.BytesIO()
    cohort = ds["filterCriteria"]["cohort"]
    count = total = 0
    for row in conn.execute("SELECT * FROM oncology_patients WHERE tenant_id=? ORDER BY ref", (ctl.tid,)):
        ref = row["ref"]
        if ref not in ds["splits"]:
            continue
        info = patient_info(conn, ctl.tid, row)
        profile = info["profile"]
        course = info.get("course", {})
        split = ds["splits"][ref]
        count += 1
        total += info["eventCount"]
        writer.writerow(map(safe_cell, [study, ref, cohort, split, info["sex"], info["ageBand"], info["stage"],
                                        info["outcome"], profile.get("osMonths"), profile.get("rfsDays"),
                                        profile.get("rfsEvent"), profile.get("pcr"), info["eventCount"],
                                        int(info["path"]), info["followups"] if study == "msk" else None,
                                        info["labels"], len(info["series"]),
                                        "|".join(info["issues"]), course.get("diagnosisDay"), course.get("drugDay"),
                                        course.get("assessmentDay"), course.get("firstDefiniteDay"),
                                        course.get("lastDefiniteDay"), course.get("firstProgressionDay")]))
        if fmt != "csv":
            lines.write(encoded({"study": study, "cohort": cohort, "split": split, **info}))
            if fmt == "jsonl" and lines.tell() > 128 * 1024**2:
                raise RequestError(413, "JSONL 超过 128 MiB，请改用 ZIP 或缩小队列")
    if count != len(ds["episodeIds"]):
        raise RequestError(409, "患者数与冻结的队列不符")
    table = summary.getvalue().encode("utf-8-sig")
    if fmt in ("csv", "jsonl"):
        return table if fmt == "csv" else lines.getvalue()
    dest = io.BytesIO()
    manifest = {
        "snapshot": ds["stats"].get("snapshot"), "format": "lingshu-oncology-v2", "datasetId": ds["datasetId"], "versionTag": ds["versionTag"],
        "version": ctl.release["version"], "patients": count, "events": total,
        "sourceHash": (ds["stats"].get("snapshot") or {}).get("sourceHash") or ctl.oncology["evidence_hash"], "cohort": cohort, "source": STUDIES[study],
        "eventSchema": schema_for(study), "qualityFlags": ISSUES, "originalPixels": False,
        "splitPolicy": "STUDY_PATIENT", "splitCounts": {s: list(ds["splits"].values()).count(s)
                                                         for s in ("TRAIN", "VAL", "TEST")},
        "notes": [
            "病程数组依 eventSchema 字段顺序编码。保留原研究临床字段与质控提示。",
            "同研究跨队列患者分组一致。原始标识、原文、DICOM 和像素不在导出范围。",
        ],
    }
    if study == "msk":
        manifest["notes"].extend([
            "多癌种患者的事件可能涉及其他癌种，按样本的 cohort 判断样本归属。NLP 标签未经本平台临床复核。",
            "course 中的 Day 为相对日。以最早诊断后首次有药物名的用药记录为界，评估须晚于该日。Y 或 N 按不同日期计数。",
            "firstProgressionDay 为用药后首次记录 Y 的日期，不能据此推断疗效或无进展生存期。",
            "基因变异依次为基因、蛋白变化和类别。结构变异依次为两端基因和类别。拷贝数变化为基因和值。",
            "保留来源许可限制。MSK-CHORD 仅在本地非商业研究环境验收，请勿对外分发加工结果。",
        ])
    else:
        manifest["notes"].extend([
            "T1 至 T4 由试验阶段标识确定。病灶长径按毫米记录，0 为已测量的零值。缺失阶段不补推。",
            "pCR 取自术后病理。rfsEvent 的 1 表示发生局部或远处进展或死亡，0 表示末次随访截止。",
            "请保留 TCIA 原始数据署名及来源链接。来源已做随机编号、分龄和数据关联处理。",
        ])
    with ZipFile(dest, "w", compression=ZIP_DEFLATED, compresslevel=4) as z:
        z.writestr("patients.csv", table)
        z.writestr("patients.jsonl", lines.getbuffer())
        if study == "msk":
            with z.open("segments.hg19.tsv", "w") as out:
                out.write(b"patient\tsample\tchrom\tstart\tend\tmarkers\tmean\n")
                n = 0
                for ref, sample, blob in conn.execute(
                        "SELECT ref,sample,content FROM oncology_segments WHERE tenant_id=? ORDER BY ref,sample",
                        (ctl.tid,)):
                    if ref not in ds["splits"]:
                        continue
                    prefix = f"{ref}\t{sample}\t".encode()
                    rows = zlib.decompress(blob).splitlines(keepends=True)
                    out.write(b"".join(prefix + line for line in rows))
                    n += len(rows)
                manifest["segments"] = n
        z.writestr("manifest.json", encoded(manifest))
    return dest.getvalue()
