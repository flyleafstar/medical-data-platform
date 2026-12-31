"""Bounded Chinese quality instructions. No expressions or source codes go to the model."""
import json
import re

from app import mapping_model as model
from app.governance import RequestError, positive_int, required_text
from app.quality_checks import CHECKS, definition, supported

RESTRICTED = "该类资料未授权"

MISSING = r"(?:缺少|缺失|缺乏|缺|未填(?:写)?|没有|未提供|漏填|为空值|为空|空白|无|空)"
CHECK_TEXT = {
    "STD-LAB": r"(?:检验|化验|检验项目|检验结果)?(?:有效格式|有效)?loinc(?:标准)?(?:代码|编码|码)?",
    "STD-DIAG": r"(?:主诊断|诊断)?icd-?10(?:标准)?(?:代码|编码|码)?",
    "LAB-UNIT": r"(?:数值型|数值类|数值|定量)?(?:检验|化验)?(?:数值|结果)?(?:计量|报告)?单位",
    "LAB-VALUE": r"(?:检验|化验)?结果(?:或原表已隐藏)?",
    "STD-PACS": r"(?:影像|影像序列|pacs|检查|影像检查)协议(?:编码|码)?",
    "EMR-TEXT": r"(?:去标识|脱敏后)?(?:电子病历|病历|文书)(?:去标识|脱敏后)?正文",
    "LAB-RANGE": r"(?:检验)?(?:参考区间|参考范围|参考)?(?:下限(?:大于|高于|超过)上限|上限(?:小于|低于)下限|上下限(?:颠倒|倒置|反了))",
    "LAB-UCUM": r"(?:数值型)?(?:检验)?单位(?:未收录于|不在|未收录在)(?:本地)?ucum(?:对照|表)?",
    "PACS-TYPE": r"(?:影像)?设备类型(?:未收录于|不在|未收录在)(?:本地)?dicom(?:对照|表)?",
}
CODE = re.compile(r"(?:检验)?(?:原码|原编码|项目编号|项目编码)\s*(?:为|是|等于|[:：])?\s*([a-zA-Z0-9_.-]{1,32})(?![a-zA-Z0-9_.-])")
FILLER = re.compile(r"帮我|请|如果|当|若|出现|发现|检查|找出|筛查|只要|只对|对(?!照)|一条|生成|创建|规则|就|则|时|给出|进行|发出|提醒我|提醒|提示我|提示|告警|预警|的|中|[\s,，。！!：:]+")
PROMPT = ("你是医疗数据质控员。将一句话转为一个检查编号。只返回 JSON 对象，唯一字段 check。"
          "输出检查编号，不要生成程序代码。不确定选 HOLD。影像中协议或协议编码缺失只选 STD-PACS。"
          "仅设备类型与 DICOM 对照时才选 PACS-TYPE。\n"
          + "\n".join(f"{code} {label}" for code, (_, label, _) in CHECKS.items())
          + '\n示例：检验缺少 LOINC 时提示，返回 {"check":"STD-LAB"}。/no_think')


def parse(instruction):
    found = CODE.findall(instruction)
    sentence = CODE.sub("", instruction)
    # Match the entire instruction. Negative, compound or unknown qualifiers must not disappear.
    text = FILLER.sub("", sentence.lower())
    if len(found) <= 1 and not re.search(r"(?:不|勿|禁止|避免|无需|除了|排除|忽略)(?!在)", instruction):
        for base, subject in CHECK_TEXT.items():
            if base not in ("LAB-RANGE", "LAB-UCUM", "PACS-TYPE"):
                matches = any(re.fullmatch(subject, text[:m.start()] + text[m.end():]) for m in re.finditer(MISSING, text))
            else:
                matches = re.fullmatch(subject, text)
            if matches and (not found or CHECKS[base][0] == "LIS"):
                return base, found[0] if found else "", sentence
    raise RequestError(400, "请只描述一项支持的检查。多项、排除条件、阈值和写入动作请分开人工核对。")


def domain_allowed(code, fields):
    from app.qc_origin import DOMAIN
    domain = DOMAIN.get(definition(code)[0])
    return bool(fields.get(domain)) and (code != "CROSS-LATERALITY-001" or bool(fields.get("visits")))


def require_domain(ctl, code):
    from app.reports import scope_for
    if ctl.space and not domain_allowed(code, scope_for(ctl).get("fields", {})):
        raise RequestError(403, RESTRICTED)


def visible_codes(ctl, episodes=None, *, batches=None):
    from app.reports import scope_for
    from app.stage_fields import _day, visit_in_scope
    from app.stay_cohort import in_window

    scope = scope_for(ctl)
    if "localCode" not in scope.get("fields", {}).get("labs", ()):
        return set()
    if episodes is None:
        episodes = ctl.clinical_state()["episodes"]
    return {row["localCode"] for ep in episodes if visit_in_scope(ep, scope)
            for row in ep["lisDetails"] if (batches is None or row["batchId"] in batches)
            and in_window(_day(row.get("measureTimeShifted")), scope)}


def hidden_rules(ctl, codes, episodes=None, *, batches=None):
    """普通库沿用原权限。仅在项目确有原码规则时核对来源。"""
    scoped = {code for code in codes if "@" in code} if ctl.space else set()
    if not scoped:
        return set()
    allowed = visible_codes(ctl, episodes, batches=batches)
    return {code for code in scoped if code.partition("@")[2] not in allowed}


def local_code(ctl, base, local):
    if not isinstance(local, str) or not isinstance(base, str) or base not in CHECKS:
        raise RequestError(400, "请选择一项检查")
    code = base + ("@" + local if local else "")
    if not supported(code):
        raise RequestError(400, "仅检验可限定 1 至 32 位原码，请保留大小写")
    if local and local not in visible_codes(ctl):
        raise RequestError(400, "本项目未找到该检验原码，请核对大小写")
    require_domain(ctl, code)
    return code


def prepare(ctl, body):
    if not ctl.space or not ctl.actor.editor:
        raise RequestError(403, "请由项目治理人员起草规则")
    if set(body) != {"instruction"}:
        raise RequestError(400, "只接受一句质控要求")
    base, local, text = parse(required_text(body, "instruction", 3, 120))
    code = local_code(ctl, base, local)
    ctx = dict(code=code, actor=ctl.actor.id, version=ctl.release["version"])
    if model.status(ctl.tid)["mode"] != "local":
        return {"skip": True, "context": ctx}
    return model.job(ctl.tid, "quality_draft", PROMPT, text, ctx, False)


def finish(ctl, task, answer):
    code = task["context"]["code"]
    base, _, local = code.partition("@")
    if "value" in answer and answer["value"] != {"check": base}:
        ctl.audit("QUALITY_DRAFT_HELD", ctl.tid, {"model": task["model"]})
        return {"message": "模型与规则校验结果不一致，未生成草案。请手工选取条件。"}
    author = task["model"] if "value" in answer else ""
    source = "本机模型" if author else "本地模板"
    draft = dict(code=code, base=base, local=local, model=author, source=source, version=ctl.release["version"])
    log = ctl.audit("QUALITY_DRAFT", code, draft)
    return {**draft, "id": log["auditId"], "message": answer.get("error", "")}


def evidence(ctl, body, code, key, action):
    stamp = positive_int(body, key, 2**63 - 1)
    row = ctl.conn.execute("""SELECT diff_summary_json FROM audit_chain WHERE tenant_id=? AND target_biz_id=?
        AND audit_id=? AND action_code=?""", (ctl.tid, code, stamp, action)).fetchone()
    log = json.loads(row[0]) if row else {}
    if log.get("actorId") != ctl.actor.id or log.get("version") != ctl.release["version"]:
        raise RequestError(409, "请重新核对本人在当前项目、当前版本生成的规则")
    return log


def has_local_inputs(item):
    # 有关联原码但全缺上下限时，仍应允许预览「证据不足」。
    counts = item["coverage"]
    return counts["inputs"] > sum(counts["reasons"].get(k, {}).get("count", 0) for k in ("otherCode", "noCode"))


def trial(ctl, body, scan, *, show_restricted=False):
    if not ctl.actor.editor:
        raise RequestError(403, "请由治理人员试跑新规则")
    if set(body)=={"code","trialId"}:
        code = required_text(body,"code")
        trace = evidence(ctl, body, code, "trialId", "QUALITY_TRIAL")
        if not supported(code):
            raise RequestError(409, "该检查已变化，请重新试跑")
        report = scan(ctl,code)
        item = report["items"][0]
        if item.get("restricted"):
            # 仅本人重读可见占位，批次试跑等操作不能用它作依据。
            if show_restricted:
                return {"item": item}
            raise RequestError(403, RESTRICTED)
        if (item["proof"]!=trace["proof"] or item["pending"] or item["conflict"]
                or trace.get("origin") and trace["origin"] not in report["reusable"]):
            raise RequestError(409, "原试跑范围已变化，请重新核对")
        return dict(item=item,trialId=body["trialId"],source=trace["source"],model=trace["model"],origin=trace.get("origin"))
    if set(body) - {"base","local","draftId","origin"} or "origin" in body and "draftId" in body:
        raise RequestError(400, "只接受检查类型、检验原码和草案编号")
    code = local_code(ctl, body.get("base"), body.get("local", ""))
    draft = evidence(ctl, body, code, "draftId", "QUALITY_DRAFT") if "draftId" in body else {}
    report = scan(ctl, code)
    item = report["items"][0]
    if "origin" in body:
        origin = next((s for s in report["reusable"] if s == body["origin"]), None)
        if (not origin or any(type(body["origin"][k]) is not int for k in ("id","revision"))
                or not item["local"] or code == origin["code"]
                or not origin["code"].startswith(body["base"]+"@")):
            raise RequestError(409, "请选择当前项目中仍启用的同类规则，并填写另一个原码")
        draft = dict(source="复用已审规则", origin=origin)
    if item["conflict"]:
        raise RequestError(409, "已有重叠的全项目或原码规则，请先处理已启用或待复核的规则")
    if item["pending"] or item["enabled"] or item["severity"] == "BLOCKER":
        raise RequestError(409, "该规则已存在，请在检查列表中查看当前状态")
    if "@" in code and not has_local_inputs(item):
        raise RequestError(409, "该原码暂无已关联资料，请先完成来源核对")
    trace = dict(version=ctl.release["version"], edition=report["edition"], coverage=item["coverage"],
                 proof=item["proof"], draftId=body.get("draftId"),
                 source=draft.get("source", "人工选择"), model=draft.get("model", ""))
    if "origin" in draft:
        trace["origin"] = draft["origin"]
    log = ctl.audit("QUALITY_TRIAL", code, trace)
    return {"item": item, "trialId": log["auditId"], **trace}


def checked(ctl, body, item, reusable):
    trace = evidence(ctl, body, item["code"], "trialId", "QUALITY_TRIAL")
    if trace["proof"] != item["proof"] or body.get("severity", "WARNING") != "WARNING" or item["enabled"]:
        raise RequestError(409, "本次试跑仅能申请启用对应的提示规则")
    if trace.get("origin") and trace["origin"] not in reusable:
        raise RequestError(409, "原规则已变化，请重新选择并试跑")
    return {k: trace[k] for k in ("source", "model", "draftId", "origin") if k in trace}
