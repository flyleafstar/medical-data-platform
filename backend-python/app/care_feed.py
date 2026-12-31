"""只按本页涉及的就诊键核对当前事件。就诊表只存日期，秒级时刻取自最后一条 HIS。"""
import json

from app.care_events import validate_events


def validate_visit(conn, tid, feed, visit):
    rows = conn.execute("""SELECT syxh AS visit_id,pat_id_card AS patient_id,kind,code,event_time,value
        FROM raw_care_events WHERE tenant_id=? AND syxh=?""", (tid, visit)).fetchall()
    if not rows:
        return
    source = conn.execute("""SELECT e.payload,v.id_card FROM feed_events e
        JOIN raw_visits v ON v.tenant_id=e.tenant_id AND v.id=e.record_key AND v.syxh=v.id
        WHERE e.tenant_id=? AND e.feed=? AND e.record_key=? AND v.channel='INCREMENTAL'
        ORDER BY e.seq DESC LIMIT 1""", (tid, feed, visit)).fetchone()
    his = json.loads(source[0]) if source else {}
    if (his.get("domain") != "HIS" or his.get("operation") != "UPSERT" or not his.get("admitted_at")
            or his["visit_key"] != visit or his["patient_key"] != source[1]):
        raise ValueError("事件须关联同一来源、患者且具备完整入院时刻的住院记录")
    stay = dict(syxh=visit, id_card=source[1], visit_type=his["visit_type"], department=his["department"],
                admitted=his["admitted_at"], discharged=his["discharged_at"])
    validate_events([dict(row) for row in rows], [stay])
