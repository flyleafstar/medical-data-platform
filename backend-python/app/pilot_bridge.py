"""Import a server-selected, published batch without copying its original identifiers or CSV."""
from __future__ import annotations

import datetime as dt
import json
import math
import re
from typing import Any
from uuid import UUID

from app.crypto_utils import now_str, sm3_hex
from app.db import ResearchDatabase


def _ensure_links(conn):
    # Keep source provenance independent of the user-facing import history.
    conn.execute("""CREATE TABLE IF NOT EXISTS pilot_source_links (
        tenant_id TEXT NOT NULL, source_id TEXT NOT NULL, source_version INTEGER NOT NULL,
        batch_id TEXT NOT NULL UNIQUE, domain TEXT NOT NULL, record_count INTEGER NOT NULL,
        PRIMARY KEY (tenant_id, source_id)
    )""")


def check_sources(db: ResearchDatabase, tid: str, active_header: str) -> bool:
    """Fail closed if any imported source is no longer published at that exact version."""
    with db.session() as conn:
        _ensure_links(conn)
        active = set((active_header or "").split(","))
        sources = conn.execute(
            "SELECT source_id, source_version FROM pilot_source_links WHERE tenant_id = ?", (tid,)
        )
        return all(f"{row['source_id']}:{row['source_version']}" in active for row in sources)


def _key(row, field, prefix):
    value = row.get(field)
    if not isinstance(value, str) or not re.fullmatch(prefix + r"_[0-9a-f]{32}", value):
        raise ValueError("来源记录缺少有效的去标识编号")
    return value


def _text(row, field):
    value = row.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > 100:
        raise ValueError("已发布数据字段不完整，请核对来源批次")
    return value.strip()


def import_pilot_records(db: ResearchDatabase, tid: str, payload: dict[str, Any], operator: str) -> dict:
    """Only called behind the Java gateway. One source version per workspace, all rows or none."""
    source = str(UUID(str(payload.get("batchId"))))
    version, domain, rows = payload.get("version"), payload.get("domain"), payload.get("records")
    if type(version) is not int or version < 1 or domain not in ("VISIT", "LAB"):
        raise ValueError("来源批次版本或类型无效")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
        raise ValueError("没有可转入的有效记录，或超过单批上限")
    result = dict(batchId=source, version=version, domain=domain, importedRows=len(rows), duplicate=False)
    batch_id = "PILOT_" + sm3_hex(f"{tid}|{source}|{version}")[:32]
    result["targetBatchId"] = batch_id
    with db.session() as conn:
        _ensure_links(conn)
        workspace = conn.execute("SELECT * FROM workspaces WHERE tenant_id=?", (tid,)).fetchone()
        if not workspace or workspace["is_sample"] or workspace["active_status"] != "ACTIVE":
            raise ValueError("请选用启用中的非示例科研库")
        previous = conn.execute(
            "SELECT * FROM pilot_source_links WHERE tenant_id=? AND source_id=?", (tid, source)
        ).fetchone()
        if previous:
            if previous["source_version"] != version or previous["domain"] != domain:
                raise ValueError("科研库中已包含该来源的其他版本")
            return dict(result, importedRows=previous["record_count"], duplicate=True)

        now = now_str()
        visits = {r["syxh"]: (r["id_card"], r["admit_date"], r["channel"]) for r in conn.execute(
            "SELECT syxh, id_card, admit_date, channel FROM raw_visits WHERE tenant_id=?", (tid,)
        )}
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ValueError("来源记录格式不正确")
            patient = _key(row, "patientKey", "PATIENT")
            visit = _key(row, "visitKey", "VISIT")
            date = dt.date.fromisoformat(_text(row, "visitDate")).isoformat()
            key = f"{batch_id}_{index}"
            if domain == "VISIT":
                if visit in visits:
                    raise ValueError("科研库内或同批次存在重复就诊编号，已取消本批转入")
                # Do not turn missing demographics, diagnoses or lab flags into clinical facts.
                conn.execute("""INSERT INTO raw_visits (
                    id, tenant_id, batch_id, syxh, channel, source_table, visit_type,
                    pat_name, id_card, sex_name, birth_date, age, dept_name, admit_date,
                    discharge_date, local_diag_name, created_at)
                    VALUES (?,?,?,?,'PILOT','院内已发布就诊','未提供','',?,'未提供','',-1,?,?,?,'',?)""",
                    (key, tid, batch_id, visit, patient, _text(row, "department"), date, date, now))
                visits[visit] = (patient, date, "PILOT")
            else:
                if visits.get(visit) != (patient, date, "PILOT"):
                    raise ValueError("有检验记录未匹配到同一患者和日期的就诊，请先转入对应就诊批次。整批未写入。")
                value = row.get("value")
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError("检验值不是有效数值，整批未写入")
                test_date = dt.date.fromisoformat(_text(row, "testDate")).isoformat()
                conn.execute("""INSERT INTO raw_labs (
                    lab_id, tenant_id, batch_id, syxh, pat_id_card, exam_date, local_name,
                    val, val_text, unit, abnormal_flag, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,'UNKNOWN',?)""",
                    (key, tid, batch_id, visit, patient, test_date, _text(row, "testName"),
                     value, str(value), _text(row, "unit"), now))
        conn.execute("INSERT INTO pilot_source_links VALUES (?,?,?,?,?,?)",
                     (tid, source, version, batch_id, domain, len(rows)))
        name = "就诊" if domain == "VISIT" else "检验"
        conn.execute("""INSERT INTO import_batches (
            batch_id, tenant_id, package_name, source_type, source_dept, modalities_json,
            parsed_record_cnt, parse_status, created_by, created_at)
            VALUES (?,?,?,'PILOT','院内已发布批次',?,?,'PARSED',?,?)""",
            (batch_id, tid, f"院内{name} · {source[:8]} · v{version}",
             json.dumps(["HIS" if domain == "VISIT" else "LIS"]), len(rows), operator, now))
        db.append_audit(conn, tid, "INGESTION", "IMPORT_PUBLISHED_BATCH", source, operator, result)
    return result
