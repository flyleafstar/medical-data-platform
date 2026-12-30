"""同键差异按原批次送审。只投影经独立核验的结果，保留原件和历次版本。"""
from collections import defaultdict
import json
import re

from app import file_inputs, lab_reports, lab_revisions
from app.batch_index import fingerprint
from app.batch_service import page_of
from app.crypto_utils import normalize_date_str, now_str
from app.governance import RequestError
from app.ingestion_service import LIS_FIELD_MAP
from app.intake import token
from app.lab_replay import source_key
from app.stay_cohort import in_window

APPLY = "已核对来源和结果，同意更正"
OPINIONS = {
    "REJECTED": ["缺少支持更正的依据，保留原记录", "来源编号复用，不能按原记录更正"],
    "SOURCE_RETURNED": ["请来源核对编号和归属后更正", "请来源核对检验结果和时间后更正", "请来源核对项目、单位、标本及方法后更正"],
}
LABELS = {k: v[-1] for k, v in LIS_FIELD_MAP.items()}
LABELS.update(pat_id_card="患者关联键", exam_date="检验时间", val="检验结果", local_code="检验项目编码")
OWNERSHIP = {LABELS[k] for k in ("syxh", "pat_id_card", "exam_date")}


def _originals(ctl, wanted):
    batches = {old["batch_id"] for old in wanted.values()}
    result, positions = {}, {}

    def check(batch, meta, records):
        for i, (line, row) in enumerate(records, 1):
            rid = f"{batch}_L{meta['tableIndex']}_{i:03d}"
            if rid not in wanted:
                continue
            old, mapping = wanted[rid], meta["fieldMapping"]
            fields = {k:row[v] for k,v in mapping.items()}
            extra = {k:v for k,v in row.items() if k not in mapping.values()}
            key = source_key(ctl.tid, fields)
            context = {k:fields[k] for k in ("source_system", "specimen_type", "method") if k in fields}
            fields.pop("source_system", None)
            fields.pop("source_record_id", None)
            if (key != old["source_key"] or line != old["source_row"] or json.loads(old["context"]) != context
                    or positions[batch, meta["tableIndex"]] != old["source_table"]
                    or fingerprint([ctl.tid, fields, extra]) != old["digest"]):
                raise ValueError("原记录不一致")
            result[rid] = fields, extra

    try:
        # tableIndex 还会计入文书和附件。向复核人展示与接入预览一致的表序号。
        for batch in batches:
            record = ctl.conn.execute("SELECT manifest_json FROM import_batches WHERE tenant_id=? AND batch_id=?",
                                      (ctl.tid, batch)).fetchone()
            sheets = (s for f in json.loads(record[0]) if f.get("headers") for s in f.get("sheets", [f]))
            for n, sheet in enumerate(sheets, 1):
                if "tableIndex" in sheet:
                    positions[batch, sheet["tableIndex"]] = n
        for batch, kind, path, stamp, item, tables in lab_reports._sources(ctl):
            if batch not in batches or kind != "LIS":
                continue
            raw = ctl.db.upload_store.read(path)
            if len(raw) != item["size"] or lab_reports.signature(path) != stamp:
                raise ValueError("原件不一致")
            if "sheets" in item:
                sheets, lines = {s["name"]:s for s in tables}, {}
                for name, _, rows in file_inputs.read_workbook(raw, item["ext"], header=tables[0]["headerRow"], line_numbers=lines):
                    if name in sheets:
                        check(batch, sheets[name], zip(lines.get(name, []), rows, strict=True))
            else:
                data = dict(relative_path=item["relativePath"], size=len(raw), bytes=raw)
                file_inputs.expand_tables([data])
                check(batch, item, lab_reports.source_rows(data["bytes"], item, False))
        if wanted.keys() != result.keys():
            raise ValueError("原件缺失")
    except lab_reports._INVALID as exc:
        raise RequestError(409, "无法核验原批次的检验原件，请先检查原件和字段映射。") from exc
    return result


def _sources(ctl, batches, labs):
    # 只让相关检验与就诊批次的变化使核对凭据失效。
    return [tuple(r) for r in ctl.conn.execute("""SELECT item_id,revision,archived FROM work_batches
        WHERE tenant_id=? AND item_id IN (
            SELECT value FROM json_each(?) UNION
            SELECT v.batch_id FROM raw_labs l JOIN raw_visits v USING(tenant_id,syxh)
            WHERE l.tenant_id=? AND l.lab_id IN (SELECT value FROM json_each(?))
        ) ORDER BY item_id""",(ctl.tid,json.dumps(list(batches)),ctl.tid,json.dumps(list(labs))))]


def _restricted(ctl):
    from app.qc_origin import scope_for
    scope = scope_for(ctl)
    return not scope or any(scope[k] for k in ("department", "start", "end")) or not (
        {"valueAsNumber", "valueAsConcept"} & set(scope["fields"].get("labs", ())))


def _available(ctl, wanted):
    """按当前岗位、项目字段、科室、平移日期和唯一归属重新限定可见结果。"""
    from app.qc_origin import scope_for
    scope = scope_for(ctl)
    allowed = set(scope.get("fields", {}).get("labs", ()))
    if not wanted or not allowed.intersection(("valueAsNumber", "valueAsConcept")):
        return {}
    records = {r["lab_id"]:r for r in ctl.conn.execute("""SELECT l.* FROM raw_labs l
        JOIN raw_visits v ON v.tenant_id=l.tenant_id AND v.syxh=l.syxh AND v.id_card=l.pat_id_card
        LEFT JOIN work_batches b ON b.tenant_id=l.tenant_id AND b.item_id=l.batch_id
        LEFT JOIN work_batches h ON h.tenant_id=v.tenant_id AND h.item_id=v.batch_id
        WHERE l.tenant_id=? AND l.lab_id IN (SELECT value FROM json_each(?))
        AND NOT coalesce(b.archived,0) AND NOT coalesce(h.archived,0)
        AND l.syxh<>'' AND l.pat_id_card<>'' AND v.channel<>'ASSET'""", (ctl.tid,json.dumps(list(wanted))))}
    result = {}
    for ep in ctl.clinical_state()["episodes"]:
        if (ep.get("identityPending") or scope["department"] and scope["department"] != ep["deptName"]
                or not in_window(ep.get("anchorEventDate"),scope)):
            continue
        for lab in ep["lisDetails"]:
            rid = lab["measurementId"]
            if (rid in records and lab["alignmentSource"] == "EXACT_APPLY_NO"
                    and in_window(lab["measureTimeShifted"],scope)):
                owner = fingerprint([ctl.tid, ep["episodeId"], ep["personId"]])
                result[rid] = records[rid], allowed, owner
    return result


def _candidate(tid, old, original, extra, prior, access, value):
    if not access:
        return
    raw, allowed, owner = access
    before = prior[-1]["after"] if prior else original.get("val", "")
    field = lab_revisions.result_field(before)
    if field not in allowed or lab_revisions.result_field(value) != field or value == before:
        return
    numeric = field == "valueAsNumber"
    if numeric and float(value) in {float(original["val"]), *(float(r["after"]) for r in prior)}:
        return
    if (not original.get("pat_id_card") or not original.get("syxh") or raw["batch_id"] != old["batch_id"]
            or raw["source_record_id"] != old["source_key"] or raw["val_text"] != original["val"]
            or raw["val"] != (float(original["val"]) if numeric else None)
            or raw["exam_date"] != normalize_date_str(original.get("exam_date"), "")
            or raw["local_name"] != (original.get("local_name") or original.get("loinc_std_name") or "未命名检验项")
            or raw["loinc_code"] != (original.get("loinc_code") or "LOINC-UNMAPPED")
            or raw["loinc_std_name"] != (original.get("loinc_std_name") or raw["local_name"])
            or any(raw[f] != original.get(f, "") for f in ("syxh", "pat_id_card", "local_code", "unit"))
            or raw["ref_range"] != original.get("ref_range", "-") or original.get("abnormal_flag")):
        return
    bounds = re.sub("[至—–]", "~", raw["ref_range"]), original.get("range_low"), original.get("range_high")
    if lab_reports.reference_bounds(raw["val"], *bounds) != (raw["range_low"], raw["range_high"], raw["abnormal_flag"]):
        return
    flag = lab_reports.reference_bounds(float(value) if numeric else None, *bounds)[2]
    previous = fingerprint([tid, dict(original, val=before), extra])
    if previous != (prior[-1]["digest"] if prior else old["digest"]):
        return
    return dict(lab=old["lab_id"], revision=len(prior)+1, previous=previous, owner=owner, raw=lab_revisions.stamp(raw),
                digest=fingerprint([tid, dict(original, val=value), extra]),
                before=before, after=value, field=field, flag=flag)


def _authorized(ctl, rows):
    # 只可退回的旧单没有 change，须从原批次、表号、行号唯一反查已接纳检验。
    limited = _restricted(ctl)
    positions = defaultdict(list)
    locations = {(r["batchId"],r["oldTable"],r["oldLine"]) for r in rows if "change" not in r} if limited else set()
    if locations:
        for batch, table, line, rid in ctl.conn.execute("""SELECT batch_id,source_table,source_row,lab_id
                FROM intake_lab_rows WHERE tenant_id=? AND (batch_id,source_table,source_row) IN (
                    SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]'),json_extract(value,'$[2]')
                    FROM json_each(?))""", (ctl.tid,json.dumps(list(locations)))):
            positions[batch,table,line].append(rid)
    wanted = {r["change"]["lab"] for r in rows if "change" in r}
    wanted.update(ids[0] for ids in positions.values() if len(ids)==1)
    visible = _available(ctl,wanted)

    def allowed(row):
        change = row.get("change")
        if change:
            access = visible.get(change["lab"])
            return bool(access and change["field"] in access[1] and change["owner"] == access[2]
                        and row["batchId"] == access[0]["batch_id"])
        if not limited:
            return True
        keys = positions[row["batchId"],row["oldTable"],row["oldLine"]]
        access = visible.get(keys[0]) if len(keys)==1 else None
        return bool(access and access[0]["batch_id"] == row["batchId"]
                    and lab_revisions.result_field(access[0]["val_text"]) in access[1]
                    and not OWNERSHIP.intersection(row["fields"]))
    return allowed, visible


def _page(rows, body, visible):
    page = page_of(rows, body)
    page["changes"] = []
    page["rows"] = [dict(row) for row in page["rows"]]
    for row in page["rows"]:
        change = row.pop("change", None)
        access = change and visible.get(change["lab"])
        show = access and change["field"] in access[1] and change["owner"] == access[2]
        page["changes"].append({k:change[k] for k in ("before", "after", "revision")} if show else None)
    return page


def propose(ctl, meta, conflicts, sources):
    limited = _restricted(ctl)
    visible = _available(ctl,{old["lab_id"] for old,*_ in conflicts.values()})
    if limited:
        # 范围外的行不进入重复单查询、原件核对或页数统计。
        def allowed(old, fields):
            access = visible.get(old["lab_id"])
            if not access:
                return False
            raw, permitted, _ = access
            return (raw["batch_id"] == old["batch_id"] and lab_revisions.result_field(raw["val_text"]) in permitted
                    and fields.get("syxh")==raw["syxh"] and fields.get("pat_id_card")==raw["pat_id_card"]
                    and normalize_date_str(fields.get("exam_date",""),"")==raw["exam_date"])
        conflicts = {k:v for k,v in conflicts.items() if allowed(v[0],v[1])}
    c, tid = ctl.conn, ctl.tid
    prior = {key: ident for key, ident in c.execute("""SELECT change_id,decision_id FROM intake_lab_corrections
        WHERE tenant_id=? AND change_id IN (SELECT value FROM json_each(?))""", (tid, json.dumps(list(conflicts))))}
    for key in prior:
        del conflicts[key]
    if limited and prior:
        shown = {item["id"] for item in history(ctl)}
        prior = {k:v for k,v in prior.items() if v in shown}
    wanted = {old["lab_id"]: old for old, *_ in conflicts.values()}
    batches = _sources(ctl,{r["batch_id"] for r in wanted.values()},wanted)
    if any(archived for _,_,archived in batches):
        raise RequestError(409,"检验或对应就诊的来源批次已归档，请恢复后重新预览更正。")
    originals = _originals(ctl, wanted) if wanted else {}
    versions = lab_revisions.history(c, tid)
    groups = defaultdict(list)
    for key, (old, fields, extra, table, line, invalid) in conflicts.items():
        rid = old["lab_id"]
        original, other = originals[rid]
        revisions = versions.get(rid, [])
        before = dict(original, val=revisions[-1]["after"]) if revisions else original
        changed = [k for k in sorted(before.keys() | fields.keys()) if before.get(k) != fields.get(k)]
        labels = [LABELS.get(k, "其他字段") for k in changed]
        if extra != other:
            labels.append("未映射列")
        if limited and OWNERSHIP.intersection(labels):
            continue
        item = dict(batchId=old["batch_id"], oldTable=old["source_table"], oldLine=old["source_row"],
                    table=table, line=line, fields=labels)
        if not invalid and changed == ["val"] and extra == other:
            candidate = _candidate(tid,old,original,extra,revisions,visible.get(rid),fields.get("val",""))
            if candidate:
                item["change"] = candidate
        # 无法核验的行单独退回，不能因此放行，也不占用可更正行的复核单。
        groups[old["batch_id"], "change" in item].append([key, item])
    if not groups and not prior:
        raise RequestError(409, "未发现与已接入记录同号异值的检验，请重新预览。")
    proof = token([tid, ctl.actor.id, sources, meta.get("templateId"), meta.get("profile"), meta.get("headerRow"),
                   meta.get("packageName"), meta.get("sourceDept"), meta.get("gateMode"), meta.get("hasForeignApplyNo"),
                   ctl.release["version"], batches, list(groups.values()), prior])
    if meta["mode"] == "correctionPreview":
        page = _page([row for group in groups.values() for _,row in group], meta, visible)
        return dict(page, proof=proof, batches=len({b for b,_ in groups}), tickets=len(groups),
                    existing=sorted(set(prior.values())))
    if not groups or proof != meta.get("proof"):
        raise RequestError(409, "差异或已有复核单已变化，请重新核对。")
    ids = []
    for (batch,_), entries in groups.items():
        digest = fingerprint(entries)
        ident = c.execute("""INSERT INTO intake_decisions
            (tenant_id,batch_id,kind,action,reason,count,proof,author,created)
            VALUES (?,?,'LAB_CORRECTION','CORRECT','来源记录编号相同、内容不同',?,?,?,?)""",
            (tid,batch,len(entries),digest,ctl.actor.id,now_str())).lastrowid
        c.executemany("INSERT INTO intake_lab_corrections VALUES (?,?,?,?)",
                      ((tid,key,ident,json.dumps(row)) for key,row in entries))
        ctl.audit("LAB_CORRECTION_REQUEST",str(ident),dict(batchId=batch,count=len(entries),proof=digest,
                  files=fingerprint([h for _,h in sources])))
        ids.append(ident)
    return {"ids":ids}


def history(ctl):
    decisions = ctl.conn.execute("""SELECT * FROM intake_decisions
        WHERE tenant_id=? AND kind='LAB_CORRECTION' ORDER BY id DESC""", (ctl.tid,)).fetchall()
    counts = {d["id"]:d["count"] for d in decisions}
    if decisions and _restricted(ctl):
        grouped = defaultdict(list)
        for row in ctl.conn.execute("""SELECT decision_id,change_id,detail FROM intake_lab_corrections
                WHERE tenant_id=? ORDER BY rowid""", (ctl.tid,)):
            grouped[row["decision_id"]].append(row)
        entries = {d["id"]:lab_revisions.entries(grouped[d["id"]],d) for d in decisions}
        allowed, _ = _authorized(ctl,[r for items in entries.values() for _,r in items])
        counts = {key:sum(allowed(r) for _,r in items) for key,items in entries.items()}
    return [dict(id=r["id"], batchId=r["batch_id"], count=counts[r["id"]], status=r["status"],
                 created=r["created"], reviewed=r["reviewed"], comment=r["comment"])
            for r in decisions if counts[r["id"]]]


def _current(ctl, decision, entries, visible):
    """复核时重新读取已认证原件并重建整单，不能用前端传入的结果值。"""
    c, tid = ctl.conn, ctl.tid
    if not c.execute("""SELECT 1 FROM project_members WHERE tenant_id=? AND user_id=?
        AND duty IN ('OWNER','GOVERN')""", (tid,decision["author"])).fetchone():
        return False
    wanted = {r["lab_id"]:r for r in c.execute("""SELECT * FROM intake_lab_rows WHERE tenant_id=? AND batch_id=?
        AND lab_id IN (SELECT value FROM json_each(?))""", (tid,decision["batch_id"],json.dumps(list(visible))))}
    if len(wanted) != len(entries):
        return False
    originals = _originals(ctl, wanted)
    versions = lab_revisions.history(c,tid)
    for key, row in entries:
        change = row["change"]
        rid = change["lab"]
        old = wanted[rid]
        original, extra = originals[rid]
        current = _candidate(tid,old,original,extra,versions.get(rid,[]),visible[rid],change["after"])
        if (current != change or key != fingerprint([tid,rid,change["previous"],change["digest"]])
                or (row["oldTable"],row["oldLine"]) != (old["source_table"],old["source_row"])):
            return False
    return True


def _inspected(ctl, ident, proof, total):
    spans = ctl.conn.execute("""SELECT json_extract(diff_summary_json,'$.start'),json_extract(diff_summary_json,'$.count')
        FROM audit_chain WHERE tenant_id=? AND action_code='LAB_CORRECTION_INSPECT' AND target_biz_id=?
        AND json_extract(diff_summary_json,'$.receipt')=? ORDER BY 1""", (ctl.tid,str(ident),fingerprint(proof)))
    seen = 0
    for start, count in spans:
        if start > seen:
            break
        seen = max(seen, start + count)
    return seen == total


def review(ctl, route, body, decision):
    c, tid, actor, ident = ctl.conn, ctl.tid, ctl.actor, decision["id"]
    if route != "POST /intake/inspect" and (route != "POST /intake/review"
            or not actor.reviewer or actor.id == decision["author"]):
        raise RequestError(403, "请由另一名项目审核人复核。")
    rows = c.execute("""SELECT change_id,detail FROM intake_lab_corrections
        WHERE tenant_id=? AND decision_id=? ORDER BY rowid""", (tid,ident))
    entries = lab_revisions.entries(rows, decision)
    pending = decision["status"] == "PENDING"
    can_review = pending and actor.reviewer and actor.id != decision["author"]
    changes = [r["change"] for _,r in entries if "change" in r]
    if changes and not c.execute("""SELECT 1 FROM audit_chain WHERE tenant_id=? AND action_code='LAB_CORRECTION_REQUEST'
        AND target_biz_id=? AND json_extract(diff_summary_json,'$.proof')=?
        AND json_extract(diff_summary_json,'$.actorId')=?""", (tid,str(ident),decision["proof"],decision["author"])).fetchone():
        raise RequestError(409, "更正单和提交依据不一致，请重新核对。")
    allowed, visible = _authorized(ctl,[r for _,r in entries])
    shown = [r for _,r in entries if allowed(r)]
    if len(shown) != len(entries):
        if route != "POST /intake/inspect":
            raise RequestError(409, "当前授权无法核对整单，请重新核实。")
        page = _page(shown,body,visible)
        if not shown:
            page["changes"] = [None]
        return dict(page, proof="", opinions={}, ready=False)
    ready = pending and len(changes) == len(entries) and _current(ctl,decision,entries,visible)
    batches = _sources(ctl,[decision["batch_id"]],[ch["lab"] for ch in changes])
    proof = token([tid, actor.id, ident, decision["proof"], decision["status"], ctl.release["version"], batches, ready])
    opinions = dict(OPINIONS, APPLIED=[APPLY]) if ready else OPINIONS
    if route == "POST /intake/inspect":
        page = _page([r for _,r in entries], body, visible)
        ctl.audit("LAB_CORRECTION_INSPECT",str(ident),dict(start=(page["page"]-1)*page["size"],
                  count=len(page["rows"]),receipt=fingerprint(proof)))
        return dict(page, proof=proof, opinions=opinions if can_review else {}, ready=ready)
    if not pending or body.get("proof") != proof:
        raise RequestError(409, "更正单已处理或依据已变化，请重新核对。")
    status, comment = body.get("decision"), body.get("comment")
    if status == "APPLIED" and not ready:
        raise RequestError(409, "整单无法核验，不能应用更正。请核对来源、授权和更正历史。")
    if not isinstance(status, str) or comment not in opinions.get(status, ()):
        raise RequestError(400, "请选择更正处理方式和对应的复核意见。")
    if status == "APPLIED":
        if not _inspected(ctl,ident,proof,len(entries)):
            raise RequestError(409, "请逐页核对本单全部结果后再批准更正。")
        if body.get("confirmed") is not True:
            raise RequestError(400, "请确认已核对整单结果及对治理和下载授权的影响。")
        c.executemany("INSERT INTO intake_lab_revisions VALUES (?,?,?,?,?)",
                      ((tid,r["change"]["lab"],r["change"]["revision"],ident,key) for key,r in entries))
        c.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)", (tid,decision["author"]))
    c.execute("""UPDATE intake_decisions SET status=?,reviewer=?,reviewed=?,comment=?
        WHERE tenant_id=? AND id=?""", (status,actor.id,now_str(),comment,tid,ident))
    ctl.audit("LAB_CORRECTION_"+status,str(ident),dict(batchId=decision["batch_id"], count=len(entries),
              comment=comment,proof=decision["proof"],author=decision["author"]))
    if status == "APPLIED":
        ctl.changed("LAB_CORRECTION_APPLIED")
        from app.stage_views import capture
        capture(ctl, "intake", decision["batch_id"])
    return {"id":ident,"status":status}
