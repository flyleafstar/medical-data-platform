"""只核对 MIMIC 检验原件中未关联的行。不推断患者、就诊或检验单。"""
import csv
import hashlib
import json
import re
import zlib
from pathlib import Path

from app import file_inputs, lab_reports, lab_timing, mapping_library, mimic_import, mimic_loinc
from app.batch_index import fingerprint
from app.batch_service import page_of
from app.clinical_labels import MIMIC
from app.extraction import limits
from app.governance import RequestError, required_text
from app.intake_gate import INVALID
from app.project_access import live


FIELDS = {"localCode", "localItemName", "valueAsNumber", "valueAsConcept", "unitStd"}
COUNTS = re.compile(r"MIMIC-IV labevents · 读取 (\d+) 行，已关联 (\d+) 行，缺少住院号 (\d+) 行，"
                    r"无对应住院 (\d+) 行。未关联行(仅保留在原件中|进入异常复核)")


def _filtered(scope):
    return any(scope.get(k) for k in ("department", "start", "end"))


def row_limited(ctl):
    """无法核实归属的记录不能按项目科室或时间筛选。字段限制另行检查。"""
    if ctl.space is None:
        return False
    from app.qc_origin import scope_for
    scope = scope_for(ctl)
    return not scope or _filtered(scope)


def permitted(ctl):
    space = ctl.space
    if not (ctl.actor.editor or ctl.actor.reviewer) or (space and space["duty"] not in ("OWNER", "GOVERN", "REVIEW")):
        raise RequestError(403, "仅负责人、治理或复核人员可核对未关联检验")
    if not space:
        return FIELDS.copy()
    if not live(space):
        raise RequestError(403, "项目未获批、已暂停或到期，不能核对未关联检验")
    try:
        scope = limits(json.loads(space["scope"]))
    except (TypeError, ValueError, RequestError) as exc:
        raise RequestError(403, "无法核实项目获准的检验范围，请先检查项目授权") from exc
    if _filtered(scope):
        raise RequestError(403, "未关联检验无法核实所属科室或研究日期，当前项目范围不允许查看")
    labs = set(scope["fields"].get("labs", ()))
    if FIELDS.isdisjoint(labs):
        raise RequestError(403, "项目未获准查看检验项目编码、名称、结果或单位")
    return labs


def sources(ctl, selected, fields):
    root = ctl.db.upload_store.root
    batches = ctl.conn.execute("""SELECT i.batch_id,i.manifest_json FROM import_batches i
        LEFT JOIN work_batches w ON w.tenant_id=i.tenant_id AND w.item_id=i.batch_id
        WHERE i.tenant_id=? AND (?='' OR i.batch_id=?) AND NOT coalesce(w.archived,0)
        AND i.manifest_json LIKE '%MIMIC-IV labevents %' ORDER BY i.batch_id""", (ctl.tid, selected, selected))
    allowed = {s["id"] for s in ctl.stage["sources"]} if ctl.stage else None
    for batch, manifest in batches:
        if allowed is not None and batch not in allowed:
            continue
        folder = root / ctl.tid / batch
        if folder.parts != (*root.parts, ctl.tid, batch):
            raise ValueError
        files = {}
        for meta in json.loads(manifest):
            table = lab_timing.table_for(meta, ("d_labitems",))
            if table != "labevents" and not (table == "d_labitems" and "localItemName" in fields):
                continue
            rel = Path(meta["relativePath"])
            if (table in files or rel.is_absolute() or ".." in rel.parts or meta["modality"] != "LIS"
                    or meta.get("headerRow", 1) != 1 or not mimic_import.COLUMNS[table].issubset(meta["headers"])):
                raise ValueError
            files[table] = meta, lab_reports.signature(folder / rel)
        if "labevents" not in files:
            raise ValueError
        yield batch, folder, files


def original(store, folder, files, table):
    meta, stamp = files[table]
    path = folder / meta["relativePath"]
    raw = store.read(path)
    if len(raw) != meta["size"] or lab_reports.signature(path) != stamp:
        raise ValueError
    trusted = hashlib.sha256(raw).hexdigest() == mimic_loinc.ORIGINALS[table + ".csv.gz"]
    item = {"relative_path": meta["relativePath"], "size": len(raw), "bytes": raw}
    file_inputs.expand_tables([item])
    return item, trusted


def read(store, folder, files, table):
    item,trusted = original(store,folder,files,table)
    return lab_reports.source_rows(item["bytes"],files[table][0],True), trusted


def registered(ctl,batch):
    return bool(ctl.conn.execute("SELECT 1 FROM intake_receipts WHERE tenant_id=? AND digest=?",
                                 (ctl.tid,"mimic:"+batch)).fetchone())


def names(store, folder, files):
    if "d_labitems" not in files:
        return {}
    rows, trusted = read(store, folder, files, "d_labitems")
    # 非固定版本字典的 label 可能是任意文本，只显示本地已核对的同码同名项。
    known = {} if trusted else {r["itemid"]: r["label"] for r in
                                mimic_loinc.read("mimic_loinc.csv", mimic_loinc.DECISIONS)}
    labels = {r["itemid"].strip(): r["label"] for _, r in rows}
    if len(labels) != files["d_labitems"][0]["rowCount"]:
        raise ValueError
    return {k: v for k, v in labels.items() if trusted or known.get(k) == v}


def reconcile(ctl, batch, folder, files, fields, linked, current):
    meta, _ = files["labevents"]
    match = COUNTS.fullmatch(meta["detail"])
    if not match:
        raise ValueError
    total, direct, missing, unmatched = map(int, match.groups()[:4])
    recovered = match[5]=="仅保留在原件中" and registered(ctl,batch)
    quarantine = match[5] == "进入异常复核" or recovered
    labels = names(ctl.db.upload_store, folder, files)
    records, trusted = read(ctl.db.upload_store, folder, files, "labevents")
    from app.intake_review import link_issues
    failed = link_issues(ctl)
    held = {r["record_id"]:r for r in ctl.conn.execute("""SELECT h.record_id,h.source_row,h.origin,
        CASE WHEN h.decision IS NULL THEN 'OPEN' ELSE d.status END AS status,
        h.patient,h.observed,CASE WHEN json_valid(h.payload) THEN
            CASE WHEN json_extract(h.payload,'$.pat_id_card')=h.patient THEN json_extract(h.payload,'$.syxh') END
        END AS syxh FROM intake_holds h
        LEFT JOIN intake_decisions d ON d.tenant_id=h.tenant_id AND d.id=h.decision AND d.batch_id=h.batch_id
        WHERE h.tenant_id=? AND h.batch_id=? AND h.record_id GLOB 'MIMIC_IV:*'""", (ctl.tid, batch))}
    source = lab_timing.location(batch, "labevents", meta, 0)["source"]
    seen, rows = set(), []
    uncertain = 0
    for i, (source_line, r) in enumerate(records):
        rid = "MIMIC_IV:" + r["labevent_id"].strip()
        visit, code = r["hadm_id"].strip(), r["itemid"].strip()
        invalid = rid in held and held[rid]["origin"] in INVALID
        if (rid in seen or not r["labevent_id"].strip().isdecimal() or not invalid and (
                not r["subject_id"].strip().isdecimal() or visit and not visit.isdecimal()
                or not re.fullmatch("[0-9]{1,6}", code))):
            raise ValueError
        seen.add(rid)
        stored = linked.get(rid) == (batch, f"{batch}_ML{i}")
        patient = "MIMIC_P_" + r["subject_id"].strip()
        stay = "MIMIC_H_" + visit if visit else ""
        observed = r["charttime"]
        if not visit:
            missing -= 1
        if rid in held:
            evidence = held.pop(rid)
            line, origin = evidence["source_row"], evidence["origin"]
            status = "OPEN" if rid in failed else evidence["status"]
            if (not quarantine or line != (source_line if recovered or meta.get("sourceLines") else i+2)
                    or status not in ("OPEN", "PENDING", "LINKED", "EXCLUDED", "PATIENT_ONLY")
                    or (status == "LINKED") != stored):
                raise ValueError
            if invalid:
                # 内容异常优先于缺关联，不能将此类行当作待补就诊。
                if status in ("LINKED", "PATIENT_ONLY"):
                    raise ValueError
                uncertain += int(bool(visit) and (origin != "CONFLICT" or not visit.isdecimal()))
                continue
            if (origin != ("VISIT" if visit else "WINDOW") or evidence["patient"] != patient
                    or evidence["syxh"] != stay or evidence["observed"] != observed):
                raise ValueError
            if visit:
                unmatched -= 1
            if status in ("LINKED", "EXCLUDED", "PATIENT_ONLY"):
                continue
        elif stored:
            if not visit:
                raise ValueError
            direct -= 1
            continue
        elif quarantine:
            raise ValueError
        elif visit:
            unmatched -= 1
        if rid in linked or failed.get(rid) == "CONFLICT":
            continue
        # 先按原接入状态完成收支核对，再按当前归属裁剪，避免冲突内容进入检索缓存。
        kind, _ = current(dict(tenant_id=ctl.tid,batch_id=batch,record_id=rid,patient=patient,
                               origin="VISIT" if visit else "WINDOW",observed=observed,
                               payload=json.dumps({"syxh":stay,"pat_id_card":patient})))
        if kind in INVALID:
            continue
        row = dict(batch=batch, source=source, line=source_line, reason="unmatched" if visit else "missing")
        if "localCode" in fields:
            row["code"] = code
            if trusted and code in MIMIC:
                row["displayName"] = MIMIC[code][1]
        if "localItemName" in fields and code in labels:
            row["name"] = labels[code]
        if "valueAsNumber" in fields:
            row["value"] = mimic_import._numeric(r["valuenum"])
        if "valueAsConcept" in fields and row.get("value") is None and r["value"].strip():
            row["withheld"] = True
        unit = r["valueuom"].strip()
        if "unitStd" in fields and unit and (trusted or mapping_library.ucum(unit)):
            row["unit"] = unit
        rows.append(row)
    if held or len(seen) != total or total != meta["rowCount"] or direct or missing or not 0 <= unmatched <= uncertain:
        raise ValueError
    return rows


def listing(ctl, body):
    fields = permitted(ctl)
    query = required_text(body, "query", 0, 200).casefold() if "query" in body else ""
    cache = ctl.view.setdefault("unlinkedLabs", {})
    rows = []
    linked = current = None
    try:
        for batch, folder, files in sources(ctl, body.get("batchId", ""), fields):
            proof = fingerprint([sorted(fields), files])
            if batch not in cache or cache[batch][0] != proof:
                if linked is None:
                    # 跨批补录按租户全量入库记录排除。仅将最终获准显示的列缓存到已授权读视图。
                    from app.intake_review import link_failures, matcher
                    current, _ = matcher(ctl.conn,ctl.tid)
                    hidden = link_failures(ctl.conn,ctl.tid,excluded=True)
                    linked = {r[0]: r[1:] for r in ctl.conn.execute("""SELECT source_record_id,batch_id,lab_id
                        FROM raw_labs WHERE tenant_id=? AND source_record_id GLOB 'MIMIC_IV:*'""", (ctl.tid,)) if r[0] not in hidden}
                cache[batch] = proof, reconcile(ctl, batch, folder, files, fields, linked, current)
            rows.extend(cache[batch][1])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, csv.Error, zlib.error, RuntimeError) as exc:
        raise RequestError(409, "未关联检验原件与接入或复核记录无法核对，已停止显示。请检查原件和批次记录。") from exc
    if query:
        rows = [r for r in rows if any(query in str(r[k]).casefold()
                                        for k in ("code", "displayName", "name", "value", "unit") if r.get(k) is not None)]
    return page_of(rows, body)
