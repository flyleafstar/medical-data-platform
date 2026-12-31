"""国密 SM3 存证、临床文本去标识化、医学白名单保护与保距日期平移工具."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from typing import Any

MEDICAL_EPONYM_ALLOWLIST = [
    "帕金森病",
    "帕金森综合征",
    "阿司匹林肠溶片",
    "阿司匹林",
    "格拉斯哥昏迷评分",
    "格拉斯哥评分",
    "多普勒超声",
    "多普勒",
    "霍奇金淋巴瘤",
    "克罗恩病",
    "库欣综合征",
    "巴宾斯基征",
    "美托洛尔缓释片",
    "阿托伐他汀钙片",
    "二甲双胍缓释片",
    "达格列净片",
    "奥希替尼",
    "替格瑞洛",
]


def sm3_hex(data: str | bytes) -> str:
    """计算国密 SM3 摘要（OpenSSL 原生支持时使用标准 SM3，否则降级 SHA-256）."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    algo = "sm3" if "sm3" in hashlib.algorithms_available else "sha256"
    return hashlib.new(algo, raw).hexdigest().upper()


def now_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_date_str(val: str, fallback: str = "2026-11-10") -> str:
    raw = (val or "").strip()
    if not raw:
        return fallback
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", raw) or re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", raw)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return fallback
    return fallback


def shift_date_str(date_str: str, offset_days: int) -> str:
    norm = normalize_date_str(date_str, "")
    if not norm:
        return date_str
    try:
        base = dt.date.fromisoformat(norm)
        return (base + dt.timedelta(days=offset_days)).isoformat()
    except ValueError:
        return date_str


def patient_offset(digest: str) -> int:
    return -(35 + (int(digest[:4], 16) % 120))


def compute_patient_empi(identity_key: str, tenant_id: str) -> tuple[str, str, int]:
    """根据身份证或姓名+生日生成稳定伪匿名 PERSON_ID、SM3 摘要与统一保距日期偏移."""
    digest = sm3_hex(f"{tenant_id}|{identity_key.strip().upper()}")
    person_id = f"EMPI_{digest[:10]}"
    return person_id, digest[:32], patient_offset(digest)


def extract_plain_text_from_xml(raw_text: str) -> str:
    """不使用 xml.etree（规避环境缺 pyexpat），通过正则提取临床病历正文."""
    if not raw_text:
        return ""
    if "<Section" in raw_text:
        sections = re.findall(r"<Section[^>]*>(.*?)</Section>", raw_text, flags=re.DOTALL | re.IGNORECASE)
        if sections:
            cleaned = [re.sub(r"<[^>]+>", "", s).strip() for s in sections]
            return "\n".join(c for c in cleaned if c)
    if "<ClinicalDocument" in raw_text or "<Body>" in raw_text:
        no_header = re.sub(r"<Header>.*?</Header>", "", raw_text, flags=re.DOTALL | re.IGNORECASE)
        return re.sub(r"<[^>]+>", "", no_header).strip()
    return raw_text.strip()


def deidentify_clinical_text(
    raw_text: str,
    known_names: list[str] | None = None,
    date_offset_days: int = -97,
) -> dict[str, Any]:
    """执行 GB/T 39725 临床文本去标识化（身份证/手机号/姓名/住址/高龄泛化/日期平移 + 医学专名保护）."""
    plain = extract_plain_text_from_xml(raw_text)
    redactions: list[dict[str, str]] = []
    allowlist_hits = [term for term in MEDICAL_EPONYM_ALLOWLIST if term in plain]

    # 先用占位符保护医学专有名词，避免误伤人名
    protected_placeholders: dict[str, str] = {}
    working = plain
    for idx, term in enumerate(allowlist_hits):
        token = f"__MED_ALLOW_{idx}__"
        protected_placeholders[token] = term
        working = working.replace(term, token)

    def _sub(pattern: str, repl_fn, entity_type: str, text_in: str) -> str:
        def _inner(m: re.Match) -> str:
            orig = m.group(0)
            masked = repl_fn(m)
            if masked != orig:
                redactions.append({"type": entity_type, "raw": orig, "masked": masked})
            return masked

        return re.sub(pattern, _inner, text_in)

    # English lab reports, FHIR narratives and OCR with missing spaces. Use field
    # boundaries so that lab names, values and units survive the replacements.
    working = _sub(
        r"(?i)(report[ \t]*for)[ \t]*[^\r\n(\[]{1,120}(?=\([ \t]*(?:MRN|medical[ \t]*record))",
        lambda m: m.group(1) + " [NAME_REDACTED] ", "姓名", working,
    )
    working = _sub(
        r"(?i)(\bsubject[ \t]*:)[^\r\n\[]{1,128}?(?=[ \t]+(?:effective|issued|performer|encounter|result)[ \t]*:)",
        lambda m: m.group(1) + " [NAME_REDACTED]", "姓名", working,
    )
    working = _sub(
        r"(?i)\b(?:MRN|medical[ \t]+record[ \t]+(?:number|no\.?))(?:[ \t]*[:#：][ \t]*|[ \t]+)"
        r"[A-Z0-9][A-Z0-9./_-]{0,62}",
        lambda _: "[MRN_REDACTED]", "病历号", working,
    )
    # FHIR references can occur outside the subject field. Remove the identifier,
    # including a version suffix, without touching clinical terminology URLs.
    working = _sub(r"(?i)\b(?:Patient|Practitioner(?:Role)?|Encounter|Organization|ServiceRequest|"
                   r"Observation|DiagnosticReport|Specimen|Device|RelatedPerson|ImagingStudy|Media)"
                   r"/[a-z0-9_.-]+(?:/_history/[a-z0-9_.-]+)?",
                   lambda _: "[REFERENCE_REDACTED]", "病历引用", working)
    # GS1 UDI on implant cards: the production identifier can contain the device serial/lot.
    working = _sub(r"\(01\)[ \t]*\d{14}(?:[ \t]*\(\d{2,4}\)[ \t]*[A-Za-z0-9._/-]+)*",
                   lambda _: "[DEVICE_REDACTED]", "器械标识", working)
    working = _sub(r"(?i)signed[ \t]*:[ \t]*dr\.?[ \t]*[a-z][a-z.'’-]{0,79}(?:[ \t]+[a-z.'’-]+){0,3}",
                   lambda _: "signed: [NAME_REDACTED]", "姓名", working)
    working = _sub(r"\b(?:Dr|Ms|Mrs|Mr)\.?[ \t]+[A-Z][a-zA-Z'’-]+(?:[ \t]+[A-Z][a-z'’-]+){0,2}",
                   lambda _: "[NAME_REDACTED]", "姓名", working)
    working = _sub(r"(?i)\bfile://[^\r\n]+", lambda _: "[PATH_REDACTED]", "本地路径", working)

    # Avoid interpreting ambiguous numeric day/month order. ISO dates below
    # still receive the same per-patient offset as structured encounters.
    month = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    working = _sub(
        rf"(?i)(?<!\d)(?:\d{{1,2}}[-/ ]{month}[ ./-]*|\d{{1,2}}/\d{{1,2}}/|\b{month}[ \t]+\d{{1,2}},?[ \t]+)(?:19|20)\d{{2}}",
        lambda _: "[DATE_REDACTED]", "报告日期", working,
    )
    # 1. 18位身份证号
    working = _sub(
        r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)",
        lambda _m: "[ID_CARD_REDACTED]",
        "身份证号",
        working,
    )
    # 2. 11位手机号
    working = _sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", lambda _m: "[PHONE_REDACTED]", "联系电话", working)
    # 3. 详细门牌住址
    working = _sub(
        r"(?:北京市|上海市|天津市|重庆市|[\u4e00-\u9fa5]{2,5}省)?[\u4e00-\u9fa5]{2,6}(?:市|区|县)[\u4e00-\u9fa5]{1,8}(?:路|街|镇|乡|弄|巷|村)\d{1,5}[号弄]?(?:\d{1,4}[号室楼栋单元]*)*",
        lambda _m: "[ADDRESS_REDACTED]",
        "详细住址",
        working,
    )
    # 4. 已知患者/医生姓名
    for name in sorted({n.strip() for n in (known_names or []) if n and len(n.strip()) >= 2}, key=len, reverse=True):
        if name in working:
            redactions.append({"type": "姓名", "raw": name, "masked": "[NAME_REDACTED]"})
            working = working.replace(name, "[NAME_REDACTED]")

    # 5. 上下文启发式姓名（患者XXX / 医师：XXX）
    def _prefix_name_repl(m: re.Match) -> str:
        prefix, person = m.group(1), m.group(2)
        if person.startswith("[") or person.startswith("__MED_ALLOW_"):
            return m.group(0)
        redactions.append({"type": "姓名", "raw": person, "masked": "[NAME_REDACTED]"})
        return f"{prefix}[NAME_REDACTED]"

    working = re.sub(r"(患者|主管医师[：:]|主治医师[：:]|手术者[：:])([\u4e00-\u9fa5]{2,4})", _prefix_name_repl, working)

    working = _sub(r"((?:姓名|报告医师|审核医师|检查医师|签名|签字)\s*[:：]\s*)[\u4e00-\u9fff·]{2,8}",
                   lambda m: m[1] + "[NAME_REDACTED]", "姓名", working)
    working = _sub(r"((?:患者编号|检查号|申请单号|报告号|病历号|住院号|门诊号|影像号)\s*[:：]\s*)[a-zA-Z0-9_.-]+",
                   lambda m: m[1] + "[MRN_REDACTED]", "就诊编号", working)
    # 6. 高龄 >89 岁泛化为 90+岁（遵循 HIPAA / GB/T 39725 准标识符防重识别）
    def _age_repl(m: re.Match) -> str:
        val = int(m.group(1))
        if val >= 90:
            redactions.append({"type": "高龄泛化", "raw": m.group(0), "masked": "90+岁"})
            return "90+岁"
        return m.group(0)

    working = re.sub(r"(?<!\d)(\d{2,3})岁", _age_repl, working)

    # 7. 保距日期平移（YYYY-MM-DD / YYYY/MM/DD）
    working = _sub(
        r"(?<!\d)((?:19|20)\d{2}[-/]\d{1,2}[-/]\d{1,2})(?!\d)",
        lambda m: shift_date_str(m.group(1), date_offset_days),
        "日期平移",
        working,
    )

    # 还原白名单医学专有名词
    for token, term in protected_placeholders.items():
        working = working.replace(token, term)

    return {
        "deid_text": working,
        "redactions": redactions,
        "allowlist_protected": allowlist_hits,
    }
