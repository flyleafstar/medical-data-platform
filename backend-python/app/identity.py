"""患者纠错只改变就诊归属。原始标识和过去的审批、档案保持不变。"""
from collections import defaultdict
import json

from app.crypto_utils import compute_patient_empi, sm3_hex
from app.governance import RequestError, required_text, utc_now
from app.intake_gate import is_missing


def episode_id(tid, visit):
    # Keep existing import IDs stable. New feeds can carry many years of visits.
    width = 32 if visit.startswith("INC_") and len(visit) == 36 else 8
    return "EPI_" + sm3_hex(f"{tid}|{visit}")[:width]


def person(digest):
    return "EMPI_" + digest[:10]


CASE_REASON = "患者编号大小写存在冲突，请核对来源后拆分或确认保留"


def case_conflict(incoming, existing=()):
    """按现有主索引的大写规则查冲突，仅检查本批涉及的键。"""
    spellings = {}
    for row in incoming:
        if "channel" in row.keys() and row["channel"] == "MIMIC_IV":
            continue
        raw = (row["id_card"] or "").strip()
        if not is_missing(raw) and spellings.setdefault(raw.upper(), raw) != raw:
            return True
    if spellings:
        for row in existing:
            raw = (row["id_card"] or "").strip()
            if row["channel"] != "MIMIC_IV" and spellings.get(raw.upper(), raw) != raw:
                return True
    return False


def case_alerts(groups, tid, history):
    # 只保护当前投影。双人确认仅对当时的成员有效；撤销或增加成员会重新触发。
    confirmed = None
    for digest, rows in groups.items():
        if len(rows) < 2 or not case_conflict(rows):
            continue
        if confirmed is None:
            active = reversible(history)
            confirmed = {json.loads(r["plan"]).get("alert") for r in history if r["id"] in active}
        refs = sorted(episode_id(tid, v["syxh"]) for v in rows)
        key = sm3_hex(json.dumps([tid, digest, refs, CASE_REASON]))
        if key not in confirmed:
            yield dict(key=key, people=[person(digest)], reason=CASE_REASON), refs


def assignments(conn, tid, visits):
    moves = {}
    history = conn.execute("""SELECT id,status,plan FROM identity_changes WHERE tenant_id=?
                           AND status='APPROVED' ORDER BY id DESC""", (tid,)).fetchall()
    for row in reversed(history):
        plan = json.loads(row["plan"])
        if plan["before"] != plan["after"]:
            moves.update(plan["after"])
    # 同一来源键只在已有唯一归属时沿用纠错结果。曾拆分的键不自动选择患者。
    keys, owners = {}, defaultdict(set)
    for v in visits:
        key = episode_id(tid, v["syxh"])
        if key in keys:
            raise RequestError(409, "就诊事件标识冲突，已停止自动归并")
        raw = (v["id_card"] or "").strip() or "UNLINKED:" + v["id"]
        if v["channel"]=="ASSET" and is_missing(raw):
            raw = "UNLINKED_" + v["syxh"]
        # MIMIC 的内部编号不与普通来源的同名（含大小写变体）编号互认。
        namespace = "LOCAL|"+tid if v["channel"]!="MIMIC_IV" and raw.upper().startswith("MIMIC_P_") else tid
        keys[key] = compute_patient_empi(raw, namespace)[1]
        if key in moves:
            owners[keys[key]].add(moves[key])
    groups, unresolved = defaultdict(list), set()
    for key, v in zip(keys, visits, strict=True):
        choices = owners[keys[key]]
        digest = moves.get(key)
        if len(choices) > 1:
            isolated = compute_patient_empi("UNRESOLVED:" + key, tid)[1]
            if not digest or digest == isolated:
                digest = isolated
                unresolved.add(key)
        if not digest:
            digest = next(iter(choices), keys[key])
        groups[digest].append(v)
    if len({person(h) for h in groups}) != len(groups):
        raise RequestError(409, "主索引存在冲突，请先核对标识")
    for _, refs in case_alerts(groups, tid, history):
        unresolved.update(refs)
    return groups, unresolved


def link_guard(tid, groups):
    """A stored manual link must still agree with the corrected patient index."""
    owners, targets, cards = {}, {}, defaultdict(set)
    for h, visits in groups.items():
        for v in visits:
            owners[v["syxh"]] = h
            if v["channel"]!="ASSET":
                targets[episode_id(tid, v["syxh"])] = h
            if not is_missing(v["id_card"]):
                cards[v["id_card"]].add(h)

    def permitted(record, target):
        key, card = record["syxh"], record["pat_id_card"]
        if target not in targets:
            return False
        if key.startswith(("VISIT_", "INC_")) and target != episode_id(tid, key):
            return False
        if key in owners:
            return owners[key] == targets[target] and (not card or owners[key] in cards[card])
        return not is_missing(card) and cards[card] == {targets[target]}

    return permitted


def reversible(history):
    seen, undone, result = set(), set(), set()
    for row in history:  # 倒序，已撤销的一对操作不再占用就诊。
        if row["status"] != "APPROVED" or row["id"] in undone:
            continue
        plan = json.loads(row["plan"])
        if plan["action"] == "UNDO":
            undone.add(plan["undo"])
        else:
            if seen.isdisjoint(plan["before"]):
                result.add(row["id"])
            seen.update(plan["before"])
    return result


def changes(ctl):
    return ctl.conn.execute("SELECT * FROM identity_changes WHERE tenant_id=? ORDER BY id DESC",
                            (ctl.tid,)).fetchall()


def public(plan):
    result = {k: v for k, v in plan.items() if k not in ("before", "after")}
    result["people"] = sorted(set(map(person, plan["before"].values())))
    result["moves"] = [{"episodeId": k, "from": person(h), "to": person(plan["after"][k])}
                       for k, h in plan["before"].items() if h != plan["after"][k]]
    return result


def real_visits(groups):
    return {h:rows for h,group in groups.items() if (rows:=[v for v in group if v["channel"]!="ASSET"])}


def alerts(groups, tid, history):
    """Only disclose pseudonymous indices and the reason to investigate."""
    result = [alert for alert, _ in case_alerts(groups, tid, history)]
    groups = real_visits(groups)
    active = reversible(history)
    confirmed = {json.loads(r["plan"]).get("alert") for r in history if r["id"] in active}
    names = defaultdict(set)

    def flag(ids, reason):
        refs = sorted(episode_id(tid, v["syxh"]) for h in ids for v in groups[h])
        case = sm3_hex(json.dumps([tid, sorted(ids), refs, reason]))
        if case not in confirmed:
            result.append({"key": case, "people": sorted(person(h) for h in ids), "reason": reason})

    for h, rows in groups.items():
        for v in rows:
            name = (v["pat_name"] or "").strip().casefold()
            if name and name not in ("未知", "未提供", "___") and v["birth_date"]:
                names[(name, v["birth_date"])].add(h)
        if any(len({v[f] for v in rows if v[f] not in ("", "未知", "未提供")}) > 1 for f in ("sex_name", "birth_date")):
            flag([h], "同一主索引的性别或出生日期不一致")
    for ids in names.values():
        if len(ids) > 1:
            flag(ids, "姓名与出生日期相同，主索引不同")
    return result


def conflicted(conn, tid, groups):
    history = conn.execute("SELECT * FROM identity_changes WHERE tenant_id=? ORDER BY id DESC", (tid,)).fetchall()
    return {p for case in alerts(groups, tid, history) for p in case["people"]}


def current(ctl):
    visits = ctl.conn.execute("SELECT * FROM raw_visits WHERE tenant_id=? ORDER BY id", (ctl.tid,)).fetchall()
    return assignments(ctl.conn, ctl.tid, visits)


def propose(ctl, body, history):
    all_groups, unresolved = current(ctl)
    groups = real_visits(all_groups)
    items = {person(h): h for h in groups}
    original = {episode_id(ctl.tid, v["syxh"]): h for h, rows in groups.items() for v in rows}
    action = body.get("action")
    version = ctl.release["version"]
    origin, alert = None, None
    case_review = False
    if action == "KEEP":
        alert = required_text(body, "case")
        match = next((c for c in alerts(all_groups, ctl.tid, history) if c["key"] == alert), None)
        if not match:
            raise RequestError(409, "待核对项已变化，请刷新")
        before = after = {k: v for k, v in original.items() if person(v) in match["people"]}
        if not before:
            raise RequestError(409, "独立资料没有可确认的就诊，请先核对来源")
        case_review = match["reason"] == CASE_REASON
    elif action == "UNDO":
        origin = body.get("changeId")
        row = next((r for r in history if r["id"] == origin and r["status"] == "APPROVED"), None)
        if not row or type(origin) is not int:
            raise RequestError(404, "未找到已通过的纠错")
        previous = json.loads(row["plan"])
        alert = previous.get("alert")
        case_review = previous.get("caseReview", False)
        before, after = previous["after"], previous["before"]
        if origin not in reversible(history):
            raise RequestError(409, "已撤销或存在后续纠错，请核对最新归属")
        scope = set(before.values()) | set(after.values())
        if {k: v for k, v in original.items() if v in scope} != before:
            raise RequestError(409, "患者已增加、移走或撤回就诊，请按当前关系重新核对")
    elif action in ("MERGE", "SPLIT"):
        source = items.get(required_text(body, "source"))
        if not source:
            raise RequestError(404, "本库没有该主索引")
        members = {k for k, v in original.items() if v == source}
        if action == "MERGE":
            target = items.get(required_text(body, "target"))
            if not target or target == source:
                raise RequestError(400, "请指定本库另一主索引")
            if any(original.get(e) == target for e in unresolved):
                raise RequestError(409, "不能合并到归属尚未核实的主索引")
            selected = members
        else:
            ids = body.get("episodeIds")
            if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
                raise RequestError(400, "请选择要拆出的就诊")
            selected = set(ids)
            if len(selected) != len(ids) or not (selected < members or selected == members <= unresolved):
                raise RequestError(400, "只能拆出同一主索引下的部分就诊")
            target = compute_patient_empi(f"SPLIT:{version}:{source}:{sorted(selected)}", ctl.tid)[1]
            if person(target) in items:
                raise RequestError(409, "目标标识已存在")
        before = {k: v for k, v in original.items() if v in (source, target)}
        after = {k: target if k in selected else v for k, v in before.items()}
    else:
        raise RequestError(400, "请选择合并、拆分或撤销")
    if any(r["status"] == "PENDING" and before.keys() & json.loads(r["plan"])["before"].keys() for r in history):
        raise RequestError(409, "相关患者已有待复核纠错")
    involved = set(before.values())
    people = [v for h in involved for v in groups[h]]
    warnings = []
    for field, label in (("sex_name", "性别"), ("birth_date", "出生日期")):
        if len({v[field] for v in people if v[field] not in ("", "未知", "未提供")}) > 1:
            warnings.append(label + "信息不一致")
    affected, overlap = 0, 0
    for raw, in ctl.conn.execute("SELECT splits_json FROM research_datasets WHERE tenant_id=?", (ctl.tid,)):
        splits = json.loads(raw)
        refs = splits.keys() & before.keys()
        if refs:
            affected += 1
            overlap += int(any(len({splits[k] for k in refs if after[k] == h}) > 1 for h in set(after.values())))
    if overlap:
        warnings.append(f"{overlap} 个版本将出现患者跨组，需重新分组后才能交付")
    return {"action": action, "alert": alert, "before": before, "after": after, "version": version, "undo": origin,
            **({"caseReview": True} if case_review else {}), "affected": affected, "warnings": warnings, "members": len(before)}


def handle(ctl, route, body):
    if ctl.actor.role == "VIEWER":
        raise RequestError(403, "无权访问身份纠错")
    actor, tid, conn = ctl.actor, ctl.tid, ctl.conn
    history = changes(ctl)
    if route == "GET /identity/alerts":
        return alerts(current(ctl)[0], tid, history)
    if route == "GET /identity":
        allowed = reversible(history)
        return [{"canUndo": actor.editor and r["id"] in allowed, **public(json.loads(r["plan"])), **{k: r[k] for k in ("id", "author", "reason", "submitted",
                 "status", "reviewer", "comment", "reviewed")}, "canReview": actor.reviewer and actor.id != r["author_id"]}
                for r in history]
    now = utc_now().isoformat()
    if route == "POST /identity/review":
        key, decision = body.get("id"), body.get("decision")
        row = next((r for r in history if r["id"] == key), None)
        if not row or type(key) is not int or row["status"] != "PENDING":
            raise RequestError(409, "纠错已处理或不存在")
        if not actor.reviewer or row["author_id"] == actor.id:
            raise RequestError(403, "必须由另一名审核人处理")
        if decision not in ("APPROVED", "REJECTED"):
            raise RequestError(400, "请选择通过或退回")
        plan = json.loads(row["plan"])
        if decision == "APPROVED":
            if ctl.space and not conn.execute("""SELECT 1 FROM project_members WHERE tenant_id=? AND user_id=?
                    AND duty IN ('OWNER','GOVERN')""",(tid,row["author_id"])).fetchone():
                raise RequestError(409,"发起人已无项目治理权限，请退回")
            if plan["version"] != ctl.release["version"]:
                raise RequestError(409, "科研库已变化，请退回并重新核对")
            if plan["warnings"] and body.get("acknowledged") is not True:
                raise RequestError(409, "请核对冲突与分组影响")
        conn.execute("""UPDATE identity_changes SET status=?,reviewer_id=?,reviewer=?,reviewed=?,comment=?
                     WHERE tenant_id=? AND id=?""", (decision, actor.id, actor.name, now, required_text(body, "comment", 2), tid, key))
        if decision=="APPROVED" and (plan["before"] != plan["after"] or plan.get("caseReview")):
            conn.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)", (tid, row["author_id"]))
            ctl.changed("/identity/review")
    elif route in ("POST /identity/preview", "POST /identity/submit") and actor.editor:
        plan = propose(ctl, body, history)
        token = sm3_hex(json.dumps([tid, actor.id, plan], sort_keys=True))
        if route.endswith("/preview"):
            return {**public(plan), "token": token}
        if body.get("token") != token:
            raise RequestError(409, "范围已变化，请重新预览")
        decision = "PENDING"
        key = conn.execute("""INSERT INTO identity_changes(tenant_id,plan,author_id,author,reason,submitted,status)
                            VALUES(?,?,?,?,?,?,?)""", (tid, json.dumps(plan), actor.id, actor.name,
                            required_text(body, "reason", 4), now, decision)).lastrowid
    else:
        raise RequestError(403, "无权执行此次纠错操作")
    ctl.audit("IDENTITY_" + decision, str(key), {"action": plan["action"], "members": plan["members"]})
    return {"id": key, "status": decision}
