"""The pre-window starts before admission. The post-window starts at discharge."""
from datetime import date


def policy_for(dept, policies):
    for p in policies:
        hint = (p["dept_match_hint"] or "").strip()
        if hint and hint in (dept or ""):
            return p
    return next((p for p in policies if not (p["dept_match_hint"] or "").strip()), None)


def bounds(row, policy, domain, override=None):
    if override:
        before, after = override
    elif domain == "PACS":
        before, after = (policy["pacs_pre_days"],policy["pacs_post_days"]) if policy else (30,7)
    else:
        before, after = (policy["lis_pre_days"],policy["lis_post_days"]) if policy else (14,7)
        if domain == "EMR":
            after = max(14, after)
    return row["admit_date"], row["discharge_date"], before, after


def position(day, window):
    start, end, before, after = window
    if not day or not start or end and end < start:
        return None
    if day < start:
        days = (date.fromisoformat(start) - date.fromisoformat(day)).days
        return f"入院前 {days} 天" if days <= before else None
    if not end:
        return "缺出院时间" if day == start else None
    if day <= end:
        return "就诊期间"
    days = (date.fromisoformat(day) - date.fromisoformat(end)).days
    return f"出院后 {days} 天" if days <= after else None
