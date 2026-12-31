"""SQLite 持久化存储层：支撑医生本地多科研数据库、上传批次、质控复核、多模态融合与科研数据集."""

from __future__ import annotations

import os
import json
import sqlite3
import re
import hmac
import shutil
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.crypto_utils import now_str, sm3_hex
from app.upload_store import UploadStore
from app.oncology_schema import SCHEMA as ONCOLOGY_SCHEMA

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workspace_releases (
    tenant_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    reviewer_name TEXT,
    comment TEXT
);
CREATE TABLE IF NOT EXISTS workspace_editors (
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY (tenant_id, user_id)
);
CREATE TABLE IF NOT EXISTS controlled_exports (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    dataset_id TEXT NOT NULL,
    dataset_name TEXT NOT NULL,
    version_tag TEXT NOT NULL,
    format TEXT NOT NULL,
    purpose TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_by_name TEXT NOT NULL,
    status TEXT NOT NULL,
    first_reviewer TEXT,
    second_reviewer TEXT,
    review_comments TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    max_downloads INTEGER NOT NULL,
    download_count INTEGER NOT NULL DEFAULT 0,
    file_hash TEXT NOT NULL,
    artifact BLOB
);
CREATE INDEX IF NOT EXISTS idx_exports_tenant ON controlled_exports(tenant_id, created_at);

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS workspaces (
    tenant_id TEXT PRIMARY KEY,
    tenant_code TEXT NOT NULL,
    hospital_name TEXT NOT NULL,
    deploy_mode TEXT NOT NULL DEFAULT 'DOCTOR_LOCAL_RESEARCH',
    owner_name TEXT NOT NULL DEFAULT '临床科研医师',
    description TEXT NOT NULL DEFAULT '',
    npu_node_spec TEXT NOT NULL DEFAULT '本地科研工作站 / 可对接 Ascend 910B',
    active_status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS datasources (
    conn_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    channel_type TEXT NOT NULL,
    source_domain TEXT NOT NULL,
    vendor_profile TEXT NOT NULL,
    engine_type TEXT NOT NULL,
    sync_mode TEXT NOT NULL,
    cron_expr TEXT NOT NULL,
    watermark_column TEXT NOT NULL,
    last_watermark_val TEXT NOT NULL,
    rate_limit_qps INTEGER NOT NULL DEFAULT 100,
    health_status TEXT NOT NULL DEFAULT 'ONLINE',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mapping_templates (
    template_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    template_name TEXT NOT NULL,
    source_domain TEXT NOT NULL,
    vendor_tag TEXT NOT NULL,
    mappings_json TEXT NOT NULL,
    created_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_batches (
    batch_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    package_name TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'UPLOAD_ZIP',
    source_dept TEXT NOT NULL,
    storage_path TEXT NOT NULL DEFAULT '',
    modalities_json TEXT NOT NULL,
    file_count INTEGER NOT NULL DEFAULT 0,
    parsed_record_cnt INTEGER NOT NULL DEFAULT 0,
    has_foreign_apply_no INTEGER NOT NULL DEFAULT 1,
    parse_status TEXT NOT NULL DEFAULT 'STAGED',
    template_name TEXT NOT NULL DEFAULT '',
    manifest_json TEXT NOT NULL DEFAULT '[]',
    unmapped_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feed_events (
    position INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    feed TEXT NOT NULL,
    seq INTEGER NOT NULL,
    record_key TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    withdrawn INTEGER NOT NULL,
    payload TEXT NOT NULL,
    run_id TEXT NOT NULL,
    UNIQUE (tenant_id, feed, seq)
);
CREATE INDEX IF NOT EXISTS feed_source_key ON feed_events(tenant_id,feed,record_key,seq);
CREATE INDEX IF NOT EXISTS feed_withdrawal ON feed_events(tenant_id,withdrawn);
CREATE TABLE IF NOT EXISTS raw_care_events (
    id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    syxh TEXT NOT NULL,
    pat_id_card TEXT NOT NULL,
    kind TEXT NOT NULL,
    code TEXT NOT NULL,
    event_time TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (tenant_id,id)
);
CREATE INDEX IF NOT EXISTS idx_care_visit ON raw_care_events(tenant_id,syxh);
CREATE TABLE IF NOT EXISTS feed_runs (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    PRIMARY KEY (tenant_id,run_id)
);

CREATE TABLE IF NOT EXISTS raw_visits (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL DEFAULT '',
    syxh TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'OFFLINE_PACKAGE_ZIP',
    visit_source TEXT DEFAULT '',
    source_table TEXT NOT NULL DEFAULT '',
    visit_type TEXT NOT NULL DEFAULT 'INPATIENT',
    zyhm TEXT NOT NULL DEFAULT '',
    pat_name TEXT NOT NULL,
    id_card TEXT NOT NULL,
    sex_name TEXT NOT NULL DEFAULT '男',
    birth_date TEXT NOT NULL DEFAULT '1965-01-01',
    age INTEGER NOT NULL DEFAULT 60,
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    dept_name TEXT NOT NULL DEFAULT '综合内科',
    admit_date TEXT NOT NULL,
    discharge_date TEXT NOT NULL,
    local_diag_code TEXT NOT NULL DEFAULT '',
    local_diag_name TEXT NOT NULL,
    diag_laterality TEXT NOT NULL DEFAULT 'UNPAIRED',
    local_proc_code TEXT NOT NULL DEFAULT '',
    local_proc_name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    open_admitted TEXT
);
CREATE INDEX IF NOT EXISTS idx_raw_visits_tenant_syxh ON raw_visits(tenant_id, syxh);

CREATE TABLE IF NOT EXISTS visit_times (
    tenant_id TEXT NOT NULL, syxh TEXT NOT NULL, admitted TEXT NOT NULL, discharged TEXT NOT NULL,
    PRIMARY KEY(tenant_id, syxh)
);
CREATE TABLE IF NOT EXISTS collection_checks (
    id INTEGER PRIMARY KEY, tenant_id TEXT NOT NULL, previous INTEGER, kind TEXT NOT NULL,
    through TEXT NOT NULL, sources TEXT NOT NULL, expected BLOB, details BLOB NOT NULL,
    summary TEXT NOT NULL, digest TEXT NOT NULL, actor TEXT NOT NULL, created TEXT NOT NULL,
    UNIQUE(tenant_id,previous)
);
CREATE INDEX IF NOT EXISTS collection_history ON collection_checks(tenant_id,id);
CREATE TABLE IF NOT EXISTS intake_receipts (
    tenant_id TEXT NOT NULL, digest TEXT NOT NULL, batch_id TEXT NOT NULL, summary TEXT NOT NULL,
    PRIMARY KEY(tenant_id, digest)
);
CREATE TABLE IF NOT EXISTS intake_lab_rows (
    tenant_id TEXT NOT NULL, lab_id TEXT NOT NULL, batch_id TEXT NOT NULL, source_row INTEGER NOT NULL,
    source_key TEXT, digest TEXT NOT NULL, context TEXT NOT NULL DEFAULT '{}', source_table INTEGER NOT NULL,
    PRIMARY KEY(tenant_id,lab_id), UNIQUE(tenant_id,source_key)
);
CREATE INDEX IF NOT EXISTS idx_intake_lab_content ON intake_lab_rows(tenant_id,digest,source_key);
CREATE TABLE IF NOT EXISTS intake_lab_corrections (
    tenant_id TEXT NOT NULL, change_id TEXT NOT NULL, decision_id INTEGER NOT NULL, detail TEXT NOT NULL,
    PRIMARY KEY(tenant_id,change_id)
);
CREATE INDEX IF NOT EXISTS idx_lab_correction_decision ON intake_lab_corrections(tenant_id,decision_id);
CREATE TABLE IF NOT EXISTS intake_lab_revisions (
    tenant_id TEXT NOT NULL, lab_id TEXT NOT NULL, revision INTEGER NOT NULL,
    decision_id INTEGER NOT NULL, change_id TEXT NOT NULL,
    PRIMARY KEY(tenant_id,lab_id,revision), UNIQUE(tenant_id,change_id)
);
CREATE TABLE IF NOT EXISTS intake_holds (
    tenant_id TEXT NOT NULL, batch_id TEXT NOT NULL, record_id TEXT NOT NULL, origin TEXT NOT NULL,
    source_row INTEGER NOT NULL, patient TEXT NOT NULL, observed TEXT NOT NULL, payload TEXT NOT NULL,
    decision INTEGER, PRIMARY KEY(tenant_id, record_id)
);
CREATE INDEX IF NOT EXISTS idx_intake_batch ON intake_holds(tenant_id,batch_id,decision);
CREATE TABLE IF NOT EXISTS intake_decisions (
    id INTEGER PRIMARY KEY, tenant_id TEXT NOT NULL, batch_id TEXT NOT NULL, kind TEXT NOT NULL,
    action TEXT NOT NULL, reason TEXT NOT NULL, count INTEGER NOT NULL, proof TEXT NOT NULL,
    author TEXT NOT NULL, created TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
    reviewer TEXT, reviewed TEXT, comment TEXT
);

CREATE TABLE IF NOT EXISTS intake_link_proofs (
    tenant_id TEXT NOT NULL, record_id TEXT NOT NULL, decision INTEGER NOT NULL,
    episode_id TEXT NOT NULL, proof TEXT NOT NULL,
    PRIMARY KEY(tenant_id,record_id,decision)
);
CREATE INDEX IF NOT EXISTS idx_link_decision ON intake_link_proofs(tenant_id,decision);

CREATE TABLE IF NOT EXISTS intake_patient_proofs (
    tenant_id TEXT NOT NULL, record_id TEXT NOT NULL, decision INTEGER NOT NULL,
    person_id TEXT NOT NULL, proof TEXT NOT NULL,
    PRIMARY KEY(tenant_id,record_id,decision)
);
CREATE INDEX IF NOT EXISTS idx_patient_decision ON intake_patient_proofs(tenant_id,decision);

CREATE TABLE IF NOT EXISTS raw_labs (
    lab_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL DEFAULT '',
    syxh TEXT NOT NULL DEFAULT '',
    pat_id_card TEXT NOT NULL DEFAULT '',
    exam_date TEXT NOT NULL,
    local_code TEXT NOT NULL DEFAULT '',
    local_name TEXT NOT NULL,
    loinc_code TEXT NOT NULL DEFAULT '',
    loinc_std_name TEXT NOT NULL DEFAULT '',
    val REAL,
    val_text TEXT NOT NULL DEFAULT '',
    unit TEXT NOT NULL DEFAULT '',
    ref_range TEXT NOT NULL DEFAULT '',
    range_low REAL,
    range_high REAL,
    abnormal_flag TEXT NOT NULL DEFAULT 'UNKNOWN',
    source_record_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_raw_labs_tenant ON raw_labs(tenant_id, pat_id_card);
CREATE INDEX IF NOT EXISTS idx_lab_visit ON raw_labs(tenant_id,syxh,exam_date,pat_id_card);
CREATE INDEX IF NOT EXISTS idx_lab_term ON raw_labs(tenant_id,local_code,local_name,unit,batch_id,loinc_code);

CREATE TABLE IF NOT EXISTS raw_emr_docs (
    doc_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL DEFAULT '',
    syxh TEXT NOT NULL DEFAULT '',
    pat_id_card TEXT NOT NULL DEFAULT '',
    doc_date TEXT NOT NULL DEFAULT '',
    doc_type TEXT NOT NULL DEFAULT 'EMR_DISCHARGE',
    section_code TEXT NOT NULL DEFAULT 'DISCHARGE_SUMMARY',
    raw_text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_raw_emr_tenant ON raw_emr_docs(tenant_id, syxh);

-- Keep the recognized text and source PDF immutable. Corrections contain only reviewed text.
CREATE TABLE IF NOT EXISTS qc_ocr_reviews (
    tenant_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    reviewer TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id,doc_id,episode_id,revision)
);
CREATE TABLE IF NOT EXISTS emr_ocr_corrections (
    tenant_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    corrected_text TEXT NOT NULL,
    editor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, doc_id, revision)
);

CREATE TABLE IF NOT EXISTS raw_pacs_series (
    pacs_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL DEFAULT '',
    syxh TEXT NOT NULL DEFAULT '',
    pat_id_card TEXT NOT NULL DEFAULT '',
    study_date TEXT NOT NULL,
    study_uid TEXT NOT NULL,
    series_uid TEXT NOT NULL,
    modality TEXT NOT NULL DEFAULT 'CT',
    raw_series_desc TEXT NOT NULL DEFAULT '',
    std_protocol_code TEXT NOT NULL DEFAULT '',
    std_protocol_name TEXT NOT NULL DEFAULT '',
    radlex_code TEXT NOT NULL DEFAULT 'RID1243',
    body_part TEXT NOT NULL DEFAULT '胸部',
    laterality TEXT NOT NULL DEFAULT 'UNPAIRED',
    contrast_phase TEXT NOT NULL DEFAULT 'NON_CONTRAST',
    slice_thickness_mm REAL,
    slice_count INTEGER NOT NULL DEFAULT 1,
    pixel_deid_verified INTEGER NOT NULL DEFAULT 1,
    continuity_pass INTEGER NOT NULL DEFAULT 1,
    burned_in_phi INTEGER NOT NULL DEFAULT 0,
    findings TEXT NOT NULL DEFAULT '',
    impression TEXT NOT NULL DEFAULT '',
    storage_rel_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_raw_pacs_tenant ON raw_pacs_series(tenant_id, pat_id_card);

CREATE TABLE IF NOT EXISTS pixel_jobs (
    id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, pacs_id TEXT NOT NULL, author TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN', created TEXT NOT NULL, submitted TEXT, reviewer TEXT,
    reviewed TEXT, comment TEXT, copy_id TEXT UNIQUE, revoked TEXT, revoke_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_active_pixel ON pixel_jobs(tenant_id,pacs_id)
    WHERE status IN ('OPEN','PENDING','APPROVED');
CREATE TABLE IF NOT EXISTS pixel_frames (
    job_id TEXT NOT NULL REFERENCES pixel_jobs(id), frame INTEGER NOT NULL,
    masks TEXT NOT NULL, stamp TEXT NOT NULL, PRIMARY KEY(job_id,frame)
);
CREATE TABLE IF NOT EXISTS pixel_views (
    job_id TEXT NOT NULL REFERENCES pixel_jobs(id), frame INTEGER NOT NULL,
    actor TEXT NOT NULL, stamp TEXT NOT NULL, viewed TEXT NOT NULL, PRIMARY KEY(job_id,frame,actor)
);

CREATE TABLE IF NOT EXISTS fusion_policies (
    policy_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    episode_type TEXT NOT NULL,
    anchor_event_domain TEXT NOT NULL DEFAULT 'ADMISSION',
    lis_pre_days INTEGER NOT NULL DEFAULT 14,
    lis_post_days INTEGER NOT NULL DEFAULT 7,
    pacs_pre_days INTEGER NOT NULL DEFAULT 30,
    pacs_post_days INTEGER NOT NULL DEFAULT 7,
    pathology_post_days INTEGER NOT NULL DEFAULT 30,
    priority_exact_key INTEGER NOT NULL DEFAULT 1,
    dept_match_hint TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS asset_decisions (
    id INTEGER PRIMARY KEY, tenant_id TEXT NOT NULL, batch_id TEXT NOT NULL,
    asset TEXT NOT NULL, target TEXT NOT NULL, digest TEXT NOT NULL, basis TEXT NOT NULL,
    author TEXT NOT NULL, created TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
    reviewer TEXT, reviewed TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS active_asset_decision ON asset_decisions(tenant_id,asset)
    WHERE status='PENDING';

CREATE TABLE IF NOT EXISTS fusion_reviews (
    id INTEGER PRIMARY KEY, tenant_id TEXT NOT NULL, modality TEXT NOT NULL, record_id TEXT NOT NULL,
    episode_id TEXT NOT NULL, action TEXT NOT NULL, basis TEXT NOT NULL, digest TEXT NOT NULL,
    author TEXT NOT NULL, created TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
    reviewer TEXT, reviewed TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS pending_fusion_review ON fusion_reviews(tenant_id,modality,record_id)
    WHERE status='PENDING';

CREATE TABLE IF NOT EXISTS fusion_links (
    link_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    modality TEXT NOT NULL,
    record_id TEXT NOT NULL,
    action TEXT NOT NULL,
    operator TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(tenant_id, modality, record_id)
);

CREATE TABLE IF NOT EXISTS qc_rules (
    rule_code TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    target_domain TEXT NOT NULL,
    dimension TEXT NOT NULL,
    rule_name TEXT NOT NULL,
    engine_expr_type TEXT NOT NULL,
    rule_expression TEXT NOT NULL,
    clean_operator_code TEXT NOT NULL,
    severity TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, rule_code)
);

CREATE TABLE IF NOT EXISTS governance_runs (
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    audit_id INTEGER PRIMARY KEY REFERENCES audit_chain(audit_id),
    report BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS governance_run_batch ON governance_runs(tenant_id,batch_id,audit_id);

CREATE TABLE IF NOT EXISTS quality_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    rule_code TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING','APPROVED','REJECTED','WITHDRAWN')),
    proposal TEXT NOT NULL,
    author TEXT NOT NULL,
    author_name TEXT NOT NULL,
    submitted TEXT NOT NULL,
    reviewer TEXT,
    reviewer_name TEXT,
    reviewed TEXT,
    reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_quality_review ON quality_changes(tenant_id,rule_code) WHERE status='PENDING';
CREATE INDEX IF NOT EXISTS quality_history ON quality_changes(tenant_id,id);

-- Evidence points to sentences in the de-identified source. Never store a second copy of the note.
CREATE TABLE IF NOT EXISTS note_checks (
    tenant_id TEXT NOT NULL, doc_id TEXT NOT NULL, revision INTEGER NOT NULL,
    source TEXT NOT NULL, status TEXT NOT NULL, engine TEXT NOT NULL, evidence TEXT NOT NULL,
    author TEXT NOT NULL, created TEXT NOT NULL,
    PRIMARY KEY (tenant_id, doc_id, revision)
);

CREATE TABLE IF NOT EXISTS qc_issue_resolutions (
    issue_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    status TEXT NOT NULL,
    action_taken TEXT NOT NULL DEFAULT '',
    resolved_by TEXT NOT NULL DEFAULT '',
    resolved_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (tenant_id, issue_id)
);

CREATE TABLE IF NOT EXISTS concept_mappings (
    map_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    domain_id TEXT NOT NULL,
    vendor_tag TEXT NOT NULL,
    local_code TEXT NOT NULL,
    local_term_raw TEXT NOT NULL,
    std_vocabulary TEXT NOT NULL,
    std_code TEXT NOT NULL,
    std_name TEXT NOT NULL,
    qwen_embed_sim REAL NOT NULL DEFAULT 0.9,
    map_status TEXT NOT NULL DEFAULT 'PENDING',
    reviewed_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

-- An approval supersedes only the same source key. Prior revisions remain readable.
CREATE TABLE IF NOT EXISTS mapping_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    owner TEXT NOT NULL,
    author TEXT NOT NULL,
    model TEXT NOT NULL,
    version INTEGER NOT NULL,
    created TEXT NOT NULL,
    items TEXT NOT NULL,
    submitted TEXT
);
CREATE INDEX IF NOT EXISTS project_mapping_runs ON mapping_runs(tenant_id,id);

CREATE TABLE IF NOT EXISTS standard_changes (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    term_key TEXT NOT NULL,
    proposal TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','REJECTED')),
    author TEXT NOT NULL,
    author_name TEXT NOT NULL,
    submitted TEXT NOT NULL,
    reviewer TEXT,
    reviewer_name TEXT,
    reviewed TEXT,
    reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_term_history ON standard_changes(tenant_id,term_key,id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_term ON standard_changes(tenant_id,term_key) WHERE status='PENDING';

CREATE TABLE IF NOT EXISTS vault_approvals (
    approval_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    person_id TEXT NOT NULL,
    purpose_type TEXT NOT NULL,
    reason TEXT NOT NULL,
    applicant_id TEXT NOT NULL,
    applicant_dept TEXT NOT NULL,
    approver1_id TEXT NOT NULL DEFAULT '伦理委员会 · 李主任',
    approver1_decision TEXT NOT NULL DEFAULT 'PENDING',
    approver2_id TEXT NOT NULL DEFAULT '信息安全科 · 王科长',
    approver2_decision TEXT NOT NULL DEFAULT 'PENDING',
    status TEXT NOT NULL DEFAULT 'PENDING_FIRST',
    sm3_ticket_hash TEXT NOT NULL,
    masked_target_hint TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS identity_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    plan TEXT NOT NULL,
    author_id TEXT NOT NULL,
    author TEXT NOT NULL,
    reason TEXT NOT NULL,
    submitted TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','REJECTED')),
    reviewer_id TEXT,
    reviewer TEXT,
    reviewed TEXT,
    comment TEXT
);
CREATE INDEX IF NOT EXISTS identity_by_workspace ON identity_changes(tenant_id,id);

CREATE TABLE IF NOT EXISTS empi_reviews (
    person_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    review_status TEXT NOT NULL,
    reviewed_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, person_id)
);

CREATE TABLE IF NOT EXISTS pathology_slides (
    slide_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL DEFAULT '',
    episode_id TEXT NOT NULL,
    specimen_no TEXT NOT NULL,
    stain_type TEXT NOT NULL DEFAULT 'H&E',
    objective_mag TEXT NOT NULL DEFAULT '40x',
    organ_site TEXT NOT NULL DEFAULT '右肺上叶',
    histology_diag TEXT NOT NULL DEFAULT '',
    width_px INTEGER NOT NULL DEFAULT 1600,
    height_px INTEGER NOT NULL DEFAULT 1100,
    mpp_um REAL NOT NULL DEFAULT 0.25,
    storage_rel_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_path_slides_ep ON pathology_slides(tenant_id, episode_id);

CREATE TABLE IF NOT EXISTS archive_ledger (
    archive_no TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    person_id TEXT NOT NULL,
    primary_icd10_name TEXT NOT NULL,
    modalities_mask TEXT NOT NULL,
    gate_deid_pass INTEGER NOT NULL DEFAULT 1,
    gate_qc_pass INTEGER NOT NULL DEFAULT 1,
    gate_std_pass INTEGER NOT NULL DEFAULT 1,
    gate_fusion_pass INTEGER NOT NULL DEFAULT 1,
    sm3_cert_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ARCHIVED',
    revoke_reason TEXT NOT NULL DEFAULT '',
    version_no INTEGER NOT NULL DEFAULT 1,
    archived_at TEXT NOT NULL,
    archived_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_archive_tenant_ep ON archive_ledger(tenant_id, episode_id);

CREATE TABLE IF NOT EXISTS research_datasets (
    dataset_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    version_tag TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    filter_criteria_json TEXT NOT NULL DEFAULT '{}',
    split_config_json TEXT NOT NULL DEFAULT '{}',
    episode_ids_json TEXT NOT NULL DEFAULT '[]',
    splits_json TEXT NOT NULL DEFAULT '{}',
    stats_json TEXT NOT NULL DEFAULT '{}',
    sm3_fingerprint TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_datasets_tenant ON research_datasets(tenant_id, created_at);

-- Display metadata is independent of frozen dataset versions and source manifests.
-- Imported batches get a live view until the first explicit management action.
CREATE TABLE IF NOT EXISTS dataset_snapshots (
    tenant_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    meta BLOB NOT NULL,
    manifest BLOB NOT NULL,
    content BLOB NOT NULL,
    PRIMARY KEY(tenant_id, dataset_id)
);

CREATE TABLE IF NOT EXISTS work_batches (
    tenant_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    step TEXT NOT NULL CHECK(step IN ('ingest','govern','dataset')),
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    note TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL,
    definition TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(tenant_id, item_id)
);

-- Project management is additive. No backfill of work assignments, clinical approvals
-- or deliveries. Existing releases and upload manifests retain their identifiers.
CREATE TABLE IF NOT EXISTS research_projects (
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    owner_name TEXT NOT NULL,
    due TEXT NOT NULL,
    mode TEXT NOT NULL CHECK(mode = 'quality'),
    kinds_json TEXT NOT NULL,
    governance_id TEXT NOT NULL DEFAULT '',
    reference_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL CHECK(state IN ('ACTIVE','PAUSED','ARCHIVED')),
    revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, project_id),
    UNIQUE (tenant_id, title COLLATE NOCASE)
);
CREATE TABLE IF NOT EXISTS project_tasks (
    tenant_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind = 'govern'),
    batch_id TEXT NOT NULL,
    title TEXT NOT NULL,
    assignee_id TEXT NOT NULL,
    assignee_name TEXT NOT NULL,
    due TEXT NOT NULL,
    instructions TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('OPEN','ASSIGNED','WORKING','SUBMITTED','RETURNED','APPROVED','CANCELLED')),
    evidence TEXT NOT NULL DEFAULT '',
    submitted_by TEXT NOT NULL DEFAULT '',
    reviewed_by TEXT NOT NULL DEFAULT '',
    feedback TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, task_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES research_projects(tenant_id, project_id)
);
CREATE INDEX IF NOT EXISTS idx_project_queue ON project_tasks(tenant_id,project_id,state);
CREATE TABLE IF NOT EXISTS project_versions (
    tenant_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    evidence TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, dataset_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES research_projects(tenant_id, project_id)
);
-- Dedicated projects reuse the tenant boundary of every clinical table, including files and feeds.
CREATE TABLE IF NOT EXISTS project_spaces (
    tenant_id TEXT PRIMARY KEY REFERENCES workspaces(tenant_id),
    project_id TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    approved_by TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (tenant_id,project_id) REFERENCES research_projects(tenant_id,project_id)
);
CREATE TABLE IF NOT EXISTS stage_versions (
    seq INTEGER PRIMARY KEY,
    version_id TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    stage TEXT NOT NULL CHECK(stage IN ('intake','govern','fusion')),
    batch_id TEXT NOT NULL CHECK(length(trim(batch_id))>0),
    revision INTEGER NOT NULL CHECK(revision>0),
    batch_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    scope_hash TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    payload BLOB NOT NULL,
    UNIQUE(tenant_id,project_id,stage,batch_id,revision),
    FOREIGN KEY (tenant_id,project_id) REFERENCES research_projects(tenant_id,project_id)
);
CREATE INDEX IF NOT EXISTS idx_stage_versions_scope
    ON stage_versions(tenant_id,project_id,stage,scope_hash,batch_id,revision DESC);
CREATE TABLE IF NOT EXISTS project_members (
    tenant_id TEXT NOT NULL REFERENCES project_spaces(tenant_id),
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL,
    duty TEXT NOT NULL,
    PRIMARY KEY(tenant_id,user_id)
);
CREATE INDEX IF NOT EXISTS idx_project_member ON project_members(user_id,role);
CREATE TABLE IF NOT EXISTS project_cohorts (
    tenant_id TEXT NOT NULL REFERENCES project_spaces(tenant_id),
    cohort_id TEXT NOT NULL,
    name TEXT NOT NULL,
    criteria TEXT NOT NULL,
    evidence TEXT NOT NULL,
    members TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    PRIMARY KEY(tenant_id,cohort_id),
    UNIQUE(tenant_id,name)
);
CREATE TABLE IF NOT EXISTS dataset_releases (
    tenant_id TEXT NOT NULL,
    dataset_id TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    frozen_by TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    reviewer TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(tenant_id,dataset_id),
    FOREIGN KEY (tenant_id,dataset_id) REFERENCES project_versions(tenant_id,dataset_id)
);
CREATE TABLE IF NOT EXISTS audit_chain (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    module_name TEXT NOT NULL,
    action_code TEXT NOT NULL,
    target_biz_id TEXT NOT NULL,
    operator_name TEXT NOT NULL,
    diff_summary_json TEXT NOT NULL,
    prev_sm3_hash TEXT NOT NULL,
    curr_sm3_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_tenant ON audit_chain(tenant_id, audit_id DESC);
"""


def has_legacy_tasks(conn: sqlite3.Connection) -> bool:
    # Historical tables are neither provisioned nor migrated. Only prior OCR approvals and
    # the empty-workspace check still need to know about them.
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='annotation_tasks'").fetchone() is not None


def verify_pilot_binding(db_path: Path, fingerprint: str):
    """在任何迁移或写入前确认科研库与当前单院标识及密钥属于同一套数据。"""
    if not re.fullmatch(r"[a-f0-9A-F]{64}", fingerprint):
        raise RuntimeError("缺少有效的单院安全标识")
    present = db_path.exists()
    if not present and any(p.is_file() for p in (db_path.parent / "uploads").rglob("*")):
        raise RuntimeError("发现科研原件但数据库缺失，请恢复完整的备份")
    db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        if not present:
            with conn:
                conn.execute("CREATE TABLE pilot_binding (id INTEGER PRIMARY KEY CHECK(id = 1), fingerprint TEXT NOT NULL)")
                conn.execute("INSERT INTO pilot_binding VALUES (1,?)", (fingerprint.lower(),))
        else:
            try:
                row = conn.execute("SELECT fingerprint FROM pilot_binding WHERE id=1").fetchone()
            except sqlite3.Error as exc:
                raise RuntimeError("旧科研库未绑定，无法自动接入，请核对并恢复配套备份") from exc
            if not row or not hmac.compare_digest(row[0], fingerprint.lower()):
                raise RuntimeError("科研库与本院密钥或医院标识不符，请恢复配套备份")
    finally:
        conn.close()


class ResearchDatabase:
    """线程安全的本地 SQLite 科研数据库管理器."""

    def __init__(self, db_path: Path, uploads_root: Path, master_key: bytes | None = None) -> None:
        self.db_path = Path(db_path)
        self.uploads_root = Path(uploads_root)
        # Standalone test instances have an ephemeral key. The gateway supplies the persistent key.
        self.upload_store = UploadStore(self.uploads_root, os.urandom(32) if master_key is None else master_key)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.uploads_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._request = threading.local()
        self._reader = None
        self._generation = None
        self._views = {}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SCHEMA_SQL + ONCOLOGY_SCHEMA)
                conn.execute("BEGIN IMMEDIATE")
                self._ensure_column_migrations(conn)
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _ensure_column_migrations(conn: sqlite3.Connection) -> None:
        """对既有 SQLite 库平滑补齐新增列（不破坏已有持久化数据）."""
        migrations = [
            ("oncology_series", "layout", "TEXT NOT NULL DEFAULT '{}'"),
            ("raw_visits", "visit_source", "TEXT DEFAULT ''"),
            ("raw_visits", "open_admitted", "TEXT"),
            ("raw_labs", "source_record_id", "TEXT NOT NULL DEFAULT ''"),
            ("raw_emr_docs", "storage_rel_path", "TEXT NOT NULL DEFAULT ''"),
            ("raw_emr_docs", "pdf_pages", "INTEGER NOT NULL DEFAULT 0"),
            ("raw_pacs_series", "frame_index_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("raw_pacs_series", "viewer_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("pathology_slides", "mpp_y_um", "REAL"),
            ("pathology_slides", "tiled", "INTEGER NOT NULL DEFAULT 0"),
            ("pathology_slides", "page_number", "INTEGER NOT NULL DEFAULT 1"),
            ("pathology_slides", "page_count", "INTEGER NOT NULL DEFAULT 1"),
            ("workspaces", "is_sample", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for table, col, ddl in migrations:
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

        from app.qc_migration import preserve_blockers
        preserve_blockers(conn)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_lab_source_record "
                     "ON raw_labs(tenant_id, source_record_id) WHERE source_record_id <> ''")

        # 上游表使用全库唯一主键。UPSERT/REPLACE 也必须禁止跨科研库覆盖已有记录。
        for table, key in (
            ("mapping_templates", "template_id"), ("fusion_policies", "policy_id"),
            ("pathology_slides", "slide_id"),
        ):
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS isolate_{table}
                BEFORE INSERT ON {table}
                WHEN EXISTS (SELECT 1 FROM {table} WHERE {key}=NEW.{key} AND tenant_id != NEW.tenant_id)
                BEGIN SELECT RAISE(ABORT, 'workspace record mismatch'); END""")

        conn.execute("UPDATE workspaces SET is_sample=1 WHERE tenant_id IN "
                     "(SELECT tenant_id FROM import_batches WHERE storage_path='builtin://seed')")

    def projection(self, conn, scope):
        """Keep at most two separately authorized workspaces for the active reader."""
        if conn is not self._reader:
            return {}
        # On this connection external commits invalidate both views. Its own audit rows do not.
        generation = scope[1], conn.execute("PRAGMA data_version").fetchone()[0]
        if generation != self._generation:
            self._views.clear()
            self._generation = generation
        view = self._views.pop(scope, {})
        self._views[scope] = view
        if len(self._views) > 2:
            del self._views[next(iter(self._views))]
        return view

    def close_reader(self):
        with self._lock:
            if self._reader is not None:
                self._reader.close()
                self._reader = None
                self._views.clear()
                self._generation = None

    @contextmanager
    def request_transaction(self, actor, *, browse=False):
        """所有下层 session 共用请求事务，提交状态、版本、审计与下载计数后才可发送响应。"""
        with self._lock:
            if browse and self._reader is None:
                self._reader = self._connect()
            conn = self._reader if browse else self._connect()
            self._request.connection = conn
            self._request.actor = actor
            self._request.staged = []
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                if browse:
                    self.close_reader()
                for path in self._request.staged:
                    shutil.rmtree(path, ignore_errors=True)
                raise
            finally:
                self._request.__dict__.clear()
                if not browse:
                    conn.close()

    def track_upload(self, path: Path) -> None:
        if hasattr(self._request, "staged"):
            self._request.staged.append(path)

    @property
    def actor_name(self) -> str:
        actor = getattr(self._request, "actor", None)
        return actor.name if actor else "本地操作员"

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        current = getattr(self._request, "connection", None)
        if current is not None:
            yield current
            return
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def append_audit(
        self,
        conn: sqlite3.Connection,
        tenant_id: str,
        module_name: str,
        action_code: str,
        target_biz_id: str,
        operator_name: str,
        diff_summary: dict[str, Any],
    ) -> dict[str, Any]:
        row = conn.execute(
            "SELECT curr_sm3_hash FROM audit_chain WHERE tenant_id = ? ORDER BY audit_id DESC LIMIT 1",
            (tenant_id,),
        ).fetchone()
        actor = getattr(self._request, "actor", None)
        if actor:
            operator_name = actor.name
            diff_summary = {**diff_summary, "actorId": actor.id, "actorName": actor.name}
        prev_hash = row["curr_sm3_hash"] if row else "0" * 64
        ts = now_str()
        diff_json = json.dumps(diff_summary, ensure_ascii=False)
        curr_hash = sm3_hex(f"{prev_hash}|{tenant_id}|{module_name}|{action_code}|{target_biz_id}|{diff_json}|{ts}")
        cur = conn.execute(
            """
            INSERT INTO audit_chain (
                tenant_id, module_name, action_code, target_biz_id,
                operator_name, diff_summary_json, prev_sm3_hash, curr_sm3_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tenant_id, module_name, action_code, target_biz_id, operator_name, diff_json, prev_hash, curr_hash, ts),
        )
        return {
            "auditId": cur.lastrowid,
            "tenantId": tenant_id,
            "moduleName": module_name,
            "actionCode": action_code,
            "targetBizId": target_biz_id,
            "operatorName": operator_name,
            "diffSummary": diff_json,
            "prevSm3Hash": prev_hash,
            "currSm3Hash": curr_hash,
            "createdAt": ts,
        }
