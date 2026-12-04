-- ============================================================================
-- 灵枢 · 医院全域多模态数据治理与融合平台 (Production v1.0)
-- 数据面融合湖仓脚本：Apache Doris 2.1+ (ARM64 鲲鹏信创版)
-- 标准对齐：国家卫健委 WS/T 445 电子病历基本数据集 + 国际 OHDSI OMOP CDM v5.4 & MI-CDM (医学影像扩展)
-- 核心特性：Unique Key 幂等更新 + 中文分词倒排索引 (Inverted Index) + Qwen3 1024维语义向量检索
-- ============================================================================

CREATE DATABASE IF NOT EXISTS lingshu_multimodal_cdr;
USE lingshu_multimodal_cdr;

-- 0. 双通道统一贴源缓冲表 (在线医院中台抽取 与 离线CSV/XML/DICOM导入包 统一汇入此表解耦)
CREATE TABLE IF NOT EXISTS ods_unified_staging_event (
    tenant_id           VARCHAR(64)     NOT NULL,
    staging_event_id    VARCHAR(96)     NOT NULL,
    ingest_date         DATE            NOT NULL,
    channel_source      VARCHAR(32)     NOT NULL COMMENT 'MIDDLE_PLATFORM / DB_REPLICA / OFFLINE_ZIP',
    source_domain       VARCHAR(32)     NOT NULL COMMENT 'HIS / LIS / EMR / PACS',
    source_table_or_pkg VARCHAR(128)    NOT NULL,
    raw_patient_key     VARCHAR(128)    NOT NULL,
    raw_visit_or_acc_no VARCHAR(128)    NULL,
    event_time_raw      DATETIME        NULL,
    payload_json        STRING          NOT NULL COMMENT '原始结构化行JSON或EMR/DICOM元数据头JSON',
    binary_object_uri    VARCHAR(512)    NULL     COMMENT 'SeaweedFS S3 URI (针对DICOM序列/归档PDF)',
    process_status      VARCHAR(24)     DEFAULT 'STAGED'
)
UNIQUE KEY(tenant_id, staging_event_id, ingest_date)
PARTITION BY RANGE(ingest_date) ()
DISTRIBUTED BY HASH(staging_event_id) BUCKETS 16
PROPERTIES (
    "replication_num" = "1",
    "enable_unique_key_merge_on_write" = "true",
    "dynamic_partition.enable" = "true",
    "dynamic_partition.time_unit" = "MONTH",
    "dynamic_partition.start" = "-24",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p",
    "dynamic_partition.buckets" = "16"
);

-- 1. [L1 身份融合层] 患者标准化人口学主表 (CDM_PERSON)
CREATE TABLE IF NOT EXISTS cdm_person (
    tenant_id           VARCHAR(64)     NOT NULL,
    person_id           VARCHAR(64)     NOT NULL COMMENT '全局唯一伪匿名EMPI',
    gender_std_code     VARCHAR(16)     NOT NULL COMMENT 'GB/T 2261.1',
    gender_std_name     VARCHAR(16)     NOT NULL,
    birth_year_shifted  INT             NULL,
    age_band_std        VARCHAR(16)     NOT NULL COMMENT '>89岁泛化为90+',
    abo_blood_code      VARCHAR(16)     NULL,
    rh_blood_code       VARCHAR(16)     NULL,
    has_his             TINYINT         DEFAULT 0,
    has_lis             TINYINT         DEFAULT 0,
    has_emr             TINYINT         DEFAULT 0,
    has_pacs            TINYINT         DEFAULT 0,
    updated_at          DATETIME        NOT NULL
)
UNIQUE KEY(tenant_id, person_id)
DISTRIBUTED BY HASH(person_id) BUCKETS 8
PROPERTIES ("replication_num" = "1", "enable_unique_key_merge_on_write" = "true");

-- 2. [L2 就诊融合层] 门急诊/住院标准化就诊主表 (CDM_VISIT_OCCURRENCE)
CREATE TABLE IF NOT EXISTS cdm_visit_occurrence (
    tenant_id               VARCHAR(64)     NOT NULL,
    visit_occurrence_id     VARCHAR(64)     NOT NULL,
    person_id               VARCHAR(64)     NOT NULL,
    admit_date_shifted      DATE            NOT NULL,
    discharge_date_shifted  DATE            NULL,
    visit_type_std          VARCHAR(24)     NOT NULL COMMENT 'INPATIENT / OUTPATIENT / EMERGENCY',
    dept_std_code           VARCHAR(64)     NULL,
    dept_std_name           VARCHAR(128)    NOT NULL,
    los_days                INT             DEFAULT 0,
    primary_icd10_code      VARCHAR(64)     NULL     COMMENT '国临版2.0主诊断码',
    primary_icd10_name      VARCHAR(256)    NULL,
    pipeline_stage          VARCHAR(24)     NOT NULL COMMENT 'BLOCKED / CLEANED / FUSED / ARCHIVED',
    archive_no              VARCHAR(64)     NULL,
    INDEX idx_dept_inv (dept_std_name) USING INVERTED,
    INDEX idx_diag_inv (primary_icd10_name) USING INVERTED("parser" = "chinese")
)
UNIQUE KEY(tenant_id, visit_occurrence_id, admit_date_shifted)
DISTRIBUTED BY HASH(person_id) BUCKETS 16
PROPERTIES ("replication_num" = "1", "enable_unique_key_merge_on_write" = "true");

-- 3. [L2 病程时空融合核心表] 多模态临床事件融合包 (CDM_EPISODE_FUSION)
-- 自动将同一患者围手术期/急性事件期的 HIS诊断手术 + LIS检验 + EMR文书 + PACS影像序列聚合为一个可科研消费的融合单元
CREATE TABLE IF NOT EXISTS cdm_episode_fusion (
    tenant_id               VARCHAR(64)     NOT NULL,
    episode_id              VARCHAR(64)     NOT NULL,
    person_id               VARCHAR(64)     NOT NULL,
    visit_occurrence_id     VARCHAR(64)     NULL,
    episode_category        VARCHAR(64)     NOT NULL COMMENT '围手术期多模态包 / 急性冠脉PCI多模态包 / 慢病随访包',
    anchor_event_date       DATE            NOT NULL,
    alignment_method        VARCHAR(32)     NOT NULL COMMENT 'EXACT_APPLY_NO (申请单硬关联) / TEMPORAL_WINDOW (时间窗智能对齐)',
    alignment_confidence    DECIMAL(5,2)    NOT NULL,
    his_diag_icd10          VARCHAR(64)     NULL,
    his_proc_icd9           VARCHAR(64)     NULL,
    lis_metric_count        INT             DEFAULT 0,
    emr_doc_count           INT             DEFAULT 0,
    pacs_series_count       INT             DEFAULT 0,
    modalities_bitmap_str   VARCHAR(64)     NOT NULL COMMENT '如 HIS+LIS+EMR+PACS',
    cross_modal_qc_status   VARCHAR(24)     DEFAULT 'PASS' COMMENT 'PASS / CONFLICT_BLOCKED',
    summary_json            STRING          NOT NULL
)
UNIQUE KEY(tenant_id, episode_id)
DISTRIBUTED BY HASH(person_id) BUCKETS 16
PROPERTIES ("replication_num" = "1", "enable_unique_key_merge_on_write" = "true");

-- 4. [LIS 定量与定性标准化明细表] (CDM_MEASUREMENT_LIS)
CREATE TABLE IF NOT EXISTS cdm_measurement_lis (
    tenant_id               VARCHAR(64)     NOT NULL,
    measurement_id          VARCHAR(64)     NOT NULL,
    person_id               VARCHAR(64)     NOT NULL,
    visit_occurrence_id     VARCHAR(64)     NULL,
    episode_id              VARCHAR(64)     NULL,
    measure_time_shifted    DATETIME        NOT NULL,
    loinc_code              VARCHAR(32)     NOT NULL,
    loinc_std_name          VARCHAR(256)    NOT NULL,
    local_item_name         VARCHAR(256)    NULL,
    value_as_number         DOUBLE          NULL     COMMENT '经单位换算清洗后的标准定量数值',
    value_as_concept        VARCHAR(64)     NULL     COMMENT '标准化定性结果 NEGATIVE / WEAK_POS / POSITIVE',
    unit_std                VARCHAR(32)     NULL     COMMENT '国标统一单位 如 mmol/L',
    range_low               DOUBLE          NULL,
    range_high              DOUBLE          NULL,
    abnormal_flag           VARCHAR(16)     NULL     COMMENT 'NORMAL / HIGH / LOW / CRITICAL_PANIC'
)
UNIQUE KEY(tenant_id, measurement_id, measure_time_shifted)
DISTRIBUTED BY HASH(person_id) BUCKETS 16
PROPERTIES ("replication_num" = "1", "enable_unique_key_merge_on_write" = "true");

-- 5. [EMR/报告 Qwen3 后结构化与混合语义向量表] (CDM_NOTE_NLP_QWEN)
CREATE TABLE IF NOT EXISTS cdm_note_nlp_qwen (
    tenant_id               VARCHAR(64)     NOT NULL,
    note_chunk_id           VARCHAR(64)     NOT NULL,
    person_id               VARCHAR(64)     NOT NULL,
    visit_occurrence_id     VARCHAR(64)     NULL,
    episode_id              VARCHAR(64)     NULL,
    note_domain             VARCHAR(32)     NOT NULL COMMENT 'EMR_ADMIT / EMR_DISCHARGE / EMR_SURGERY / PACS_REPORT / PATHOLOGY_REPORT',
    section_std_code        VARCHAR(32)     NOT NULL COMMENT 'CHIEF_COMPLAINT / PRESENT_ILLNESS / IMPRESSION',
    deid_clean_text         STRING          NOT NULL,
    extracted_entities_json STRING          NOT NULL COMMENT 'Qwen3-32B Guided JSON 抽取的标准化实体、关系与指标',
    affirmative_concepts    STRING          NULL     COMMENT '剔除否认/家族史后的患者本人阳性概念词串',
    negated_or_family_terms STRING          NULL     COMMENT 'Qwen3-4B 识别出的否认排除/既往/家族史词串',
    qwen3_embedding_1024    ARRAY<FLOAT>    NOT NULL COMMENT 'Qwen3-Embedding-4B Matryoshka 1024维稠密语义向量',
    INDEX idx_clean_text_inv (deid_clean_text) USING INVERTED("parser" = "chinese"),
    INDEX idx_affirm_inv (affirmative_concepts) USING INVERTED("parser" = "chinese")
)
UNIQUE KEY(tenant_id, note_chunk_id)
DISTRIBUTED BY HASH(person_id) BUCKETS 16
PROPERTIES ("replication_num" = "1", "enable_unique_key_merge_on_write" = "true");

-- 6. [PACS 影像扩展核心表 1：OMOP MI-CDM 影像序列发生表] (MI_IMAGE_OCCURRENCE)
-- 解决医院 PACS SeriesDescription 混乱无法检索的痛点，存储标准化物理参数与 DICOMweb URI 指针
CREATE TABLE IF NOT EXISTS mi_image_occurrence (
    tenant_id               VARCHAR(64)     NOT NULL,
    image_occurrence_id     VARCHAR(64)     NOT NULL,
    person_id               VARCHAR(64)     NOT NULL,
    visit_occurrence_id     VARCHAR(64)     NULL,
    episode_id              VARCHAR(64)     NULL,
    study_date_shifted      DATE            NOT NULL,
    study_instance_uid      VARCHAR(128)    NOT NULL COMMENT '脱敏重映射后的合规 StudyInstanceUID',
    series_instance_uid     VARCHAR(128)    NOT NULL,
    modality_code           VARCHAR(16)     NOT NULL COMMENT 'CT / MR / DR / US / XA / PT / MG',
    radlex_body_part_code   VARCHAR(64)     NOT NULL COMMENT 'RadLex 标准解剖部位码',
    body_part_std_name      VARCHAR(128)    NOT NULL COMMENT '如 胸部 / 头颅 / 冠状动脉',
    laterality_std          VARCHAR(16)     NULL     COMMENT 'LEFT / RIGHT / BILATERAL / UNPAIRED (支撑跨模态左右侧别质控)',
    raw_series_desc         VARCHAR(256)    NULL     COMMENT '医院技师手输原始序列描述',
    std_protocol_code       VARCHAR(64)     NOT NULL COMMENT '平台标准化序列协议码 如 CT_CHEST_PLAIN_THIN_1MM',
    std_protocol_name       VARCHAR(128)    NOT NULL,
    contrast_phase          VARCHAR(32)     DEFAULT 'NON_CONTRAST' COMMENT 'NON_CONTRAST / ARTERIAL / VENOUS / DELAYED',
    slice_thickness_mm      DOUBLE          NULL,
    slice_spacing_mm        DOUBLE          NULL,
    instance_slice_count    INT             NOT NULL,
    pixel_deid_verified     TINYINT         DEFAULT 1 COMMENT '烧录文字像素擦除核验标记',
    slice_continuity_pass   TINYINT         DEFAULT 1 COMMENT '序列无断层/缺层质检通过标记',
    dicomweb_wado_uri       VARCHAR(512)    NOT NULL COMMENT '指向 dcm4chee-arc / SeaweedFS 的流式加载URI',
    INDEX idx_proto_inv (std_protocol_name) USING INVERTED("parser" = "chinese")
)
UNIQUE KEY(tenant_id, image_occurrence_id, study_date_shifted)
DISTRIBUTED BY HASH(person_id) BUCKETS 16
PROPERTIES ("replication_num" = "1", "enable_unique_key_merge_on_write" = "true");

-- 7. [PACS 影像扩展核心表 2：OMOP MI-CDM 影像定量与征象特征表] (MI_IMAGE_FEATURE)
CREATE TABLE IF NOT EXISTS mi_image_feature (
    tenant_id               VARCHAR(64)     NOT NULL,
    image_feature_id        VARCHAR(64)     NOT NULL,
    image_occurrence_id     VARCHAR(64)     NOT NULL,
    person_id               VARCHAR(64)     NOT NULL,
    episode_id              VARCHAR(64)     NULL,
    finding_type_std        VARCHAR(64)     NOT NULL COMMENT '如 肺磨玻璃结节 / 冠脉前降支狭窄 / 脑黑质燕尾征改变',
    anatomic_site_std       VARCHAR(128)    NOT NULL COMMENT '如 右肺上叶尖后段 / 左前降支近段',
    laterality_std          VARCHAR(16)     NULL     COMMENT 'LEFT / RIGHT / BILATERAL',
    max_diameter_mm         DOUBLE          NULL,
    solid_ratio_pct         DOUBLE          NULL,
    stenosis_pct            DOUBLE          NULL,
    rads_grade              VARCHAR(32)     NULL     COMMENT 'Lung-RADS 4X / BI-RADS 4B / TI-RADS',
    extractor_provenance    VARCHAR(64)     NOT NULL COMMENT 'QWEN3_REPORT_NLP / MONAI_SEG_MODEL / RADIOLOGIST_QC',
    dicom_seg_uri           VARCHAR(512)    NULL
)
UNIQUE KEY(tenant_id, image_feature_id)
DISTRIBUTED BY HASH(person_id) BUCKETS 16
PROPERTIES ("replication_num" = "1", "enable_unique_key_merge_on_write" = "true");
