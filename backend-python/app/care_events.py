"""文件与增量共用同一住院时钟。"""
import re

from app.intake_gate import is_missing
from app.lab_timing import instant


def validate_events(rows, visits):
    stays = {v["syxh"]: v for v in visits if v["visit_type"] == "INPATIENT"}
    starts = set()
    for n, row in enumerate(rows, 2):
        v = stays.get(row["visit_id"])
        if not (v and row["patient_id"] and v["id_card"] == row["patient_id"]):
            raise ValueError(f"科研事件第 {n} 行与住院或患者不匹配")
        start, end, at = map(instant, (v["admitted"], v["discharged"], row["event_time"]))
        kind, code, value = row["kind"], row["code"], row["value"]
        if (not start or not at or (v["discharged"] and (not end or end < start))
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,47}|[0-9.]{1,12}", code)):
            raise ValueError(f"科研事件第 {n} 行请核对编码和完整时间")
        during = start <= at and (not end or at <= end)
        if kind == "service":
            if value != "START" or not during or is_missing(code):
                raise ValueError(f"科研事件第 {n} 行请核对科室、开始时间和住院范围")
            if at == start and code != (v.get("department") or v.get("dept_name")):
                raise ValueError(f"科研事件第 {n} 行首个科室与入院科室不一致")
            key = v["syxh"], at
            if key in starts:
                raise ValueError(f"科研事件第 {n} 行同次住院同一时刻有多条科室记录")
            starts.add(key)
        elif not (kind == "treatment" and value == "GIVEN" and during
                  or kind == "diagnosis" and value in ("ICD9", "ICD10") and at == end
                  or kind == "followup" and value in ("0", "1") and end and at > end):
            raise ValueError(f"科研事件第 {n} 行类型、执行状态或相对出院时间不符")
