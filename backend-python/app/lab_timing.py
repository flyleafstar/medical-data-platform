"""Reconcile a lab to its authenticated originals. Cache only relative seconds per reader."""
import csv
import datetime as dt
import hashlib
import json
import re
from pathlib import Path

from app import file_inputs, mimic_import
from app.batch_index import fingerprint
from app.governance import RequestError


def instant(text):
    text = text.strip()
    if re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d", text):
        try:
            return dt.datetime.fromisoformat(text)
        except ValueError:
            pass
    return None


def table_for(item, extra=()):
    table = Path(item["relativePath"]).name.lower().removesuffix(".gz").removesuffix(".csv")
    if "events" in extra and item.get("researchEvents"):
        return "events"
    if table in ("admissions", "labevents", *extra) and item.get("detail", "").startswith("MIMIC-IV " + table + " "):
        return table
    if "tableIndex" not in item:
        return
    fields = item.get("fieldMapping", {})
    if item["modality"] == "HIS" and {"syxh", "id_card", "admit_date", "discharge_date"} <= fields.keys():
        return "HIS"
    if (item["modality"] == "LIS" and {"syxh", "pat_id_card", "val", "local_code", "unit"} <= fields.keys()
            and fields.get("exam_date", "").lower() in ("exam_date", "exam_time", "检验时间", "检验日期")):
        return "LIS"


def originals(ctl, sources, extra=(), *, only=None):
    store = ctl.db.upload_store
    for batch, manifest in ctl.conn.execute(
        "SELECT batch_id,manifest_json FROM import_batches WHERE tenant_id=? ORDER BY batch_id", (ctl.tid,)
    ):
        if batch not in sources:
            continue
        for item in json.loads(manifest):
            table = table_for(item, extra)
            if not table or (only is not None and table not in only):
                continue
            folder = store.root / ctl.tid / batch
            path = folder / item["relativePath"]
            if (path.resolve() != path or not path.is_relative_to(folder) or
                    path.stat().st_size > file_inputs.MAX_BYTES + 64):
                raise ValueError("原件路径或大小无效")
            yield batch, table, item, store.read(path)


def rows(table, meta, data):
    item = {"relative_path": meta["relativePath"], "size": len(data), "bytes": data}
    file_inputs.expand_tables([item])
    if table not in ("HIS", "LIS", "events"):
        yield from mimic_import._reader(item)
    else:
        _, records = file_inputs.parse_csv(item["bytes"], meta["ext"].removesuffix(".gz"), meta["headerRow"])
        for r in records:
            yield r if table=="events" else {k: r[v] for k, v in meta["fieldMapping"].items()}


def location(batch, table, meta, i):
    return dict(batch=batch, table=table, line=meta.get("headerRow", 1)+i+1,
                source=fingerprint([batch, meta["relativePath"]])[:12])


def stay_times(ctl, files, locations=None):
    visits = {r["syxh"]: r for r in ctl.conn.execute(
        """SELECT syxh,batch_id,id_card,admit_date,discharge_date FROM raw_visits
           WHERE tenant_id=? AND visit_type='INPATIENT'""", (ctl.tid,))}
    stays = {}
    for batch, table, meta, data in files:
        if table not in ("admissions", "HIS"):
            continue
        for i, r in enumerate(rows(table, meta, data)):
            if table == "admissions":
                key, patient = "MIMIC_H_" + r["hadm_id"].strip(), "MIMIC_P_" + r["subject_id"].strip()
                start, end = instant(r["admittime"]), instant(r["dischtime"])
            else:
                key, patient = r["syxh"], r["id_card"]
                start, end = instant(r["admit_date"]), instant(r["discharge_date"])
            v = visits.get(key)
            if not (v and v["batch_id"] == batch and patient and v["id_card"] == patient):
                continue
            if locations is not None:
                locations[key] = location(batch, table, meta, i)
            if (start and end and start <= end
                    and (v["admit_date"], v["discharge_date"]) == (str(start.date()), str(end.date()))):
                stays[key] = patient, start, int((end - start).total_seconds())
    return stays


def offsets(ctl, files, codes, stays=None, locations=None):
    if stays is None:
        stays = stay_times(ctl, files)
    labs = {r["lab_id"]: r for r in ctl.conn.execute(
        """SELECT lab_id,source_record_id,syxh,pat_id_card,exam_date,local_code,unit,val FROM raw_labs
           WHERE tenant_id=? AND local_code IN (SELECT value FROM json_each(?)) AND val IS NOT NULL""",
        (ctl.tid, json.dumps(sorted(codes))))}
    result = {}
    for batch, table, meta, data in files:
        if table not in ("labevents", "LIS"):
            continue
        for i, r in enumerate(rows(table, meta, data)):
            if table == "labevents":
                code = r["itemid"].strip()
                if code not in codes:
                    continue
                key, patient = "MIMIC_H_" + r["hadm_id"].strip(), "MIMIC_P_" + r["subject_id"].strip()
                rid, source = f"{batch}_ML{i}", "MIMIC_IV:" + r["labevent_id"].strip()
                when, unit, value = instant(r["charttime"]), r["valueuom"], r["valuenum"]
            else:
                code = r["local_code"]
                if code not in codes:
                    continue
                key, patient = r["syxh"], r["pat_id_card"]
                rid, source = f"{batch}_L{meta['tableIndex']}_{i+1:03d}", ""
                when, unit, value = instant(r["exam_date"]), r["unit"], r["val"]
            lab = labs.get(rid)
            if (not lab or not patient or lab["local_code"] != code or lab["syxh"] != key
                    or lab["source_record_id"] != source or lab["pat_id_card"] != patient
                    or lab["unit"] != unit or lab["val"] != float(value)):
                continue
            if locations is not None:
                locations[rid] = location(batch, table, meta, i)
            if not when or key not in stays or patient != stays[key][0] or lab["exam_date"] != str(when.date()):
                continue
            _, start, duration = stays[key]
            result[rid] = key, int((when - start).total_seconds()), duration, table
    return result


def timing(ctl, sources, rule):
    spec = rule["encounter"]
    if spec["window"] == "linked" and spec["pick"] == "any":
        return {}, ""
    try:
        files = list(originals(ctl, sources))
        proof = fingerprint([(b, t, m, hashlib.sha256(data).hexdigest()) for b, t, m, data in files])
        view = ctl.view
        key = (proof, rule["code"])
        if view.get("timingKey") != key:
            result = offsets(ctl, files, {rule["code"]}) if files else {}
            view.update(timingKey=key, offsets=result)
        return view["offsets"], proof
    except (OSError, ValueError, csv.Error, KeyError) as exc:
        raise RequestError(409, "住院或检验原件无法核验，已停止按时间取数。请检查本项目原件。") from exc
