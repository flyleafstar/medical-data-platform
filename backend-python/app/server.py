"""医生多模态科研数据库全栈 HTTP 服务端（Python 3.14 标准库 + SQLite3 + SM3 审计链）."""

from __future__ import annotations

import argparse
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

from app.annotation_service import (  # noqa: E402
    delete_image_roi_annotation,
    delete_pathology_annotation,
    get_annotation_workspace,
    rerun_task_ai_prelabel,
    save_image_roi_annotation,
    save_pathology_annotation,
    update_annotation_task,
)
from app.crypto_utils import deidentify_clinical_text, now_str, sm3_hex  # noqa: E402
from app.dataset_service import (  # noqa: E402
    create_research_dataset,
    delete_research_dataset,
    export_dataset_artifact,
    get_research_dataset_detail,
    list_research_datasets,
)
from app.db import ResearchDatabase  # noqa: E402
from app.dicom_pathology_utils import build_pathology_slide_svg, resolve_uploaded_series_file  # noqa: E402
from app.fusion_service import (  # noqa: E402
    compute_tenant_multimodal_state,
    resolve_qc_issue_in_db,
    save_manual_fusion_link,
)
from app.ingestion_service import (  # noqa: E402
    MAX_UPLOAD_BYTES,
    build_sample_research_zip,
    ingest_uploaded_files,
    preview_csv_headers_with_ai,
)
from app.preannotation_hub import (  # noqa: E402
    export_open_annotation_format,
    get_or_build_series_dicom_bytes,
    get_pacs_series_viewer_metadata,
    import_open_annotation_format,
    list_preannotation_engines,
    probe_preannotation_engine,
    run_image_presegmentation_hub,
    update_preannotation_engine,
)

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

    def __init__(self, db_path: Path, uploads_root: Path) -> None:
        self.db = ResearchDatabase(db_path=db_path, uploads_root=uploads_root)
        ensure_default_workspaces_and_seed(self.db)

    def _ensure_tenant_exists(self, tenant_id: str) -> str:
        tid = (tenant_id or DEFAULT_TENANT_ID).strip() or DEFAULT_TENANT_ID
        with self.db.session() as conn:
            row = conn.execute("SELECT tenant_id FROM workspaces WHERE tenant_id = ?", (tid,)).fetchone()
            if not row:
                return DEFAULT_TENANT_ID
        return tid

    def list_workspaces(self) -> list[dict[str, Any]]:
        with self.db.session() as conn:
            rows = conn.execute("SELECT * FROM workspaces ORDER BY created_at ASC").fetchall()
            out = []
            for r in rows:
                tid = r["tenant_id"]
                v_cnt = conn.execute("SELECT COUNT(*) FROM raw_visits WHERE tenant_id = ?", (tid,)).fetchone()[0]
                ds_cnt = conn.execute("SELECT COUNT(*) FROM research_datasets WHERE tenant_id = ?", (tid,)).fetchone()[0]
                out.append(
                    {
                        "tenantId": tid,
                        "tenantCode": r["tenant_code"],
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
        owner = str(payload.get("ownerName") or "林主治医师").strip()
        desc = str(payload.get("description") or "医生个人多模态科研数据库").strip()
        deploy_mode = str(payload.get("deployMode") or "LOCAL_RESEARCH_DB").strip()
        with_sample = bool(payload.get("withSampleCases", False))
        ts = now_str()
        tid = f"DOC_DB_{sm3_hex(f'{name}|{ts}')[:8]}"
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

    def update_workspace(self, tenant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM workspaces WHERE tenant_id = ?", (tenant_id,)).fetchone()
            if not row:
                raise ValueError(f"工作空间不存在: {tenant_id}")
            name = str(payload.get("hospitalName") or row["hospital_name"]).strip()
            deploy_mode = str(payload.get("deployMode") or row["deploy_mode"]).strip()
            npu_spec = str(payload.get("npuNodeSpec") or row["npu_node_spec"]).strip()
            desc = str(payload.get("description") if payload.get("description") is not None else row["description"]).strip()
            conn.execute(
                "UPDATE workspaces SET hospital_name = ?, deploy_mode = ?, npu_node_spec = ?, description = ? WHERE tenant_id = ?",
                (name, deploy_mode, npu_spec, desc, tenant_id),
            )
            self.db.append_audit(conn, tenant_id, "SYSTEM", "UPDATE_WORKSPACE", tenant_id, "林主治医师", {"hospitalName": name, "deployMode": deploy_mode})
        return next(w for w in self.list_workspaces() if w["tenantId"] == tenant_id)

    def get_bootstrap_state(self, tenant_id: str) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        with self.db.session() as conn:
            fused = compute_tenant_multimodal_state(conn, tid)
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
            batches = [
                {
                    "batchId": r["batch_id"],
                    "packageName": r["package_name"],
                    "sourceType": r["source_type"],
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
                for r in conn.execute("SELECT * FROM import_batches WHERE tenant_id = ? ORDER BY created_at DESC, batch_id DESC", (tid,)).fetchall()
            ]
            templates = [
                {
                    "templateId": r["template_id"],
                    "templateName": r["template_name"],
                    "sourceDomain": r["source_domain"],
                    "vendorTag": r["vendor_tag"],
                    "mappings": json.loads(r["mappings_json"] or "[]"),
                    "createdBy": r["created_by"],
                    "updatedAt": r["updated_at"],
                }
                for r in conn.execute("SELECT * FROM mapping_templates WHERE tenant_id = ? ORDER BY updated_at DESC", (tid,)).fetchall()
            ]
            qc_rules = []
            issue_hit_map: dict[str, int] = {}
            for iss in fused["qcIssues"]:
                issue_hit_map[iss["ruleCode"]] = issue_hit_map.get(iss["ruleCode"], 0) + 1
            for r in conn.execute("SELECT * FROM qc_rules WHERE tenant_id = ? ORDER BY rule_code", (tid,)).fetchall():
                qc_rules.append(
                    {
                        "ruleCode": r["rule_code"],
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

        anno_ws = get_annotation_workspace(self.db, tid)
        datasets = list_research_datasets(self.db, tid)
        workspaces = self.list_workspaces()

        return {
            "tenantId": tid,
            "workspaces": workspaces,
            "connections": conns,
            "importBatches": batches,
            "mappingTemplates": templates,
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
            "annotationSummary": anno_ws["summary"],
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

    def save_mapping_template(self, tenant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        tpl_name_key = payload.get("templateName") or ""
        tpl_id = str(payload.get("templateId") or "").strip() or f"TPL_{sm3_hex(f'{tid}|{tpl_name_key}|{ts}')[:8]}"
        name = str(payload.get("templateName") or "自定义字段映射模板").strip()
        domain = str(payload.get("sourceDomain") or "HIS").strip().upper()
        vendor = str(payload.get("vendorTag") or "医生自定义表").strip()
        mappings = payload.get("mappings") or []

        with self.db.session() as conn:
            conn.execute(
                """
                INSERT INTO mapping_templates (template_id, tenant_id, template_name, source_domain, vendor_tag, mappings_json, created_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, '林主治医师', ?)
                ON CONFLICT(template_id) DO UPDATE SET
                    template_name = excluded.template_name,
                    source_domain = excluded.source_domain,
                    vendor_tag = excluded.vendor_tag,
                    mappings_json = excluded.mappings_json,
                    updated_at = excluded.updated_at
                """,
                (tpl_id, tid, name, domain, vendor, json.dumps(mappings, ensure_ascii=False), ts),
            )
            self.db.append_audit(conn, tid, "INGESTION", "SAVE_MAPPING_TEMPLATE", tpl_id, "林主治医师", {"name": name, "columns": len(mappings)})
        return {
            "templateId": tpl_id,
            "templateName": name,
            "sourceDomain": domain,
            "vendorTag": vendor,
            "mappings": mappings,
            "createdBy": "林主治医师",
            "updatedAt": ts,
        }

    def save_qc_rule(self, tenant_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        code = str(payload.get("ruleCode") or "").strip()
        if not code:
            raise ValueError("规则编码不能为空")
        with self.db.session() as conn:
            conn.execute(
                """
                INSERT INTO qc_rules (
                    rule_code, tenant_id, target_domain, dimension, rule_name,
                    engine_expr_type, rule_expression, clean_operator_code, severity, enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id, rule_code) DO UPDATE SET
                    target_domain = excluded.target_domain,
                    dimension = excluded.dimension,
                    rule_name = excluded.rule_name,
                    engine_expr_type = excluded.engine_expr_type,
                    rule_expression = excluded.rule_expression,
                    clean_operator_code = excluded.clean_operator_code,
                    severity = excluded.severity,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (
                    code, tid, payload.get("targetDomain", "HIS"), payload.get("dimension", "一致性"),
                    payload.get("ruleName", code), payload.get("engineExprType", "DORIS_SQL"),
                    payload.get("ruleExpression", ""), payload.get("cleanOperatorCode", "MANUAL_FIX"),
                    payload.get("severity", "WARNING"), 1 if payload.get("enabled", True) else 0, ts,
                ),
            )
            self.db.append_audit(conn, tid, "QUALITY", "SAVE_QC_RULE", code, "林主治医师", {"enabled": bool(payload.get("enabled", True))})
        return self.get_bootstrap_state(tid)["qcRules"]

    def save_fusion_policy(self, tenant_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        ep_type_key = payload.get("episodeType") or ""
        pid = str(payload.get("policyId") or "").strip() or f"POL_{sm3_hex(f'{tid}|{ep_type_key}|{ts}')[:8]}"
        with self.db.session() as conn:
            conn.execute(
                """
                INSERT INTO fusion_policies (
                    policy_id, tenant_id, episode_type, anchor_event_domain,
                    lis_pre_days, lis_post_days, pacs_pre_days, pacs_post_days,
                    pathology_post_days, priority_exact_key, dept_match_hint, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(policy_id) DO UPDATE SET
                    episode_type = excluded.episode_type,
                    anchor_event_domain = excluded.anchor_event_domain,
                    lis_pre_days = excluded.lis_pre_days,
                    lis_post_days = excluded.lis_post_days,
                    pacs_pre_days = excluded.pacs_pre_days,
                    pacs_post_days = excluded.pacs_post_days,
                    pathology_post_days = excluded.pathology_post_days,
                    priority_exact_key = excluded.priority_exact_key,
                    dept_match_hint = excluded.dept_match_hint,
                    updated_at = excluded.updated_at
                """,
                (
                    pid, tid, str(payload.get("episodeType") or "自定义专病融合策略"),
                    str(payload.get("anchorEventDomain") or "ADMISSION"),
                    max(0, int(payload.get("lisWindowPreDays", 14))),
                    max(0, int(payload.get("lisWindowPostDays", 7))),
                    max(0, int(payload.get("pacsWindowPreDays", 30))),
                    max(0, int(payload.get("pacsWindowPostDays", 7))),
                    max(0, int(payload.get("pathologyPostDays", 30))),
                    1 if payload.get("priorityExactKey", True) else 0,
                    str(payload.get("deptMatchHint") or ""),
                    ts,
                ),
            )
            self.db.append_audit(conn, tid, "FUSION", "SAVE_FUSION_POLICY", pid, "林主治医师", payload)
            return compute_tenant_multimodal_state(conn, tid)["fusionPolicies"]

    def execute_fusion(self, tenant_id: str, pre_days: int, post_days: int) -> dict[str, Any]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        with self.db.session() as conn:
            conn.execute(
                "UPDATE fusion_policies SET lis_pre_days = ?, lis_post_days = ?, pacs_pre_days = ?, pacs_post_days = ?, updated_at = ? WHERE tenant_id = ?",
                (max(0, pre_days), max(0, post_days), max(0, pre_days), max(0, post_days), ts, tid),
            )
            self.db.append_audit(conn, tid, "FUSION", "EXECUTE_TEMPORAL_FUSION", tid, "林主治医师", {"windowPreDays": pre_days, "windowPostDays": post_days})
            return compute_tenant_multimodal_state(conn, tid)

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
                VALUES (?, ?, ?, '林主治医师', ?)
                ON CONFLICT(tenant_id, person_id) DO UPDATE SET review_status = excluded.review_status, updated_at = excluded.updated_at
                """,
                (person_id, tid, review_status, ts),
            )
            self.db.append_audit(conn, tid, "PRIVACY", "EMPI_REVIEW", person_id, "林主治医师", {"reviewStatus": review_status})
            return compute_tenant_multimodal_state(conn, tid)["empiRecords"]

    def upsert_concept(self, tenant_id: str, payload: dict[str, Any], map_id: str | None = None) -> list[dict[str, Any]]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        local_code_key = payload.get("localCode") or ""
        mid = map_id or str(payload.get("mapId") or "").strip() or f"MAP_{sm3_hex(f'{tid}|{local_code_key}|{ts}')[:8]}"
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM concept_mappings WHERE tenant_id = ? AND map_id = ?", (tid, mid)).fetchone()
            if row:
                conn.execute(
                    """
                    UPDATE concept_mappings
                    SET std_vocabulary = ?, std_code = ?, std_name = ?, map_status = ?, reviewed_by = ?, updated_at = ?
                    WHERE tenant_id = ? AND map_id = ?
                    """,
                    (
                        payload.get("stdVocabulary", row["std_vocabulary"]),
                        payload.get("stdCode", row["std_code"]),
                        payload.get("stdName", row["std_name"]),
                        payload.get("mapStatus", row["map_status"]),
                        payload.get("reviewedBy", "林主治医师"),
                        ts,
                        tid,
                        mid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO concept_mappings (
                        map_id, tenant_id, domain_id, vendor_tag, local_code, local_term_raw,
                        std_vocabulary, std_code, std_name, qwen_embed_sim, map_status, reviewed_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '林主治医师', ?)
                    """,
                    (
                        mid, tid, payload.get("domainId", "CONDITION"), payload.get("vendorTag", "CUSTOM"),
                        payload.get("localCode", mid), payload.get("localTermRaw", ""),
                        payload.get("stdVocabulary", "ICD-10-CN-2.0"), payload.get("stdCode", ""),
                        payload.get("stdName", ""), float(payload.get("qwenEmbedSim", 1.0)),
                        payload.get("mapStatus", "APPROVED"), ts,
                    ),
                )
            self.db.append_audit(conn, tid, "GOVERNANCE", "UPSERT_CONCEPT_MAPPING", mid, "林主治医师", {"stdCode": payload.get("stdCode"), "status": payload.get("mapStatus")})
        return self.get_bootstrap_state(tid)["conceptMappings"]

    def commit_archive(self, tenant_id: str, episode_ids: list[str], operator: str = "林主治医师") -> list[dict[str, Any]]:
        tid = self._ensure_tenant_exists(tenant_id)
        ts = now_str()
        created: list[dict[str, Any]] = []
        with self.db.session() as conn:
            state = compute_tenant_multimodal_state(conn, tid)
            ep_map = {e["episodeId"]: e for e in state["episodes"]}
            existing_cnt = conn.execute("SELECT COUNT(*) FROM archive_ledger WHERE tenant_id = ?", (tid,)).fetchone()[0]

            for eid in episode_ids:
                ep = ep_map.get(eid)
                if not ep or ep["crossModalQcStatus"] != "PASS" or ep.get("archiveNo"):
                    continue
                existing_cnt += 1
                prev_ver = conn.execute(
                    "SELECT COALESCE(MAX(version_no), 0) FROM archive_ledger WHERE tenant_id = ? AND episode_id = ?",
                    (tid, eid),
                ).fetchone()[0]
                arc_no = f"ARC-{ts[:7].replace('-', '')}-{existing_cnt:04d}"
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


def make_request_handler(service: ResearchPlatformService, frontend_dist: Path | None = None):
    class PlatformHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stdout.write(f"[MedResearchAPI] {self.address_string()} - {fmt % args}\n")
            sys.stdout.flush()

        def _tenant_id(self) -> str:
            return self.headers.get("X-LingShu-Tenant") or DEFAULT_TENANT_ID

        def _send_cors_headers(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-LingShu-Tenant, X-Filename, Authorization")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")

        def _send_envelope(self, data: Any, status: int = HTTPStatus.OK, message: str = "OK") -> None:
            payload = {
                "code": int(status),
                "message": message,
                "data": data,
                "sm3TraceId": sm3_hex(f"{now_str()}|{self.path}|{status}")[:24],
            }
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_download(self, raw: bytes, filename: str, content_type: str) -> None:
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers()
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_binary_inline(self, raw: bytes, content_type: str) -> None:
            self.send_response(HTTPStatus.OK)
            self._send_cors_headers()
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return b""
            if length > MAX_UPLOAD_BYTES + 8 * 1024 * 1024:
                raise ValueError("请求体体积超过上限")
            return self.rfile.read(length)

        def _read_json(self) -> dict[str, Any]:
            raw = self._read_body()
            return json.loads(raw.decode("utf-8")) if raw else {}

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            tid = self._tenant_id()
            try:
                if path == "/api/v1/health":
                    self._send_envelope({"status": "UP", "engine": "SQLite3 + Python3 + SM3", "dbPath": str(service.db.db_path)})
                    return
                if path == "/api/v1/workspaces":
                    self._send_envelope(service.list_workspaces())
                    return
                if path == "/api/v1/bootstrap":
                    self._send_envelope(service.get_bootstrap_state(tid))
                    return
                if path == "/api/v1/ingestion/sample-zip":
                    self._send_download(build_sample_research_zip(), "doctor_multimodal_sample.zip", "application/zip")
                    return
                if path == "/api/v1/ingestion/mapping-templates":
                    self._send_envelope(service.get_bootstrap_state(tid)["mappingTemplates"])
                    return
                if path == "/api/v1/ingestion/batches":
                    self._send_envelope(service.get_bootstrap_state(tid)["importBatches"])
                    return
                m = re.fullmatch(r"/api/v1/ingestion/batches/([^/]+)", path)
                if m:
                    bid = unquote(m.group(1))
                    found = next((b for b in service.get_bootstrap_state(tid)["importBatches"] if b["batchId"] == bid), None)
                    if not found:
                        self._send_envelope(None, HTTPStatus.NOT_FOUND, f"批次不存在: {bid}")
                        return
                    self._send_envelope(found)
                    return
                if path == "/api/v1/vault/approvals":
                    self._send_envelope(service.get_bootstrap_state(tid)["vaultApprovals"])
                    return
                if path == "/api/v1/qc/rules":
                    self._send_envelope(service.get_bootstrap_state(tid)["qcRules"])
                    return
                if path == "/api/v1/fusion/state":
                    st = service.get_bootstrap_state(tid)
                    self._send_envelope({"episodes": st["episodes"], "orphanRecords": st["orphanRecords"], "fusionPolicies": st["fusionPolicies"]})
                    return
                if path == "/api/v1/annotations/workspace":
                    self._send_envelope(get_annotation_workspace(service.db, service._ensure_tenant_exists(tid)))
                    return
                if path == "/api/v1/preannotation/engines":
                    self._send_envelope(list_preannotation_engines(service.db, service._ensure_tenant_exists(tid)))
                    return
                if path == "/api/v1/annotations/interop/export":
                    q_tid = service._ensure_tenant_exists(qs.get("tenantId", [tid])[0])
                    task_id = qs.get("taskId", [""])[0]
                    fmt = qs.get("format", ["label_studio_json"])[0]
                    slide_id = qs.get("slideId", [""])[0]
                    pacs_id = qs.get("pacsId", [""])[0]
                    raw_bytes, fname, ctype = export_open_annotation_format(
                        service.db, q_tid, task_id=task_id, fmt=fmt, slide_id=slide_id, pacs_id=pacs_id
                    )
                    self._send_download(raw_bytes, fname, ctype)
                    return
                m = re.fullmatch(r"/api/v1/pacs/series/([^/]+)/metadata", path)
                if m:
                    pacs_id = unquote(m.group(1))
                    q_tid = service._ensure_tenant_exists(qs.get("tenantId", [tid])[0])
                    self._send_envelope(get_pacs_series_viewer_metadata(service.db, q_tid, pacs_id))
                    return
                m = re.fullmatch(r"/api/v1/pacs/series/([^/]+)/(?:dicom|preview)", path)
                if m:
                    pacs_id = unquote(m.group(1))
                    q_tid = service._ensure_tenant_exists(qs.get("tenantId", [tid])[0])
                    slice_idx = int(qs.get("slice", ["112"])[0])
                    with service.db.session() as conn:
                        p_row = conn.execute(
                            "SELECT * FROM raw_pacs_series WHERE tenant_id = ? AND pacs_id = ?",
                            (q_tid, pacs_id),
                        ).fetchone()
                    dcm_bytes = get_or_build_series_dicom_bytes(service.db, q_tid, p_row, slice_idx)
                    self._send_binary_inline(dcm_bytes, "application/dicom")
                    return
                m = re.fullmatch(r"/api/v1/pathology/slides/([^/]+)/image", path)
                if m:
                    slide_id = unquote(m.group(1))
                    q_tid = service._ensure_tenant_exists(qs.get("tenantId", [tid])[0])
                    with service.db.session() as conn:
                        s_row = conn.execute(
                            "SELECT * FROM pathology_slides WHERE tenant_id = ? AND slide_id = ?",
                            (q_tid, slide_id),
                        ).fetchone()
                    if s_row and s_row["batch_id"] and s_row["storage_rel_path"]:
                        uploaded = resolve_uploaded_series_file(
                            service.db.uploads_root, q_tid, s_row["batch_id"], s_row["storage_rel_path"], 1
                        )
                        if uploaded and uploaded.is_file():
                            ctype, _ = mimetypes.guess_type(str(uploaded))
                            self._send_binary_inline(uploaded.read_bytes(), ctype or "image/svg+xml")
                            return
                    stain = s_row["stain_type"] if s_row else "H&E"
                    title = f"{s_row['organ_site']} · {stain}" if s_row else "病理组织切片"
                    self._send_binary_inline(build_pathology_slide_svg(stain, title), "image/svg+xml; charset=utf-8")
                    return
                if path == "/api/v1/datasets":
                    self._send_envelope(list_research_datasets(service.db, service._ensure_tenant_exists(tid)))
                    return
                m = re.fullmatch(r"/api/v1/datasets/([^/]+)/export", path)
                if m:
                    ds_id = unquote(m.group(1))
                    fmt = qs.get("format", ["jsonl"])[0]
                    q_tid = qs.get("tenantId", [tid])[0]
                    raw_bytes, fname, ctype = export_dataset_artifact(service.db, service._ensure_tenant_exists(q_tid), ds_id, fmt)
                    self._send_download(raw_bytes, fname, ctype)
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
                    self._send_envelope(service.get_bootstrap_state(tid)["auditLogs"])
                    return

                # 托管前端生产构建包（单端口开箱即用）
                if frontend_dist and frontend_dist.is_dir() and not path.startswith("/api/"):
                    rel = "index.html" if path in ("/", "") else path.lstrip("/")
                    target = (frontend_dist / rel).resolve()
                    if not str(target).startswith(str(frontend_dist.resolve())) or not target.is_file():
                        target = (frontend_dist / "index.html").resolve()
                    if target.is_file():
                        ctype, _ = mimetypes.guess_type(str(target))
                        raw_bytes = target.read_bytes()
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}")
                        self.send_header("Content-Length", str(len(raw_bytes)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(raw_bytes)
                        return

                self._send_envelope(None, HTTPStatus.NOT_FOUND, f"未找到资源: {path}")
            except Exception as exc:
                self._send_envelope(None, HTTPStatus.BAD_REQUEST, str(exc))

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            tid = self._tenant_id()
            try:
                if path == "/api/v1/ingestion/upload":
                    ctype = self.headers.get("Content-Type") or ""
                    body = self._read_body()
                    if "multipart/form-data" in ctype.lower():
                        fields, files = parse_multipart_form_data(ctype, body)
                        meta = json.loads(fields.get("metadata") or "{}")
                        pkg_name = meta.get("packageName") or (files[0]["name"] if files else "本地数据包.zip")
                        src_type = "UPLOAD_ZIP" if (len(files) == 1 and files[0]["name"].lower().endswith(".zip")) else "UPLOAD_FOLDER"
                        res = ingest_uploaded_files(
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
                        )
                        self._send_envelope(res)
                        return
                    if "application/json" in ctype.lower():
                        body_json = json.loads(body.decode("utf-8")) if body else {}
                        res = ingest_uploaded_files(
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
                        )
                        self._send_envelope(res)
                        return
                    # 原始 ZIP 二进制流直传
                    fname = unquote(self.headers.get("X-Filename") or "uploaded.zip")
                    res = ingest_uploaded_files(
                        db=service.db,
                        tenant_id=service._ensure_tenant_exists(tid),
                        file_items=[{"name": fname, "relative_path": fname, "bytes": body, "size": len(body)}],
                        package_name=fname,
                        source_type="UPLOAD_ZIP",
                    )
                    self._send_envelope(res)
                    return

                body_json = self._read_json()

                if path == "/api/v1/workspaces":
                    self._send_envelope(service.create_workspace(body_json))
                    return
                if path == "/api/v1/ingestion/sync":
                    self._send_envelope(service.trigger_channel_sync(tid, body_json.get("connId", ""), body_json.get("channel", "MIDDLE_PLATFORM")))
                    return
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
                if path == "/api/v1/vault/approvals":
                    self._send_envelope(service.handle_vault_action(tid, body_json))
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
                            body_json.get("operator", "林主治医师"),
                        )
                    )
                    return
                if path == "/api/v1/governance/concepts":
                    self._send_envelope(service.upsert_concept(tid, body_json))
                    return
                if path == "/api/v1/fusion/execute":
                    res = service.execute_fusion(tid, int(body_json.get("windowPreDays", 14)), int(body_json.get("windowPostDays", 7)))
                    self._send_envelope(res["episodes"])
                    return
                if path == "/api/v1/fusion/policies":
                    self._send_envelope(service.save_fusion_policy(tid, body_json))
                    return
                if path == "/api/v1/fusion/links":
                    res = save_manual_fusion_link(
                        db=service.db,
                        tenant_id=service._ensure_tenant_exists(tid),
                        episode_id=str(body_json.get("episodeId") or ""),
                        modality=str(body_json.get("modality") or ""),
                        record_id=str(body_json.get("recordId") or ""),
                        action=str(body_json.get("action") or "LINK"),
                        operator=str(body_json.get("operator") or "林主治医师"),
                        note=str(body_json.get("note") or ""),
                    )
                    self._send_envelope({"episodes": res["episodes"], "orphanRecords": res["orphanRecords"]})
                    return
                m = re.fullmatch(r"/api/v1/preannotation/engines/([^/]+)/probe", path)
                if m:
                    self._send_envelope(
                        probe_preannotation_engine(
                            service.db,
                            service._ensure_tenant_exists(tid),
                            unquote(m.group(1)),
                        )
                    )
                    return
                if path == "/api/v1/preannotation/segment-image":
                    self._send_envelope(
                        run_image_presegmentation_hub(
                            service.db,
                            service._ensure_tenant_exists(tid),
                            body_json,
                        )
                    )
                    return
                if path == "/api/v1/annotations/interop/import":
                    res = import_open_annotation_format(
                        service.db,
                        service._ensure_tenant_exists(tid),
                        body_json,
                    )
                    res["workspace"] = get_annotation_workspace(service.db, service._ensure_tenant_exists(tid))
                    self._send_envelope(res)
                    return
                m = re.fullmatch(r"/api/v1/annotations/tasks/([^/]+)/ai-prelabel", path)
                if m:
                    self._send_envelope(
                        rerun_task_ai_prelabel(
                            service.db,
                            service._ensure_tenant_exists(tid),
                            unquote(m.group(1)),
                            engine_code=str(body_json.get("engineCode") or "QWEN3_VLLM"),
                        )
                    )
                    return
                m = re.fullmatch(r"/api/v1/annotations/tasks/([^/]+)", path)
                if m:
                    self._send_envelope(
                        update_annotation_task(
                            db=service.db,
                            tenant_id=service._ensure_tenant_exists(tid),
                            task_id=unquote(m.group(1)),
                            role=str(body_json.get("role") or "A"),
                            spans=body_json.get("spans"),
                            relations=body_json.get("relations"),
                            phenotype=body_json.get("phenotype"),
                            stage=body_json.get("stage"),
                            arbitrate_strategy=body_json.get("arbitrateStrategy"),
                            note=body_json.get("note"),
                            operator=str(body_json.get("operator") or "林主治医师"),
                        )
                    )
                    return
                if path == "/api/v1/annotations/rois":
                    self._send_envelope(save_image_roi_annotation(service.db, service._ensure_tenant_exists(tid), body_json))
                    return
                if path == "/api/v1/annotations/pathology":
                    self._send_envelope(save_pathology_annotation(service.db, service._ensure_tenant_exists(tid), body_json))
                    return
                if path == "/api/v1/archive/commit":
                    self._send_envelope(service.commit_archive(tid, body_json.get("episodeIds") or [], body_json.get("operator", "林主治医师")))
                    return
                m = re.fullmatch(r"/api/v1/archive/([^/]+)/revoke", path)
                if m:
                    self._send_envelope(service.revoke_archive(tid, unquote(m.group(1)), body_json.get("reason", ""), body_json.get("operator", "林主治医师")))
                    return
                if path == "/api/v1/datasets":
                    self._send_envelope(create_research_dataset(service.db, service._ensure_tenant_exists(tid), body_json))
                    return
                if path == "/api/v1/cdr/multimodal-search":
                    self._send_envelope(execute_multimodal_search(service.db, service._ensure_tenant_exists(tid), body_json))
                    return

                self._send_envelope(None, HTTPStatus.NOT_FOUND, f"未知 API: {path}")
            except Exception as exc:
                self._send_envelope(None, HTTPStatus.BAD_REQUEST, str(exc))

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            tid = self._tenant_id()
            try:
                body_json = self._read_json()
                m = re.fullmatch(r"/api/v1/workspaces/([^/]+)", path)
                if m:
                    self._send_envelope(service.update_workspace(unquote(m.group(1)), body_json))
                    return
                m = re.fullmatch(r"/api/v1/governance/concepts/([^/]+)", path)
                if m:
                    self._send_envelope(service.upsert_concept(tid, body_json, map_id=unquote(m.group(1))))
                    return
                m = re.fullmatch(r"/api/v1/preannotation/engines/([^/]+)", path)
                if m:
                    self._send_envelope(
                        update_preannotation_engine(
                            service.db,
                            service._ensure_tenant_exists(tid),
                            unquote(m.group(1)),
                            body_json,
                        )
                    )
                    return
                self._send_envelope(None, HTTPStatus.NOT_FOUND, f"未知 PUT API: {path}")
            except Exception as exc:
                self._send_envelope(None, HTTPStatus.BAD_REQUEST, str(exc))

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            tid = self._tenant_id()
            try:
                m = re.fullmatch(r"/api/v1/annotations/rois/([^/]+)", path)
                if m:
                    self._send_envelope(delete_image_roi_annotation(service.db, service._ensure_tenant_exists(tid), unquote(m.group(1))))
                    return
                m = re.fullmatch(r"/api/v1/annotations/pathology/([^/]+)", path)
                if m:
                    self._send_envelope(delete_pathology_annotation(service.db, service._ensure_tenant_exists(tid), unquote(m.group(1))))
                    return
                m = re.fullmatch(r"/api/v1/datasets/([^/]+)", path)
                if m:
                    self._send_envelope(delete_research_dataset(service.db, service._ensure_tenant_exists(tid), unquote(m.group(1))))
                    return
                self._send_envelope(None, HTTPStatus.NOT_FOUND, f"未知 DELETE API: {path}")
            except Exception as exc:
                self._send_envelope(None, HTTPStatus.BAD_REQUEST, str(exc))

    return PlatformHTTPHandler


def run_server(host: str = "127.0.0.1", port: int = 8080, db_path: Path | None = None, uploads_root: Path | None = None, frontend_dist: Path | None = None) -> None:
    resolved_db = db_path or (BACKEND_DIR / "data" / "research_platform.db")
    resolved_uploads = uploads_root or (BACKEND_DIR / "data" / "uploads")
    resolved_dist = frontend_dist if frontend_dist is not None else DEFAULT_FRONTEND_DIST
    service = ResearchPlatformService(db_path=resolved_db, uploads_root=resolved_uploads)
    handler_cls = make_request_handler(service, resolved_dist if resolved_dist.is_dir() else None)
    httpd = ReusableThreadingHTTPServer((host, port), handler_cls)
    print(f"MedResearch Platform Server running at http://{host}:{port}")
    print(f"SQLite Research DB: {resolved_db}")
    if resolved_dist and resolved_dist.is_dir():
        print(f"Serving frontend dist: {resolved_dist}")
    sys.stdout.flush()
    httpd.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="灵枢医生个人多模态科研数据库全栈服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--db-path", default="")
    parser.add_argument("--uploads-dir", default="")
    args = parser.parse_args()
    run_server(
        host=args.host,
        port=args.port,
        db_path=Path(args.db_path) if args.db_path else None,
        uploads_root=Path(args.uploads_dir) if args.uploads_dir else None,
    )


if __name__ == "__main__":
    main()
