-- ============================================================================
-- 灵枢 · 医院全域多模态数据治理与融合平台 (Production v1.0)
-- 数据面扩展湖仓脚本：Apache Doris 2.1+ (ARM64 鲲鹏信创版)
-- 职责：跨模态语义+结构化混合检索宽表(倒排+Qwen3 1024维向量)、
--       科室级每日治理与质控指标汇总表(AGGREGATE KEY)、
--       黄金归档版本演进与撤回回滚历史表(DUPLICATE KEY)
-- ============================================================================

CREATE DATABASE IF NOT EXISTS lingshu_multimodal_cdr;
USE lingshu_multimodal_cdr;

-- 1. [跨模态检索宽表] 病程级语义+结构化混合检索宽表 (CDM_EPISODE_SEARCH_INDEX)
-- 对齐前端 CrossModalSearchRequest，支持中文倒排 + Qwen3 1024维向量 + 影像层厚/检验指标联合过滤
CREATE TABLE IF NOT EXISTS cdm_episode_search_index (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    episode_id              VARCHAR(64)     NOT NULL COMMENT '多模态临床病程融合包ID',
    person_id               VARCHAR(64)     NOT NULL COMMENT '全局唯一伪匿名EMPI',
    visit_occurrence_id     VARCHAR(64)     NULL     COMMENT '关联标准化就诊ID',
    anchor_event_date       DATE            NOT NULL COMMENT '病程锚点偏移日期',
    dept_std_code           VARCHAR(64)     NULL     COMMENT '标准科室编码',
    dept_std_name           VARCHAR(128)    NOT NULL COMMENT '标准科室名称',
    gender_std_code         VARCHAR(16)     NULL     COMMENT 'GB/T 2261.1性别码',
    age_band_std            VARCHAR(16)     NULL     COMMENT '泛化年龄段(>89岁为90+)',
    episode_category        VARCHAR(64)     NOT NULL COMMENT '病程融合包类型',
    primary_icd10_code      VARCHAR(64)     NULL     COMMENT '国临版2.0主诊断编码',
    primary_icd10_name      VARCHAR(256)    NULL     COMMENT '主诊断标准名称',
    his_proc_icd9           VARCHAR(64)     NULL     COMMENT '主手术操作ICD-9-CM3编码',
    modalities_bitmap_str   VARCHAR(64)     NOT NULL COMMENT '覆盖模态串 如 HIS+LIS+EMR+PACS',
    emr_summary_text        STRING          NOT NULL COMMENT '脱敏后EMR与检查报告融合摘要文本',
    affirmative_concepts    STRING          NULL     COMMENT '剔除否认/家族史后的患者本人阳性概念词串',
    negated_or_family_terms STRING          NULL     COMMENT '否认排除与家族史词串(支持检索过滤)',
    embedding_qwen3_1024    ARRAY<FLOAT>    NOT NULL COMMENT 'Qwen3-Embedding-4B Matryoshka 1024维语义向量',
    pacs_modality           VARCHAR(32)     NULL     COMMENT '主影像模态 CT / MR / DR / US / XA / PT / MG',
    pacs_body_part_std      VARCHAR(128)    NULL     COMMENT 'RadLex标准影像解剖部位',
    min_slice_thickness_mm  DOUBLE          NULL     COMMENT '关联影像序列最薄层厚(mm)',
    max_lesion_diameter_mm  DOUBLE          NULL     COMMENT '影像最大病灶径线(mm)',
    rads_grade_max          VARCHAR(32)     NULL     COMMENT '最高影像分级 Lung-RADS / BI-RADS / TI-RADS',
    hba1c_val               DOUBLE          NULL     COMMENT '糖化血红蛋白HbA1c标准定量值(%)',
    egfr_val                DOUBLE          NULL     COMMENT '估算肾小球滤过率eGFR标准值',
    crp_val                 DOUBLE          NULL     COMMENT 'C反应蛋白CRP标准值(mg/L)',
    cross_modal_qc_status   VARCHAR(24)     DEFAULT 'PASS' COMMENT 'PASS / CONFLICT_BLOCKED',
    archive_no              VARCHAR(64)     NULL     COMMENT '当前生效黄金归档编号',
    archive_version         INT             DEFAULT 1 COMMENT '当前生效归档版本号',
    is_revoked              TINYINT         DEFAULT 0 COMMENT '归档撤回标记: 0=有效, 1=已撤回',
    indexed_at              DATETIME        NOT NULL COMMENT '宽表索引最后构建时间',
    INDEX idx_search_emr_summary_inv (emr_summary_text) USING INVERTED("parser" = "chinese"),
    INDEX idx_search_affirm_inv (affirmative_concepts) USING INVERTED("parser" = "chinese"),
    INDEX idx_search_diag_inv (primary_icd10_name) USING INVERTED("parser" = "chinese"),
    INDEX idx_search_dept_inv (dept_std_name) USING INVERTED,
    INDEX idx_search_modality_inv (pacs_modality) USING INVERTED
)
UNIQUE KEY(tenant_id, episode_id)
DISTRIBUTED BY HASH(episode_id) BUCKETS 16
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true"
);

-- 2. [治理监控汇总层] 科室级每日治理与质控指标汇总表 (DWS_DEPT_QUALITY_DAILY)
-- 使用 AGGREGATE KEY 支撑全院与科室维度亚秒级质控通过率、冲突拦截率与归档产率聚合查询
CREATE TABLE IF NOT EXISTS dws_dept_quality_daily (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    stat_date               DATE            NOT NULL COMMENT '统计日期',
    dept_std_code           VARCHAR(64)     NOT NULL COMMENT '标准科室编码',
    dept_std_name           VARCHAR(128)    NOT NULL COMMENT '标准科室名称',
    source_domain           VARCHAR(32)     NOT NULL COMMENT '数据域 HIS / LIS / EMR / PACS / CROSS_MODAL',
    staged_record_cnt       BIGINT          SUM DEFAULT 0 COMMENT '当日贴源缓冲接入记录数',
    deid_pass_cnt           BIGINT          SUM DEFAULT 0 COMMENT '脱敏闸门通过记录数',
    qc_checked_cnt          BIGINT          SUM DEFAULT 0 COMMENT '参与质控校验总记录数',
    qc_pass_cnt             BIGINT          SUM DEFAULT 0 COMMENT '质控一次通过记录数',
    qc_blocker_cnt          BIGINT          SUM DEFAULT 0 COMMENT '阻断级BLOCKER异常工单数',
    qc_critical_cnt         BIGINT          SUM DEFAULT 0 COMMENT '严重级CRITICAL异常工单数',
    qc_warning_cnt          BIGINT          SUM DEFAULT 0 COMMENT '警告级WARNING异常工单数',
    auto_cleaned_cnt        BIGINT          SUM DEFAULT 0 COMMENT '清洗算子自动修复记录数',
    cross_modal_conflict_cnt BIGINT         SUM DEFAULT 0 COMMENT '跨模态侧别/时空冲突拦截数',
    std_mapped_cnt          BIGINT          SUM DEFAULT 0 COMMENT '标准术语自动映射命中数',
    fused_episode_cnt       BIGINT          SUM DEFAULT 0 COMMENT '多模态融合生成病程包数',
    archived_episode_cnt    BIGINT          SUM DEFAULT 0 COMMENT '黄金归档正式发布病程包数',
    revoked_episode_cnt     BIGINT          SUM DEFAULT 0 COMMENT '当日归档撤回病程包数',
    max_pipeline_latency_ms BIGINT          MAX DEFAULT 0 COMMENT '当日治理流水线最大端到端耗时(ms)',
    last_updated_at         DATETIME        REPLACE NOT NULL COMMENT '指标最后聚合刷新时间',
    INDEX idx_dws_dept_name_inv (dept_std_name) USING INVERTED
)
AGGREGATE KEY(tenant_id, stat_date, dept_std_code, dept_std_name, source_domain)
PARTITION BY RANGE(stat_date) ()
DISTRIBUTED BY HASH(tenant_id, dept_std_code) BUCKETS 8
PROPERTIES (
    "replication_num" = "1",
    "dynamic_partition.enable" = "true",
    "dynamic_partition.time_unit" = "MONTH",
    "dynamic_partition.start" = "-24",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p",
    "dynamic_partition.buckets" = "8"
);

-- 3. [归档版本与回滚明细层] 归档版本演进与撤回历史表 (DWD_ARCHIVE_VERSION_HISTORY)
-- 使用 DUPLICATE KEY 保留只追加不可篡改的版本快照链，支撑黄金归档版本追溯、合规撤回与一键回滚
CREATE TABLE IF NOT EXISTS dwd_archive_version_history (
    tenant_id               VARCHAR(64)     NOT NULL COMMENT '租户ID',
    archive_no              VARCHAR(64)     NOT NULL COMMENT '黄金归档编号(关联DM8 GOV_ARCHIVE_LEDGER)',
    archive_version         INT             NOT NULL COMMENT '单调递增归档版本号',
    event_time              DATETIME        NOT NULL COMMENT '版本发布/修订/撤回/回滚时间戳',
    episode_id              VARCHAR(64)     NOT NULL COMMENT '多模态临床病程包ID',
    person_id               VARCHAR(64)     NOT NULL COMMENT '全局唯一伪匿名EMPI',
    operation_type          VARCHAR(24)     NOT NULL COMMENT 'PUBLISH / AMEND / REVOKE / ROLLBACK',
    prev_archive_version    INT             NULL     COMMENT '变更前版本号(首次发布为NULL)',
    rollback_to_version     INT             NULL     COMMENT '回滚目标版本号(仅ROLLBACK操作非空)',
    is_revoked              TINYINT         DEFAULT 0 COMMENT '本次事件生效后的撤回状态: 0=有效, 1=已撤回',
    modalities_mask         VARCHAR(64)     NOT NULL COMMENT '版本覆盖模态掩码 如 HIS|LIS|EMR|PACS',
    snapshot_payload_json   STRING          NOT NULL COMMENT '该版本完整多模态融合快照JSON(支撑无损回滚)',
    lineage_summary_json    STRING          NOT NULL COMMENT '算子版本与血缘链路摘要JSON',
    sm3_snapshot_hash       VARCHAR(128)    NOT NULL COMMENT '当前版本快照国密SM3摘要',
    prev_sm3_snapshot_hash  VARCHAR(128)    NULL     COMMENT '上一版本快照SM3摘要(版本防篡改链)',
    change_reason           VARCHAR(512)    NULL     COMMENT '修订、撤回或回滚变更说明',
    operator_id             VARCHAR(64)     NOT NULL COMMENT '执行操作人用户ID',
    approval_order_id       VARCHAR(64)     NULL     COMMENT '关联审批工单号',
    INDEX idx_arch_hist_reason_inv (change_reason) USING INVERTED("parser" = "chinese"),
    INDEX idx_arch_hist_op_inv (operation_type) USING INVERTED
)
DUPLICATE KEY(tenant_id, archive_no, archive_version, event_time)
DISTRIBUTED BY HASH(archive_no) BUCKETS 8
PROPERTIES ("replication_num" = "1");
