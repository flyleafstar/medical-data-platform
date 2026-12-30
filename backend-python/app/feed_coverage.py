"""以院方独立清单核对当前落地行。只返回来源内的键摘要和序号。"""
import csv
from contextlib import closing
import datetime as dt
import io
import json
from typing import NamedTuple

from app.crypto_utils import now_str, patient_offset, sm3_hex
from app.governance import RequestError, positive_int, required_text
from app.incremental import DOMAINS, FILE, LIMIT, _key, connect, sequence
from app.intake_gate import is_missing

HEADERS = ["domain", "record_key", "operation", "change_no"]
MAX_KEYS = 200_000
PAGE = 25


class Restore(NamedTuple):
    seq: int
    data: dict
    batch: str
    manifest: str


def index(tid, code, rows):
    keys, numbers = {}, set()
    for n, row in enumerate(rows, 1):
        if n > MAX_KEYS:
            raise ValueError("来源清单超过 20 万行，本次未核实")
        if len(row) != 4:
            raise ValueError(f"清单第 {n} 条列数不符")
        domain, raw, op, number = (str(v).strip() if v is not None else "" for v in row)
        if domain not in DOMAINS or op not in ("UPSERT", "DELETE"):
            raise ValueError(f"清单第 {n} 条类型或操作无效")
        if len(raw) > 160 or not raw.isprintable() or is_missing(raw):
            raise ValueError(f"清单第 {n} 条来源主键无效")
        # 源表有记录、变更日志尚未编号时，仍能按主键找出缺漏。
        key, seq = _key(tid, code, domain, raw), sequence(number) if number else None
        if key in keys or (seq is not None and seq in numbers):
            raise ValueError(f"清单第 {n} 条主键或序号重复，请仅列每个主键的最后状态")
        keys[key] = (domain, op, seq)
        numbers.add(seq)
    return keys


def progress(cursor, marker, watermark):
    cursor.execute("SELECT max(change_no) FROM hospital_changes")
    tail = cursor.fetchone()[0]
    info = {"sourceEnd": str(sequence(tail)) if tail is not None else "0"}
    cursor.execute(f"SELECT change_no FROM hospital_changes WHERE change_no >= {marker} "
                   f"ORDER BY change_no LIMIT {LIMIT + 2}", (watermark,))
    numbers = [sequence(row[0]) for row in cursor.fetchmany(LIMIT + 2)]
    expected = watermark or 1
    if watermark and (not numbers or numbers[0] != watermark):
        info["alert"] = "来源断点消失，请恢复原始变更日志"
        return info
    for no in numbers:
        if no != expected:
            missing = f"#{expected}" + (f" 至 #{no - 1}" if no > expected + 1 else "")
            info["alert"] = (f"缺少序号 {missing}，请在来源补齐后重试"
                             if no > expected else f"来源序号 #{no} 重复，请核实后重试")
            break
        expected += 1
    return info


def read(tid, code, path, body, watermark):
    if code == FILE:
        if "manifest" not in body:
            return None, {"reason": "请另选院方导出的完整来源清单。变更文件不能证明应收总数。"}
        text = required_text(body, "manifest", 1, 8_000_000)
        rows = csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True)
        try:
            if next(rows, None) != HEADERS:
                raise ValueError("来源清单表头不符，请使用独立清单模板")
            keys = index(tid, code, rows)
            return (keys, {}) if keys else (None, {"reason": "来源清单只有表头，请核对导出范围。"})
        except (csv.Error, ValueError) as exc:
            raise RequestError(400, "来源清单格式无效" if isinstance(exc, csv.Error) else str(exc)) from None
    info = {}
    try:
        spec = json.loads(path.read_text())
        db, marker = connect(spec)
        with closing(db):
            if spec["engine"] == "sqlite":
                db.execute("BEGIN")
            cursor = db.cursor()
            info = progress(cursor, marker, watermark)
            if spec.get("manifest") is not True:
                return None, dict(info, reason="未配置独立来源清单，仅能核对变更进度。")
            cursor.execute(f"SELECT {','.join(HEADERS)} FROM hospital_manifest LIMIT {MAX_KEYS + 1}")
            keys = index(tid, code, cursor)
            if int(info["sourceEnd"]) != max((r[2] or 0 for r in keys.values()), default=0):
                info.setdefault("alert", "来源清单与变更日志的最大序号不一致，请核对导出时点")
            return keys, info
    except Exception:
        return None, dict(info, reason="只读来源或清单不可核验，请检查视图权限、键、序号唯一性和行数上限。")


def local(conn, tid, code):
    return conn.execute("""SELECT e.record_key,json_extract(e.payload,'$.domain'),
        json_extract(e.payload,'$.operation'),e.seq,coalesce(v.batch_id,l.batch_id,c.batch_id)
        FROM feed_events e
        LEFT JOIN raw_visits v ON v.tenant_id=e.tenant_id AND v.id=e.record_key AND v.channel='INCREMENTAL'
        LEFT JOIN raw_labs l ON l.tenant_id=e.tenant_id AND l.lab_id=e.record_key AND l.source_record_id=e.record_key
        LEFT JOIN raw_care_events c ON c.tenant_id=e.tenant_id AND c.id=e.record_key
        WHERE e.tenant_id=? AND e.feed=? AND NOT EXISTS(
            SELECT 1 FROM feed_events n WHERE n.tenant_id=e.tenant_id AND n.feed=e.feed
            AND n.record_key=e.record_key AND n.seq>e.seq)
        ORDER BY e.seq""", (tid, code))


def restricted_scope(ctl):
    if not ctl.space:
        return None
    from app.qc_origin import scope_for
    scope = scope_for(ctl)
    return scope if not scope or any(scope[k] for k in ("department", "start", "end")) else None


def _authorized(ctl, code, seq=None):
    """明细与补采共用当前授权。只有清单、没有本地接纳依据的键只计入合计。"""
    from app.identity import assignments, episode_id
    from app.stay_cohort import in_window
    scope = restricted_scope(ctl)
    if scope is None:
        return None
    if not scope:
        return set()

    def inside(day, offset):
        try:
            shifted = dt.date.fromisoformat(day) + dt.timedelta(days=offset)
        except (TypeError, ValueError, OverflowError):
            return False
        return in_window(shifted.isoformat(), scope)

    db, tid = ctl.conn, ctl.tid
    visits = list(db.execute("""SELECT id,syxh,channel,id_card,dept_name,admit_date,batch_id
        FROM raw_visits WHERE tenant_id=?""",(tid,)))
    current = {r["syxh"]:r for r in visits}
    archived = {r[0] for r in db.execute("SELECT item_id FROM work_batches WHERE tenant_id=? AND archived=1",(tid,))}
    latest = """ WHERE e.tenant_id=? AND e.feed=? AND e.withdrawn=0 AND NOT EXISTS(
          SELECT 1 FROM feed_events n WHERE n.tenant_id=e.tenant_id AND n.feed=e.feed
          AND n.record_key=e.record_key AND n.seq>e.seq)"""
    # 以同源最新 HIS 复核科室，不能用检验自报的科室。缺失 HIS 仅凭自身回执补回，
    # 未恢复前不能用它为其他明细证明归属。
    anchors = {}
    for key, raw, batch, ep in db.execute("SELECT e.record_key,e.payload,e.run_id,e.episode_id FROM feed_events e"+latest+
            " AND json_extract(e.payload,'$.domain')='HIS'",(tid,code)):
        data = json.loads(raw)
        patient, dept = data.get("patient_key"), data.get("department")
        if (batch in archived or data.get("operation")!="UPSERT" or data.get("record_key")!=key
                or data.get("visit_key")!=key or ep!=episode_id(tid,key) or not patient or not dept
                or scope["department"] and dept!=scope["department"]):
            continue
        visit = current.get(key)
        if visit is None:
            visits.append(dict(id=key,syxh=key,id_card=patient,channel="INCREMENTAL"))
        elif (visit["id"]!=key or visit["channel"]!="INCREMENTAL" or visit["id_card"]!=patient
                or visit["dept_name"]!=dept or visit["admit_date"]!=data.get("event_date") or visit["batch_id"] in archived):
            continue
        anchors[key] = patient, data.get("event_date")
    groups, pending = assignments(db,tid,visits)
    offsets = {}
    for digest, group in groups.items():
        offset = patient_offset(digest)
        for row in group:
            key = row["syxh"]
            if key in anchors and episode_id(tid,key) not in pending and inside(anchors[key][1],offset):
                offsets[key] = offset
    sql = """SELECT e.seq,e.record_key,e.payload,e.episode_id,e.run_id,
             coalesce(l.syxh,c.syxh),coalesce(l.pat_id_card,c.pat_id_card),
             coalesce(l.exam_date,substr(c.event_time,1,10)),coalesce(l.batch_id,c.batch_id)
        FROM feed_events e
        LEFT JOIN raw_labs l ON l.tenant_id=e.tenant_id AND l.lab_id=e.record_key
        LEFT JOIN raw_care_events c ON c.tenant_id=e.tenant_id AND c.id=e.record_key""" + latest
    if seq is not None:
        sql += " AND e.seq=?"
    allowed = set()
    for n,key,raw,ep,batch,link,owner,day,source in db.execute(sql,(tid,code) if seq is None else (tid,code,seq)):
        data = json.loads(raw)
        visit, domain, date = data.get("visit_key"),data["domain"],data.get("event_date")
        if (visit not in offsets or data.get("operation")!="UPSERT" or data.get("record_key")!=key
                or data.get("patient_key")!=anchors[visit][0] or episode_id(tid,visit)!=ep
                or batch in archived or source in archived or not date
                or domain!="HIS" and visit not in current
                or source is not None and (link,owner,day)!=(visit,anchors[visit][0],date)
                or not scope["fields"].get("labs" if domain=="LIS" else "visits")):
            continue
        if inside(date,offsets[visit]):
            allowed.add(n)
    return allowed


def reconcile(ctl, code, path, body, watermark):
    kind, domain = body.get("kind", "issues"), body.get("domain", "all")
    if kind not in ("issues", "missing", "extra", "changed", "withdrawn", "matched", "pending") or domain not in (*DOMAINS, "all"):
        raise RequestError(400, "请选择有效的差异类型和来源域")
    page = positive_int(body, "page", 1_000_000) if "page" in body else 1
    keys, info = read(ctl.tid, code, path, body, watermark)
    verified = keys is not None
    if info.get("alert") and restricted_scope(ctl) is not None:
        info["alert"] = "来源进度异常，请核对清单和变更日志后重试"
    allowed = _authorized(ctl,code) if verified else None
    counts = {d:dict(received=0, localWithdrawn=0, **{k:0 if verified else None for k in
              ("expected", "matched", "missing", "extra", "changed", "withdrawn", "pending")}) for d in DOMAINS}
    rows, total, issues = [], 0, 0
    if verified:
        info["manifestEnd"] = str(max((r[2] or 0 for r in keys.values()), default=0))
        info["pending"] = sum(r[2] is None for r in keys.values())

    def compare(key, group, op=None, seq=None, batch=None):
        nonlocal total, issues
        stats = counts[group]
        present = batch is not None
        stats["received"] += present
        stats["localWithdrawn"] += op == "DELETE"
        if not verified:
            return
        _, source_op, source_seq = keys.pop(key, (group, None, None))
        expected = source_op == "UPSERT"
        stats["expected"] += expected
        stats["withdrawn"] += source_op == "DELETE"
        pending = bool(source_op and not source_seq)
        stats["pending"] += pending
        if expected and not present:
            difference = "missing"
        elif present and not expected:
            difference = "extra"
        elif pending:
            difference = "pending"
        elif op != source_op or seq != source_seq:
            difference = "changed"
        else:
            difference = "matched" if expected else "withdrawn"
        if difference not in ("withdrawn", "pending"):
            stats[difference] += 1
        issue = difference not in ("matched", "withdrawn")
        issues += issue
        show = {"issues": issue, "withdrawn": source_op == "DELETE",
                "pending": pending}.get(kind, difference == kind)
        if not show or domain not in ("all", group):
            return
        # 旧版本的归属不能证明清单中新版本的可见性。
        if allowed is not None and (seq not in allowed or source_op and (source_op,source_seq)!=(op,seq)):
            return
        total += 1
        if (page - 1) * PAGE < total <= page * PAGE:
            action = "VERIFY"
            if difference == "missing" and op == "UPSERT" and seq == source_seq:
                action = "RESTORE"
            elif issue and source_seq and source_seq > watermark and op != "DELETE":
                action = "PULL"
            rows.append(dict(domain=group, ref=key[-12:], kind=difference, sourceOp=source_op,
                             sourceSeq=str(source_seq) if source_seq else None, localSeq=str(seq) if seq else None,
                             batchId=batch or None, action=action if issue else None))

    for row in local(ctl.conn, ctl.tid, code):
        compare(*row)
    for key in sorted(keys or (), key=lambda k:(keys[k][2] or 0, k)):
        compare(key, keys[key][0])
    status = "UNVERIFIED" if not verified else ("DIFFERENCES" if issues or info.get("alert") else "MATCHED")
    summary = dict(source=code, watermark=watermark, time=now_str(), status=status, counts=counts, **info,
                   issues=issues if verified else None, total=total, page=page, size=PAGE, kind=kind, domain=domain)
    ctl.audit("FEED_RECONCILE", code, summary)
    return dict(summary, rows=rows)


def restore_row(ctl, code, path, body, watermark):
    """只恢复与当前清单和已提交事件完全一致的单条原记录，不写新序号或重建批次。"""
    keys, info = read(ctl.tid, code, path, body, watermark)
    if keys is None or info.get("alert"):
        raise RequestError(409, "请先核实独立来源清单和原始变更进度")
    seq = sequence(body.get("repairSeq"))
    row = ctl.conn.execute("""SELECT record_key,payload FROM feed_events e
        WHERE tenant_id=? AND feed=? AND seq=? AND NOT EXISTS(
            SELECT 1 FROM feed_events n WHERE n.tenant_id=e.tenant_id AND n.feed=e.feed
            AND n.record_key=e.record_key AND n.seq>e.seq)""", (ctl.tid, code, seq)).fetchone()
    allowed = _authorized(ctl,code,seq)
    if not row or allowed is not None and seq not in allowed:
        raise RequestError(409, "没有可补采的当前事件，请重新对账")
    key, payload = row
    data = json.loads(payload)
    if data["operation"] != "UPSERT" or keys.get(key) != (data["domain"], "UPSERT", seq):
        raise RequestError(409, "已撤回或来源状态不一致，禁止恢复")
    batch = ctl.conn.execute("""SELECT e.run_id FROM feed_events e JOIN import_batches b
        ON b.tenant_id=e.tenant_id AND b.batch_id=e.run_id AND b.source_type='INCREMENTAL'
        WHERE e.tenant_id=? AND e.feed=? AND e.record_key=? AND e.payload=? AND e.seq>(
            SELECT coalesce(max(seq),0) FROM feed_events WHERE tenant_id=? AND feed=? AND record_key=? AND payload<>?)
        ORDER BY e.seq LIMIT 1""", (ctl.tid, code, key, payload, ctl.tid, code, key, payload)).fetchone()
    if not batch:
        raise RequestError(409, "原接入批次不可核实，禁止恢复")
    if allowed is not None and ctl.conn.execute("""SELECT 1 FROM work_batches
            WHERE tenant_id=? AND item_id=? AND archived=1""", (ctl.tid,batch[0])).fetchone():
        raise RequestError(409, "没有可补采的当前事件，请重新对账")
    return Restore(seq, data, batch[0], sm3_hex(json.dumps(keys, sort_keys=True)))
