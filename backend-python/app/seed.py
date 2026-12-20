"""初始化医生个人科研数据库种子数据（胸外科肺结节多模态队列 + 综合治理演示队列）."""

from __future__ import annotations

import json
import sqlite3

from app.crypto_utils import compute_patient_empi, now_str, sm3_hex
from app.db import ResearchDatabase

DEFAULT_TENANT_ID = "HOSP_FIRST_AFFILIATED"


def ensure_default_workspaces_and_seed(db: ResearchDatabase) -> None:
    """若数据库为空，写入默认工作空间与一套高质量多模态科研种子数据；若已存在则幂等补齐新增开源预标注引擎与数字病理种子."""
    with db.session() as conn:
        ts = now_str()
        cnt = conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0]
        if cnt > 0:
            ws_rows = conn.execute("SELECT tenant_id FROM workspaces").fetchall()
            for wr in ws_rows:
                _ensure_preannotation_engines(conn, wr["tenant_id"], ts)
            _ensure_seed_pathology(conn, DEFAULT_TENANT_ID, ts)
            return
        workspaces = [
            (
                "HOSP_FIRST_AFFILIATED",
                "DR-RESEARCH-01",
                "医生个人多模态科研数据库（胸外科·心内·内分泌）",
                "LOCAL_RESEARCH_DB",
                "林主治医师",
                "支持医生本地上传 HIS/LIS/EMR/PACS 数据并持久化为个人科研库",
                "本地 SQLite 科研库 · 兼容 DM8/Doris + Qwen3",
                "ACTIVE",
                ts,
            ),
            (
                "DOC_LUNG_COHORT",
                "DR-LUNG-02",
                "早期肺癌磨玻璃结节随访专病库",
                "LOCAL_RESEARCH_DB",
                "郑主任医师",
                "面向肺结节微创切除患者术前薄层 CT、CEA 检验与病理随访",
                "本地 SQLite 科研库 · Qwen3-VL / 32B 就绪",
                "ACTIVE",
                ts,
            ),
            (
                "MULTICENTER_SAAS_01",
                "MC-UNION-01",
                "区域医联体多中心专病协作库",
                "MULTICENTER_SAAS",
                "科研协作组",
                "院端前置脱敏后汇聚多中心科研队列",
                "Ascend 910B × 2 + DM8/Doris",
                "ACTIVE",
                ts,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO workspaces (
                tenant_id, tenant_code, hospital_name, deploy_mode,
                owner_name, description, npu_node_spec, active_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            workspaces,
        )

        # 为默认科研库注入基础配置与多模态科研样本
        _seed_tenant_defaults(conn, db, DEFAULT_TENANT_ID, with_sample_cases=True)
        _seed_tenant_defaults(conn, db, "DOC_LUNG_COHORT", with_sample_cases=False)
        _seed_tenant_defaults(conn, db, "MULTICENTER_SAAS_01", with_sample_cases=False)


def seed_new_workspace_defaults(
    conn: sqlite3.Connection,
    db: ResearchDatabase,
    tenant_id: str,
    with_sample_cases: bool = False,
) -> None:
    _seed_tenant_defaults(conn, db, tenant_id, with_sample_cases=with_sample_cases)


def _ensure_preannotation_engines(conn: sqlite3.Connection, tenant_id: str, ts: str) -> None:
    """为指定科研空间幂等注册 6 类商业友好许可证（Apache-2.0 / MIT）的开源预标注连接器."""
    engines = [
        (
            f"ENG_{tenant_id}_MONAI",
            tenant_id,
            "MONAI_LABEL",
            "MONAI Label 医学影像预分割服务",
            "MONAI_REST",
            "PACS",
            "Apache-2.0",
            "",
            "deepedit_lung_nodule",
            "",
            1,
            "LOCAL_DICOM_HU_OTSU",
            "LOCAL_READY",
            14,
            ts,
        ),
        (
            f"ENG_{tenant_id}_MEDSAM",
            tenant_id,
            "MEDSAM_PROMPT",
            "MedSAM 框/点提示交互式分割引擎",
            "MEDSAM_HTTP",
            "PACS_PATHOLOGY",
            "Apache-2.0",
            "",
            "medsam-vit-base",
            "",
            1,
            "LOCAL_RADIAL_CONTOUR",
            "LOCAL_READY",
            11,
            ts,
        ),
        (
            f"ENG_{tenant_id}_LSML",
            tenant_id,
            "LS_ML_BACKEND",
            "Label Studio ML Backend 通用预标注网关",
            "LABEL_STUDIO_ML",
            "EMR_MULTIMODAL",
            "Apache-2.0",
            "",
            "ls-clinical-ner-relation",
            "",
            1,
            "LOCAL_CLINICAL_NER_REL",
            "LOCAL_READY",
            9,
            ts,
        ),
        (
            f"ENG_{tenant_id}_QWEN3",
            tenant_id,
            "QWEN3_VLLM",
            "vLLM-Ascend Qwen3-32B 临床实体关系抽取",
            "OPENAI_COMPAT",
            "EMR",
            "Apache-2.0",
            "",
            "Qwen3-32B-Medical",
            "",
            1,
            "LOCAL_CLINICAL_NER_REL",
            "LOCAL_READY",
            18,
            ts,
        ),
        (
            f"ENG_{tenant_id}_OCR",
            tenant_id,
            "PADDLE_OCR",
            "PaddleOCR / Qwen3-VL 扫描报告识别适配器",
            "OCR_HTTP",
            "EMR_SCAN",
            "Apache-2.0",
            "",
            "PP-OCRv4-Med",
            "",
            1,
            "LOCAL_REPORT_PARSER",
            "LOCAL_READY",
            15,
            ts,
        ),
        (
            f"ENG_{tenant_id}_PRESIDIO",
            tenant_id,
            "PRESIDIO_PII",
            "Microsoft Presidio 临床隐私 PHI 预打标",
            "PRESIDIO_REST",
            "PRIVACY_EMR",
            "MIT",
            "",
            "presidio-analyzer-zh",
            "",
            1,
            "LOCAL_GBT39725_REGEX",
            "LOCAL_READY",
            6,
            ts,
        ),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO preannotation_engines (
            engine_id, tenant_id, engine_code, engine_name, protocol_type,
            modality_scope, license_spdx, endpoint_url, model_name, auth_token,
            enabled, fallback_mode, last_status, last_latency_ms, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        engines,
    )


def _ensure_seed_pathology(conn: sqlite3.Connection, tenant_id: str, ts: str) -> None:
    """为含示例病例的科研库幂等注入数字病理切片与 QuPath 兼容 GeoJSON 多边形标注."""
    has_visit = conn.execute("SELECT COUNT(*) FROM raw_visits WHERE tenant_id = ?", (tenant_id,)).fetchone()[0]
    if has_visit == 0:
        return
    ep1 = f"EPI_{sm3_hex(f'{tenant_id}|ZY202610001')[:8]}"
    ep2 = f"EPI_{sm3_hex(f'{tenant_id}|ZY202610019')[:8]}"
    slides = [
        (
            f"SLIDE_{tenant_id}_001",
            tenant_id,
            "BATCH_SEED_001",
            ep1,
            "PA-2026-11081-A1",
            "H&E",
            "40x",
            "右肺上叶前段切除标本",
            "浸润性肺腺癌（腺泡型为主 70%，贴壁型 30%，未见脉管癌栓）",
            1600,
            1100,
            0.25,
            "",
            ts,
        ),
        (
            f"SLIDE_{tenant_id}_002",
            tenant_id,
            "BATCH_SEED_001",
            ep1,
            "PA-2026-11081-IHC",
            "PD-L1 (22C3) IHC",
            "20x",
            "右肺上叶前段免疫组化",
            "PD-L1 TPS = 35%（部分肿瘤细胞膜中-强阳性着色）",
            1600,
            1100,
            0.50,
            "",
            ts,
        ),
        (
            f"SLIDE_{tenant_id}_003",
            tenant_id,
            "BATCH_SEED_001",
            ep2,
            "PA-2026-10192-A2",
            "H&E",
            "40x",
            "右肺上叶尖后段切除标本",
            "浸润性肺腺癌（实体型与微乳头成分占 40%）",
            1600,
            1100,
            0.25,
            "",
            ts,
        ),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO pathology_slides (
            slide_id, tenant_id, batch_id, episode_id, specimen_no, stain_type,
            objective_mag, organ_site, histology_diag, width_px, height_px, mpp_um, storage_rel_path, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        slides,
    )

    s1_id = f"SLIDE_{tenant_id}_001"
    s2_id = f"SLIDE_{tenant_id}_002"
    s3_id = f"SLIDE_{tenant_id}_003"
    tumor_poly = [[0.18, 0.20], [0.51, 0.18], [0.54, 0.69], [0.22, 0.71]]
    til_poly = [[0.53, 0.38], [0.66, 0.38], [0.66, 0.68], [0.53, 0.68]]
    pdl1_poly = [[0.20, 0.22], [0.50, 0.21], [0.52, 0.66], [0.21, 0.67]]
    micropap_poly = [[0.22, 0.24], [0.52, 0.22], [0.53, 0.68], [0.24, 0.70]]
    annos = [
        (
            f"PANNO_{tenant_id}_001",
            tenant_id,
            ep1,
            s1_id,
            "POLYGON",
            json.dumps(tumor_poly),
            "肿瘤浸润区 (Tumor)",
            "#cb2634",
            None,
            186400.0,
            "PATHOLOGIST_QC",
            "周病理主任",
            "腺泡型异型腺管浸润灶，核浆比增高",
            ts,
        ),
        (
            f"PANNO_{tenant_id}_002",
            tenant_id,
            ep1,
            s1_id,
            "POLYGON",
            json.dumps(til_poly),
            "间质淋巴细胞 (TILs)",
            "#165dff",
            28.5,
            42800.0,
            "MEDSAM_ASSIST",
            "周病理主任",
            "肿瘤边缘间质密集淋巴细胞浸润带",
            ts,
        ),
        (
            f"PANNO_{tenant_id}_003",
            tenant_id,
            ep1,
            s2_id,
            "POLYGON",
            json.dumps(pdl1_poly),
            "PD-L1 阳性肿瘤区",
            "#d25f00",
            35.0,
            162000.0,
            "PATHOLOGIST_QC",
            "周病理主任",
            "TPS 35% 细胞膜阳性区（兼容 QuPath 导出）",
            ts,
        ),
        (
            f"PANNO_{tenant_id}_004",
            tenant_id,
            ep2,
            s3_id,
            "POLYGON",
            json.dumps(micropap_poly),
            "肿瘤浸润区 (Tumor)",
            "#cb2634",
            40.0,
            174200.0,
            "PATHOLOGIST_QC",
            "周病理主任",
            "实体型伴微乳头高危亚型浸润灶",
            ts,
        ),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO pathology_annotations (
            path_anno_id, tenant_id, episode_id, slide_id, geometry_type, coordinates_json,
            cell_class, qupath_color, positive_pct, area_um2, provenance, annotator, note, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        annos,
    )


def _seed_tenant_defaults(
    conn: sqlite3.Connection,
    db: ResearchDatabase,
    tenant_id: str,
    with_sample_cases: bool,
) -> None:
    ts = now_str()
    _ensure_preannotation_engines(conn, tenant_id, ts)

    # 1. 默认融合时间窗策略（分病种/临床场景）
    policies = [
        (f"POL_{tenant_id}_THORACIC", tenant_id, "肺结节/胸外科手术事件", "PROCEDURE", 14, 7, 30, 7, 30, 1, "胸外科", ts),
        (f"POL_{tenant_id}_CARDIO", tenant_id, "急性冠脉综合征/PCI事件", "ADMISSION", 7, 7, 7, 7, 14, 1, "心血管内科", ts),
        (f"POL_{tenant_id}_CHRONIC", tenant_id, "慢病/内分泌代谢住院事件", "ADMISSION", 14, 7, 21, 7, 14, 1, "内分泌", ts),
        (f"POL_{tenant_id}_GENERAL", tenant_id, "通用多模态临床就诊事件", "ADMISSION", 14, 7, 14, 7, 21, 1, "", ts),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO fusion_policies (
            policy_id, tenant_id, episode_type, anchor_event_domain,
            lis_pre_days, lis_post_days, pacs_pre_days, pacs_post_days,
            pathology_post_days, priority_exact_key, dept_match_hint, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        policies,
    )

    # 2. 默认可配置质控规则
    rules = [
        ("CROSS-LATERALITY-001", tenant_id, "CROSS_MODAL", "跨模态融合一致性", "HIS诊断解剖侧别与PACS病灶侧别一致性校验", "QWEN3_SEMANTIC_CHECK", "his.diag_laterality == pacs.laterality_std", "FIX_CROSS_MODAL_LATERALITY", "BLOCKER", 1, ts),
        ("WS445-TIME-001", tenant_id, "HIS", "合理性", "入出院日期逻辑顺序校验（出院不得早于入院）", "DORIS_SQL", "discharge_date >= admit_date", "SWAP_ADMIT_DISCHARGE", "CRITICAL", 1, ts),
        ("DQD-GENDER-014", tenant_id, "HIS", "一致性", "性别与专属疾病诊断一致性校验（如男患妊娠）", "AVIATOR_EXPR", "!(sex == '男' && diag.contains('妊娠'))", "FIX_GENDER_DIAG", "BLOCKER", 1, ts),
        ("LOINC-UNIT-008", tenant_id, "LIS", "规范性", "空腹血糖计量单位国标一致性校验（禁止混用 mg/dL）", "AVIATOR_EXPR", "!(item == 'JY_FPG' && unit == 'mg/dL')", "UNIT_CONVERT_MGDL_TO_MMOLL", "WARNING", 1, ts),
        ("DQD-PLAUS-029", tenant_id, "LIS", "合理性", "HbA1c 生理极限值域校验 [2.5%, 25.0%]", "DORIS_SQL", "hba1c BETWEEN 2.5 AND 25.0", "FIX_HBA1C_DECIMAL", "CRITICAL", 1, ts),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO qc_rules (
            rule_code, tenant_id, target_domain, dimension, rule_name,
            engine_expr_type, rule_expression, clean_operator_code, severity, enabled, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rules,
    )

    # 3. 默认字段映射模板
    templates = [
        (
            f"TPL_{tenant_id}_HIS_STD",
            tenant_id,
            "临床科研 HIS 标准 CSV 模板",
            "HIS",
            "通用/卫宁HIS",
            json.dumps(
                [
                    {"sourceColumn": "syxh", "sampleValue": "ZY20261001", "targetField": "syxh", "autoMatched": True},
                    {"sourceColumn": "pat_name", "sampleValue": "张某某", "targetField": "pat_name", "autoMatched": True},
                    {"sourceColumn": "id_card", "sampleValue": "31010419620514281X", "targetField": "id_card", "autoMatched": True},
                    {"sourceColumn": "dept_name", "sampleValue": "胸外科", "targetField": "dept_name", "autoMatched": True},
                    {"sourceColumn": "admit_date", "sampleValue": "2026-10-08", "targetField": "admit_date", "autoMatched": True},
                    {"sourceColumn": "local_diag_name", "sampleValue": "右肺上叶恶性肿瘤", "targetField": "local_diag_name", "autoMatched": True},
                ],
                ensure_ascii=False,
            ),
            "系统预置",
            ts,
        ),
        (
            f"TPL_{tenant_id}_LIS_STD",
            tenant_id,
            "检验定量指标 LIS 标准 CSV 模板",
            "LIS",
            "通用/卫宁LIS",
            json.dumps(
                [
                    {"sourceColumn": "lab_id", "sampleValue": "LIS_001", "targetField": "lab_id", "autoMatched": True},
                    {"sourceColumn": "pat_id_card", "sampleValue": "31010419620514281X", "targetField": "pat_id_card", "autoMatched": True},
                    {"sourceColumn": "exam_date", "sampleValue": "2026-10-06", "targetField": "exam_date", "autoMatched": True},
                    {"sourceColumn": "local_name", "sampleValue": "癌胚抗原CEA", "targetField": "local_name", "autoMatched": True},
                    {"sourceColumn": "val", "sampleValue": "9.8", "targetField": "val", "autoMatched": True},
                    {"sourceColumn": "unit", "sampleValue": "ng/mL", "targetField": "unit", "autoMatched": True},
                ],
                ensure_ascii=False,
            ),
            "系统预置",
            ts,
        ),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO mapping_templates (
            template_id, tenant_id, template_name, source_domain, vendor_tag, mappings_json, created_by, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        templates,
    )

    # 4. 在线数据源占位（支持院内扩展）
    conns = [
        (f"CONN_{tenant_id}_MP", tenant_id, "DATA_MIDDLE_PLATFORM", "HIS", "医院数据中台视图", "SeaTunnel JDBC", "双水位线增量", "0 */15 * * * ?", "UPDATE_TIME", "2026-12-20 08:00:00", 200, "ONLINE", ts),
        (f"CONN_{tenant_id}_LIS", tenant_id, "DB_READONLY_REPLICA", "LIS", "卫宁 LIS 只读备库", "SQL Server AlwaysOn", "增量定时", "0 */10 * * * ?", "REPORT_TIME", "2026-12-20 08:05:00", 150, "ONLINE", ts),
        (f"CONN_{tenant_id}_PACS", tenant_id, "DICOM_QR", "PACS", "院内 PACS / dcm4chee", "DICOMweb WADO-RS", "C-MOVE 异步", "0 */30 * * * ?", "STUDY_DATE", "2026-12-20 07:30:00", 80, "ONLINE", ts),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO datasources (
            conn_id, tenant_id, channel_type, source_domain, vendor_profile, engine_type,
            sync_mode, cron_expr, watermark_column, last_watermark_val, rate_limit_qps, health_status, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        conns,
    )

    # 5. 默认术语标准映射词条
    terms = [
        (f"MAP_{tenant_id}_001", tenant_id, "CONDITION", "WINNING_HIS", "WN_TH_009", "右肺上叶浸润性腺癌", "ICD-10-CN-2.0", "C34.101", "右肺上叶恶性肿瘤", 0.97, "APPROVED", "跨院知识库复用", ts),
        (f"MAP_{tenant_id}_002", tenant_id, "CONDITION", "WINNING_HIS", "WN_DM_021", "2型糖网病(增殖前期)", "ICD-10-CN-2.0", "E11.300x021", "2型糖尿病性视网膜病变", 0.94, "APPROVED", "跨院知识库复用", ts),
        (f"MAP_{tenant_id}_003", tenant_id, "CONDITION", "WINNING_HIS", "WN_CV_102", "非ST抬高心梗", "ICD-10-CN-2.0", "I21.401", "急性非ST段抬高型心肌梗死", 0.96, "APPROVED", "跨院知识库复用", ts),
        (f"MAP_{tenant_id}_004", tenant_id, "PROCEDURE", "WINNING_HIS", "WN_OP_511", "胸腔镜右上肺叶根治切除", "ICD-9-CM-3", "32.4100x002", "胸腔镜下右肺上叶切除术", 0.93, "PENDING", "", ts),
        (f"MAP_{tenant_id}_005", tenant_id, "MEASUREMENT_LIS", "WINNING_LIS", "JY_CEA", "癌胚抗原CEA", "LOINC", "2039-6", "癌胚抗原 (CEA) [ng/mL]", 0.98, "APPROVED", "跨院知识库复用", ts),
        (f"MAP_{tenant_id}_006", tenant_id, "MEASUREMENT_LIS", "WINNING_LIS", "JY_HBA1C", "糖化血红蛋白GHb", "LOINC", "4548-4", "糖化血红蛋白A1c [%]", 0.91, "PENDING", "", ts),
        (f"MAP_{tenant_id}_007", tenant_id, "PACS_PROTOCOL", "GE_CT", "LUNG_1MM_RECON", "LUNG THIN 1.0 RECON R-UPPER", "RadLex", "CT_CHEST_PLAIN_THIN_1MM", "胸部CT平扫薄层重建(1.0mm)", 0.95, "APPROVED", "DICOM规则自动归一", ts),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO concept_mappings (
            map_id, tenant_id, domain_id, vendor_tag, local_code, local_term_raw,
            std_vocabulary, std_code, std_name, qwen_embed_sim, map_status, reviewed_by, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        terms,
    )

    if not with_sample_cases:
        db.append_audit(conn, tenant_id, "SYSTEM", "WORKSPACE_INITIALIZED", tenant_id, "林主治医师", {"mode": "EMPTY_RESEARCH_DB"})
        return

    # 6. 写入丰富且覆盖全部业务场景的初始医生科研样本（含孤儿记录、跨模态冲突、双盲标注分歧、ROI 标注）
    conn.execute(
        """
        INSERT INTO import_batches (
            batch_id, tenant_id, package_name, source_type, source_dept, storage_path,
            modalities_json, file_count, parsed_record_cnt, has_foreign_apply_no, parse_status,
            template_name, manifest_json, unmapped_json, created_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "BATCH_SEED_001",
            tenant_id,
            "胸外科_内分泌_心内_多模态基线科研包.zip",
            "PRESET_DEMO",
            "多学科联合科研队列",
            "builtin://seed",
            json.dumps(["HIS", "LIS", "EMR", "PACS"], ensure_ascii=False),
            12,
            6,
            0,
            "STAGED",
            "临床科研 HIS 标准 CSV 模板",
            json.dumps(
                [
                    {"relativePath": "his/visits.csv", "modality": "HIS", "size": 2480, "mappingStatus": "MAPPED", "detail": "6 例临床就诊基线记录"},
                    {"relativePath": "lis/labs.csv", "modality": "LIS", "size": 1920, "mappingStatus": "MAPPED", "detail": "9 条检验记录（含时间窗与孤儿测试项）"},
                    {"relativePath": "emr/discharge_notes.xml", "modality": "EMR", "size": 4360, "mappingStatus": "MAPPED", "detail": "5 份脱敏后结构化病历文书"},
                    {"relativePath": "pacs/ct_mr_xa_index.csv", "modality": "PACS", "size": 1850, "mappingStatus": "MAPPED", "detail": "5 套 DICOM 影像序列（含 1 套待手动挂接孤儿序列）"},
                ],
                ensure_ascii=False,
            ),
            "[]",
            "林主治医师",
            "2026-12-18 09:30:00",
        ),
    )

    visits = [
        ("V_001", tenant_id, "BATCH_SEED_001", "ZY202610001", "OFFLINE_PACKAGE_ZIP", "his/visits.csv", "INPATIENT", "ZY900101", "陆振华", "310112196004155512", "男", "1960-04-15", 66, "13701998877", "上海市闵行区水清路500弄3号", "胸外科", "2026-11-08", "2026-11-17", "WN_TH_009", "右肺上叶恶性肿瘤", "RIGHT", "WN_OP_511", "胸腔镜下右肺上叶切除术", ts),
        ("V_002", tenant_id, "BATCH_SEED_001", "ZY202610019", "OFFLINE_PACKAGE_ZIP", "his/visits.csv", "INPATIENT", "ZY900119", "林晓雯", "31010619680923442X", "女", "1968-09-23", 58, "13918886622", "上海市静安区愚园路220号", "胸外科", "2026-10-08", "2026-10-16", "WN_TH_010", "左上肺腺癌", "LEFT", "WN_OP_511", "胸腔镜下右肺上叶切除术", ts),
        ("V_003", tenant_id, "BATCH_SEED_001", "ZY202608001", "MIDDLE_PLATFORM", "DWD_HIS_ZY_BRSYK", "INPATIENT", "ZY00891201", "陈建国", "31010419620514281X", "男", "1962-05-14", 64, "13817654321", "上海市徐汇区漕溪北路418弄", "内分泌代谢科", "2026-08-10", "2026-08-18", "WN_DM_021", "2型糖网病(增殖前期)", "BILATERAL", "WN_OP_881", "眼底视网膜激光光凝术", ts),
        ("V_004", tenant_id, "BATCH_SEED_001", "ZY202609022", "MIDDLE_PLATFORM", "DWD_HIS_ZY_BRSYK", "INPATIENT", "ZY00892204", "沈国强", "320502195103110035", "男", "1951-03-11", 75, "13601667788", "江苏省苏州市姑苏区人民路88号", "心血管内科", "2026-09-04", "2026-09-12", "WN_CV_102", "急性非ST段抬高型心肌梗死", "UNPAIRED", "WN_OP_301", "经皮冠状动脉药物洗脱支架置入术", ts),
        ("V_005", tenant_id, "BATCH_SEED_001", "ZY202609088", "MIDDLE_PLATFORM", "DWD_HIS_ZY_BRSYK", "INPATIENT", "ZY00898812", "周建平", "330106193302080913", "男", "1933-02-08", 93, "13588881122", "浙江省杭州市西湖区文三路99号", "神经内科", "2026-09-12", "2026-09-21", "WN_NE_005", "帕金森病", "BILATERAL", "", "", ts),
        ("V_006", tenant_id, "BATCH_SEED_001", "ZY202610055", "OFFLINE_PACKAGE_ZIP", "his/visits.csv", "INPATIENT", "ZY900155", "马志强", "310109197011224119", "男", "1970-11-22", 56, "13900112233", "上海市虹口区四川北路108号", "内分泌代谢科", "2026-10-20", "2026-10-16", "WN_DM_001", "2型糖尿病", "UNPAIRED", "", "", ts),
    ]
    conn.executemany(
        """
        INSERT INTO raw_visits (
            id, tenant_id, batch_id, syxh, channel, source_table, visit_type, zyhm,
            pat_name, id_card, sex_name, birth_date, age, phone, address, dept_name,
            admit_date, discharge_date, local_diag_code, local_diag_name, diag_laterality,
            local_proc_code, local_proc_name, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        visits,
    )

    labs = [
        ("LAB_001", tenant_id, "BATCH_SEED_001", "", "310112196004155512", "2026-11-06", "JY_CEA", "癌胚抗原CEA", "2039-6", "癌胚抗原 (CEA)", 9.8, "9.8", "ng/mL", "0-5.0", 0.0, 5.0, "HIGH", ts),
        ("LAB_002", tenant_id, "BATCH_SEED_001", "", "31010619680923442X", "2026-10-05", "JY_CEA", "癌胚抗原CEA", "2039-6", "癌胚抗原 (CEA)", 12.4, "12.4", "ng/mL", "0-5.0", 0.0, 5.0, "HIGH", ts),
        ("LAB_003", tenant_id, "BATCH_SEED_001", "ZY202608001", "31010419620514281X", "2026-08-11", "JY_HBA1C", "糖化血红蛋白HbA1c", "4548-4", "糖化血红蛋白A1c", 9.4, "9.4", "%", "4.0-6.0", 4.0, 6.0, "HIGH", ts),
        ("LAB_004", tenant_id, "BATCH_SEED_001", "ZY202608001", "31010419620514281X", "2026-08-11", "JY_FPG", "空腹血糖", "1558-6", "空腹静脉血浆葡萄糖", 11.2, "11.2", "mmol/L", "3.9-6.1", 3.9, 6.1, "HIGH", ts),
        ("LAB_005", tenant_id, "BATCH_SEED_001", "ZY202609022", "320502195103110035", "2026-09-04", "JY_CTNT", "高敏肌钙蛋白T", "6598-7", "高敏肌钙蛋白T (hs-cTnT)", 428.0, "428.0", "ng/L", "0-14.0", 0.0, 14.0, "CRITICAL_PANIC", ts),
        ("LAB_006", tenant_id, "BATCH_SEED_001", "ZY202609022", "320502195103110035", "2026-09-05", "JY_BNP", "N末端脑钠肽前体", "33762-6", "NT-proBNP", 680.0, "680.0", "pg/mL", "0-300.0", 0.0, 300.0, "HIGH", ts),
        # 故意埋入单位混用与极值错误（质控校验展示）
        ("LAB_007", tenant_id, "BATCH_SEED_001", "ZY202610055", "310109197011224119", "2026-10-17", "JY_FPG", "空腹血糖", "1558-6", "空腹静脉血浆葡萄糖", 198.0, "198.0", "mg/dL", "70-110", 70.0, 110.0, "HIGH", ts),
        ("LAB_008", tenant_id, "BATCH_SEED_001", "ZY202610055", "310109197011224119", "2026-10-17", "JY_HBA1C", "糖化血红蛋白HbA1c", "4548-4", "糖化血红蛋白A1c", 86.0, "86.0", "%", "4.0-6.0", 4.0, 6.0, "CRITICAL_PANIC", ts),
        # 故意埋入 1 条超出自动时间窗（术前 45 天）的孤儿检验记录，用于验证「手动多模态挂接」能力！
        ("LAB_ORPHAN_01", tenant_id, "BATCH_SEED_001", "", "310112196004155512", "2026-09-20", "JY_CYFRA", "细胞角蛋白19片段(CYFRA21-1)", "33959-8", "CYFRA 21-1", 4.6, "4.6", "ng/mL", "0-3.3", 0.0, 3.3, "HIGH", ts),
    ]
    conn.executemany(
        """
        INSERT INTO raw_labs (
            lab_id, tenant_id, batch_id, syxh, pat_id_card, exam_date, local_code, local_name,
            loinc_code, loinc_std_name, val, val_text, unit, ref_range, range_low, range_high, abnormal_flag, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        labs,
    )

    emr_docs = [
        (
            "EMR_001",
            tenant_id,
            "BATCH_SEED_001",
            "ZY202610001",
            "310112196004155512",
            "2026-11-17",
            "EMR_DISCHARGE",
            "DISCHARGE_SUMMARY",
            "患者陆振华，男，66岁，住上海市闵行区水清路500弄3号，因体检CT发现右肺上叶磨玻璃混合密度结节1月于2026-11-08入院。术前CEA 9.8ng/mL，1.0mm胸部薄层CT示右肺上叶19mm×15mm分叶状混合磨玻璃结节(mGGN)，否认脑出血及糖尿病病史。于2026-11-10行胸腔镜下右肺上叶切除术，术后病理确诊右肺上叶恶性肿瘤（浸润性腺癌，IA2期）。",
            ts,
        ),
        (
            "EMR_002",
            tenant_id,
            "BATCH_SEED_001",
            "ZY202610019",
            "31010619680923442X",
            "2026-10-16",
            "EMR_SURGERY",
            "OPERATION_RECORD",
            "患者林晓雯，女，58岁，术前薄层CT提示右肺上叶尖后段22mm×18mm混合磨玻璃结节，CEA 12.4ng/mL。2026-10-10在全麻下行胸腔镜下右肺上叶切除术，术后石蜡病理证实浸润性肺腺癌。病案首页误录为左上肺腺癌，需跨模态核对修正。",
            ts,
        ),
        (
            "EMR_003",
            tenant_id,
            "BATCH_SEED_001",
            "ZY202608001",
            "31010419620514281X",
            "2026-08-18",
            "EMR_DISCHARGE",
            "DISCHARGE_SUMMARY",
            "患者陈建国，男，64岁，既往2型糖尿病12年，长期血糖控制不佳（HbA1c 9.4%，空腹血糖11.2mmol/L），本次因双眼视物模糊入院。眼底荧光素血管造影提示重度非增殖性糖尿病视网膜病变，予二甲双胍缓释片0.5g bid联合达格列净片10mg qd，并行眼底视网膜激光光凝术。否认脑出血史。",
            ts,
        ),
        (
            "EMR_004",
            tenant_id,
            "BATCH_SEED_001",
            "ZY202609022",
            "320502195103110035",
            "2026-09-12",
            "EMR_DISCHARGE",
            "DISCHARGE_SUMMARY",
            "患者沈国强，男，75岁，因持续胸闷胸痛4小时于2026-09-04急诊入院。高敏肌钙蛋白T 428.0ng/L，诊断急性非ST段抬高型心肌梗死。急诊行冠状动脉造影示LAD近段狭窄90%，于LAD置入药物洗脱支架1枚（经皮冠状动脉药物洗脱支架置入术），术后LVEF 56%心功能尚可，予阿司匹林肠溶片100mg qd及阿托伐他汀钙片20mg qn。",
            ts,
        ),
        (
            "EMR_005",
            tenant_id,
            "BATCH_SEED_001",
            "ZY202609088",
            "330106193302080913",
            "2026-09-21",
            "EMR_ADMIT",
            "ADMISSION_NOTE",
            "患者周建平，男，93岁，既往帕金森病6年伴重度高血压3级，格拉斯哥昏迷评分15分，本次因右侧肢体静止性震颤加重入院。头颅MR压水序列及SWI提示双侧黑质燕尾征模糊，否认脑出血与急性脑梗死。",
            ts,
        ),
    ]
    conn.executemany(
        """
        INSERT INTO raw_emr_docs (
            doc_id, tenant_id, batch_id, syxh, pat_id_card, doc_date, doc_type, section_code, raw_text, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        emr_docs,
    )

    pacs_list = [
        ("PACS_001", tenant_id, "BATCH_SEED_001", "", "310112196004155512", "2026-11-05", "1.2.840.113619.2.55.3.99011.20261105", "1.2.840.113619.2.55.3.99011.1", "CT", "HRCT_CHEST_1.0mm_LUNG_WIN", "CT_CHEST_PLAIN_THIN_1MM", "胸部CT平扫薄层重建(1.0mm)", "RID1243", "胸部", "RIGHT", "NON_CONTRAST", 1.0, 298, 1, 1, 0, "右肺上叶见19mm×15mm混合磨玻璃结节(mGGN)，边界欠清伴微血管穿行。", "右肺上叶高危结节(Lung-RADS 4B)，建议胸腔镜切除。", "", ts),
        ("PACS_002", tenant_id, "BATCH_SEED_001", "", "31010619680923442X", "2026-10-03", "1.2.840.113619.2.55.3.28311.20261003", "1.2.840.113619.2.55.3.28311.1", "CT", "LUNG THIN 1.0 RECON R-UPPER", "CT_CHEST_PLAIN_THIN_1MM", "胸部CT平扫薄层重建(1.0mm)", "RID1243", "胸部", "RIGHT", "NON_CONTRAST", 1.0, 312, 1, 1, 0, "右肺上叶尖后段见22mm×18mm混合磨玻璃结节(mGGN)，实性成分70%，见浅分叶与胸膜牵拉。", "右肺上叶高危结节(Lung-RADS 4X)，倾向浸润性肺腺癌。", "", ts),
        ("PACS_003", tenant_id, "BATCH_SEED_001", "ZY202609022", "320502195103110035", "2026-09-05", "1.2.840.113619.2.55.3.55102.20260905", "1.2.840.113619.2.55.3.55102.1", "XA", "CORO_ANGIO_LAD_PCI", "XA_CORONARY_ANGIO", "冠状动脉选择性造影序列", "RID1385", "心脏及冠状动脉", "LEFT", "ARTERIAL", None, 48, 1, 1, 1, "左前降支(LAD)近段重度狭窄约90%，置入DES支架后残余狭窄<10%，TIMI 3级血流。", "冠脉三支病变(LAD主支闭塞风险)，PCI术后血流通畅。", "", ts),
        ("PACS_004", tenant_id, "BATCH_SEED_001", "ZY202609088", "330106193302080913", "2026-09-13", "1.2.840.113619.2.55.3.28317.20260913", "1.2.840.113619.2.55.3.28317.1", "MR", "BRAIN t2_tse_dark-fluid_tra + SWI", "MR_BRAIN_T2_FLAIR", "头颅MR T2压水与SWI序列", "RID9080", "头颅", "BILATERAL", "NON_CONTRAST", 2.0, 72, 1, 1, 0, "双侧中脑黑质致密带燕尾征模糊，DWI未见急性高信号。", "符合帕金森病脑黑质改变，无急性出血或梗死。", "", ts),
        # 故意埋入 1 套超出自动时间窗（术后 45 天复查 CT）的孤儿影像序列，供测试手动融合挂接！
        ("PACS_ORPHAN_01", tenant_id, "BATCH_SEED_001", "", "310112196004155512", "2026-12-20", "1.2.840.113619.2.55.3.99011.20261220", "1.2.840.113619.2.55.3.99011.2", "CT", "CHEST_POSTOP_FOLLOWUP_1.25MM", "CT_CHEST_PLAIN_THIN_1MM", "胸部CT术后随访薄层(1.25mm)", "RID1243", "胸部", "RIGHT", "NON_CONTRAST", 1.25, 240, 1, 1, 0, "右肺上叶术后改变，残肺复张良好，未见明显胸腔积液或复发灶。", "右肺上叶术后稳定期表现。", "", ts),
    ]
    conn.executemany(
        """
        INSERT INTO raw_pacs_series (
            pacs_id, tenant_id, batch_id, syxh, pat_id_card, study_date, study_uid, series_uid,
            modality, raw_series_desc, std_protocol_code, std_protocol_name, radlex_code,
            body_part, laterality, contrast_phase, slice_thickness_mm, slice_count,
            pixel_deid_verified, continuity_pass, burned_in_phi, findings, impression, storage_rel_path, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        pacs_list,
    )

    # 7. 预置 PACS 定量 ROI 标注（与事件包 EPI_<sm3> 对齐）
    ep1 = f"EPI_{sm3_hex(f'{tenant_id}|ZY202610001')[:8]}"
    ep2 = f"EPI_{sm3_hex(f'{tenant_id}|ZY202610019')[:8]}"
    ep4 = f"EPI_{sm3_hex(f'{tenant_id}|ZY202609022')[:8]}"
    rois = [
        ("ROI_SEED_001", tenant_id, ep1, "PACS_001", 112, json.dumps({"x": 0.28, "y": 0.24, "w": 0.14, "h": 0.18}), "混合磨玻璃结节(mGGN)", "右肺上叶前段", "RIGHT", 19.0, 55.0, None, "Lung-RADS 4B", "RADIOLOGIST_QC", "郑主任医师", "边界分叶伴血管穿行", ts),
        ("ROI_SEED_002", tenant_id, ep2, "PACS_002", 126, json.dumps({"x": 0.26, "y": 0.22, "w": 0.16, "h": 0.20}), "混合磨玻璃结节(mGGN)", "右肺上叶尖后段", "RIGHT", 22.0, 70.0, None, "Lung-RADS 4X", "RADIOLOGIST_QC", "郑主任医师", "实性成分占比高", ts),
        ("ROI_SEED_003", tenant_id, ep4, "PACS_003", 24, json.dumps({"x": 0.44, "y": 0.36, "w": 0.15, "h": 0.16}), "冠脉近段重度狭窄", "左前降支(LAD)近段", "LEFT", None, None, 90.0, "CAD-RADS 4A", "QWEN3_REPORT_NLP", "心内介入组", "PCI 术后 TIMI 3 级", ts),
    ]
    conn.executemany(
        """
        INSERT OR IGNORE INTO image_roi_annotations (
            roi_id, tenant_id, episode_id, pacs_id, slice_index, bbox_json,
            finding_type, anatomic_site, laterality, max_diameter_mm, solid_ratio_pct,
            stenosis_pct, rads_grade, provenance, annotator, note, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rois,
    )

    # 8. 预置 2 条初始归档记录与 1 条 Vault 审批单
    p1, _, _ = compute_patient_empi("310112196004155512", tenant_id)
    p3, _, _ = compute_patient_empi("31010419620514281X", tenant_id)
    ep3 = f"EPI_{sm3_hex(f'{tenant_id}|ZY202608001')[:8]}"
    conn.executemany(
        """
        INSERT OR IGNORE INTO archive_ledger (
            archive_no, tenant_id, episode_id, person_id, primary_icd10_name, modalities_mask,
            gate_deid_pass, gate_qc_pass, gate_std_pass, gate_fusion_pass, sm3_cert_hash,
            status, revoke_reason, version_no, archived_at, archived_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("ARC-202612-0001", tenant_id, ep1, p1, "右肺上叶恶性肿瘤", "HIS+LIS+EMR+PACS", 1, 1, 1, 1, sm3_hex(f"ARC1|{ep1}")[:24], "ARCHIVED", "", 1, "2026-12-18 10:10:00", "林主治医师"),
            ("ARC-202612-0002", tenant_id, ep3, p3, "2型糖尿病性视网膜病变", "HIS+LIS+EMR", 1, 1, 1, 1, sm3_hex(f"ARC2|{ep3}")[:24], "ARCHIVED", "", 1, "2026-12-18 10:12:00", "林主治医师"),
        ],
    )

    conn.execute(
        """
        INSERT OR IGNORE INTO vault_approvals (
            approval_id, tenant_id, person_id, purpose_type, reason, applicant_id, applicant_dept,
            approver1_id, approver1_decision, approver2_id, approver2_decision,
            status, sm3_ticket_hash, masked_target_hint, created_at, expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "VLT_202612_001",
            tenant_id,
            p1,
            "CRITICAL_CALLBACK",
            "胸外科术后 1 年 CT 随访异常复核",
            "林主治医师",
            "胸外科",
            "伦理委员会 · 李主任",
            "APPROVED",
            "信息安全科 · 王科长",
            "PENDING",
            "PENDING_SECOND",
            sm3_hex(f"VLT_202612_001|{p1}")[:24],
            "陆** (男, 66岁, 310112********5512)",
            "2026-12-19 14:20:00",
            "2026-12-26 14:20:00",
        ),
    )

    _ensure_seed_pathology(conn, tenant_id, ts)

    db.append_audit(
        conn,
        tenant_id,
        "INGESTION",
        "SEED_RESEARCH_DB",
        "BATCH_SEED_001",
        "林主治医师",
        {"visits": 6, "labs": 9, "emr_docs": 5, "pacs_series": 5, "pathology_slides": 3},
    )
