"""已批准的文件检验更正只叠加到读视图。原始结果仍用于核对原件和来源位置。"""
from collections import defaultdict
from decimal import Decimal
from itertools import groupby
import json
import math
import re

from app.batch_index import fingerprint
from app.intake_gate import NUMBER

TEXT = {"阴性", "阳性", "弱阳性", "检出", "未检出", "NEGATIVE", "POSITIVE", "NEG", "POS"}


def stamp(row):
    return fingerprint([row[k] for k in ("source_record_id","syxh","pat_id_card","exam_date","local_code","local_name",
        "loinc_code","loinc_std_name","unit","val","val_text","ref_range","range_low","range_high","abnormal_flag")])


def result_field(value):
    if value in TEXT:
        return "valueAsConcept"
    # 不把长串编号、自由文本、遮蔽结果或溢出值带入复核单。
    if (len(value) <= 32 and value.isascii() and NUMBER.fullmatch(value)
            and not re.search(r"[0-9]{7}", value) and math.isfinite(float(value))
            and Decimal(value) == Decimal(str(float(value)))):
        return "valueAsNumber"


def entries(rows, decision):
    from app.governance import RequestError
    try:
        items = [[r["change_id"], json.loads(r["detail"])] for r in rows]
        if (len(items) != decision["count"] or fingerprint(items) != decision["proof"]
                or any(item["batchId"] != decision["batch_id"] for _, item in items)):
            raise ValueError
        return items
    except (TypeError, ValueError, KeyError) as exc:
        raise RequestError(409, "更正证据不完整，请核对原批次。") from exc


def history(conn, tid):
    """核对每单的审计摘要与逐行版本链。某单只有全部行落入同一版本索引才生效。"""
    from app.governance import RequestError
    result = defaultdict(list)
    rows = conn.execute("""SELECT d.id,d.batch_id,d.count,d.proof,d.author,d.reviewer,
            c.change_id,c.detail,v.lab_id,v.revision,r.digest,r.source_key,
            a.diff_summary_json,l.*
        FROM intake_decisions d
        LEFT JOIN intake_lab_corrections c ON c.tenant_id=d.tenant_id AND c.decision_id=d.id
        LEFT JOIN intake_lab_revisions v ON v.tenant_id=c.tenant_id AND v.change_id=c.change_id AND v.decision_id=d.id
        LEFT JOIN intake_lab_rows r ON r.tenant_id=v.tenant_id AND r.lab_id=v.lab_id AND r.batch_id=d.batch_id
        LEFT JOIN raw_labs l ON l.tenant_id=r.tenant_id AND l.lab_id=r.lab_id AND l.batch_id=r.batch_id
        LEFT JOIN audit_chain a ON a.tenant_id=d.tenant_id AND a.target_biz_id=CAST(d.id AS TEXT)
            AND a.action_code='LAB_CORRECTION_APPLIED'
        WHERE d.tenant_id=? AND d.kind='LAB_CORRECTION' AND d.status='APPLIED' ORDER BY d.id,c.rowid""", (tid,))
    try:
        for ident, group in groupby(rows, lambda r: r["id"]):
            batch = list(group)
            decision = batch[0]
            audit = json.loads(decision["diff_summary_json"])
            if (not decision["reviewer"] or decision["author"] == decision["reviewer"]
                    or audit["author"] != decision["author"] or audit["actorId"] != decision["reviewer"]
                    or audit["proof"] != decision["proof"]):
                raise ValueError
            for row, (key, item) in zip(batch, entries(batch, decision)):
                change = item["change"]
                rid = row["lab_id"]
                prior = result[rid]
                digest = prior[-1]["digest"] if prior else row["digest"]
                value = prior[-1]["after"] if prior else row["val_text"]
                if (not rid or change["lab"] != rid or not row["source_key"] or row["source_key"] != row["source_record_id"]
                        or row["revision"] != len(prior) + 1 or change["revision"] != row["revision"]
                        or value != change["before"] or change["previous"] != digest or stamp(row) != change["raw"]
                        or key != fingerprint([tid, rid, digest, change["digest"]])):
                    raise ValueError
                prior.append(dict(change, decision=ident))
        if sum(map(len,result.values())) != conn.execute(
                "SELECT count(*) FROM intake_lab_revisions WHERE tenant_id=?", (tid,)).fetchone()[0]:
            raise ValueError
    except (TypeError, ValueError, KeyError) as exc:
        raise RequestError(409, "检验更正版本或复核依据不完整，请核对更正历史。") from exc
    return result


def project(row, versions):
    updates = versions.get(row["lab_id"])
    if not updates:
        return row
    last = updates[-1]
    value = last["after"]
    return dict(row, val=float(value) if last["field"] == "valueAsNumber" else None,
                val_text=value, abnormal_flag=last["flag"])
