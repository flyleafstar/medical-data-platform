"""SQLite 持久化存储层：支撑医生本地多科研数据库、上传批次、多模态融合、临床标注与科研数据集."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.crypto_utils import now_str, sm3_hex

SCHEMA_SQL = """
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

CREATE TABLE IF NOT EXISTS raw_visits (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    batch_id TEXT NOT NULL DEFAULT '',
    syxh TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'OFFLINE_PACKAGE_ZIP',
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
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_raw_visits_tenant_syxh ON raw_visits(tenant_id, syxh);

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
    abnormal_flag TEXT NOT NULL DEFAULT 'NORMAL',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_raw_labs_tenant ON raw_labs(tenant_id, pat_id_card);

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

CREATE TABLE IF NOT EXISTS empi_reviews (
    person_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    review_status TEXT NOT NULL,
    reviewed_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, person_id)
);

CREATE TABLE IF NOT EXISTS annotation_tasks (
    task_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    person_id TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'PRE_LABELED',
    ai_spans_json TEXT NOT NULL DEFAULT '[]',
    annotator_a_spans_json TEXT NOT NULL DEFAULT '[]',
    annotator_b_spans_json TEXT NOT NULL DEFAULT '[]',
    final_spans_json TEXT NOT NULL DEFAULT '[]',
    relations_json TEXT NOT NULL DEFAULT '[]',
    phenotype_json TEXT NOT NULL DEFAULT '{}',
    iaa_f1 REAL NOT NULL DEFAULT 100.0,
    annotator_a TEXT NOT NULL DEFAULT '王医师(标注A)',
    annotator_b TEXT NOT NULL DEFAULT '赵医师(标注B)',
    arbitrator TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(tenant_id, episode_id)
);

CREATE TABLE IF NOT EXISTS image_roi_annotations (
    roi_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    pacs_id TEXT NOT NULL,
    slice_index INTEGER NOT NULL DEFAULT 1,
    geometry_type TEXT NOT NULL DEFAULT 'BBOX',
    bbox_json TEXT NOT NULL DEFAULT '{}',
    polygon_json TEXT NOT NULL DEFAULT '[]',
    ruler_mm REAL,
    hu_mean REAL,
    finding_type TEXT NOT NULL,
    anatomic_site TEXT NOT NULL,
    laterality TEXT NOT NULL DEFAULT 'UNPAIRED',
    max_diameter_mm REAL,
    solid_ratio_pct REAL,
    stenosis_pct REAL,
    rads_grade TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT 'RADIOLOGIST_QC',
    annotator TEXT NOT NULL DEFAULT '临床医师',
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_roi_tenant_ep ON image_roi_annotations(tenant_id, episode_id);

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

CREATE TABLE IF NOT EXISTS pathology_annotations (
    path_anno_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    slide_id TEXT NOT NULL,
    geometry_type TEXT NOT NULL DEFAULT 'POLYGON',
    coordinates_json TEXT NOT NULL DEFAULT '[]',
    cell_class TEXT NOT NULL,
    qupath_color TEXT NOT NULL DEFAULT '#cb2634',
    positive_pct REAL,
    area_um2 REAL,
    provenance TEXT NOT NULL DEFAULT 'PATHOLOGIST_QC',
    annotator TEXT NOT NULL DEFAULT '病理科医师',
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_path_anno_ep ON pathology_annotations(tenant_id, episode_id);

CREATE TABLE IF NOT EXISTS preannotation_engines (
    engine_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    engine_code TEXT NOT NULL,
    engine_name TEXT NOT NULL,
    protocol_type TEXT NOT NULL,
    modality_scope TEXT NOT NULL,
    license_spdx TEXT NOT NULL,
    endpoint_url TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT '',
    auth_token TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    fallback_mode TEXT NOT NULL DEFAULT 'LOCAL_ALGO',
    last_status TEXT NOT NULL DEFAULT 'LOCAL_READY',
    last_latency_ms INTEGER NOT NULL DEFAULT 12,
    updated_at TEXT NOT NULL,
    UNIQUE(tenant_id, engine_code)
);
CREATE INDEX IF NOT EXISTS idx_preanno_tenant ON preannotation_engines(tenant_id);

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


class ResearchDatabase:
    """线程安全的本地 SQLite 科研数据库管理器."""

    def __init__(self, db_path: Path, uploads_root: Path) -> None:
        self.db_path = Path(db_path)
        self.uploads_root = Path(uploads_root)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.uploads_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SCHEMA_SQL)
                self._ensure_column_migrations(conn)
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _ensure_column_migrations(conn: sqlite3.Connection) -> None:
        """对既有 SQLite 库平滑补齐新增列（不破坏已有持久化数据）."""
        migrations = [
            ("annotation_tasks", "relations_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("image_roi_annotations", "geometry_type", "TEXT NOT NULL DEFAULT 'BBOX'"),
            ("image_roi_annotations", "polygon_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("image_roi_annotations", "ruler_mm", "REAL"),
            ("image_roi_annotations", "hu_mean", "REAL"),
        ]
        for table, col, ddl in migrations:
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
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
