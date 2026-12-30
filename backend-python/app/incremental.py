"""Read a hospital-owned change feed, never accept SQL, connection paths or credentials from the client."""
import csv
import datetime as dt
from contextlib import closing
from decimal import Decimal, InvalidOperation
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
from app.intake_gate import NUMBER, is_missing
from app.lab_reference import missing_unit

COLUMNS = "change_no domain operation record_key visit_key patient_key event_date department item_code item_name result_value unit".split()
EXTENDED = COLUMNS + "updated_at specimen method ref_low ref_high order_key specimen_key report_key".split()
TYPED = EXTENDED + ["result_kind", "result_text"]
TIMED = TYPED + ["visit_type", "admitted_at", "discharged_at", "sampled_at"]
EVENT_FIELDS = ["event_kind", "event_code", "event_time", "event_value"]
COURSE = TIMED + EVENT_FIELDS
CONTRACTS = {1: COLUMNS, 2: EXTENDED, 3: TYPED, 4: TIMED, 5: COURSE}
DOMAINS = ("HIS", "LIS", "EVENT")
VISIT_TYPES = {"住院": "INPATIENT", "门诊": "OUTPATIENT", "急诊": "EMERGENCY"}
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


def pull(path, watermark, *, exact=False):
    try:
        spec = json.loads(path.read_text())
        db, marker = connect(spec)
        with closing(db):
            cursor = db.cursor()
            columns = CONTRACTS[spec.get("contract", 1)]
            # Bound buffered drivers at the source. Include the checkpoint and a lookahead row.
            op, limit = ("=", 2) if exact else (">=", LIMIT + 2)
            sql = (f"SELECT {','.join(columns)} FROM hospital_changes WHERE change_no {op} {marker} "
                   f"ORDER BY change_no LIMIT {limit}")
            cursor.execute(sql, (watermark,))
            raw = cursor.fetchmany(limit)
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


def _key(tid, code, kind, value):
    return "INC_" + sm3_hex(json.dumps([tid, code, kind, value]))[:32]


def _legacy_unit_marker(data):
    # 老模板没有结果类型列。仅沿用质控已识别的单位占位符，留原值待核。
    return (data["domain"] == "LIS" and "result_kind" not in data
            and bool(data["unit"]) and missing_unit(data["unit"]))


def _number(text):
    if not text.isascii() or not NUMBER.fullmatch(text):
        raise ValueError
    value = Decimal(text)
    projected = float(value)
    if not math.isfinite(projected) or (value and not projected):
        raise ValueError
    return value


def sequence(value):
    text = str(value).strip()
    if not re.fullmatch(r"[1-9][0-9]{0,17}", text):
        raise ValueError("变更序号应为 1 至 18 位正整数")
    return int(text)


def _normalize_times(data, day):
    from app.lab_timing import instant

    def clock(field):
        value = instant(data[field])
        if value is None:
            raise ValueError(f"{field} 须提供精确到秒的院区当地时间，请在来源统一时区后按 YYYY-MM-DD HH:MM:SS 填写")
        data[field] = str(value)
        return value

    if data["domain"] == "EVENT":
        event = clock("event_time")
    elif data["domain"] == "HIS":
        if data["sampled_at"]:
            raise ValueError("就诊记录须留空 sampled_at")
        kind = VISIT_TYPES.get(data["visit_type"], data["visit_type"])
        if kind not in VISIT_TYPES.values():
            raise ValueError("visit_type 须为住院 INPATIENT、门诊 OUTPATIENT 或急诊 EMERGENCY")
        data["visit_type"] = kind
        event = clock("admitted_at")
        if data["discharged_at"] and clock("discharged_at") < event:
            raise ValueError("出院时刻 discharged_at 不能早于入院时刻 admitted_at")
    else:
        if data["visit_type"] or data["admitted_at"] or data["discharged_at"]:
            raise ValueError("检验记录须留空 visit_type、admitted_at 和 discharged_at")
        event = clock("sampled_at")
    if event.date().isoformat() != day:
        raise ValueError("业务日期 event_date 应与就诊、采样或事件时刻的日期一致")


def normalize(row, tid, code, watermark=0):
    data = {k: str(v).strip() if v is not None else "" for k, v in row.items()}
    if any(len(v) > 160 or not v.isprintable() for v in data.values()):
        raise ValueError("单元格过长或含控制字符")
    no = sequence(data.pop("change_no"))
    domain, op = data["domain"], data["operation"]
    if domain not in DOMAINS or op not in ("UPSERT", "DELETE"):
        raise ValueError("类型须为 HIS、LIS 或 EVENT，操作须为 UPSERT 或 DELETE")
    if domain == "EVENT":
        if "event_kind" not in data:
            raise ValueError("EVENT 须使用第五版增量模板")
        if any(data[k] for k in TIMED[7:] if k != "updated_at"):
            raise ValueError("EVENT 不可混入就诊或检验字段")
        if op == "UPSERT":
            if any(is_missing(data[k]) for k in EVENT_FIELDS):
                raise ValueError("须填写事件类型、编码、时刻和取值")
            if data["event_kind"] not in ("service", "treatment", "diagnosis", "followup"):
                raise ValueError("事件类型不受支持")
    elif any(data.get(k) for k in EVENT_FIELDS):
        raise ValueError("HIS、LIS 不可混入事件字段")
    if no > watermark:
        for field, label in (("record_key", "来源主键"), ("visit_key", "就诊键"), ("patient_key", "患者键")):
            if (field == "record_key" or op != "DELETE" or data[field]) and is_missing(data[field]):
                raise ValueError(f"{label}为空或为占位符，请核对 {field}")
        if domain == "HIS" and op != "DELETE" and data["record_key"] != data["visit_key"]:
            raise ValueError("就诊主键与就诊号不一致，请核对 record_key 和 visit_key")
    for key, kind in (("record_key", domain), ("visit_key", "HIS"), ("patient_key", "PERSON")):
        if data[key] and (op != "DELETE" or key == "record_key"):
            data[key] = _key(tid, code, kind, data[key])
    if "updated_at" in data:
        try:
            when = dt.datetime.fromisoformat(data["updated_at"])
            if not when.tzinfo:
                raise ValueError
            data["updated_at"] = when.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")
        except (ValueError, OverflowError):
            raise ValueError("来源更新时间必须包括时区，例如 2026-04-01T13:30:00+08:00") from None
        for field in ("order_key", "specimen_key", "report_key"):
            if data[field]:
                if no > watermark and op != "DELETE" and is_missing(data[field]):
                    raise ValueError(f"关联键 {field} 是占位符，缺少原始编号时请留空")
                data[field] = sm3_hex(json.dumps([tid, code, field, data[field]]))[:32]
    if op == "DELETE":
        return no, {k: data[k] for k in ("record_key", "domain", "operation", "updated_at") if k in data}
    try:
        day = dt.date.fromisoformat(data["event_date"]).isoformat()
    except ValueError:
        raise ValueError("业务日期缺失或无效，请按 YYYY-MM-DD 填写 event_date") from None
    if "visit_type" in data:
        _normalize_times(data, day)
    if no <= watermark:
        # 旧断点沿用原日期格式化方式，调用方仍逐条比对已存内容。
        return no, dict(data, event_date=day)
    if day != data["event_date"]:
        raise ValueError("业务日期格式无效，请按 YYYY-MM-DD 填写 event_date")
    if domain == "EVENT":
        return no, data
    if domain == "HIS":
        if is_missing(data["department"]):
            raise ValueError("就诊科室为空或为占位符，请核对 department")
        if any(data.get(k) for k in TYPED[10:] if k != "updated_at"):
            raise ValueError("就诊混入检验字段，请将检验明细另填为 LIS")
    else:
        kind = data.get("result_kind", "NUMBER")
        text = data.get("result_text", "")
        numeric = kind in ("NUMBER", "NO_UNIT")
        for field in ("item_code", "item_name"):
            if is_missing(data[field], "item"):
                raise ValueError(f"检验项目编码或名称缺失，请核对 {field}")
        if not numeric and kind not in ("TEXT", "EMPTY", "WITHHELD"):
            raise ValueError("请在 result_kind 声明 NUMBER、NO_UNIT、TEXT、EMPTY 或 WITHHELD")
        unit = data["unit"]
        if kind == "NUMBER" and unit != "nA" and not _legacy_unit_marker(data) and (
                is_missing(unit, "unit") or unit.upper() in ("NO_UNIT", "无单位")):
            raise ValueError("数值型检验缺少有效单位。原表无单位请用完整检验模板声明 NO_UNIT，并留空 unit")
        if kind == "NO_UNIT" and unit:
            raise ValueError("NO_UNIT 的单位须留空，原表有单位请用 NUMBER")
        if numeric != bool(data["result_value"]):
            raise ValueError("数值结果须填 result_value，其他类型留空。请核对原表结果和类型")
        if kind == "TEXT" and is_missing(text, "text"):
            raise ValueError("TEXT 须填写有效的 result_text，请核对原表，不得用占位符代替结果")
        if kind in ("EMPTY", "WITHHELD") and text:
            raise ValueError("EMPTY 和 WITHHELD 只保留缺失状态，两列结果均须留空")
        try:
            value = _number(data["result_value"]) if numeric else None
            if numeric and text not in ("", "___") and _number(text) != value:
                raise ValueError
            low = _number(data["ref_low"]) if data.get("ref_low") else None
            high = _number(data["ref_high"]) if data.get("ref_high") else None
        except (ValueError, InvalidOperation):
            raise ValueError("请核对检验数值和参考界限，数值须有限且与原文一致") from None
        if low is not None and high is not None and low > high:
            raise ValueError("参考下限不能超过上限")
    return no, data


def apply_row(conn, tid, batch, data, prev, now):
    key, domain = data["record_key"], data["domain"]
    exists = prev and prev["operation"] != "DELETE"
    if domain == "HIS":
        current = conn.execute("""SELECT syxh,id_card FROM raw_visits WHERE tenant_id=? AND id=?
                               AND channel='INCREMENTAL'""", (tid, key)).fetchone()
    elif domain == "EVENT":
        current = conn.execute("SELECT syxh,pat_id_card FROM raw_care_events WHERE tenant_id=? AND id=?",
                               (tid, key)).fetchone()
    else:
        current = conn.execute("""SELECT syxh,pat_id_card FROM raw_labs WHERE tenant_id=? AND lab_id=?
                               AND source_record_id=lab_id""", (tid, key)).fetchone()
    if exists and (not current or tuple(current) != (prev["visit_key"], prev["patient_key"])):
        raise ValueError("已接入行缺失或归属变化，请先核对来源清单和原始批次")
    if not exists and current:
        raise ValueError("当前主键已有记录，禁止覆盖")
    if data == prev:
        return "skipped"
    if prev and prev.get("updated_at") and data.get("updated_at", "") < prev["updated_at"]:
        raise ValueError("来源更新时间早于上一条记录，请核对更正顺序")
    if data["operation"] == "DELETE":
        if not exists:
            raise ValueError("撤回的来源记录不存在")
        if domain == "HIS":
            if any(conn.execute(f"SELECT 1 FROM {table} WHERE tenant_id=? AND syxh=? LIMIT 1",
                                (tid, key)).fetchone() for table in ("raw_labs", "raw_emr_docs", "raw_pacs_series", "raw_care_events")):
                raise ValueError("就诊仍有关联记录，请先撤回对应明细")
            conn.execute("DELETE FROM raw_visits WHERE tenant_id=? AND id=? AND channel='INCREMENTAL'", (tid, key))
        elif domain == "EVENT":
            conn.execute("DELETE FROM raw_care_events WHERE tenant_id=? AND id=?", (tid, key))
        else:
            conn.execute("DELETE FROM raw_labs WHERE tenant_id=? AND lab_id=? AND source_record_id=?", (tid, key, key))
        return "deleted"
    patient, visit = data["patient_key"], data["visit_key"]
    if prev and not exists:
        raise ValueError("已撤回的来源主键不能重用，请使用新主键接入")
    if exists and "visit_type" in prev and "visit_type" not in data:
        raise ValueError("该记录已有原始时刻，更正须使用第四版增量模板")
    if exists and (patient != prev["patient_key"] or visit != prev["visit_key"]):
        raise ValueError("来源主键关联的患者或就诊发生变化，请先核实身份")
    values = (key, tid, batch, visit, patient, data["event_date"], data["item_code"], data["item_name"], now)
    if domain == "HIS":
        if not exists and conn.execute("SELECT 1 FROM raw_visits WHERE tenant_id=? AND syxh=?", (tid, visit)).fetchone():
            raise ValueError("就诊键重复")
        saved = conn.execute("""INSERT INTO raw_visits(id,tenant_id,batch_id,syxh,id_card,admit_date,local_diag_code,
            local_diag_name,created_at,dept_name,discharge_date,channel,source_table,visit_type,pat_name,sex_name,birth_date,age)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'INCREMENTAL','院内增量就诊',?,'','未提供','',-1)
            ON CONFLICT(id) DO UPDATE SET batch_id=excluded.batch_id,admit_date=excluded.admit_date,
            discharge_date=excluded.discharge_date,visit_type=excluded.visit_type,local_diag_code=excluded.local_diag_code,
            local_diag_name=excluded.local_diag_name,dept_name=excluded.dept_name
            WHERE raw_visits.tenant_id=excluded.tenant_id AND raw_visits.channel='INCREMENTAL'""",
            (*values, data["department"], data.get("discharged_at", data["event_date"])[:10],
             data.get("visit_type", "未提供")))
    else:
        if not conn.execute("""SELECT 1 FROM raw_visits WHERE tenant_id=? AND id=? AND id_card=?
                              AND channel='INCREMENTAL'""", (tid, visit, patient)).fetchone():
            raise ValueError("没有同一患者的对应就诊，请先同步 HIS 记录")
        if domain == "EVENT":
            conn.execute("""INSERT INTO raw_care_events(id,tenant_id,batch_id,syxh,pat_id_card,kind,code,event_time,value)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(tenant_id,id) DO UPDATE SET batch_id=excluded.batch_id,
                kind=excluded.kind,code=excluded.code,event_time=excluded.event_time,value=excluded.value""",
                         (key, tid, batch, visit, patient, *(data[k] for k in EVENT_FIELDS)))
            return "updated" if exists else "added"
        value = data["result_value"]
        text = "___" if data.get("result_kind") == "WITHHELD" else data.get("result_text") or value
        saved = conn.execute("""INSERT INTO raw_labs(lab_id,tenant_id,batch_id,syxh,pat_id_card,exam_date,local_code,
            local_name,created_at,val,val_text,unit,source_record_id,range_low,range_high)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(lab_id) DO UPDATE SET batch_id=excluded.batch_id,
            exam_date=excluded.exam_date,local_code=excluded.local_code,local_name=excluded.local_name,
            val=excluded.val,val_text=excluded.val_text,unit=excluded.unit,
            range_low=excluded.range_low,range_high=excluded.range_high
            WHERE raw_labs.tenant_id=excluded.tenant_id AND raw_labs.source_record_id=excluded.source_record_id""",
            (*values, float(value) if value else None, text, data["unit"], key,
             data.get("ref_low") or None, data.get("ref_high") or None))
    if saved.rowcount != 1:
        raise ValueError("当前主键冲突，禁止覆盖")
    return "updated" if exists else "added"


def lab_context(conn, tid):
    """Only return the latest source attributes, without order, specimen or report identifiers."""
    from app.lab_conditions import file_context, source_conditions
    rows = conn.execute("""SELECT record_key,json_extract(payload,'$.specimen'),json_extract(payload,'$.method'),feed
      FROM feed_events e WHERE tenant_id=? AND json_extract(payload,'$.domain')='LIS'
      AND json_extract(payload,'$.operation')='UPSERT'
      AND NOT EXISTS(SELECT 1 FROM feed_events n WHERE n.tenant_id=e.tenant_id AND n.feed=e.feed
                     AND n.record_key=e.record_key AND n.seq>e.seq)""", (tid,))
    result = {key: dict(labSource="增量·"+sm3_hex(tid+feed)[:12],
                        **source_conditions(tid, spec, method))
              for key, spec, method, feed in rows}
    for key, context in conn.execute("SELECT lab_id,context FROM intake_lab_rows WHERE tenant_id=? AND context<>'{}'", (tid,)):
        result[key] = file_context(tid, json.loads(context))
    return result


def latest(conn, tid, code):
    return conn.execute("SELECT coalesce(max(seq),0) FROM feed_events WHERE tenant_id=? AND feed=?", (tid, code)).fetchone()[0]


def _checkpoint_row(row, saved):
    # 视图升级后仍须核对旧断点，只有新增列全空时才按原契约重放。
    if "event_kind" in saved or (saved["operation"] == "DELETE" and "updated_at" in saved):
        return row
    columns = (TIMED if "visit_type" in saved else TYPED if "result_kind" in saved
               else EXTENDED if "updated_at" in saved else COLUMNS)
    if any(row.get(k) is not None and str(row[k]).strip() for k in COURSE[len(columns):]):
        raise ValueError("历史序号新增列须留空，补充时刻或更正请追加新序号")
    return {k: row[k] for k in columns}


def run(ctl, code, rows, watermark, dry, token, mode, context, repair):
    tid, conn, now = ctl.tid, ctl.conn, now_str()
    batch = "DELTA_" + uuid4().hex
    counts = dict(added=0, updated=0, deleted=0, skipped=0)
    review = {"NO_UNIT": 0, "EMPTY": 0, "WITHHELD": 0}
    cursor, domains, hashes = watermark, set(), []
    affected_visits = {}
    previous_no, restored = 0, False
    conn.execute("SAVEPOINT feed")
    try:
        for line, row in enumerate(rows, 1):
            no = sequence(row["change_no"])
            if no <= previous_no:
                raise ValueError("变更序号必须严格递增且不能重复")
            previous_no = no
            if no <= watermark:
                replay = conn.execute("SELECT payload FROM feed_events WHERE tenant_id=? AND feed=? AND seq=?",
                                      (tid, code, no)).fetchone()
                if replay and "visit_type" in row:
                    row = _checkpoint_row(row, json.loads(replay[0]))
            _, data = normalize(row, tid, code, watermark)
            key = data["record_key"]
            packed = json.dumps(data, ensure_ascii=False, sort_keys=True)
            hashes.append(sm3_hex(f"{no}:{packed}"))
            if no <= watermark:
                if not replay or replay[0] != packed:
                    raise ValueError("历史序号被改写。更正或迟到记录必须追加新序号")
                if repair and no == repair.seq:
                    # 按当前门槛再校验一次，不沿用旧断点的宽松回放规则。
                    _, current = normalize(row, tid, code)
                    if current != repair.data or (ctl.space and current.get("result_kind") == "EMPTY"):
                        raise ValueError("原始记录与当前接入要求不一致")
                    apply_row(conn, tid, repair.batch, current, None, now)
                    affected_visits[current["visit_key"]] = line
                    counts["added"], restored = 1, True
                elif code == FILE and not repair:
                    counts["skipped"] += 1
                continue
            if repair:
                raise ValueError("补采文件只能包含已提交的原序号，新序号请另行预检")
            if no != cursor + 1:
                raise ValueError(f"缺少变更序号 {cursor + 1}，请补齐后重试")
            if ctl.space and data.get("result_kind") == "EMPTY":
                raise ValueError("项目检验缺少结果（EMPTY），请核对原表，不可用 0 或阴性代填")
            last = conn.execute("""SELECT payload FROM feed_events WHERE tenant_id=? AND feed=? AND record_key=?
                                ORDER BY seq DESC LIMIT 1""", (tid, code, key)).fetchone()
            prev = json.loads(last[0]) if last else None
            if prev and "event_kind" in prev and "event_kind" not in row:
                raise ValueError("第五版记录更正或撤回不可回退到旧版模板")
            if data["operation"] == "DELETE" and prev and prev["operation"] != "DELETE":
                for field, kind in (("visit_key", "HIS"), ("patient_key", "PERSON")):
                    value = str(row[field]).strip() if row[field] is not None else ""
                    if value and _key(tid, code, kind, value) != prev[field]:
                        raise ValueError(f"撤回记录与原患者或就诊归属不一致，请核对 {field}")
                if data["domain"] == "EVENT":
                    for field in ("event_date", *EVENT_FIELDS):
                        value = str(row[field]).strip() if row[field] is not None else ""
                        if field == "event_time":
                            value = value.replace("T", " ")
                        if value and value != prev[field]:
                            raise ValueError(f"撤回信息与原事件不一致，请核对 {field}")
            result = apply_row(conn, tid, batch, data, prev, now)
            counts[result] += 1
            if result in ("added", "updated"):
                kind = "NO_UNIT" if _legacy_unit_marker(data) else data.get("result_kind")
                if kind in review:
                    review[kind] += 1
            visit = (prev if data["operation"] == "DELETE" else data).get("visit_key")
            if result != "skipped":
                affected_visits[visit] = line
            conn.execute("""INSERT INTO feed_events(tenant_id,feed,seq,record_key,episode_id,withdrawn,payload,run_id)
                            VALUES(?,?,?,?,?,?,?,?)""",
                         (tid, code, no, key, episode_id(tid, visit) if visit else "", result == "deleted", packed, batch))
            domains.add(data["domain"])
            cursor = no
        if repair and not restored:
            raise ValueError("缺少需补采的原始变更，请核对序号和文件")
        # 整页应用后再核对，允许同批同步更正出院时刻和关联事件。
        from app.care_feed import validate_visit
        for visit, line in affected_visits.items():
            validate_visit(conn, tid, code, visit)
    except ValueError as exc:
        conn.execute("ROLLBACK TO feed")
        conn.execute("RELEASE feed")
        return {"status": "BLOCKED", "start": watermark, "end": watermark, "line": line,
                "error": f"第 {line} 条 · {exc}。增量序号不能跳过，整批未写入，修正后从原进度重试"}
    digest = sm3_hex(json.dumps([tid, ctl.actor.id, ctl.actor.role, ctl.release["version"], ctl.release["status"],
                                 code, watermark, hashes, mode, context, repair]))
    result = {**counts, "start": watermark, "end": cursor, "total": sum(counts.values())}
    if any(review.values()):
        result["review"] = review
    manual = mode == "catchup" and (counts["deleted"] or any(review.values()))
    if dry or token != digest or manual:
        conn.execute("ROLLBACK TO feed")
        conn.execute("RELEASE feed")
        if manual:
            if dry:
                return {**result, "status": "PREVIEW", "manual": True}
            raise RequestError(409, "涉及撤回或缺失结果，请改用人工预检")
        if not dry:
            raise RequestError(409, "数据源、进度或科研库已变化，请重新预检")
        return {**result, "status": "PREVIEW", "token": digest}
    conn.execute("RELEASE feed")
    affected = counts["added"] + counts["updated"] + counts["deleted"]
    if affected and not repair:
        if "visit_type" in rows[0]:
            from app.lab_timing import feed_times
            result["clockHash"], _ = feed_times(conn, tid, batch, code, watermark, cursor)
        conn.execute("""INSERT INTO import_batches(batch_id,tenant_id,package_name,source_type,source_dept,modalities_json,
             parsed_record_cnt,parse_status,created_by,created_at) VALUES (?,?,?,'INCREMENTAL','院内增量',?,?,'STAGED',?,?)""",
             (batch, tid, f"{code} · {watermark + 1} 至 {cursor}", json.dumps(sorted(domains)), affected, ctl.actor.name, now))
    if affected:
        from app.standards import retire_missing
        retire_missing(ctl)
        ctl.changed("/feeds/run")
        from app.stage_views import capture
        capture(ctl, "intake", repair.batch if repair else batch)
    return {**result, "status": "APPLIED" if affected else "UNCHANGED", "runId": batch,
            "batchId": repair.batch if repair else (batch if affected else None)}


def source_stamp(path):
    if path is None:
        return None
    try:
        return sm3_hex(path.read_bytes())
    except OSError:
        raise RequestError(503, "来源配置不可用，请重新核对") from None


def _receipt(summary):
    result = dict(summary)
    result.pop("line", None)
    if result.get("error"):
        result["error"] = "增量接入未完成，整批未写入，请核对来源后重新预检"
    return result


def handle(ctl, route, body):
    from app import feed_coverage

    tid, conn = ctl.tid, ctl.conn
    available = sources(tid)
    published = [(row[0], row[1]) for row in conn.execute("""SELECT dataset_id,revision FROM dataset_releases
        WHERE tenant_id=? AND status='PUBLISHED' ORDER BY dataset_id""", (tid,))] if ctl.space else []
    can_edit = ctl.actor.editor and not ctl.sample
    catchup = can_edit and not ctl.published and not published
    if route == "GET /feeds":
        history = [json.loads(row[0]) for row in conn.execute(
            "SELECT summary FROM feed_runs WHERE tenant_id=? ORDER BY rowid DESC LIMIT 30", (tid,))]
        if feed_coverage.restricted_scope(ctl) is not None:
            # 历史回执只保留任务与合计，行级定位在对账时按当前范围核验。
            history = [_receipt(item) for item in history]
            for item in history:
                if item.get("mode") == "repair":
                    item.pop("repairSeq", None)
                    item.pop("batchId", None)
        last = dict(conn.execute("""SELECT json_extract(summary,'$.source'),max(json_extract(summary,'$.time'))
            FROM feed_runs WHERE tenant_id=? AND json_extract(summary,'$.status') IN ('APPLIED','UNCHANGED')
            GROUP BY 1""", (tid,)))
        return {"sources": [{"name": name, "watermark": latest(conn, tid, name), "lastSuccess": last.get(name)}
                            for name in [FILE, *sorted(available)]], "canCatchup": catchup, "canEdit": can_edit,
                "history": history, "columns": COLUMNS, "extended": EXTENDED, "typed": TYPED, "timed": TIMED,
                "course": COURSE, "manifest": feed_coverage.HEADERS}
    if not can_edit or route not in ("POST /feeds/preview", "POST /feeds/run", "POST /feeds/reconcile"):
        raise RequestError(403, "请用编辑账号在独立科研库进行增量同步")
    code = required_text(body, "source", 1, 48)
    if code != FILE:
        if code not in available:
            raise RequestError(404, "当前库未配置该来源")
        if "csv" in body or "manifest" in body:
            raise RequestError(400, "不能向院内只读视图提交文件或清单")
    path, watermark = available.get(code), latest(conn, tid, code)
    if route == "POST /feeds/reconcile":
        return feed_coverage.reconcile(ctl, code, path, body, watermark)
    mode = body.get("mode", "manual")
    if mode not in ("manual", "catchup", "repair"):
        raise RequestError(400, "请选择有效的接入方式")
    if mode == "catchup" and (not catchup or code == FILE):
        raise RequestError(409, "连续采集仅限未发布的只读来源，请改用人工预检")
    stamp = source_stamp(path)
    project = [ctl.space[k] for k in ("project_id", "duty", "revision", "status")] if ctl.space else None

    def resume(position):
        return sm3_hex(json.dumps([tid, ctl.actor.id, ctl.actor.role, project, code, stamp, position,
                                  ctl.release["version"], ctl.release["status"]]))

    if mode == "catchup" and "after" in body and body["after"] != resume(watermark):
        raise RequestError(409, "来源、账号或进度已变更，连续采集已暂停，请重新预检")
    repair = feed_coverage.restore_row(ctl, code, path, body, watermark) if mode == "repair" else None
    more = False
    if code == FILE:
        try:
            rows = parse_csv(body)
        except ValueError as exc:
            raise RequestError(400, str(exc)) from None
    else:
        rows = pull(path, watermark, exact=True) if repair else pull(path, watermark)
        if watermark and (not rows or str(rows[0]["change_no"]) != str(watermark)):
            raise RequestError(409, "上次断点记录不存在，请核实院内变更日志")
        if repair and repair.seq != watermark:
            rows = pull(path, repair.seq, exact=True) + rows
        if not repair:
            size = LIMIT + bool(watermark)
            more = len(rows) > size
            # 页尾已能发现的重复和缺号，应在本次预检中一并拦截。
            if more:
                try:
                    gap = sequence(rows[size]["change_no"]) != sequence(rows[size-1]["change_no"]) + 1
                except ValueError:
                    gap = True
                if gap:
                    size += 1
            rows = rows[:size]
        if stamp != source_stamp(path):
            raise RequestError(409, "只读来源配置已变化，请重新预检")
    result = run(ctl, code, rows, watermark, route.endswith("/preview"), body.get("token"), mode,
                 [project, published, stamp, more], repair)
    result.update(source=code, mode=mode, more=more, operator=ctl.actor.name, time=now_str())
    if repair:
        result["repairSeq"] = str(repair.seq)
    if result["status"] != "PREVIEW":
        key = result.get("runId") or uuid4().hex
        conn.execute("INSERT INTO feed_runs VALUES(?,?,?)", (tid, key, json.dumps(result, ensure_ascii=False)))
        ctl.audit("FEED_" + result["status"], key, result)
    if mode == "catchup" and result["status"] != "BLOCKED":
        result["after"] = resume(watermark if result["status"] == "PREVIEW" else result["end"])
    if result["status"] == "BLOCKED" and feed_coverage.restricted_scope(ctl) is not None:
        return _receipt(result)
    return result
