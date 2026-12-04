"""华为昇腾 vLLM-Ascend 全栈 Qwen3 开源模型网关编排器.

封装四大生产级医疗治理与多模态检索原语：
1. build_qwen3_emr_structuring_request: 基于 Qwen3-32B Guided JSON Schema 抽取结构化临床要素 + 四维语境。
2. build_qwen3_embedding_payload: 基于 Qwen3-Embedding-4B 指令感知提示词 + Matryoshka 1024维截断输出。
3. build_qwen3_rerank_payload: 基于 Qwen3-Reranker-4B 临床查询指令重排。
4. build_qwen3_nl2multimodal_plan_prompt: 将临床自然语言转化为跨 HIS+LIS+EMR+PACS (OMOP MI-CDM) 联合检索计划。
"""

from __future__ import annotations

from typing import Any

# WS/T 445 电子病历后结构化强制约束 JSON Schema (供 vLLM-Ascend Guided Decoding 使用)
EMR_EXTRACTION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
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
