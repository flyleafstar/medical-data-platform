# 临床科研多模态数据治理与融合平台

支持**首期医生本地上传数据构建个人持久化科研数据库（开箱即用）**，并具备平滑演进至院内**达梦 DM8 + Apache Doris + SeaweedFS/dcm4chee + 华为昇腾 Qwen3** 信创生产部署的完整分层工程。

## 核心能力（v1.1 全栈闭环）

1. **医生个人科研数据库与本地上传（`backend-python` + `frontend-web`）**
   - 内置 SQLite3 本地持久化与多科研库切换（医生可一键新建空白个人科研库，按 `tenant_id` 隔离存储）。
   - 支持 `.zip` 压缩包、本地文件夹（`webkitdirectory`）与多文件拖拽上传、真实落盘、按扩展名分拣 HIS/LIS/EMR/PACS、调用 `ai-ascend-qwen/field_mapper.py` 智能表头映射与自定义模板保存，并提供标准示例数据包下载。
2. **多模态时空融合与人工覆盖**
   - 支持分病种/分模态（LIS/PACS 独立窗口）临床时间窗对齐、跨模态左右侧别冲突质控（`CROSS-LATERALITY-001`）。
   - 新增「未关联孤儿记录池」：支持医生手动将超出自动时间窗的 LIS 检验、EMR 文书、PACS 随访影像挂接到指定事件包，或在 360° 档案抽屉中一键解绑。
3. **临床多模态标注与开源预标注生态工作台（商业友好许可证 MIT / Apache-2.0 / BSD-3）**
   - **EMR 实体与关系标注**：9 类临床实体 + 四维语境（`AFFIRMED` / `NEGATED` / `HISTORICAL` / `FAMILY_HISTORY`）+ 4 类临床关系三元组连线（给药剂量、病灶部位、循证依据、手术靶点），双向兼容 **Label Studio XML/JSON (Apache-2.0)** 与 **Doccano JSONL (MIT)**。
   - **放射影像真实 DICOM 阅片与三维 MPR 分割**：内嵌 **`@cornerstonejs/core` + `@cornerstonejs/tools` + `@cornerstonejs/dicom-image-loader` v5 (MIT, WebGL2 + WASM)**，支持医院真实 512×512 CT/MR 原片（Explicit/Implicit VR、JPEG Lossless、JPEG 2000、JPEG-LS、RLE）、滚轮连续翻层、右键无级调窗、轴位/冠状位/矢状位 **3D 正交 MPR 重建**、本地 `.dcm` 拖入直开、实时像素 HU 探针、物理距离卡尺（mm）与多边形掩码分割，支持 **MS-COCO 实例分割** 与 **DICOM-SR TID 1500** 导出及 OHIF / 3D Slicer 协同桥接。
   - **数字病理切片阅读与标注**：内嵌 **`OpenSeadragon` (BSD-3-Clause)** 深度缩放显微切片阅读器，支持多边形组织勾画与阳性细胞点标，双向导入导出 **QuPath v0.5+ GeoJSON**（规避 QuPath GPL 服务端依赖）。
   - **开源预标注中心（Pre-Annotation Hub）**：统一挂载 **MONAI Label REST**、**MedSAM 框/点提示分割**、**Label Studio ML Backend (`/predict`)**、**vLLM-Ascend Qwen3-32B**、**PaddleOCR** 与 **Microsoft Presidio** 6 类开源连接器，支持在线探测与本地确定性/像素算法自动兜底。
   - **双盲仲裁**：支持标注员 A / B / 终稿 Final 切换、实时计算 Span F1 一致率并高亮分歧项，一键采纳或合并并集定稿。
4. **版本化科研数据集保存与多格式导出**
   - 支持从跨模态检索队列或数据集中心冻结版本化科研集，**强制按患者主索引 `person_id` 互斥切分 Train / Val / Test（0 跨集患者泄漏校验）**，生成国密 SM3 指纹。
   - 支持一键下载 **JSONL**（模型微调）、**UTF-8 BOM CSV 统计宽表**（SPSS / R / Pandas 直接打开）及 **完整多模态科研数据包 ZIP**（含 `manifest.json`、融合样本、EMR 标注、PACS ROI 与数据字典）。

## 一键本地启动（医生科研库模式）

仅需 Python 3.10+（内置 SQLite3 与 OpenSSL SM3，零外部依赖）和 Node 18+：

```bash
chmod +x start_local.sh
./start_local.sh 8080
# 浏览器打开 http://127.0.0.1:8080/
```

## 目录结构

- `backend-python/`：医生本地持久化科研库全栈后端（SQLite3 + 原生国密 SM3 审计链 + 全量 `/api/v1/*` 接口 + 托管前端生产包）。
- `frontend-web/`：React 18 + TypeScript + Vite 企业级前端（10 大业务模块：数据接入、隐私保护、质量校验、数据治理、数据融合、临床标注、数据归档、科研数据集、数据检索、系统管理）。
- `ai-ascend-qwen/`：华为昇腾 `vLLM-Ascend` Qwen3 编排、DICOM PS3.15 脱敏与协议标准化、智能字段映射引擎与 NL2Plan/VL 网关。
- `backend-java/`：Spring Boot 3.3 + MyBatis-Plus（DM8 + Doris 双数据源）+ Sa-Token RBAC + 国密 SM3/SM4 + Vault 双人审批/标注/数据集接口契约。
- `sql/`：达梦 DM8 控制面与 Apache Doris 2.1+ 数据面全套 5 份 DDL（38 张表）及静态校验脚本 `validate_ddl.py`。

## 验证命令

```bash
python3 sql/validate_ddl.py
(cd ai-ascend-qwen && python3 -m unittest discover -s tests -v)
(cd backend-python && python3 -m unittest discover -s tests -v)
(cd frontend-web && npm run build)
```
