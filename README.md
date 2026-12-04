# 灵枢 · 医院全域多模态数据治理与融合平台 (Phase 0 生产工程骨架)

本工程为面向**达梦 DM8 + Apache Doris + SeaweedFS/dcm4chee + 华为昇腾 NPU（全栈 Qwen3 Apache-2.0 模型）**的生产级代码仓初始化基线。

## 目录结构

- `sql/`
  - `01_dm8_governance_meta.sql`：**达梦 DM8** 控制面全套建表脚本（多租户与硬件指纹 License、中台连接池与离线导入批次、EMPI 与物理隔离 Vault、四域及跨模态质控规则引擎、标准术语库、时间窗融合策略、归档血缘与 SM3 链式审计）。
  - `02_doris_multimodal_cdm.sql`：**Apache Doris 2.1+** 多模态融合湖仓脚本（对齐 `WS/T 445` + `OMOP CDM & MI-CDM`：`ods_unified_staging_event` 双通道统一缓冲表 + `cdm_person`、`cdm_visit_occurrence`、`cdm_episode_fusion`、`cdm_measurement_lis`、`cdm_note_nlp_qwen`、`mi_image_occurrence`、`mi_image_feature`）。
- `backend-java/`：Spring Boot 3.3 + MyBatis-Plus（DM8 + Doris 动态双数据源）+ 国密 SM3/SM4 + 双通道统一接入适配器 + 临床时间窗多模态融合与跨模态侧别冲突质控引擎。
- `ai-ascend-qwen/`：华为昇腾 `vLLM-Ascend` 全栈 Qwen3（`Qwen3-32B-W8A8` + `Qwen3-Embedding-4B` + `Qwen3-Reranker-4B`）容器编排、JSON Schema 约束后结构化网关与 PACS DICOM 序列物理参数标准化服务。
- `frontend-web/`：React 18 + TypeScript + Vite 企业级前端领域模型契约与工程配置。
