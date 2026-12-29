"""HIS 来源展示。只有已核对的公开示例能补充入库首条诊断以外的登记行。"""
import csv
from datetime import date, timedelta
from functools import lru_cache
import gzip
import hashlib
import io

from app import lab_timing
from app.clinical_labels import DIAGNOSES, SERVICES

# MIMIC-IV Demo 2.2 原件。名单、版本和诊断名称均从该批密文读取。
DEMO = {
    "admissions": "910b9f160ffdf1e08ea673585393f347c773ccc87d66875c627584a903ae8493",
    "diagnoses_icd": "958565670c0b3903c0c12825366dc2bae8561d2d55f16feac0c949dd630ed3e4",
    "d_icd_diagnoses": "0f715a3c4c5e44400305d4deb86ff648e499a3bfcb946f353e8b030022d3ec06",
    "services": "28306d68e952fe2cc9ef6e60b0afda93c27d7a06bee8ef39e71ccc4de5ded793",
}


def rows(raw):
    return csv.DictReader(io.StringIO(gzip.decompress(raw).decode("utf-8-sig"), newline=""))


@lru_cache(maxsize=1)
def titles(raw):
    return {(r["icd_version"], r["icd_code"].strip()): r["long_title"] for r in rows(raw)}


def public_stay(ctl, ep, visit):
    batch = ep["batchId"]
    files = {}
    for _, table, meta, raw in lab_timing.originals(ctl, {batch}, DEMO, only=DEMO):
        if table in files or hashlib.sha256(raw).hexdigest() != DEMO[table]:
            return
        files[table] = raw
    if files.keys() != DEMO.keys():
        return

    def linked(table):
        src = rows(files[table])
        for row in src:
            if ("MIMIC_H_" + row["hadm_id"] == ep["rawSyxh"]
                    and "MIMIC_P_" + row["subject_id"] == visit["id_card"]):
                yield src.line_num, row

    (line, adm), = linked("admissions")
    if (visit["admit_date"], visit["discharge_date"]) != (adm["admittime"][:10], adm["dischtime"][:10]):
        return
    start = date.fromisoformat(adm["admittime"][:10])
    shifted = date.fromisoformat(ep["anchorEventDate"])
    end = shifted + (date.fromisoformat(adm["dischtime"][:10]) - start)
    dictionary = titles(files["d_icd_diagnoses"])
    diagnoses = []
    for i, r in linked("diagnoses_icd"):
        version, code = r["icd_version"], r["icd_code"].strip()
        name = dictionary[version, code]
        diagnoses.append(dict(line=i, rank=int(r["seq_num"]), code=code, version=version,
                              name=name, label=DIAGNOSES.get(name)))
    diagnoses.sort(key=lambda r:r["rank"])
    if not diagnoses or diagnoses[0]["rank"] != 1 or diagnoses[0]["name"] != ep.get("localDiagName"):
        return
    services = []
    for i, r in sorted(linked("services"), key=lambda v:v[1]["transfertime"]):
        d = date.fromisoformat(r["transfertime"][:10])
        code = r["curr_service"]
        services.append(dict(line=i, date=str(shifted + (d-start)), code=code, label=SERVICES.get(code)))
    return dict(line=line, discharged=str(end), diagnoses=diagnoses, services=services)


def visit_proof(ctl, ep):
    if ctl.actor.role == "VIEWER" or ctl.space or not ep.get("batchId"):
        return {}
    data = {k:ep[k] for k in ("batchId", "visitOccurrenceId", "localDiagName", "localDiagCode",
            "localProcName", "localProcCode", "diagnosisRevision", "procedureRevision") if ep.get(k)}
    if not ep.get("rawSyxh"):
        return data
    v = ctl.conn.execute("""SELECT channel,id_card,admit_date,discharge_date FROM raw_visits
        WHERE tenant_id=? AND batch_id=? AND syxh=?""", (ctl.tid,ep["batchId"],ep["rawSyxh"])).fetchone()
    if v and v["channel"]=="MIMIC_IV":
        try:
            data["stay"] = public_stay(ctl, ep, v)
        except (OSError, ValueError, KeyError, TypeError, csv.Error, OverflowError):
            data["stay"] = None
    return data
