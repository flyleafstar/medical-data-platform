"""Read a hospital-owned change feed, never accept SQL, connection paths or credentials from the client."""
import csv
import datetime as dt
from contextlib import closing
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from app.crypto_utils import sm3_hex, now_str
from app.governance import RequestError, required_text
from app.identity import episode_id

COLUMNS = "change_no domain operation record_key visit_key patient_key event_date department item_code item_name result_value unit".split()
EXTENDED = COLUMNS + "updated_at specimen method ref_low ref_high order_key specimen_key report_key".split()
TYPED = EXTENDED + ["result_kind", "result_text"]
CONTRACTS = {1: COLUMNS, 2: EXTENDED, 3: TYPED}
LIMIT = 5000
FILE = "CSV"


def sources(tid):
    root = os.getenv("PILOT_FEED_DIR")
    if not root or not re.fullmatch(r"[\w-]+", tid):
        return {}
    folder = Path(root) / tid
    return {p.stem: p for p in folder.glob("*.json") if p.stem != FILE and re.fullmatch(r"[\w-]{1,48}", p.stem)
            and p.is_file() and not p.is_symlink() and not folder.is_symlink()}


def connect(spec):
    engine = spec["engine"]
    if engine == "sqlite":
        path = Path(spec["database"])
        if not path.is_absolute() or not path.is_file():
            raise ValueError
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        return db, "?"
    # Drivers and read-only logins are installed only on the hospital host.
    if engine == "dm8":
        import dmPython
        return dmPython.connect(**spec["connect"]), "?"
    if engine == "doris":
        import pymysql
        return pymysql.connect(connect_timeout=5, read_timeout=12, **spec["connect"]), "%s"
    raise ValueError


def pull(path, watermark):
    try:
        spec = json.loads(path.read_text())
        db, marker = connect(spec)
        with closing(db):
            cursor = db.cursor()
            columns = CONTRACTS[spec.get("contract", 1)]
            # Bound buffered drivers at the source. Include the checkpoint and a lookahead row.
            sql = (f"SELECT {','.join(columns)} FROM hospital_changes WHERE change_no >= {marker} "
                   f"ORDER BY change_no LIMIT {LIMIT + 2}")
            cursor.execute(sql, (watermark,))
            raw = cursor.fetchmany(LIMIT + 2)
            return [dict(zip(columns, row, strict=True)) for row in raw]
    except ImportError:
        raise RequestError(503, "未安装该院内数据库驱动") from None
    except Exception:
        raise RequestError(503, "院内只读视图不可用，请核对连接、字段或权限，进度未推进") from None


def parse_csv(body):
    text = required_text(body, "csv", 1, 4_000_000)
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    try:
        if reader.fieldnames not in CONTRACTS.values():
            raise ValueError("请用下载的 UTF-8 增量模板，保留列名及顺序")
        rows = []
        for row in reader:
            if len(rows) >= LIMIT or None in row or None in row.values():
                raise ValueError("每批最多 5,000 行，列数须与模板一致")
            rows.append(row)
    except csv.Error:
        raise ValueError("CSV 内容无法解析") from None
    if not rows:
        raise ValueError("文件没有变更记录")
    return rows


def normalize(row, tid, code):
    data = {k: str(v).strip() if v is not None else "" for k, v in row.items()}
    if any(len(v) > 160 or not v.isprintable() for v in data.values()):
        raise ValueError("单元格过长或含控制字符")
    no = data.pop("change_no")
    if not re.fullmatch(r"[1-9][0-9]{0,17}", no):
        raise ValueError("变更序号应为正整数")
    domain, op = data["domain"], data["operation"]
    if domain not in ("HIS", "LIS") or op not in ("UPSERT", "DELETE"):
        raise ValueError("类型须为 HIS 或 LIS，操作须为 UPSERT 或 DELETE")
    if not data["record_key"] or (domain == "HIS" and op != "DELETE" and data["record_key"] != data["visit_key"]):
        raise ValueError("缺来源主键或就诊主键与就诊号不一致")
    for key, kind in (("record_key", domain), ("visit_key", "HIS"), ("patient_key", "PERSON")):
        if data[key]:
            data[key] = "INC_" + sm3_hex(json.dumps([tid, code, kind, data[key]]))[:32]
    if "updated_at" in data:
        try:
            when = dt.datetime.fromisoformat(data["updated_at"])
            if not when.tzinfo:
                raise ValueError
            data["updated_at"] = when.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")
        except ValueError:
            raise ValueError("来源更新时间必须包括时区，例如 2026-04-01T13:30:00+08:00") from None
        for field in ("order_key", "specimen_key", "report_key"):
            if data[field]:
                data[field] = sm3_hex(json.dumps([tid, code, field, data[field]]))[:32]
    if op == "DELETE":
        return int(no), {k: data[k] for k in ("record_key", "domain", "operation", "updated_at") if k in data}
    if not data["patient_key"] or not data["visit_key"]:
        raise ValueError("缺就诊号或患者键")
    try:
        data["event_date"] = dt.date.fromisoformat(data["event_date"]).isoformat()
    except ValueError:
        raise ValueError("日期无效") from None
    if domain == "HIS":
        if not data["department"] or any(data.get(k) for k in TYPED[10:] if k != "updated_at"):
            raise ValueError("就诊缺科室或混入检验字段")
    else:
        kind = data.get("result_kind", "NUMBER")
        text = data.get("result_text", "")
        numeric = kind in ("NUMBER", "NO_UNIT")
        if not data["item_name"] or not data["item_code"]:
            raise ValueError("检验缺少项目或编码")
        if (kind == "NUMBER" and not data["unit"]) or (kind == "NO_UNIT" and data["unit"]):
            raise ValueError("请核对检验单位。明确无单位的数值须用完整检验模板并声明 NO_UNIT")
        if numeric != bool(data["result_value"]):
            raise ValueError("数值结果须填写 result_value，其他类型留空")
        if not numeric:
            if kind not in ("TEXT", "EMPTY", "WITHHELD"):
                raise ValueError("未知检验结果类型，请核对 result_kind")
            if (kind == "TEXT") != bool(text) or text == "___":
                raise ValueError("TEXT 须提供检验文本，EMPTY 和 WITHHELD 两种类型的结果应留空")
        try:
            value = float(data["result_value"]) if numeric else None
            if numeric and text not in ("", "___") and float(text) != value:
                raise ValueError("数值不符")
            low = float(data["ref_low"]) if data.get("ref_low") else None
            high = float(data["ref_high"]) if data.get("ref_high") else None
            if not all(math.isfinite(x) for x in (value, low, high) if x is not None):
                raise ValueError
        except ValueError:
            raise ValueError("请核对检验数值和参考界限，数值须有限且与原文一致") from None
        if low is not None and high is not None and low > high:
            raise ValueError("参考下限不能超过上限")
    return int(no), data


def apply_row(conn, tid, batch, data, prev, now):
    key, domain = data["record_key"], data["domain"]
    exists = prev and prev["operation"] != "DELETE"
    if data == prev:
        return "skipped"
    if prev and prev.get("updated_at") and data.get("updated_at", "") < prev["updated_at"]:
        raise ValueError("来源更新时间早于上一条记录，请核对更正顺序")
    if data["operation"] == "DELETE":
        if not exists:
            raise ValueError("撤回的来源记录不存在")
        if domain == "HIS":
            if any(conn.execute(f"SELECT 1 FROM {table} WHERE tenant_id=? AND syxh=? LIMIT 1",
                                (tid, key)).fetchone() for table in ("raw_labs", "raw_emr_docs", "raw_pacs_series")):
                raise ValueError("就诊仍有关联记录，请先撤回对应明细")
            conn.execute("DELETE FROM raw_visits WHERE tenant_id=? AND id=? AND channel='INCREMENTAL'", (tid, key))
        else:
            conn.execute("DELETE FROM raw_labs WHERE tenant_id=? AND lab_id=? AND source_record_id=?", (tid, key, key))
        return "deleted"
    patient, visit = data["patient_key"], data["visit_key"]
    if prev and not exists:
        raise ValueError("已撤回的来源主键不能重用，请使用新主键接入")
    if exists and (patient != prev["patient_key"] or visit != prev["visit_key"]):
        raise ValueError("来源主键关联的患者或就诊发生变化，请先核实身份")
    values = (key, tid, batch, visit, patient, data["event_date"], data["item_code"], data["item_name"], now)
    if domain == "HIS":
        if not exists and conn.execute("SELECT 1 FROM raw_visits WHERE tenant_id=? AND syxh=?", (tid, visit)).fetchone():
            raise ValueError("就诊键重复")
        conn.execute("""INSERT INTO raw_visits(id,tenant_id,batch_id,syxh,id_card,admit_date,local_diag_code,
            local_diag_name,created_at,dept_name,discharge_date,channel,source_table,visit_type,pat_name,sex_name,birth_date,age)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'INCREMENTAL','院内增量就诊','未提供','','未提供','',-1)
            ON CONFLICT(id) DO UPDATE SET batch_id=excluded.batch_id,admit_date=excluded.admit_date,
            discharge_date=excluded.discharge_date,local_diag_code=excluded.local_diag_code,
            local_diag_name=excluded.local_diag_name,dept_name=excluded.dept_name
            WHERE raw_visits.tenant_id=excluded.tenant_id AND raw_visits.channel='INCREMENTAL'""",
            (*values, data["department"], data["event_date"]))
    else:
        if not conn.execute("""SELECT 1 FROM raw_visits WHERE tenant_id=? AND id=? AND id_card=?
                              AND channel='INCREMENTAL'""", (tid, visit, patient)).fetchone():
            raise ValueError("没有同一患者的对应就诊，请先同步 HIS 记录")
        value = data["result_value"]
        text = "___" if data.get("result_kind") == "WITHHELD" else data.get("result_text") or value
        conn.execute("""INSERT INTO raw_labs(lab_id,tenant_id,batch_id,syxh,pat_id_card,exam_date,local_code,
            local_name,created_at,val,val_text,unit,source_record_id,range_low,range_high)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(lab_id) DO UPDATE SET batch_id=excluded.batch_id,
            exam_date=excluded.exam_date,local_code=excluded.local_code,local_name=excluded.local_name,
            val=excluded.val,val_text=excluded.val_text,unit=excluded.unit,
            range_low=excluded.range_low,range_high=excluded.range_high
            WHERE raw_labs.tenant_id=excluded.tenant_id AND raw_labs.source_record_id=excluded.source_record_id""",
            (*values, float(value) if value else None, text, data["unit"], key,
             data.get("ref_low") or None, data.get("ref_high") or None))
    return "updated" if exists else "added"


def lab_context(conn, tid):
    """Only return the latest source attributes, without order, specimen or report identifiers."""
    rows = conn.execute("""SELECT record_key,json_extract(payload,'$.specimen'),json_extract(payload,'$.method')
      FROM feed_events e WHERE tenant_id=? AND json_extract(payload,'$.domain')='LIS'
      AND json_extract(payload,'$.operation')='UPSERT' AND json_extract(payload,'$.updated_at') IS NOT NULL
      AND NOT EXISTS(SELECT 1 FROM feed_events n WHERE n.tenant_id=e.tenant_id AND n.feed=e.feed
                     AND n.record_key=e.record_key AND n.seq>e.seq)""", (tid,))
    return {key: dict(specimen=spec, method=method) for key, spec, method in rows if spec or method}


def latest(conn, tid, code):
    return conn.execute("SELECT coalesce(max(seq),0) FROM feed_events WHERE tenant_id=? AND feed=?", (tid, code)).fetchone()[0]


def run(ctl, code, rows, watermark, dry, token):
    tid, conn, now = ctl.tid, ctl.conn, now_str()
    batch = "DELTA_" + uuid4().hex
    counts = dict(added=0, updated=0, deleted=0, skipped=0)
    review = {"NO_UNIT": 0, "EMPTY": 0, "WITHHELD": 0}
    cursor, domains, hashes = watermark, set(), []
    previous_no = 0
    conn.execute("SAVEPOINT feed")
    try:
        for line, row in enumerate(rows, 1):
            no, data = normalize(row, tid, code)
            key = data["record_key"]
            packed = json.dumps(data, ensure_ascii=False, sort_keys=True)
            hashes.append(sm3_hex(f"{no}:{packed}"))
            if no <= previous_no:
                raise ValueError("变更序号必须严格递增且不能重复")
            previous_no = no
            if no <= watermark:
                replay = conn.execute("SELECT payload FROM feed_events WHERE tenant_id=? AND feed=? AND seq=?",
                                      (tid, code, no)).fetchone()
                if not replay or replay[0] != packed:
                    raise ValueError("历史序号被改写。更正或迟到记录必须追加新序号")
                if code == FILE:
                    counts["skipped"] += 1
                continue
            if no != cursor + 1:
                raise ValueError(f"缺少变更序号 {cursor + 1}，请补齐后重试")
            last = conn.execute("""SELECT payload FROM feed_events WHERE tenant_id=? AND feed=? AND record_key=?
                                ORDER BY seq DESC LIMIT 1""", (tid, code, key)).fetchone()
            prev = json.loads(last[0]) if last else None
            result = apply_row(conn, tid, batch, data, prev, now)
            counts[result] += 1
            if result in ("added", "updated") and data.get("result_kind") in review:
                review[data["result_kind"]] += 1
            visit = (prev if data["operation"] == "DELETE" else data).get("visit_key")
            conn.execute("""INSERT INTO feed_events(tenant_id,feed,seq,record_key,episode_id,withdrawn,payload,run_id)
                            VALUES(?,?,?,?,?,?,?,?)""",
                         (tid, code, no, key, episode_id(tid, visit) if visit else "", result == "deleted", packed, batch))
            domains.add(data["domain"])
            cursor = no
    except ValueError as exc:
        conn.execute("ROLLBACK TO feed")
        conn.execute("RELEASE feed")
        return {"status": "BLOCKED", "start": watermark, "end": watermark, "line": line,
                "error": f"第 {line} 条 · {exc}。整批未写入，修正后可从原进度重试"}
    digest = sm3_hex(json.dumps([tid, ctl.actor.id, ctl.release["version"], code, watermark, hashes]))
    result = {**counts, "start": watermark, "end": cursor, "total": sum(counts.values())}
    if any(review.values()):
        result["review"] = review
    if dry:
        conn.execute("ROLLBACK TO feed")
        conn.execute("RELEASE feed")
        return {**result, "status": "PREVIEW", "token": digest}
    if token != digest:
        raise RequestError(409, "数据源、进度或科研库已变化，请重新预检")
    conn.execute("RELEASE feed")
    affected = counts["added"] + counts["updated"] + counts["deleted"]
    if affected:
        conn.execute("""INSERT INTO import_batches(batch_id,tenant_id,package_name,source_type,source_dept,modalities_json,
             parsed_record_cnt,parse_status,created_by,created_at) VALUES (?,?,?,'INCREMENTAL','院内增量',?,?,'STAGED',?,?)""",
             (batch, tid, f"{code} · {watermark + 1} 至 {cursor}", json.dumps(sorted(domains)), affected, ctl.actor.name, now))
        from app.standards import retire_missing
        retire_missing(ctl)
        ctl.changed("/feeds/run")
    return {**result, "status": "APPLIED" if affected else "UNCHANGED", "runId": batch, "batchId": batch if affected else None}


def handle(ctl, route, body):
    tid, conn = ctl.tid, ctl.conn
    available = sources(tid)
    if route == "GET /feeds":
        history = [json.loads(row[0]) for row in conn.execute(
            "SELECT summary FROM feed_runs WHERE tenant_id=? ORDER BY rowid DESC LIMIT 30", (tid,))]
        return {"sources": [{"name": name, "watermark": latest(conn, tid, name)} for name in [FILE, *sorted(available)]],
                "history": history, "columns": COLUMNS, "extended": EXTENDED, "typed": TYPED}
    if not ctl.actor.editor or ctl.sample or route not in ("POST /feeds/preview", "POST /feeds/run"):
        raise RequestError(403, "请用编辑账号在独立科研库进行增量同步")
    code = required_text(body, "source", 1, 48)
    watermark = latest(conn, tid, code)
    if code == FILE:
        try:
            rows, more = parse_csv(body), False
        except ValueError as exc:
            raise RequestError(400, str(exc)) from None
    elif code in available:
        if "csv" in body:
            raise RequestError(400, "不能向院内只读视图提交文件")
        rows = pull(available[code], watermark)
        if watermark and (not rows or str(rows[0]["change_no"]) != str(watermark)):
            raise RequestError(409, "上次断点记录不存在，请核实院内变更日志")
        size = LIMIT + bool(watermark)
        rows, more = rows[:size], len(rows) > size
    else:
        raise RequestError(404, "当前库未配置该来源")
    result = run(ctl, code, rows, watermark, route.endswith("/preview"), body.get("token"))
    result.update(source=code, more=more, operator=ctl.actor.name, time=now_str())
    if result["status"] != "PREVIEW":
        key = result.get("runId") or uuid4().hex
        conn.execute("INSERT INTO feed_runs VALUES(?,?,?)", (tid, key, json.dumps(result, ensure_ascii=False)))
        ctl.audit("FEED_" + result["status"], key, result)
    return result
