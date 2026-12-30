"""医生多模态科研数据库全栈 HTTP 服务端（Python 3.14 标准库 + SQLite3 + SM3 审计链）."""

from __future__ import annotations

import argparse
import os
import signal
import threading
import uuid
import datetime as dt
import json
import mimetypes
import re
import sys
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.research_routes import ResearchRoutes, RequestError
from app.quality_checks import BUILTIN, ADVISORY, GENERAL, definition, supported
from app.crypto_utils import deidentify_clinical_text, now_str, sm3_hex  # noqa: E402
from app.dataset_service import (  # noqa: E402
    create_research_dataset,
    delete_research_dataset,
    get_research_dataset_detail,
    list_research_datasets,
)
from app.project_access import require_media  # noqa: E402
from app.db import ResearchDatabase, verify_pilot_binding  # noqa: E402
from app.slide_service import render_slide  # noqa: E402
from app.dicom_pathology_utils import build_pathology_slide_svg, resolve_uploaded_series_file  # noqa: E402
from app.fusion_service import (  # noqa: E402
    compute_tenant_multimodal_state,
    resolve_qc_issue_in_db,
    save_manual_fusion_link,
)
from app.ingestion_service import (  # noqa: E402
    FIELD_MAPS, validated_mapping,
    build_sample_research_zip,
    ingest_uploaded_files,
    preview_csv_headers_with_ai,
)
from app.dicom_viewer import get_or_build_series_dicom_bytes, get_pacs_series_viewer_metadata

mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/dicom", ".dcm")
from app.search_service import execute_multimodal_search  # noqa: E402
from app.seed import DEFAULT_TENANT_ID, ensure_default_workspaces_and_seed, seed_new_workspace_defaults  # noqa: E402

PROD_ROOT = BACKEND_DIR.parent
DEFAULT_FRONTEND_DIST = PROD_ROOT / "frontend-web" / "dist"


def parse_multipart_form_data(content_type: str, body: bytes) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """基于 Python 标准库 email.parser 解析 multipart/form-data（兼容 Python 3.14，不依赖已移除的 cgi）."""
    raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
    msg = BytesParser(policy=email_default_policy).parsebytes(raw_msg)
    fields: dict[str, str] = {}
    files: list[dict[str, Any]] = []
    if not msg.is_multipart():
        return fields, files
    for part in msg.iter_parts():
        disp_name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            files.append(
                {
                    "field": disp_name or "files",
                    "name": filename,
                    "relative_path": filename,
                    "bytes": payload,
                    "size": len(payload),
                }
            )
        elif disp_name:
            fields[disp_name] = payload.decode("utf-8", errors="replace")
    return fields, files


class ResearchPlatformService:
    """封装全平台核心业务逻辑，便于 HTTP Handler 与单元测试直接调用."""

    def __init__(self, db_path: Path, uploads_root: Path, master_key: bytes | None = None) -> None:
        self.db = ResearchDatabase(db_path=db_path, uploads_root=uploads_root, master_key=master_key)
        ensure_default_workspaces_and_seed(self.db)

    def _ensure_tenant_exists(self, tenant_id: str) -> str:
        tid = (tenant_id or DEFAULT_TENANT_ID).strip() or DEFAULT_TENANT_ID
        with self.db.session() as conn:
            row = conn.execute("SELECT tenant_id FROM workspaces WHERE tenant_id = ?", (tid,)).fetchone()
            if not row:
                raise RequestError(404, '科研库不存在，请重新选择')
        return tid

    def list_workspaces(self) -> list[dict[str, Any]]:
        with self.db.session() as conn:
            rows = conn.execute("""SELECT w.*,o.study FROM workspaces w LEFT JOIN oncology_sources o
                USING(tenant_id) ORDER BY created_at ASC""").fetchall()
            out = []
            for r in rows:
                tid = r["tenant_id"]
                if r["study"]:
                    v_cnt = conn.execute("SELECT COUNT(*) FROM oncology_patients WHERE tenant_id=?", (tid,)).fetchone()[0]
                else:
                    v_cnt = conn.execute("SELECT COUNT(*) FROM raw_visits WHERE tenant_id=?", (tid,)).fetchone()[0]
                ds_cnt = conn.execute("SELECT COUNT(*) FROM research_datasets WHERE tenant_id = ?", (tid,)).fetchone()[0]
                out.append(
                    {
                        "tenantId": tid,
                        "tenantCode": r["tenant_code"],
                        "oncologyStudy": r["study"],
                        "isSample": bool(r["is_sample"]),
                        "hospitalName": r["hospital_name"],
                        "deployMode": r["deploy_mode"],
                        "ownerName": r["owner_name"],
                        "description": r["description"],
                        "npuNodeSpec": r["npu_node_spec"],
                        "activeStatus": r["active_status"],
                        "caseCount": v_cnt,
                        "datasetCount": ds_cnt,
                        "createdAt": r["created_at"],
                    }
                )
            return out

    def create_workspace(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("hospitalName") or payload.get("name") or "").strip()
        if not name:
            raise ValueError("科研数据库名称不能为空")
        owner = str(payload.get("ownerName") or self.db.actor_name).strip()
        desc = str(payload.get("description") or "医生个人多模态科研数据库").strip()
        deploy_mode = str(payload.get("deployMode") or "LOCAL_RESEARCH_DB").strip()
        with_sample = bool(payload.get("withSampleCases", False))
        if with_sample:
            raise RequestError(400, "新建科研库默认为空，如需样例请切换到内置示例库")
        ts = now_str()
        tid = f"DOC_DB_{uuid.uuid4().hex[:16]}"
        code = str(payload.get("tenantCode") or f"DR-{tid[-4:]}").strip().upper()

        with self.db.session() as conn:
            conn.execute(
                """
                INSERT INTO workspaces (
                    tenant_id, tenant_code, hospital_name, deploy_mode, owner_name,
                    description, npu_node_spec, active_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                """,
                (tid, code, name, deploy_mode, owner, desc, "本地 SQLite 科研库 · 兼容 DM8/Doris + Qwen3", ts),
            )
            seed_new_workspace_defaults(conn, self.db, tid, with_sample_cases=with_sample)
            self.db.append_audit(conn, tid, "SYSTEM", "CREATE_RESEARCH_DB", tid, owner, {"name": name, "withSampleCases": with_sample})
        return next(w for w in self.list_workspaces() if w["tenantId"] == tid)

    def update_workspace(self, tenant_id: str, payload: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM workspaces WHERE tenant_id = ?", (tenant_id,)).fetchone()
            if not row:
                raise ValueError(f"工作空间不存在: {tenant_id}")
            name = str(payload.get("hospitalName") or row["hospital_name"]).strip()
            deploy_mode = str(payload.get("deployMode") or row["deploy_mode"]).strip()
            npu_spec = str(payload.get("npuNodeSpec") or row["npu_node_spec"]).strip()
            desc = str(payload.get("description") if payload.get("description") is not None else row["description"]).strip()
            values = name, deploy_mode, npu_spec, desc
            changed = values != (row["hospital_name"], row["deploy_mode"], row["npu_node_spec"], row["description"])
            if changed:
                conn.execute(
                    "UPDATE workspaces SET hospital_name=?, deploy_mode=?, npu_node_spec=?, description=? WHERE tenant_id=?",
                    (*values, tenant_id),
                )
            self.db.append_audit(conn, tenant_id, "SYSTEM", "UPDATE_WORKSPACE", tenant_id, "林主治医师",
                                 {"hospitalName": name, "deployMode": deploy_mode, "changed": changed})
        return next(w for w in self.list_workspaces() if w["tenantId"] == tenant_id), changed

    @staticmethod
    def mapping_templates(conn, tid):
        return [
            {
                "templateId": r["template_id"],
                "templateName": r["template_name"],
                "sourceDomain": r["source_domain"],
                "vendorTag": r["vendor_tag"],
                "mappings": [{**m, "sampleValue":""} for m in json.loads(r["mappings_json"] or "[]")],
                "createdBy": r["created_by"],
                "updatedAt": r["updated_at"],
            }
            for r in conn.execute("SELECT * FROM mapping_templates WHERE tenant_id = ? ORDER BY updated_at DESC", (tid,)).fetchall()
        ]

    def get_bootstrap_state(self, tenant_id: str, *, quality_only=False, computed_state=None) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        with self.db.session() as conn:
            fused = computed_state if computed_state is not None else compute_tenant_multimodal_state(conn, tid)
            conns = [
                {
                    "connId": r["conn_id"],
                    "channelType": r["channel_type"],
                    "sourceDomain": r["source_domain"],
                    "vendorProfile": r["vendor_profile"],
                    "engineType": r["engine_type"],
                    "syncMode": r["sync_mode"],
                    "cronExpr": r["cron_expr"],
                    "watermarkColumn": r["watermark_column"],
                    "lastWatermarkVal": r["last_watermark_val"],
                    "rateLimitQps": r["rate_limit_qps"],
                    "healthStatus": r["health_status"],
                    "updatedAt": r["updated_at"],
                }
                for r in conn.execute("SELECT * FROM datasources WHERE tenant_id = ? ORDER BY conn_id", (tid,)).fetchall()
            ]
            increments = {r[0]:json.loads(r[1]) for r in conn.execute(
                "SELECT run_id,summary FROM feed_runs WHERE tenant_id=? AND json_extract(summary,'$.status')='APPLIED'",(tid,))}
            batches = [
                {
                    "batchId": r["batch_id"],
                    "packageName": r["package_name"],
                    "sourceType": r["source_type"],
                    **({"increment":increments[r["batch_id"]]} if r["batch_id"] in increments else {}),
                    "sourceDept": r["source_dept"],
                    "storagePath": r["storage_path"],
                    "modalitiesIncluded": json.loads(r["modalities_json"] or "[]"),
                    "fileCount": r["file_count"],
                    "parsedRecordCnt": r["parsed_record_cnt"],
                    "hasForeignApplyNo": bool(r["has_foreign_apply_no"]),
                    "parseStatus": r["parse_status"],
                    "templateName": r["template_name"],
                    "manifest": json.loads(r["manifest_json"] or "[]"),
                    "unmappedColumns": json.loads(r["unmapped_json"] or "[]"),
                    "createdBy": r["created_by"],
                    "createdAt": r["created_at"],
                }
                for r in conn.execute("SELECT * FROM import_batches WHERE tenant_id = ? ORDER BY created_at DESC, rowid DESC", (tid,)).fetchall()
            ]
            for batch in batches:
                if batch["manifest"] and "gate" in batch["manifest"][0]:
                    batch["gate"] = batch["manifest"][0]["gate"]
            templates = self.mapping_templates(conn, tid)
            qc_rules = []
            issue_hit_map: dict[str, int] = {}
            for iss in fused["qcIssues"]:
                issue_hit_map[iss["ruleCode"]] = issue_hit_map.get(iss["ruleCode"], 0) + 1
            for r in conn.execute("SELECT * FROM qc_rules WHERE tenant_id = ? ORDER BY rule_code", (tid,)).fetchall():
                qc_rules.append(
                    {
                        "ruleCode": r["rule_code"],
                        "executable": r["rule_code"] in BUILTIN or
                                      (supported(r["rule_code"]) and r["engine_expr_type"] == "LOCAL"),
                        "targetDomain": r["target_domain"],
                        "dimension": r["dimension"],
                        "ruleName": r["rule_name"],
                        "engineExprType": r["engine_expr_type"],
                        "ruleExpression": r["rule_expression"],
                        "cleanOperatorCode": r["clean_operator_code"],
                        "severity": r["severity"],
                        "enabled": bool(r["enabled"]),
                        "hitCount": issue_hit_map.get(r["rule_code"], 0),
                        "updatedAt": r["updated_at"],
                    }
                )
            if quality_only:
                return {"tenantId": tid, "importBatches": batches, "qcRules": qc_rules, "qcIssues": fused["qcIssues"]}
            concepts = [
                {
                    "mapId": r["map_id"],
                    "domainId": r["domain_id"],
                    "vendorTag": r["vendor_tag"],
                    "localCode": r["local_code"],
                    "localTermRaw": r["local_term_raw"],
                    "stdVocabulary": r["std_vocabulary"],
                    "stdCode": r["std_code"],
                    "stdName": r["std_name"],
                    "qwenEmbedSim": r["qwen_embed_sim"],
                    "mapStatus": r["map_status"],
                    "reviewedBy": r["reviewed_by"] or None,
                    "updatedAt": r["updated_at"],
                }
                for r in conn.execute("SELECT * FROM concept_mappings WHERE tenant_id = ? ORDER BY updated_at DESC", (tid,)).fetchall()
            ]
            vaults = [
                {
                    "approvalId": r["approval_id"],
                    "personId": r["person_id"],
                    "purposeType": r["purpose_type"],
                    "reason": r["reason"],
                    "applicantId": r["applicant_id"],
                    "applicantDept": r["applicant_dept"],
                    "approver1Id": r["approver1_id"],
                    "approver1Decision": r["approver1_decision"],
                    "approver2Id": r["approver2_id"],
                    "approver2Decision": r["approver2_decision"],
                    "status": r["status"],
                    "sm3TicketHash": r["sm3_ticket_hash"],
                    "maskedTargetHint": r["masked_target_hint"],
                    "createdAt": r["created_at"],
                    "expiresAt": r["expires_at"],
                }
                for r in conn.execute("SELECT * FROM vault_approvals WHERE tenant_id = ? ORDER BY created_at DESC", (tid,)).fetchall()
            ]
            audits = [
                {
                    "auditId": r["audit_id"],
                    "tenantId": r["tenant_id"],
                    "moduleName": r["module_name"],
                    "actionCode": r["action_code"],
                    "targetBizId": r["target_biz_id"],
                    "operatorName": r["operator_name"],
                    "diffSummary": r["diff_summary_json"],
                    "prevSm3Hash": r["prev_sm3_hash"],
                    "currSm3Hash": r["curr_sm3_hash"],
                    "createdAt": r["created_at"],
                }
                for r in conn.execute("SELECT * FROM audit_chain WHERE tenant_id = ? ORDER BY audit_id DESC LIMIT 60", (tid,)).fetchall()
            ]

        datasets = list_research_datasets(self.db, tid)
        workspaces = self.list_workspaces()

        return {
            "tenantId": tid,
            "workspaces": workspaces,
            "connections": conns if tid == DEFAULT_TENANT_ID else [],
            "importBatches": batches,
            "mappingTemplates": templates,
            "targetFields": {domain: {name:"患者关联键" if name in ("id_card","pat_id_card") else aliases[-1]
                                      for name,aliases in fields.items()}
                             for domain, fields in FIELD_MAPS.items()},
            "episodes": fused["episodes"],
            "orphanRecords": fused["orphanRecords"],
            "fusionPolicies": fused["fusionPolicies"],
            "qcRules": qc_rules,
            "qcIssues": fused["qcIssues"],
            "conceptMappings": concepts,
            "empiRecords": fused["empiRecords"],
            "dicomDeidRecords": fused["dicomDeidRecords"],
            "vaultApprovals": vaults,
            "archiveRecords": fused["archiveRecords"],
            "datasets": datasets,
            "auditLogs": audits,
        }

    def trigger_channel_sync(self, tenant_id: str, conn_id: str, channel: str) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        with self.db.session() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM raw_visits WHERE tenant_id = ?", (tid,)).fetchone()[0] + 1
            syxh = f"SYNC_ZY202612{cnt:02d}"
            id_card = f"310108196306{cnt:02d}2118"
            conn.execute(
                """
                INSERT INTO raw_visits (
                    id, tenant_id, batch_id, syxh, channel, source_table, visit_type, zyhm,
                    pat_name, id_card, sex_name, birth_date, age, phone, address, dept_name,
                    admit_date, discharge_date, local_diag_code, local_diag_name, diag_laterality,
                    local_proc_code, local_proc_name, created_at
                ) VALUES (?, ?, 'SYNC_INCREMENTAL', ?, ?, 'DWD_HIS_ZY_BRSYK', 'INPATIENT', ?, '顾明华', ?, '男', '1963-06-15', 63, '13811223344', '上海市浦东新区张杨路800号', '胸外科', '2026-12-10', '2026-12-17', 'WN_TH_009', '右肺上叶恶性肿瘤', 'RIGHT', 'WN_OP_511', '胸腔镜下右肺上叶切除术', ?)
                """,
                (f"V_SYNC_{cnt:03d}", tid, syxh, channel or "MIDDLE_PLATFORM", f"ZY99{cnt:04d}", id_card, ts),
            )
            conn.execute(
                "UPDATE datasources SET last_watermark_val = ?, updated_at = ?, health_status = 'ONLINE' WHERE tenant_id = ? AND conn_id = ?",
                (ts, ts, tid, conn_id),
            )
            self.db.append_audit(conn, tid, "INGESTION", "CHANNEL_INCREMENTAL_SYNC", conn_id or syxh, "林主治医师", {"syxh": syxh, "channel": channel})
        return {"stagedCount": 1, "newSyxh": syxh}

    def save_mapping_template(self, tenant_id: str, payload: dict[str, Any], *, strict=False) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        tpl_id = "TPL_" + uuid.uuid4().hex
        name = str(payload.get("templateName") or "").strip()
        domain = str(payload.get("sourceDomain") or "").strip().upper()
        vendor = str(payload.get("vendorTag") or "本地").strip()
        if not name or len(name)>100 or payload.get("templateId"):
            raise ValueError("请填写模板名称并另存新版本，已使用的模板不可覆盖")
        fields = validated_mapping(domain, payload.get("mappings"))
        mappings = [{"sourceColumn":src,"targetField":target,"sampleValue":"","autoMatched":False}
                    for src, target in fields.items()]
        if strict:
            mappings[0]["strict"] = True
            for item, raw in zip(mappings, payload["mappings"]):
                if raw.get("adviceId"):
                    item["adviceId"] = raw["adviceId"]
        with self.db.session() as conn:
            conn.execute("""INSERT INTO mapping_templates (template_id,tenant_id,template_name,source_domain,
                vendor_tag,mappings_json,created_by,updated_at) VALUES (?,?,?,?,?,?,?,?)""",
                (tpl_id,tid,name,domain,vendor,json.dumps(mappings,ensure_ascii=False),self.db.actor_name,ts))
            self.db.append_audit(conn, tid, "INGESTION", "SAVE_MAPPING_TEMPLATE", tpl_id, self.db.actor_name,
                                 {"domain":domain,"columns":sum(bool(v) for v in fields.values()),
                                  "suggestions":[m["adviceId"] for m in mappings if "adviceId" in m]})
        return {
            "templateId": tpl_id,
            "templateName": name,
            "sourceDomain": domain,
            "vendorTag": vendor,
            "mappings": mappings,
            "createdBy": self.db.actor_name,
            "updatedAt": ts,
        }

    def save_qc_rule(self, tenant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        code, enabled = payload.get("ruleCode"), payload.get("enabled")
        if not isinstance(enabled, bool) or not isinstance(code, str):
            raise ValueError("请指定规则与启用状态")
        with self.db.session() as conn:
            if (code in GENERAL or code in ADVISORY or "@" in code) and not conn.execute(
                    "SELECT 1 FROM project_spaces WHERE tenant_id=?", (tid,)).fetchone():
                raise RequestError(403, "此检查需要在独立项目内送审")
            row = conn.execute("SELECT * FROM qc_rules WHERE tenant_id=? AND rule_code=?", (tid,code)).fetchone()
            if row:
                if code not in BUILTIN and (not supported(code) or row["engine_expr_type"] != "LOCAL"):
                    raise ValueError("该历史规则仅保存了配置，暂不支持执行")
                if "expectedVersion" in payload:
                    raise RequestError(409, "此检查已配置，请在列表操作")
                if bool(row["enabled"]) == enabled:
                    raise RequestError(409, "启用状态已经变化，请刷新规则列表")
                if not enabled and any(i["ruleCode"]==code and i["status"]=="QUARANTINED"
                                       for i in compute_tenant_multimodal_state(conn, tid)["qcIssues"]):
                    raise RequestError(409, "请先核对并重新打开本规则下的隔离工单")
                conn.execute("UPDATE qc_rules SET enabled=?,updated_at=? WHERE tenant_id=? AND rule_code=?",
                             (enabled,ts,tid,code))
                severity = row["severity"]
            else:
                severity = payload.get("severity")
                if not supported(code) or severity not in ("WARNING","BLOCKER") or (
                        "@" in code or code in GENERAL or code in ADVISORY) and severity != "WARNING":
                    raise ValueError("请选择支持的本地质控检查和级别")
                version = conn.execute("SELECT version FROM workspace_releases WHERE tenant_id=?", (tid,)).fetchone()
                if not version or version[0] != payload.get("expectedVersion"):
                    raise RequestError(409, "科研库已更新，请重新预检后确认")
                domain, name = definition(code)
                base = code.partition("@")[0]
                dimension = "规范性" if base.startswith("STD-") or base in ADVISORY else "合理性" if base=="LAB-RANGE" else "完整性"
                if code in GENERAL:
                    dimension = GENERAL[code].category
                conn.execute("""INSERT INTO qc_rules (rule_code,tenant_id,target_domain,dimension,rule_name,
                    engine_expr_type,rule_expression,clean_operator_code,severity,enabled,updated_at)
                    VALUES (?,?,?,?,?,'LOCAL',?,'CHECK_SOURCE',?,?,?)""",
                    (code,tid,domain,dimension,name,code,severity,enabled,ts))
            self.db.append_audit(conn, tid, "QUALITY", "SAVE_QC_RULE", code, self.db.actor_name,
                                 {"enabled":enabled, "severity":severity})
        return {"ruleCode":code, "enabled":enabled}

    def save_fusion_policy(self, tenant_id: str, payload: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        pid = str(payload.get("policyId") or "").strip()
        with self.db.session() as conn:
            previous = conn.execute("SELECT * FROM fusion_policies WHERE policy_id=?", (pid,)).fetchone() if pid else None
            pid = pid or "POL_" + uuid.uuid4().hex
            if previous and previous["tenant_id"] != tid:
                raise ValueError("当前项目找不到该融合策略")
            for key in ("lisWindowPreDays","lisWindowPostDays","pacsWindowPreDays","pacsWindowPostDays","pathologyPostDays"):
                if key in payload and (type(payload[key]) != int or not 0 <= payload[key] <= 180):
                    raise ValueError("融合窗口须为 0 至 180 天的整数")
            fields = dict(
                episode_type=str(payload.get("episodeType") or "自定义专病融合策略"),
                anchor_event_domain=str(payload.get("anchorEventDomain") or "ADMISSION"),
                lis_pre_days=payload.get("lisWindowPreDays", 14),
                lis_post_days=payload.get("lisWindowPostDays", 7),
                pacs_pre_days=payload.get("pacsWindowPreDays", 30),
                pacs_post_days=payload.get("pacsWindowPostDays", 7),
                pathology_post_days=payload.get("pathologyPostDays", 30),
                priority_exact_key=int(bool(payload.get("priorityExactKey", True))),
                dept_match_hint=str(payload.get("deptMatchHint") or ""),
            )
            changed = not previous or any(previous[k] != v for k, v in fields.items())
            if changed:
                # 列名只来自上面的固定字段。原样保存时保留快照所引用的策略时间。
                fields["updated_at"] = ts
                if previous:
                    assignments = ",".join(f"{k}=?" for k in fields)
                    conn.execute(f"UPDATE fusion_policies SET {assignments} WHERE policy_id=? AND tenant_id=?",
                                 (*fields.values(), pid, tid))
                else:
                    conn.execute(f"INSERT INTO fusion_policies(policy_id,tenant_id,{','.join(fields)}) "
                                 f"VALUES(?,?,{','.join('?' for _ in fields)})", (pid, tid, *fields.values()))
            self.db.append_audit(conn, tid, "FUSION", "SAVE_FUSION_POLICY", pid, "林主治医师", {**payload, "changed": changed})
            return compute_tenant_multimodal_state(conn, tid)["fusionPolicies"], changed

    def execute_fusion(self, tenant_id: str) -> dict[str, Any]:
        """按已保存的各病种策略重算。只有 save_fusion_policy 可修改时间窗。"""
        tid = self._ensure_tenant_exists(tenant_id)
        with self.db.session() as conn:
            state = compute_tenant_multimodal_state(conn, tid)
            self.db.append_audit(conn, tid, "FUSION", "EXECUTE_TEMPORAL_FUSION", tid, "本地操作员",
                                 {"policyIds": [p["policyId"] for p in state["fusionPolicies"]],
                                  "episodes": len(state["episodes"])})
            return state

    def handle_vault_action(self, tenant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        action = str(payload.get("action") or "CREATE").upper()
        ts = now_str()
        exp = (dt.datetime.now() + dt.timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        with self.db.session() as conn:
            if action == "CREATE":
                pid = str(payload.get("personId") or "").strip()
                reason = str(payload.get("reason") or "").strip()
                if not pid or not reason:
                    raise ValueError("患者伪匿名 ID 与调阅事由不能为空")
                cnt = conn.execute("SELECT COUNT(*) FROM vault_approvals WHERE tenant_id = ?", (tid,)).fetchone()[0] + 1
                aid = f"VLT_{ts[:10].replace('-', '')}_{cnt:03d}"
                ticket = sm3_hex(f"{aid}|{pid}|{ts}")[:24]
                conn.execute(
                    """
                    INSERT INTO vault_approvals (
                        approval_id, tenant_id, person_id, purpose_type, reason, applicant_id, applicant_dept,
                        approver1_id, approver1_decision, approver2_id, approver2_decision,
                        status, sm3_ticket_hash, masked_target_hint, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, '伦理委员会 · 李主任', 'PENDING', '信息安全科 · 王科长', 'PENDING', 'PENDING_FIRST', ?, ?, ?, ?)
                    """,
                    (
                        aid, tid, pid, payload.get("purposeType", "CRITICAL_CALLBACK"), reason,
                        payload.get("operatorId", "林主治医师"), payload.get("applicantDept", "胸外科"),
                        ticket, f"{pid} (脱敏待双审)", ts, exp,
                    ),
                )
                self.db.append_audit(conn, tid, "PRIVACY", "VAULT_CREATE", aid, payload.get("operatorId", "林主治医师"), {"personId": pid, "reason": reason})
            else:
                aid = str(payload.get("approvalId") or "").strip()
                row = conn.execute("SELECT * FROM vault_approvals WHERE tenant_id = ? AND approval_id = ?", (tid, aid)).fetchone()
                if not row:
                    raise ValueError(f"审批单不存在: {aid}")
                if action == "APPROVE_FIRST":
                    conn.execute("UPDATE vault_approvals SET approver1_decision = 'APPROVED', status = 'PENDING_SECOND' WHERE tenant_id = ? AND approval_id = ?", (tid, aid))
                elif action == "APPROVE_SECOND":
                    conn.execute("UPDATE vault_approvals SET approver2_decision = 'APPROVED', status = 'APPROVED' WHERE tenant_id = ? AND approval_id = ?", (tid, aid))
                elif action == "REJECT":
                    col = "approver1_decision" if row["status"] == "PENDING_FIRST" else "approver2_decision"
                    conn.execute(f"UPDATE vault_approvals SET {col} = 'REJECTED', status = 'REJECTED' WHERE tenant_id = ? AND approval_id = ?", (tid, aid))
                self.db.append_audit(conn, tid, "PRIVACY", f"VAULT_{action}", aid, payload.get("operatorId", "审批员"), {"action": action})
            row = conn.execute("SELECT * FROM vault_approvals WHERE tenant_id = ? AND approval_id = ?", (tid, aid)).fetchone()
            return {
                "approvalId": row["approval_id"],
                "personId": row["person_id"],
                "purposeType": row["purpose_type"],
                "reason": row["reason"],
                "applicantId": row["applicant_id"],
                "applicantDept": row["applicant_dept"],
                "approver1Id": row["approver1_id"],
                "approver1Decision": row["approver1_decision"],
                "approver2Id": row["approver2_id"],
                "approver2Decision": row["approver2_decision"],
                "status": row["status"],
                "sm3TicketHash": row["sm3_ticket_hash"],
                "maskedTargetHint": row["masked_target_hint"],
                "createdAt": row["created_at"],
                "expiresAt": row["expires_at"],
            }

    def review_empi(self, tenant_id: str, person_id: str, review_status: str) -> list[dict[str, Any]]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        with self.db.session() as conn:
            conn.execute(
                """
                INSERT INTO empi_reviews (person_id, tenant_id, review_status, reviewed_by, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id, person_id) DO UPDATE SET review_status = excluded.review_status, reviewed_by=excluded.reviewed_by, updated_at = excluded.updated_at
                """,
                (person_id, tid, review_status, self.db.actor_name, ts),
            )
            self.db.append_audit(conn, tid, "PRIVACY", "EMPI_REVIEW", person_id, "林主治医师", {"reviewStatus": review_status})
            return compute_tenant_multimodal_state(conn, tid)["empiRecords"]

    def commit_archive(self, tenant_id: str, episode_ids: list[str], operator: str = "林主治医师") -> list[dict[str, Any]]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        created: list[dict[str, Any]] = []
        with self.db.session() as conn:
            state = compute_tenant_multimodal_state(conn, tid)
            ep_map = {e["episodeId"]: e for e in state["episodes"]}

            for eid in episode_ids:
                ep = ep_map.get(eid)
                if not ep or ep["crossModalQcStatus"] != "PASS" or ep.get("archiveNo"):
                    raise ValueError("请选择当前科研库中已通过质控且尚未归档的事件")
                if any(not p["pixelDeidVerified"] for p in ep["pacsSeriesList"]):
                    raise ValueError("影像像素尚未核验，当前事件不能标记为已脱敏归档")
                prev_ver = conn.execute(
                    "SELECT COALESCE(MAX(version_no), 0) FROM archive_ledger WHERE tenant_id = ? AND episode_id = ?",
                    (tid, eid),
                ).fetchone()[0]
                arc_no = f"ARC-{uuid.uuid4().hex}"
                cert = sm3_hex(f"{arc_no}|{eid}|{ep['personId']}|{ts}")[:24]
                mask = "+".join(ep["modalitiesBitmap"])
                conn.execute(
                    """
                    INSERT INTO archive_ledger (
                        archive_no, tenant_id, episode_id, person_id, primary_icd10_name, modalities_mask,
                        gate_deid_pass, gate_qc_pass, gate_std_pass, gate_fusion_pass,
                        sm3_cert_hash, status, revoke_reason, version_no, archived_at, archived_by
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, 1, 1, 1, ?, 'ARCHIVED', '', ?, ?, ?)
                    """,
                    (arc_no, tid, eid, ep["personId"], ep["primaryIcd10Name"], mask, cert, prev_ver + 1, ts, operator),
                )
                created.append(
                    {
                        "archiveNo": arc_no,
                        "episodeId": eid,
                        "personId": ep["personId"],
                        "primaryIcd10Name": ep["primaryIcd10Name"],
                        "modalitiesMask": mask,
                        "gateDeidPass": True,
                        "gateQcPass": True,
                        "gateStdPass": True,
                        "gateFusionPass": True,
                        "sm3CertHash": cert,
                        "status": "ARCHIVED",
                        "versionNo": prev_ver + 1,
                        "archivedAt": ts,
                        "archivedBy": operator,
                    }
                )
            if created:
                self.db.append_audit(conn, tid, "ARCHIVE", "COMMIT_ARCHIVE", f"BATCH({len(created)})", operator, {"archiveNos": [c["archiveNo"] for c in created]})
        return created

    def revoke_archive(self, tenant_id: str, archive_no: str, reason: str, operator: str = "林主治医师") -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM archive_ledger WHERE tenant_id = ? AND archive_no = ?", (tid, archive_no)).fetchone()
            if not row:
                raise ValueError(f"归档凭证不存在: {archive_no}")
            conn.execute(
                "UPDATE archive_ledger SET status = 'REVOKED', revoke_reason = ? WHERE tenant_id = ? AND archive_no = ?",
                (reason or "临床科研复核撤回", tid, archive_no),
            )
            self.db.append_audit(conn, tid, "ARCHIVE", "REVOKE_ARCHIVE", archive_no, operator, {"reason": reason})
            updated = conn.execute("SELECT * FROM archive_ledger WHERE tenant_id = ? AND archive_no = ?", (tid, archive_no)).fetchone()
            return {
                "archiveNo": updated["archive_no"],
                "episodeId": updated["episode_id"],
                "personId": updated["person_id"],
                "primaryIcd10Name": updated["primary_icd10_name"],
                "modalitiesMask": updated["modalities_mask"],
                "gateDeidPass": bool(updated["gate_deid_pass"]),
                "gateQcPass": bool(updated["gate_qc_pass"]),
                "gateStdPass": bool(updated["gate_std_pass"]),
                "gateFusionPass": bool(updated["gate_fusion_pass"]),
                "sm3CertHash": updated["sm3_cert_hash"],
                "status": updated["status"],
                "revokeReason": updated["revoke_reason"],
                "versionNo": updated["version_no"],
                "archivedAt": updated["archived_at"],
                "archivedBy": updated["archived_by"],
            }

    def verify_audit_chain(self, tenant_id: str) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        with self.db.session() as conn:
            rows = conn.execute("SELECT * FROM audit_chain WHERE tenant_id = ? ORDER BY audit_id ASC", (tid,)).fetchall()
        expected_prev = "0" * 64
        broken_ids: list[int] = []
        for r in rows:
            recomputed = sm3_hex(
                f"{r['prev_sm3_hash']}|{r['tenant_id']}|{r['module_name']}|{r['action_code']}|{r['target_biz_id']}|{r['diff_summary_json']}|{r['created_at']}"
            )
            if r["prev_sm3_hash"] != expected_prev or r["curr_sm3_hash"] != recomputed:
                broken_ids.append(r["audit_id"])
            expected_prev = r["curr_sm3_hash"]
        return {"valid": len(broken_ids) == 0, "checkedCount": len(rows), "brokenAuditIds": broken_ids}


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    # 等在途写入事务提交或回滚后才退出。
    daemon_threads = False
    block_on_close = True


def make_request_handler(service: ResearchPlatformService, gateway_token: str):
    if not gateway_token or len(gateway_token) < 32:
        raise RuntimeError("科研服务只能由工作台网关启动")

    class PlatformHTTPHandler(ResearchRoutes, BaseHTTPRequestHandler):
        gateway_secret = gateway_token.encode("utf-8")
        timeout = 60

        def log_message(self, fmt, *args):
            # URL 可能带有病历标识，不写入访问日志。
            pass

        def log_error(self, fmt, *args):
            print("Research API:", fmt % args, file=sys.stderr, flush=True)

        def _route_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            tid = self._tenant_id()
            if path == "/api/v1/ingestion/sample-zip":
                self._send_download(build_sample_research_zip(), "doctor_multimodal_sample.zip", "application/zip")
                return
            if path == "/api/v1/ingestion/mapping-templates":
                self._send_envelope(service.mapping_templates(self.conn, tid))
                return
            if path == "/api/v1/ingestion/batches":
                self._send_envelope(self._read_state()["importBatches"])
                return
            m = re.fullmatch(r"/api/v1/ingestion/batches/([^/]+)", path)
            if m:
                bid = unquote(m.group(1))
                found = next((b for b in self._read_state()["importBatches"] if b["batchId"] == bid), None)
                if not found:
                    self._send_envelope(None, HTTPStatus.NOT_FOUND, f"批次不存在: {bid}")
                    return
                self._send_envelope(found)
                return
            if path == "/api/v1/vault/approvals":
                self._send_envelope(self._read_state()["vaultApprovals"])
                return
            if path == "/api/v1/qc/rules":
                self._send_envelope(self._read_state()["qcRules"])
                return
            if path == "/api/v1/fusion/state":
                st = self._read_state()
                self._send_envelope({"episodes": st["episodes"], "orphanRecords": st["orphanRecords"], "fusionPolicies": st["fusionPolicies"]})
                return
            m = re.fullmatch(r"/api/v1/qc/documents/([^/]+)/pages/(\d+)", path)
            if m:
                from app.pdf_documents import render_page
                require_media(self.control, "notes", unquote(m.group(1)))
                with service.db.session() as conn:
                    doc = conn.execute("""
                        SELECT batch_id, storage_rel_path, pdf_pages FROM raw_emr_docs
                        WHERE tenant_id=? AND doc_id=? AND pdf_pages>0
                    """, (tid, unquote(m.group(1)))).fetchone()
                number = int(m.group(2))
                if not doc or not 1 <= number <= doc["pdf_pages"]:
                    raise RequestError(404, "未找到文书页面")
                uploaded = resolve_uploaded_series_file(service.db.upload_store, tid, doc["batch_id"], doc["storage_rel_path"], 1)
                if not uploaded or not uploaded.is_file():
                    raise RequestError(404, "文书原件缺失")
                self._send_binary_inline(render_page(service.db.upload_store.read(uploaded), number), "image/png")
                return
            m = re.fullmatch(r"/api/v1/pacs/series/([^/]+)/metadata", path)
            if m:
                pacs_id = unquote(m.group(1))
                require_media(self.control, "images", pacs_id)
                q_tid = tid
                metadata = get_pacs_series_viewer_metadata(service.db, q_tid, pacs_id)
                if qs.get("preview") == ["1"]:
                    from app.dicom_input import is_mosaic
                    metadata.update(manufacturer="", modelName="", protocolName="",
                                    imageType="MOSAIC" if is_mosaic(metadata) else "")
                self._send_envelope(metadata)
                return
            m = re.fullmatch(r"/api/v1/pacs/series/([^/]+)/(?:dicom|preview)", path)
            if m:
                pacs_id = unquote(m.group(1))
                require_media(self.control, "images", pacs_id)
                q_tid = tid
                slice_idx = int(qs.get("slice", ["1"])[0])
                with service.db.session() as conn:
                    p_row = conn.execute(
                        "SELECT * FROM raw_pacs_series WHERE tenant_id = ? AND pacs_id = ?",
                        (q_tid, pacs_id),
                    ).fetchone()
                if p_row is None:
                    raise RequestError(404, "未找到该影像序列")
                if path.endswith("/preview"):
                    from app.dicom_input import _read, _render_frame, indexed_frame
                    if p_row["frame_index_json"] != "[]":
                        dcm_bytes = indexed_frame(service.db, tid, p_row, slice_idx, preview=True)
                    else:
                        raw = get_or_build_series_dicom_bytes(service.db, tid, p_row, slice_idx)
                        dcm_bytes = _render_frame(_read(raw), 0, tid)
                else:
                    dcm_bytes = get_or_build_series_dicom_bytes(service.db, tid, p_row, slice_idx)
                self._send_binary_inline(dcm_bytes, "application/dicom")
                return
            m = re.fullmatch(r"/api/v1/pathology/slides/([^/]+)/(?:image|tiles/(\d+)/(\d+)/(\d+))", path)
            if m:
                slide_id = unquote(m.group(1))
                require_media(self.control, "slides", slide_id)
                q_tid = tid
                with service.db.session() as conn:
                    s_row = conn.execute(
                        "SELECT * FROM pathology_slides WHERE tenant_id = ? AND slide_id = ?",
                        (q_tid, slide_id),
                    ).fetchone()
                if s_row and s_row["batch_id"] and s_row["storage_rel_path"]:
                    uploaded = resolve_uploaded_series_file(
                        service.db.upload_store, q_tid, s_row["batch_id"], s_row["storage_rel_path"], 1
                    )
                    if uploaded and uploaded.is_file():
                        tile = tuple(map(int, m.groups()[1:])) if m.group(2) else None
                        self._send_binary_inline(*render_slide(service.db.upload_store.read(uploaded),
                                                               s_row["storage_rel_path"], s_row["tiled"], tile,
                                                               s_row["page_number"]))
                        return
                if s_row is None or m.group(2) or not self.control.sample or s_row["storage_rel_path"]:
                    raise RequestError(404, "未找到已上传的切片原文件")
                stain = s_row["stain_type"]
                title = f"{s_row['organ_site']} · {stain}" if s_row else "病理组织切片"
                self._send_binary_inline(build_pathology_slide_svg(stain, title), "image/svg+xml; charset=utf-8")
                return
            if path == "/api/v1/datasets":
                self._send_envelope(list_research_datasets(service.db, service._ensure_tenant_exists(tid)))
                return
            m = re.fullmatch(r"/api/v1/datasets/([^/]+)", path)
            if m:
                ds_id = unquote(m.group(1))
                self._send_envelope(get_research_dataset_detail(service.db, service._ensure_tenant_exists(tid), ds_id))
                return
            if path == "/api/v1/audit/verify":
                self._send_envelope(service.verify_audit_chain(tid))
                return
            if path == "/api/v1/audit/logs":
                self._send_envelope(self._read_state()["auditLogs"])
                return

            raise RequestError(404, "未找到科研资源")

        def _route_POST(self) -> bool | None:
            parsed = urlparse(self.path)
            path = parsed.path
            tid = self._tenant_id()
            if path == "/api/v1/ingestion/upload":
                ctype = self.headers.get("Content-Type") or ""
                body = self._read_body()
                if "multipart/form-data" in ctype.lower():
                    fields, files = parse_multipart_form_data(ctype, body)
                    meta = json.loads(fields.get("metadata") or "{}")
                    if not isinstance(meta, dict):
                        raise ValueError("上传参数格式无效")
                    pkg_name = meta.get("packageName") or (files[0]["name"] if files else "本地数据包.zip")
                    src_type = "UPLOAD_ZIP" if (len(files) == 1 and files[0]["name"].lower().endswith(".zip")) else "UPLOAD_FOLDER"
                    res = ingest_uploaded_files(
                        operator=self.actor.name,
                        db=service.db,
                        tenant_id=service._ensure_tenant_exists(tid),
                        file_items=files,
                        package_name=pkg_name,
                        source_dept=meta.get("sourceDept", "医生个人科研队列"),
                        source_type=src_type,
                        has_foreign_apply_no=bool(meta.get("hasForeignApplyNo", False)),
                        template_id=meta.get("templateId"),
                        template_name=meta.get("templateName", ""),
                        custom_mapping_override=meta.get("customMapping"),
                        profile=meta.get("profile", "") if self.control.space else "",
                        gate_mode=meta.get("gateMode", "isolate"),
                    )
                    self._send_receipt(res)
                    return
                if "application/json" in ctype.lower():
                    body_json = self._read_json()
                    res = ingest_uploaded_files(
                        operator=self.actor.name,
                        db=service.db,
                        tenant_id=service._ensure_tenant_exists(tid),
                        file_items=body_json.get("files") or [],
                        package_name=body_json.get("packageName", "本地文件夹上传"),
                        source_dept=body_json.get("sourceDept", "医生个人科研队列"),
                        source_type=body_json.get("sourceType", "UPLOAD_FOLDER"),
                        has_foreign_apply_no=bool(body_json.get("hasForeignApplyNo", False)),
                        template_id=body_json.get("templateId"),
                        template_name=body_json.get("templateName", ""),
                        custom_mapping_override=body_json.get("customMapping"),
                        profile=body_json.get("profile", "") if self.control.space else "",
                        gate_mode=body_json.get("gateMode", "isolate"),
                    )
                    self._send_receipt(res)
                    return
                # 原始 ZIP 二进制流直传
                fname = unquote(self.headers.get("X-Filename") or "uploaded.zip")
                res = ingest_uploaded_files(
                    operator=self.actor.name,
                    db=service.db,
                    tenant_id=service._ensure_tenant_exists(tid),
                    file_items=[{"name": fname, "relative_path": fname, "bytes": body, "size": len(body)}],
                    package_name=fname,
                    source_type="UPLOAD_ZIP",
                    gate_mode=self.headers.get("X-Gate-Mode", "isolate"),
                )
                self._send_receipt(res)
                return

            body_json = self._read_json()

            if path == "/api/v1/ingestion/preview-headers":
                self._send_envelope(
                    preview_csv_headers_with_ai(
                        headers=body_json.get("headers") or [],
                        sample_rows=body_json.get("sampleRows") or [],
                        domain_hint=body_json.get("domainHint"),
                    )
                )
                return
            if path == "/api/v1/ingestion/mapping-templates":
                self._send_envelope(service.save_mapping_template(tid, body_json))
                return
            if path == "/api/v1/deid/preview":
                self._send_envelope(
                    deidentify_clinical_text(
                        raw_text=str(body_json.get("rawText") or ""),
                        date_offset_days=int(body_json.get("offsetDays", -97)),
                    )
                )
                return
            m = re.fullmatch(r"/api/v1/empi/([^/]+)/review", path)
            if m:
                self._send_envelope(service.review_empi(tid, unquote(m.group(1)), body_json.get("reviewStatus", "CONFIRMED")))
                return
            if path == "/api/v1/qc/rules":
                self._send_envelope(service.save_qc_rule(tid, body_json))
                return
            m = re.fullmatch(r"/api/v1/qc/issues/([^/]+)/resolve", path)
            if m:
                self._send_envelope(
                    resolve_qc_issue_in_db(
                        service.db,
                        service._ensure_tenant_exists(tid),
                        unquote(m.group(1)),
                        body_json.get("status", "AUTO_CLEANED"),
                        self.actor.name, control=self.control,
                    )
                )
                return
            if path == "/api/v1/fusion/execute":
                from app.project_access import clinical_view
                res = clinical_view(self.control, service.execute_fusion(tid))
                self._send_envelope(res["episodes"])
                return False
            if path == "/api/v1/fusion/policies":
                policies, changed = service.save_fusion_policy(tid, body_json)
                self._send_envelope(policies)
                return changed
            if path == "/api/v1/fusion/links":
                res = save_manual_fusion_link(
                    db=service.db,
                    tenant_id=service._ensure_tenant_exists(tid),
                    episode_id=str(body_json.get("episodeId") or ""),
                    modality=str(body_json.get("modality") or ""),
                    record_id=str(body_json.get("recordId") or ""),
                    action=str(body_json.get("action") or "LINK"),
                    operator=self.actor.name,
                    note=str(body_json.get("note") or ""),
                )
                self._send_envelope({"episodes": res["episodes"], "orphanRecords": res["orphanRecords"]})
                return
            if path == "/api/v1/qc/verify-ocr":
                from app.quality_review import verify_ocr
                self._send_envelope(verify_ocr(self.control, body_json))
                return
            if path == "/api/v1/archive/commit":
                self._send_envelope(service.commit_archive(tid, body_json.get("episodeIds") or [], self.actor.name))
                return
            m = re.fullmatch(r"/api/v1/archive/([^/]+)/revoke", path)
            if m:
                self._send_envelope(service.revoke_archive(tid, unquote(m.group(1)), body_json.get("reason", ""), self.actor.name))
                return
            if path == "/api/v1/datasets":
                self._send_envelope(create_research_dataset(service.db, tid, body_json, self.actor.name))
                return
            if path == "/api/v1/cdr/multimodal-search":
                self._send_envelope(execute_multimodal_search(service.db, service._ensure_tenant_exists(tid), body_json))
                return

            self._send_envelope(None, HTTPStatus.NOT_FOUND, f"未知 API: {path}")

        def _route_PUT(self) -> bool | None:
            parsed = urlparse(self.path)
            path = parsed.path
            tid = self._tenant_id()
            body_json = self._read_json()
            m = re.fullmatch(r"/api/v1/workspaces/([^/]+)", path)
            if m:
                workspace, changed = service.update_workspace(unquote(m.group(1)), body_json)
                self._send_envelope(workspace)
                return changed
            self._send_envelope(None, HTTPStatus.NOT_FOUND, f"未知 PUT API: {path}")

        def _route_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            tid = self._tenant_id()
            m = re.fullmatch(r"/api/v1/datasets/([^/]+)", path)
            if m:
                self._send_envelope(delete_research_dataset(service.db, tid, unquote(m.group(1)), self.actor.name))
                return
            self._send_envelope(None, HTTPStatus.NOT_FOUND, f"未知 DELETE API: {path}")


    PlatformHTTPHandler.service = service
    return PlatformHTTPHandler


def run_server(host, port, db_path, uploads_root, gateway_token, parent_pid=None):
    if host != "127.0.0.1" or not gateway_token or len(gateway_token) < 32:
        raise RuntimeError("请通过本机 Java 网关启动科研服务")
    verify_pilot_binding(db_path, os.environ.pop("RESEARCH_PILOT_BINDING", ""))
    key = (Path(os.environ["PILOT_DATA_DIR"]) / "keys" / "pilot.key").read_bytes()
    service = ResearchPlatformService(db_path=db_path, uploads_root=uploads_root, master_key=key)
    handler = make_request_handler(service, gateway_token)
    with ReusableThreadingHTTPServer((host, port), handler) as httpd:
        stop = threading.Event()

        def shutdown_when_requested():
            while not stop.wait(0.5):
                if parent_pid and os.getppid() != parent_pid:
                    break
            httpd.shutdown()

        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        threading.Thread(target=shutdown_when_requested, daemon=True).start()
        print(f"RESEARCH_READY {httpd.server_port}", flush=True)
        httpd.serve_forever(poll_interval=0.1)
    service.db.close_reader()


def main() -> None:
    parser = argparse.ArgumentParser(description="灵枢科研库内部服务，仅由 Java 网关启动")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("RESEARCH_PORT", "0")))
    args = parser.parse_args()
    token = os.environ.pop("RESEARCH_GATEWAY_TOKEN", "")
    if not token or "PILOT_DATA_DIR" not in os.environ:
        parser.error("请从项目根目录运行 make start，通过统一工作台登录")
    os.umask(0o077)
    root = Path(os.environ["PILOT_DATA_DIR"]).resolve() / "research"
    run_server(args.host, args.port, root / "research.sqlite3", root / "uploads", token,
               int(os.environ.get("RESEARCH_PARENT_PID", "0")))


if __name__ == "__main__":
    main()
