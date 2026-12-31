"""按已授权的本次住院转科事件归属采样。时刻和时长均为相对入院的整数秒。"""


def _starts(events, duration):
    if type(duration) is not int:
        return "unknown", []
    if duration < 0:
        return "conflict", []
    starts = {}
    incomplete = False
    for event in events:
        if event.get("kind") != "service" or event.get("value") != "START":
            continue
        at, code = event.get("seconds"), event.get("code")
        if type(at) is not int:
            incomplete = True
            continue
        if not 0 <= at <= duration or at in starts:
            return "conflict", []
        if not isinstance(code, str) or not code.strip():
            incomplete = True
        starts[at] = event
    if incomplete or 0 not in starts:
        return "unknown", []
    return "matched", [starts[t] for t in sorted(starts)]


def assign(events, duration, seconds):
    """返回 (状态, 对应的原始授权事件)，仅 matched 携带事件。"""
    if type(seconds) is not int or type(duration) is not int:
        return "unknown", None
    if duration < 0:
        return "conflict", None
    if not 0 <= seconds <= duration:
        return "outside", None
    status, starts = _starts(events, duration)
    for event in reversed(starts):
        if event["seconds"] <= seconds:
            return status, event
    return status, None


def timeline(events, duration):
    """返回有序区间。起点含，普通终点不含，最终出院点含。缺证或冲突不画区间。"""
    _, starts = _starts(events, duration)
    intervals = []
    for i, event in enumerate(starts):
        last = i + 1 == len(starts)
        end = duration if last else starts[i + 1]["seconds"]
        intervals.append(dict(start=event["seconds"], end=end, endInclusive=last,
                              code=event["code"], event=event))
    return intervals
