"""Project column preview. Values stay in the browser. Inference returns suggestions only."""
from collections import Counter, defaultdict
import json
import re

from app import mapping_model as model
from app.batch_index import fingerprint
from app.governance import RequestError
from app.ingestion_service import DATES, FIELD_MAPS, preview_csv_headers_with_ai

TIME = "时间 日期 时点 time date dt ts"
CODE = "编码 代码 代号 code id"
MEANING = {
    "exam_date": TIME, "study_date": TIME, "doc_date": TIME,
    "admit_date": "入院 入住 入科 就诊 收治 admit admission start", "discharge_date": "出院 离院 disch discharge end",
    "dept_name": "科室 科别 department dept", "visit_type": "类型",
    "local_name": "项目 指标 名称 名 简称 中文名 检验 item test lab label name",
    "local_code": CODE, "val": "值 数值 定量 结果 报告值 amount num numeric result val value",
    "unit": "单位 unit units uom", "ref_range": "区间 范围 参考 range ref reference interval",
    "local_diag_name": "诊断 疾病 diag diagnosis", "local_diag_code": "诊断 疾病 diag diagnosis",
    "local_proc_name": "手术 proc procedure", "local_proc_code": "手术 proc procedure",
    "modality": "设备 模态 modality", "body_part": "部位 body part", "raw_series_desc": "序列 series desc description",
    "slice_count": "层数 帧数 count", "slice_thickness_mm": "层厚 thickness",
    "impression": "结论 印象 impression", "findings": "所见 findings finding",
    "raw_text": "正文 内容 text content",
}


# Only these business words can reach the model. Unknown fragments keep the entire column local.
WORDS = set(" ".join(MEANING.values()).split()) | set("""化验 检测 测定 报告 出具 签发 报出 项 明细 本院
院内 本地 原始 原 全称 实测 计量 扫描 主要 主 检查 影像 描述 文书 病历 病程 记录 书写 生成
assay measure measurement report chart event local visit primary study scan image slice note doc document""".split())
TOKEN = re.compile("|".join(sorted(WORDS, key=len, reverse=True)))
OPPOSITES = [(set(MEANING[a].split()), set(MEANING[b].split())) for a, b in (
    ("admit_date", "discharge_date"), ("local_diag_name", "local_proc_name"), ("findings", "impression"))]


def compatible(col, target):
    words = set(business_words(col))
    if not words.intersection(MEANING.get(target, "").split()):
        return False
    for suffix, hints in [("_date", TIME), ("_code", CODE),
                          ("unit", MEANING["unit"]), ("ref_range", MEANING["ref_range"])]:
        if target.endswith(suffix) != bool(words.intersection(hints.split())):
            return False
    return True


PROMPT = ("你是医院数据工程师。逐列找同义字段，从 targets 中选择含义最接近的英文键。"
          "时间和日期同类。找不到对应值时选 HOLD。"
          "只输出 JSON 对象，逐个保留 columns 的键，值只能选 targets 的英文键或 HOLD。"
          '格式示例 {"C1":"DATE_FIELD","C2":"HOLD"}。时间选 DATE_FIELD，出院时间为 discharge_date。'
          '示例按实际列调整，不能把原列名作为值。/no_think')


def business_words(header):
    compact = re.sub(r"[\s_.-]+", "", header.lower())
    compact = re.sub(r"^(his|lis|pacs|emr)", "", compact)
    words = TOKEN.findall(compact)
    if (not 0 < len(words) <= 6 or "".join(words) != compact or "id" in words and words != ["item", "id"]
            or any(a.intersection(words) and b.intersection(words) for a, b in OPPOSITES)):
        return []
    return words


def history(ctl, domain):
    """Use only explicit template columns actually imported into this project."""
    seen = defaultdict(Counter)
    rows = ctl.conn.execute("""SELECT manifest_json FROM import_batches b
        WHERE b.tenant_id=? AND instr(manifest_json,'"templateId"')
        AND (parsed_record_cnt>0 OR EXISTS (SELECT 1 FROM intake_holds h
            WHERE h.tenant_id=b.tenant_id AND h.batch_id=b.batch_id))""", (ctl.tid,))
    for raw, in rows:
        for file in json.loads(raw):
            for sheet in file.get("sheets", [file]):
                if sheet.get("templateId") and sheet.get("modality") == domain and sheet.get("rowCount"):
                    for target, col in sheet["fieldMapping"].items():
                        if target in MEANING:
                            seen[col][target] += 1
    return seen


def preview(ctl, headers, domain):
    domain = domain or preview_csv_headers_with_ai(headers)["detectedDomain"]
    fields, past = FIELD_MAPS[domain], history(ctl, domain)
    aliases = {alias.casefold(): k for k, values in fields.items() for alias in [k, *values]}
    hits = [aliases.get(h.casefold(), "") for h in headers]
    counts = Counter(hits)
    columns = []
    for col, exact in zip(headers, hits):
        known = past[col]
        row = dict(sourceColumn=col, targetField="", reason="")
        if len(known) > 1 or exact and known and exact not in known:
            row["reason"] = "历史模板与当前候选有冲突，需人工核对"
        elif exact and counts[exact] > 1:
            row["reason"] = f"多列对应 {exact}，请只选一列"
        elif exact:
            row.update(targetField=exact, reason="标准字段或内置别名")
        elif known:
            target, n = next(iter(known.items()))
            row.update(suggestion=target, reason=f"本项目已有 {n} 份表使用此映射")
        elif business_words(col):
            row.update(eligible=True, reason="可由本机模型核对")
        else:
            row["reason"] = "需人工核对，未交给模型"
        columns.append(row)
    return domain, columns


def prepare(ctl, body):
    if not ctl.space or not ctl.actor.editor:
        raise RequestError(403, "请由本项目治理人员核对字段")
    headers, domain = body.get("headers"), body.get("domain", "")
    if (set(body) - {"headers", "domain", "ask"} or not isinstance(headers, list) or not 1 <= len(headers) <= 512
            or any(not isinstance(h, str) or not h.strip() or h != h.strip() or len(h) > 128 for h in headers)
            or len(set(headers)) != len(headers) or not isinstance(domain, str) or domain and domain not in FIELD_MAPS):
        raise RequestError(400, "只接受不同的表头和业务域，请勿提交样例值")
    domain, columns = preview(ctl, headers, domain)
    cfg = model.status(ctl.tid)
    ctx = dict(domain=domain, columns=columns, model=cfg["model"] if cfg["mode"] == "local" else "",
               version=ctl.release["version"], actor=ctl.actor.id)
    if "ask" not in body:
        return dict(skip=True, context=ctx)
    indexes = body["ask"]
    if (not isinstance(indexes, list) or not 1 <= len(indexes) <= 6
            or any(type(i) is not int or not 0 <= i < len(columns) or not columns[i].get("eligible") for i in indexes)
            or len(set(indexes)) != len(indexes)):
        raise RequestError(400, "请重新选择最多 6 列待核对的业务表头")
    ctx["ask"] = indexes
    inputs = {f"C{i}": "".join(business_words(headers[i])) for i in indexes}
    targets = {k: "/".join(v[-3:]) for k, v in FIELD_MAPS[domain].items() if k in MEANING}
    if domain == "PACS":
        targets["impression"] += "/检查结论"
    prompt = PROMPT.replace("DATE_FIELD", DATES[domain])
    return model.job(ctl.tid, "fields", prompt, dict(domain=domain, targets=targets, columns=inputs), ctx, False)


def finish(ctl, task, answer):
    ctx = task["context"]
    domain, columns = ctx["domain"], ctx["columns"]
    result = dict(domain=domain, columns=columns, model=ctx["model"])
    if "skip" in task:
        return result
    chosen = answer.get("value", {})
    if set(chosen) != {f"C{i}" for i in ctx["ask"]}:
        chosen = {}
    used = Counter([c.get("suggestion") or c["targetField"] for c in columns] + list(chosen.values()))
    accepted = {}
    for i in ctx["ask"]:
        row = columns[i]
        key = chosen.get(f"C{i}")
        if not chosen:
            row["reason"] = answer.get("error") or "模型回答不完整，可重试"
            continue
        row["eligible"] = False
        if key not in FIELD_MAPS[domain] or used[key] > 1 or not compatible(row["sourceColumn"], key):
            row["reason"] = "模型保留或目标冲突，需人工核对"
        else:
            row.update(suggestion=key, reason="本机 AI 建议，需核对")
            accepted[str(i)] = key
    proof = fingerprint([domain, [c["sourceColumn"] for c in columns]])
    log = ctl.audit("FIELD_ASSIST", proof, dict(model=ctx["model"], domain=domain, version=ctx["version"],
                                               asked=ctx["ask"], suggestions=accepted))
    return dict(result, adviceId=log["auditId"], retry=not chosen)


def save(ctl, body, service):
    """Tie accepted suggestions to this user's preview without saving a sample row."""
    from app.ingestion_service import validated_mapping
    domain, rows = body.get("sourceDomain"), body.get("mappings")
    mapping = validated_mapping(domain, rows)
    proof = fingerprint([domain, list(mapping)])
    ids = {}
    for i, row in enumerate(rows):
        if "adviceId" not in row:
            continue
        key = row["adviceId"]
        if type(key) is not int or not 0 < key < 2**63:
            raise RequestError(400, "字段核对编号无效")
        if key not in ids:
            found = ctl.conn.execute("""SELECT diff_summary_json FROM audit_chain WHERE tenant_id=?
                AND action_code='FIELD_ASSIST' AND target_biz_id=? AND audit_id=?""", (ctl.tid, proof, key)).fetchone()
            ids[key] = json.loads(found[0]) if found else {}
        log = ids[key]
        if (log.get("actorId") != ctl.actor.id or log.get("version") != ctl.release["version"]
                or not row.get("targetField") or log["suggestions"].get(str(i)) != row["targetField"]):
            raise RequestError(409, "模型依据与本项目、表头或目标不符，请重新核对")
    return service.save_mapping_template(ctl.tid, body, strict=True)
