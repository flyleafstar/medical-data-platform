"""华为昇腾 vLLM-Ascend 全栈 Qwen3 开源模型网关编排器.

封装医疗治理与多模态检索请求及轻量 HTTP 客户端（实际模型部署需另行验证）：
1. build_qwen3_emr_structuring_request: 基于 Qwen3-32B Guided JSON Schema 抽取结构化临床要素 + 四维语境。
2. build_qwen3_embedding_payload: 基于 Qwen3-Embedding-4B 指令感知提示词 + Matryoshka 1024维截断输出。
3. build_qwen3_rerank_payload: 基于 Qwen3-Reranker-4B 临床查询指令重排。
4. build_qwen3_nl2multimodal_plan_prompt: 将临床自然语言转化为跨 HIS+LIS+EMR+PACS (OMOP MI-CDM) 联合检索计划。
5. build_qwen3_vl_pdf_ocr_payload: 构造 Qwen3-VL 扫描病历/影像像素烧录文字识别多模态请求体。
6. VllmAscendClient: 标准库 HTTP 客户端与 jsonschema 返回校验（支持离线 transport 测试）。
"""

from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from jsonschema import Draft202012Validator

SUPPORTED_MODALITIES: tuple[str, ...] = ("HIS", "LIS", "EMR", "PACS")
_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

HttpTransport = Callable[
    [urllib.request.Request, float],
    tuple[int, Mapping[str, str], bytes],
]

# WS/T 445 电子病历后结构化强制约束 JSON Schema (供 vLLM-Ascend Guided Decoding 使用)
EMR_EXTRACTION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["entities", "laterality_summary", "clinical_stage"],
    "properties": {
        "laterality_summary": {
            "type": "string",
            "enum": ["LEFT", "RIGHT", "BILATERAL", "UNPAIRED"],
            "description": "主要病变或手术部位解剖侧别，用于跨模态HIS/PACS侧别冲突校验",
        },
        "clinical_stage": {
            "type": "string",
            "description": "肿瘤TNM分期、心功能分级或慢病分期，无则填空字符串",
        },
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "category", "assertion", "std_hint"],
                "properties": {
                    "text": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["疾病诊断", "症状体征", "手术操作", "药物名称", "剂量频次", "检验指标", "影像病灶特征"],
                    },
                    "assertion": {
                        "type": "string",
                        "enum": ["AFFIRMED", "NEGATED", "HISTORICAL", "FAMILY_HISTORY"],
                        "description": "临床四维语境消歧：患者现病阳性 / 否认阴性 / 既往史 / 家族史",
                    },
                    "std_hint": {"type": "string", "description": "推荐映射的ICD-10/ICD-9/LOINC标准名称提示"},
                },
            },
        },
    },
}


def build_qwen3_emr_structuring_request(
    deid_emr_text: str,
    model_name: str = "Qwen/Qwen3-32B-W8A8",
    enable_thinking: bool = False,
) -> dict[str, Any]:
    """构造发送至昇腾 vLLM-Ascend `/v1/chat/completions` 的 JSON Schema 约束抽取请求体.

    常规大批量病历抽取默认注入 `/no_think` 关闭长思维链以获取 3~5 倍吞吐加速；
    疑难多病种分期仲裁可设 enable_thinking=True。
    """
    mode_prefix = "" if enable_thinking else "/no_think\n"
    system_prompt = (
        f"{mode_prefix}你是三甲医院临床数据中心(CDR)后结构化治理引擎。"
        "请严格依据输入病历抽取医学实体、解剖侧别与临床四维语境(区分患者本人阳性、否认排除、既往史与家族史)，"
        "严禁编造原文未提及的信息。"
    )
    return {
        "model": model_name,
        "temperature": 0.0,
        "max_tokens": 2048,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": deid_emr_text},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "med_cdr_extraction",
                "strict": True,
                "schema": EMR_EXTRACTION_JSON_SCHEMA,
            },
        },
    }


def format_qwen3_instruction_query(task_instruction: str, user_query: str) -> str:
    """按照 Qwen3-Embedding / Qwen3-Reranker 官方指令模板格式化查询端文本."""
    return f"Instruct: {task_instruction}\nQuery: {user_query.strip()}"


def build_qwen3_embedding_payload(
    texts: list[str],
    is_query: bool = False,
    dimensions: int = 1024,
    model_name: str = "Qwen/Qwen3-Embedding-4B",
) -> dict[str, Any]:
    """构造 Qwen3-Embedding-4B 请求体（采用 Matryoshka 截断至 1024 维落库 Apache Doris）."""
    clinical_task = "给定临床科研检索描述，召回匹配相应疾病诊断、检验指标异常、手术干预及影像征象的患者病历记录"
    formatted = (
        [format_qwen3_instruction_query(clinical_task, t) for t in texts]
        if is_query
        else texts
    )
    return {
        "model": model_name,
        "input": formatted,
        "dimensions": dimensions,
        "encoding_format": "float",
    }


def build_qwen3_rerank_payload(
    user_query: str,
    candidate_docs: list[str],
    top_n: int = 10,
    model_name: str = "Qwen/Qwen3-Reranker-4B",
) -> dict[str, Any]:
    """构造 Qwen3-Reranker-4B 交叉注意力精排请求体."""
    instruction = "判断候选患者脱敏病历是否满足临床检索意图，注意剔除‘否认/未见/排除’或家族史假阳性记录"
    return {
        "model": model_name,
        "query": format_qwen3_instruction_query(instruction, user_query),
        "documents": candidate_docs,
        "top_n": top_n,
    }


# 跨 HIS + LIS + EMR + PACS 多模态自然语言检索计划 Guided JSON Schema (NL2Plan)
MULTIMODAL_SEARCH_PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "query_intent_summary",
        "target_modalities",
        "structured_filters",
        "semantic_queries",
        "negated_exclusions",
        "temporal_constraints",
    ],
    "properties": {
        "query_intent_summary": {
            "type": "string",
            "description": "对临床自然语言检索需求的一句话规范化临床意图摘要",
        },
        "target_modalities": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "string",
                "enum": list(SUPPORTED_MODALITIES),
            },
            "description": "本次联合检索需要参与召回或过滤的数据模态集合",
        },
        "structured_filters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["his", "lis", "pacs"],
            "properties": {
                "his": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "icd10_codes": {"type": "array", "items": {"type": "string"}},
                        "icd9_proc_codes": {"type": "array", "items": {"type": "string"}},
                        "dept_names": {"type": "array", "items": {"type": "string"}},
                        "visit_types": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": ["INPATIENT", "OUTPATIENT", "EMERGENCY"],
                            },
                        },
                        "gender": {
                            "type": "string",
                            "enum": ["ANY", "MALE", "FEMALE"],
                        },
                        "age_min": {"type": ["integer", "null"]},
                        "age_max": {"type": ["integer", "null"]},
                    },
                },
                "lis": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["item_name", "operator"],
                        "properties": {
                            "loinc_hint": {"type": "string"},
                            "item_name": {"type": "string"},
                            "operator": {
                                "type": "string",
                                "enum": [">", ">=", "<", "<=", "=", "BETWEEN", "CONTAINS"],
                            },
                            "value": {"type": ["number", "string", "null"]},
                            "value_upper": {"type": ["number", "null"]},
                            "unit": {"type": "string"},
                            "abnormal_flag": {
                                "type": "string",
                                "enum": ["ANY", "NORMAL", "HIGH", "LOW", "CRITICAL_PANIC"],
                            },
                        },
                    },
                },
                "pacs": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "modalities": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": ["CT", "MR", "DR", "DX", "US", "XA", "PT", "MG"],
                            },
                        },
                        "body_parts": {"type": "array", "items": {"type": "string"}},
                        "laterality": {
                            "type": "string",
                            "enum": ["ANY", "LEFT", "RIGHT", "BILATERAL", "UNPAIRED"],
                        },
                        "protocol_codes": {"type": "array", "items": {"type": "string"}},
                        "contrast_phase": {
                            "type": "string",
                            "enum": ["ANY", "NON_CONTRAST", "ARTERIAL", "VENOUS", "DELAYED"],
                        },
                        "max_slice_thickness_mm": {"type": ["number", "null"]},
                        "min_lesion_diameter_mm": {"type": ["number", "null"]},
                        "rads_grades": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
        },
        "semantic_queries": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "string"},
            "description": "面向 Qwen3-Embedding-4B / 倒排索引扩展的临床阳性语义召回短语",
        },
        "negated_exclusions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "明确排除的合并症、转移灶、禁忌症或阴性条件词串",
        },
        "temporal_constraints": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "anchor_event": {"type": "string"},
                "window_days_before": {"type": ["integer", "null"]},
                "window_days_after": {"type": ["integer", "null"]},
                "date_from": {"type": ["string", "null"]},
                "date_to": {"type": ["string", "null"]},
            },
        },
    },
}


# Qwen3-VL 医疗扫描 PDF 病历及 PACS 像素烧录隐私文字识别 Guided JSON Schema
VL_PDF_OCR_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "document_type",
        "full_text",
        "sections",
        "has_burned_in_phi",
        "detected_phi_texts",
        "low_confidence_spans",
    ],
    "properties": {
        "document_type": {
            "type": "string",
            "description": "识别确认的医疗文书或影像页面类型，如出院记录、病理报告、超声影像帧",
        },
        "full_text": {
            "type": "string",
            "description": "按自然阅读顺序完整转写的页面文字内容，模糊无法辨认处标注 [模糊]",
        },
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["heading", "content"],
                "properties": {
                    "heading": {"type": "string"},
                    "content": {"type": "string"},
                },
            },
            "description": "按临床章节或键值块切分后的结构化文本段落",
        },
        "has_burned_in_phi": {
            "type": "boolean",
            "description": "页面或影像像素中是否检出烧录的患者姓名、住院号、身份证号、医院名等隐私文字",
        },
        "detected_phi_texts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["category", "text", "region_hint"],
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": [
                            "PATIENT_NAME",
                            "PATIENT_ID",
                            "ID_CARD",
                            "PHONE",
                            "INSTITUTION",
                            "DATE_TIME",
                            "OTHER_PHI",
                        ],
                    },
                    "text": {"type": "string"},
                    "region_hint": {
                        "type": "string",
                        "enum": [
                            "TOP_LEFT",
                            "TOP_RIGHT",
                            "BOTTOM_LEFT",
                            "BOTTOM_RIGHT",
                            "HEADER",
                            "BODY",
                            "FOOTER",
                        ],
                    },
                },
            },
        },
        "low_confidence_spans": {
            "type": "array",
            "items": {"type": "string"},
            "description": "手写潦草、印章遮挡或低分辨率导致的低置信度片段列表",
        },
    },
}


def build_qwen3_nl2multimodal_plan_prompt(
    natural_query: str,
    available_modalities: Sequence[str] | None = None,
    *,
    model_name: str = "Qwen/Qwen3-32B-W8A8",
    enable_thinking: bool = False,
) -> dict[str, Any]:
    """构造发往 Qwen3-32B 的 Guided JSON Schema 请求体，将临床自然语言转化为 NL2Plan 检索计划.

    输出计划包含：
    - 结构化过滤条件（HIS 诊断手术/人口学 + LIS 检验指标阈值 + PACS 模态/部位/层厚/RADS）；
    - 语义召回短语（供 Qwen3-Embedding-4B 稠密检索与 Doris 中文倒排检索）；
    - 否定排除词（供四维语境过滤剔除否认/排除/家族史假阳性）。
    """
    cleaned_query = (natural_query or "").strip()
    if not cleaned_query:
        raise ValueError("natural_query must be a non-empty string")

    if available_modalities is None:
        modalities = list(SUPPORTED_MODALITIES)
    else:
        normalized: list[str] = []
        for mod in available_modalities:
            m = str(mod).strip().upper()
            if not m:
                continue
            if m not in SUPPORTED_MODALITIES:
                raise ValueError(
                    f"Unsupported modality {mod!r}; expected subset of {SUPPORTED_MODALITIES}"
                )
            if m not in normalized:
                normalized.append(m)
        if not normalized:
            raise ValueError("available_modalities must contain at least one valid modality")
        modalities = normalized

    schema = copy.deepcopy(MULTIMODAL_SEARCH_PLAN_JSON_SCHEMA)
    schema["properties"]["target_modalities"]["items"]["enum"] = modalities

    mode_prefix = "" if enable_thinking else "/no_think\n"
    system_prompt = (
        f"{mode_prefix}你是三甲医院全域多模态临床数据中心(OMOP CDM & MI-CDM)的检索计划规划器(NL2Plan)。"
        f"当前可用数据模态仅限：{', '.join(modalities)}。"
        "请将临床科研自然语言检索需求严格拆解为三部分：\n"
        "1. structured_filters：可下推至 Apache Doris 结构化列过滤的 HIS/LIS/PACS 条件；\n"
        "2. semantic_queries：用于 Qwen3-Embedding-4B 向量召回与中文倒排的阳性临床语义短语；\n"
        "3. negated_exclusions：从‘排除/否认/无/非’表述中提取的独立否定排除词，切勿混入阳性召回词。\n"
        "严禁编造查询未提及的诊断码或数值阈值。"
    )
    user_prompt = (
        f"可用模态：{', '.join(modalities)}\n"
        f"临床检索需求：{cleaned_query}"
    )

    return {
        "model": model_name,
        "temperature": 0.0,
        "max_tokens": 2048,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "med_multimodal_search_plan",
                "strict": True,
                "schema": schema,
            },
        },
    }


def build_qwen3_vl_pdf_ocr_payload(
    page_image_base64: str,
    doc_hint: str = "出院记录",
    model_name: str = "Qwen/Qwen3-VL-32B-Instruct",
    *,
    image_mime: str = "image/png",
    enable_thinking: bool = False,
) -> dict[str, Any]:
    """构造 Qwen3-VL 扫描病历 PDF / 影像像素烧录文字识别的多模态 `image_url` 请求体."""
    raw_b64 = (page_image_base64 or "").strip()
    if not raw_b64:
        raise ValueError("page_image_base64 must be a non-empty string")

    if raw_b64.startswith("data:"):
        data_url = raw_b64
    else:
        compact_b64 = "".join(raw_b64.split())
        data_url = f"data:{image_mime};base64,{compact_b64}"

    hint = (doc_hint or "医疗文档").strip()
    mode_prefix = "" if enable_thinking else "/no_think\n"
    system_prompt = (
        f"{mode_prefix}你是医院多模态数据治理平台的视觉文档识别(OCR)与隐私烧录核查引擎。"
        "请逐行忠实识别扫描病历或医学影像帧中的全部中文、英文、数字及检验单位，"
        "并重点核查图像四角/页眉/页脚是否存在烧录的患者姓名、住院号、证件号或机构名称等隐私文字。"
        "若因手写潦草或遮挡无法辨认，请在对应位置标注 [模糊]，严禁凭空补全。"
    )
    user_instruction = (
        f"文档/影像类型提示：{hint}。"
        "请按 JSON Schema 完整提取页面全文、分段结构化内容，以及检出的所有烧录隐私文字及位置区域。"
    )

    return {
        "model": model_name,
        "temperature": 0.0,
        "max_tokens": 4096,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_instruction},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "med_vl_pdf_ocr_result",
                "strict": True,
                "schema": copy.deepcopy(VL_PDF_OCR_JSON_SCHEMA),
            },
        },
    }


class VllmAscendError(RuntimeError):
    """vLLM-Ascend 推理网关 HTTP 或响应解析异常."""

    def __init__(
        self,
        message: str,
        *,
        endpoint: str = "",
        status_code: int | None = None,
        response_body: str = "",
    ) -> None:
        super().__init__(message)
        self.endpoint = endpoint
        self.status_code = status_code
        self.response_body = response_body


def _parse_chat_json_content(response_json: Mapping[str, Any]) -> dict[str, Any]:
    """从 OpenAI/vLLM `/v1/chat/completions` 响应中提取并解析结构化 JSON 内容."""
    try:
        content = response_json["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VllmAscendError(
            "Invalid chat completion response structure: missing choices[0].message.content",
            response_body=json.dumps(response_json, ensure_ascii=False),
        ) from exc

    if isinstance(content, dict):
        return content
    if not isinstance(content, str):
        raise VllmAscendError(f"Unsupported assistant content type: {type(content).__name__}")

    cleaned = _THINK_TAG_RE.sub("", content).strip()
    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise VllmAscendError(
            f"Failed to parse structured JSON from assistant content: {exc}",
            response_body=content,
        ) from exc
    if not isinstance(parsed, dict):
        raise VllmAscendError(
            f"Expected JSON object in assistant content, got {type(parsed).__name__}",
            response_body=content,
        )
    return parsed


def _validated_chat_json(
    response_json: Mapping[str, Any], schema: Mapping[str, Any]
) -> dict[str, Any]:
    """验证模型返回，而不是依赖提示词或推理端的 JSON 约束承诺。

    schema 来自本次请求，因此还会检查本次允许的数据模态。
    错误只报告字段路径与校验项，不把病历值写入异常消息。
    """
    parsed = _parse_chat_json_content(response_json)
    try:
        # Python JSON 默认允许 NaN/Infinity；这些不是可接受的标准 JSON 数值。
        json.dumps(parsed, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise VllmAscendError("Model result contains non-JSON or non-finite values") from exc
    Draft202012Validator.check_schema(schema)
    error = next(Draft202012Validator(schema).iter_errors(parsed), None)
    if error is not None:
        field_path = ".".join(str(part) for part in error.absolute_path)
        raise VllmAscendError(
            f"Model result failed schema validation at $.{field_path} ({error.validator})"
        )
    return parsed


class VllmAscendClient:
    """面向华为昇腾 vLLM-Ascend OpenAI 兼容端点的轻量标准库 HTTP 客户端.

    HTTP 使用 Python 标准库 `urllib.request`，结构化返回使用 jsonschema 校验。
    支持超时、Bearer Token，以及通过 `transport` 注入离线 Mock。
    """

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 30.0,
        transport: HttpTransport | None = None,
        default_headers: Mapping[str, str] | None = None,
    ) -> None:
        cleaned_url = (base_url or "").strip().rstrip("/")
        if not cleaned_url:
            raise ValueError("base_url must be a non-empty string")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0")

        self.base_url = cleaned_url
        self.api_key = api_key.strip() if api_key else None
        self.timeout_seconds = float(timeout_seconds)
        self.default_headers = dict(default_headers or {})
        self._transport = transport

    def _build_url(self, endpoint: str) -> str:
        path = endpoint if endpoint.startswith("/") else f"/{endpoint}"
        return f"{self.base_url}{path}"

    def _build_headers(self, extra_headers: Mapping[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        headers.update(self.default_headers)
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def _execute(
        self,
        method: str,
        endpoint: str,
        payload: Mapping[str, Any] | None = None,
        *,
        timeout_seconds: float | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self._build_url(endpoint)
        timeout = self.timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        if timeout <= 0:
            raise ValueError("timeout_seconds must be > 0")

        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        req = urllib.request.Request(
            url=url,
            data=data,
            headers=self._build_headers(extra_headers),
            method=method.upper(),
        )

        if self._transport is not None:
            try:
                status, resp_headers, body = self._transport(req, timeout)
            except Exception as exc:
                raise VllmAscendError(
                    f"Transport failure calling {endpoint}: {exc}",
                    endpoint=endpoint,
                ) from exc
            return int(status), dict(resp_headers), bytes(body)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", resp.getcode())
                resp_headers = dict(resp.headers.items())
                body = resp.read()
                return int(status), resp_headers, body
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            raise VllmAscendError(
                f"HTTP {exc.code} error calling {endpoint}: {exc.reason}",
                endpoint=endpoint,
                status_code=exc.code,
                response_body=err_body,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise VllmAscendError(
                f"Network error calling {endpoint}: {exc}",
                endpoint=endpoint,
            ) from exc

    def post_json(
        self,
        endpoint: str,
        payload: Mapping[str, Any],
        *,
        timeout_seconds: float | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """向指定端点发送 JSON POST 请求并解析 JSON 响应体."""
        status, _, body = self._execute(
            "POST",
            endpoint,
            payload=payload,
            timeout_seconds=timeout_seconds,
            extra_headers=extra_headers,
        )
        body_text = body.decode("utf-8", errors="replace")
        if not (200 <= status < 300):
            raise VllmAscendError(
                f"HTTP {status} error calling {endpoint}",
                endpoint=endpoint,
                status_code=status,
                response_body=body_text,
            )
        try:
            parsed = json.loads(body_text)
        except json.JSONDecodeError as exc:
            raise VllmAscendError(
                f"Invalid JSON response from {endpoint}: {exc}",
                endpoint=endpoint,
                status_code=status,
                response_body=body_text,
            ) from exc
        if not isinstance(parsed, dict):
            raise VllmAscendError(
                f"Expected JSON object response from {endpoint}, got {type(parsed).__name__}",
                endpoint=endpoint,
                status_code=status,
                response_body=body_text,
            )
        return parsed

    def health_check(self, *, timeout_seconds: float | None = None) -> bool:
        """探测 vLLM-Ascend `/health` 存活状态."""
        try:
            status, _, _ = self._execute("GET", "/health", timeout_seconds=timeout_seconds)
            return 200 <= status < 300
        except VllmAscendError:
            return False

    def chat_completions(
        self,
        payload: Mapping[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return self.post_json("/v1/chat/completions", payload, timeout_seconds=timeout_seconds)

    def embeddings(
        self,
        payload: Mapping[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return self.post_json("/v1/embeddings", payload, timeout_seconds=timeout_seconds)

    def rerank(
        self,
        payload: Mapping[str, Any],
        *,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        return self.post_json("/v1/rerank", payload, timeout_seconds=timeout_seconds)

    def extract_emr_structured(
        self,
        deid_emr_text: str,
        *,
        model_name: str = "Qwen/Qwen3-32B-W8A8",
        enable_thinking: bool = False,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """端到端调用 Qwen3-32B 完成脱敏病历后结构化 JSON 抽取并直接返回解析对象."""
        payload = build_qwen3_emr_structuring_request(
            deid_emr_text=deid_emr_text,
            model_name=model_name,
            enable_thinking=enable_thinking,
        )
        raw_resp = self.chat_completions(payload, timeout_seconds=timeout_seconds)
        return _validated_chat_json(raw_resp, payload["response_format"]["json_schema"]["schema"])

    def plan_multimodal_search(
        self,
        natural_query: str,
        available_modalities: Sequence[str] | None = None,
        *,
        model_name: str = "Qwen/Qwen3-32B-W8A8",
        enable_thinking: bool = False,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """端到端调用 Qwen3-32B 生成 NL2Plan 多模态检索计划并解析返回 JSON 对象."""
        payload = build_qwen3_nl2multimodal_plan_prompt(
            natural_query=natural_query,
            available_modalities=available_modalities,
            model_name=model_name,
            enable_thinking=enable_thinking,
        )
        raw_resp = self.chat_completions(payload, timeout_seconds=timeout_seconds)
        return _validated_chat_json(raw_resp, payload["response_format"]["json_schema"]["schema"])

    def ocr_medical_page(
        self,
        page_image_base64: str,
        doc_hint: str = "出院记录",
        *,
        model_name: str = "Qwen/Qwen3-VL-32B-Instruct",
        image_mime: str = "image/png",
        enable_thinking: bool = False,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """端到端调用 Qwen3-VL 完成医疗扫描页 OCR 与烧录隐私文字核查."""
        payload = build_qwen3_vl_pdf_ocr_payload(
            page_image_base64=page_image_base64,
            doc_hint=doc_hint,
            model_name=model_name,
            image_mime=image_mime,
            enable_thinking=enable_thinking,
        )
        raw_resp = self.chat_completions(payload, timeout_seconds=timeout_seconds)
        return _validated_chat_json(raw_resp, payload["response_format"]["json_schema"]["schema"])
