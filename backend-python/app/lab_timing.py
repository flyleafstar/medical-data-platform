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
from app.lab_replay import source_key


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


def feed_times(conn, tid, batch, source, start, end):
    changes = conn.execute("""SELECT seq, record_key, payload FROM feed_events
        WHERE tenant_id=? AND feed=? AND run_id=? AND seq>? AND seq<=? ORDER BY seq""",
        (tid, source, batch, start, end))
    # Include every change in the receipt. Only the last version of each key supplies a clock.
    current = {}
    digest = hashlib.sha256()
    for seq, key, raw in changes:
        data = json.loads(raw)
        if key != data["record_key"]:
            raise ValueError("增量记录主键不符")
        digest.update(f"{seq}:{raw}\n".encode())
        current[key] = dict(data, seq=seq)
    return digest.hexdigest(), [r for r in current.values() if r["operation"] == "UPSERT"]


def current_events(conn, tid, batch, source, records):
    """原回执含已更正、撤回的旧值。只允许当前落地批次提供事件证据。"""
    events = {r["record_key"]: r for r in records if r["domain"] == "EVENT"}
    if not events:
        return records
    fields = ("visit_key", "patient_key", "event_kind", "event_code", "event_time", "event_value")
    live = set()
    for key, *values in conn.execute("""SELECT id,syxh,pat_id_card,kind,code,event_time,value
            FROM raw_care_events WHERE tenant_id=? AND batch_id=?""", (tid, batch)):
        if key not in events or values != [events[key][f] for f in fields]:
            raise ValueError("当前科研事件与增量原件不一致")
        live.add(key)
    if missing := events.keys() - live:
        latest = dict(conn.execute("""SELECT record_key,max(seq) FROM feed_events
            WHERE tenant_id=? AND feed=? AND record_key IN (SELECT value FROM json_each(?))
            GROUP BY record_key""", (tid, source, json.dumps(list(missing)))))
        if any(latest.get(key, 0) <= events[key]["seq"] for key in missing):
            raise ValueError("科研事件缺失，请核对增量来源清单")
    return [r for r in records if r["domain"] != "EVENT" or r["record_key"] in live]


def originals(ctl, sources, extra=(), *, only=None):
    store = ctl.db.upload_store
    for batch, manifest, summary in ctl.conn.execute(
        """SELECT b.batch_id, b.manifest_json, f.summary FROM import_batches b
        LEFT JOIN feed_runs f ON f.tenant_id=b.tenant_id AND f.run_id=b.batch_id
        WHERE b.tenant_id=? ORDER BY b.batch_id""", (ctl.tid,)
    ):
        if batch not in sources:
            continue
        if summary and only is None:
            run = json.loads(summary)
            if run.get("clockHash"):
                digest, records = feed_times(ctl.conn, ctl.tid, batch, run["source"], run["start"], run["end"])
                if digest != run["clockHash"]:
                    raise ValueError("增量时刻来源与接入回执不符")
                if "events" in extra:
                    records = current_events(ctl.conn, ctl.tid, batch, run["source"], records)
                else:
                    records = [r for r in records if r["domain"] != "EVENT"]
                yield batch, "增量", {"relativePath": digest}, json.dumps(records, ensure_ascii=False).encode()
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


def rows(table, meta, data, line_numbers=None):
    if table == "增量":
        yield from json.loads(data)
        return
    item = {"relative_path": meta["relativePath"], "size": len(data), "bytes": data}
    file_inputs.expand_tables([item])
    if table not in ("HIS", "LIS", "events"):
        yield from mimic_import._reader(item)
    else:
        _, records = file_inputs.parse_csv(item["bytes"], meta["ext"].removesuffix(".gz"), meta["headerRow"], line_numbers)
        for r in records:
            yield r if table=="events" else {k: r[v] for k, v in meta["fieldMapping"].items()}


def location(batch, table, meta, i):
    return dict(batch=batch, table=table, line=i if table == "增量" else meta.get("headerRow", 1)+i+1,
                source=fingerprint([batch, meta["relativePath"]])[:12])


def stay_times(ctl, files, locations=None):
    visits = {r["syxh"]: r for r in ctl.conn.execute(
        """SELECT syxh,batch_id,id_card,admit_date,discharge_date FROM raw_visits
           WHERE tenant_id=? AND visit_type='INPATIENT'""", (ctl.tid,))}
    stays = {}
    for batch, table, meta, data in files:
        if table not in ("admissions", "HIS", "增量"):
            continue
        for i, r in enumerate(rows(table, meta, data)):
            if table == "增量":
                if r["domain"] != "HIS" or r["visit_type"] != "INPATIENT":
                    continue
                key, patient, i = r["visit_key"], r["patient_key"], r["seq"]
                start, end = instant(r["admitted_at"]), instant(r["discharged_at"])
            elif table == "admissions":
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
        """SELECT lab_id,batch_id,source_record_id,syxh,pat_id_card,exam_date,local_code,unit,val,val_text FROM raw_labs
           WHERE tenant_id=? AND local_code IN (SELECT value FROM json_each(?))""",
        (ctl.tid, json.dumps(sorted(codes))))}
    result = {}
    for batch, table, meta, data in files:
        if table not in ("labevents", "LIS", "增量"):
            continue
        lines = []
        for i, r in enumerate(rows(table, meta, data, lines)):
            if table == "增量":
                code = r["item_code"]
                if r["domain"] != "LIS" or code not in codes:
                    continue
                key, patient, i = r["visit_key"], r["patient_key"], r["seq"]
                rid = source = r["record_key"]
                when, unit, value = instant(r["sampled_at"]), r["unit"], r["result_value"]
                text = "___" if r.get("result_kind") == "WITHHELD" else r.get("result_text") or value
            elif table == "labevents":
                code = r["itemid"].strip()
                if code not in codes:
                    continue
                key, patient = "MIMIC_H_" + r["hadm_id"].strip(), "MIMIC_P_" + r["subject_id"].strip()
                rid, source = f"{batch}_ML{i}", "MIMIC_IV:" + r["labevent_id"].strip()
                when, unit, value = instant(r["charttime"]), r["valueuom"], r["valuenum"]
                text = r["value"]
            else:
                code = r["local_code"]
                if code not in codes:
                    continue
                key, patient = r["syxh"], r["pat_id_card"]
                rid, source = f"{batch}_L{meta['tableIndex']}_{i+1:03d}", source_key(ctl.tid, r)
                when, unit, value = instant(r["exam_date"]), r["unit"], r["val"]
                text = value
            lab = labs.get(rid)
            if (not lab or not patient or lab["batch_id"] != batch or lab["local_code"] != code or lab["syxh"] != key
                    or lab["source_record_id"] != source or lab["pat_id_card"] != patient
                    or lab["unit"] != unit or (lab["val_text"] != text if lab["val"] is None else lab["val"] != float(value))):
                continue
            if locations is not None:
                locations[rid] = location(batch, table, meta, i)
                if lines:
                    locations[rid]["line"] = lines[i]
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
