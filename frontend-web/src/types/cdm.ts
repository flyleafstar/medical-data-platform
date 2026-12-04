/**
 * 医院全域多模态数据治理与融合平台 (Production v1.0)
 * 严格对齐后端达梦 DM8 与 Apache Doris (WS/T 445 + OMOP MI-CDM) 的前端核心领域契约
 */

export type ModalityDomain = "HIS" | "LIS" | "EMR" | "PACS";

export type IngestionChannel = "MIDDLE_PLATFORM" | "DB_READONLY_REPLICA" | "OFFLINE_PACKAGE_ZIP";

export type PipelineStage = "STAGED" | "DEIDENTIFIED" | "BLOCKED" | "CLEANED" | "FUSED" | "ARCHIVED";

export type RuntimeConnectionMode = "ONLINE" | "OFFLINE_DEMO";

export interface DicomSeriesOccurrence {
  imageOccurrenceId: string;
  studyInstanceUid: string;
  seriesInstanceUid: string;
  modalityCode: "CT" | "MR" | "DR" | "US" | "XA" | "PT" | "MG";
  radlexBodyPartCode: string;
  bodyPartStdName: string;
  lateralityStd: "LEFT" | "RIGHT" | "BILATERAL" | "UNPAIRED";
  rawSeriesDesc: string;
  stdProtocolCode: string;
  stdProtocolName: string;
  contrastPhase: "NON_CONTRAST" | "ARTERIAL" | "VENOUS" | "DELAYED";
  sliceThicknessMm: number | null;
  instanceSliceCount: number;
  pixelDeidVerified: boolean;
  sliceContinuityPass: boolean;
  dicomwebWadoUri: string;
}

export interface LisMeasurementDetail {
  measurementId: string;
  measureTimeShifted: string;
  loincCode: string;
  loincStdName: string;
  localItemName: string;
  valueAsNumber: number | null;
  valueAsConcept: string | null;
  unitStd: string;
  rangeLow: number | null;
  rangeHigh: number | null;
  abnormalFlag: "NORMAL" | "HIGH" | "LOW" | "CRITICAL_PANIC";
}

export interface EmrStructuredNote {
  noteChunkId: string;
  noteDomain: "EMR_ADMIT" | "EMR_DISCHARGE" | "EMR_SURGERY" | "PACS_REPORT" | "PATHOLOGY_REPORT";
  sectionStdCode: string;
  deidCleanText: string;
  affirmativeConcepts: string[];
  negatedOrFamilyTerms: string[];
  extractedEntities: Array<{
    entityType: string;
    text: string;
    stdCode: string;
    polarity: "POSITIVE" | "NEGATED" | "FAMILY_HISTORY";
  }>;
}

export interface ImageFeatureFinding {
  imageFeatureId: string;
  imageOccurrenceId: string;
  findingTypeStd: string;
  anatomicSiteStd: string;
  lateralityStd: "LEFT" | "RIGHT" | "BILATERAL" | "UNPAIRED";
  maxDiameterMm: number | null;
  solidRatioPct: number | null;
  stenosisPct: number | null;
  radsGrade: string | null;
  extractorProvenance: "QWEN3_REPORT_NLP" | "MONAI_SEG_MODEL" | "RADIOLOGIST_QC";
}

export interface EpisodeLineageNode {
  stage: PipelineStage;
  timestamp: string;
  operator: string;
  detail: string;
  sm3Digest: string;
}

export interface MultimodalEpisode {
  episodeId: string;
  personId: string;
  visitOccurrenceId: string;
  episodeCategory: string;
  anchorEventDate: string;
  alignmentMethod: "EXACT_APPLY_NO" | "TEMPORAL_WINDOW";
  alignmentConfidence: number;
  modalitiesBitmap: ModalityDomain[];
  crossModalQcStatus: "PASS" | "CONFLICT_BLOCKED";
  primaryIcd10Code: string;
  primaryIcd10Name: string;
  lisMetricCount: number;
  emrEntityCount: number;
  pacsSeriesList: DicomSeriesOccurrence[];
  archiveNo?: string;
  // 扩展临床展示与检索属性（向后兼容）
  deptName?: string;
  visitTypeStd?: "INPATIENT" | "OUTPATIENT" | "EMERGENCY";
  patientGender?: string;
  patientAgeBand?: string;
  primaryProcIcd9?: string;
  primaryProcName?: string;
  conflictDetail?: string;
  hba1cValue?: number | null;
  pipelineStage?: PipelineStage;
  lisDetails?: LisMeasurementDetail[];
  emrNotes?: EmrStructuredNote[];
  imageFeatures?: ImageFeatureFinding[];
  lineageTrace?: EpisodeLineageNode[];
  matchScore?: number;
  matchedHighlights?: string[];
}

export interface CrossModalSearchRequest {
  naturalLanguageQuery: string;
  mode: "HYBRID_QWEN3" | "SEMANTIC_ONLY" | "LEXICAL_ONLY";
  excludeNegatedAndFamilyHistory: boolean;
  requireModalities: ModalityDomain[];
  pacsModality?: string;
  maxSliceThicknessMm?: number;
  minHba1c?: number;
  // 扩展结构化过滤项
  deptName?: string;
  icd10Prefix?: string;
  dateFrom?: string;
  dateTo?: string;
}

export interface CrossModalSearchResponse {
  total: number;
  items: MultimodalEpisode[];
  latencyMs?: number;
  rerankModel?: string;
}

/* ==================== 1. 数据接入域 ==================== */

export interface DatasourceConnection {
  connId: string;
  channelType: "DATA_MIDDLE_PLATFORM" | "DB_READONLY_REPLICA" | "ESB_HL7_STREAM" | "DICOM_QR";
  sourceDomain: ModalityDomain;
  vendorProfile: string;
  engineType: string;
  syncMode: string;
  cronExpr: string;
  watermarkColumn: string;
  lastWatermarkVal: string;
  rateLimitQps: number;
  healthStatus: "ONLINE" | "DEGRADED" | "OFFLINE";
  updatedAt: string;
}

export interface ImportBatchRecord {
  batchId: string;
  packageName: string;
  sourceDept: string;
  modalitiesIncluded: string[];
  fileCount: number;
  parsedRecordCnt: number;
  hasForeignApplyNo: boolean;
  parseStatus: "UPLOADING" | "PARSING" | "STAGED" | "FAILED";
  templateName?: string;
  createdBy: string;
  createdAt: string;
}

export interface ColumnMappingItem {
  sourceColumn: string;
  sampleValue: string;
  targetField: string;
  autoMatched: boolean;
}

export interface MappingTemplate {
  templateId: string;
  templateName: string;
  sourceDomain: ModalityDomain;
  vendorTag: string;
  mappings: ColumnMappingItem[];
  createdBy: string;
  updatedAt: string;
}

export interface SaveMappingTemplateRequest {
  templateId?: string;
  templateName: string;
  sourceDomain: ModalityDomain;
  vendorTag: string;
  mappings: ColumnMappingItem[];
}

export interface UploadIngestionMetadata {
  packageName: string;
  sourceDept: string;
  hasForeignApplyNo: boolean;
  templateId?: string;
  templateName?: string;
  modalitiesIncluded: string[];
  files: Array<{ name: string; relativePath: string; size: number; modality: ModalityDomain }>;
}

/* ==================== 2. 隐私保护与 EMPI / Vault ==================== */

export type VaultApprovalStatus =
  | "PENDING_FIRST"
  | "PENDING_SECOND"
  | "APPROVED"
  | "REJECTED"
  | "EXPIRED";

export interface VaultApprovalRecord {
  approvalId: string;
  personId: string;
  purposeType: "CRITICAL_CALLBACK" | "ETHICS_AUDIT" | "LEGAL_COMPLIANCE";
  reason: string;
  applicantId: string;
  applicantDept: string;
  approver1Id: string;
  approver1Decision: "PENDING" | "APPROVED" | "REJECTED";
  approver2Id: string;
  approver2Decision: "PENDING" | "APPROVED" | "REJECTED";
  status: VaultApprovalStatus;
  sm3TicketHash: string;
  createdAt: string;
  expiresAt: string;
  maskedTargetHint: string;
}

export interface VaultApprovalActionRequest {
  action: "CREATE" | "APPROVE_FIRST" | "APPROVE_SECOND" | "REJECT";
  approvalId?: string;
  personId?: string;
  purposeType?: VaultApprovalRecord["purposeType"];
  reason?: string;
  applicantDept?: string;
  operatorId?: string;
  comment?: string;
}

export interface EmpiMasterRecord {
  personId: string;
  sm3IdentityHash: string;
  genderStd: string;
  birthYearMasked: number;
  ageGroupDisplay: string;
  dateShiftDays: number;
  hisPatCnt: number;
  lisSampleCnt: number;
  pacsStudyCnt: number;
  matchConfidence: number;
  reviewStatus: "AUTO_MERGED" | "PENDING_SPLIT_CHECK" | "CONFIRMED";
  candidateSummary: string;
  updatedAt: string;
}

export interface DicomDeidRecord {
  recordId: string;
  studyInstanceUid: string;
  personId: string;
  modalityCode: "CT" | "MR" | "DR" | "US" | "XA";
  bodyPartStdName: string;
  headerTagScrubbed: boolean;
  pixelBurnInCleared: boolean;
  uidRemapped: boolean;
  sliceCount: number;
  status: "VERIFIED" | "PENDING_OCR" | "FAILED";
  checkedAt: string;
}

/* ==================== 3. 质量校验与 4. 数据治理 ==================== */

export interface QcRule {
  ruleCode: string;
  targetDomain: ModalityDomain | "CROSS_MODAL";
  dimension: "完整性" | "一致性" | "合理性" | "规范性" | "跨模态融合一致性";
  ruleName: string;
  engineExprType: "DORIS_SQL" | "AVIATOR_EXPR" | "QWEN3_SEMANTIC_CHECK" | "DICOM_TAG_CHECK";
  ruleExpression: string;
  cleanOperatorCode: string;
  severity: "BLOCKER" | "CRITICAL" | "WARNING";
  enabled: boolean;
  hitCount: number;
  updatedAt: string;
}

export interface SaveQcRuleRequest {
  ruleCode: string;
  targetDomain: QcRule["targetDomain"];
  dimension: QcRule["dimension"];
  ruleName: string;
  engineExprType: QcRule["engineExprType"];
  ruleExpression: string;
  cleanOperatorCode: string;
  severity: QcRule["severity"];
  enabled: boolean;
}

export interface QcIssueRecord {
  issueId: string;
  ruleCode: string;
  personId: string;
  recordKey: string;
  modalitiesInvolved: string;
  severity: "BLOCKER" | "CRITICAL" | "WARNING";
  issueDetail: string;
  rawConflictSnapshot: string;
  suggestedOperator: string;
  status: "OPEN" | "AUTO_CLEANED" | "MANUAL_FIXED" | "QUARANTINED";
  resolvedBy?: string;
  resolvedAt?: string;
}

export interface ConceptMappingRecord {
  mapId: string;
  domainId: "CONDITION" | "PROCEDURE" | "DRUG" | "MEASUREMENT_LIS" | "PACS_PROTOCOL";
  vendorTag: string;
  localCode: string;
  localTermRaw: string;
  stdVocabulary: string;
  stdCode: string;
  stdName: string;
  qwenEmbedSim: number;
  mapStatus: "APPROVED" | "PENDING" | "REJECTED";
  reviewedBy?: string;
  updatedAt: string;
}

/* ==================== 5. 融合策略与 6. 数据归档 ==================== */

export interface FusionWindowPolicy {
  policyId: string;
  episodeType: string;
  anchorEventDomain: "PROCEDURE" | "ADMISSION" | "CONDITION";
  lisWindowPreDays: number;
  lisWindowPostDays: number;
  pacsWindowPreDays: number;
  pacsWindowPostDays: number;
  pathologyPostDays: number;
  priorityExactKey: boolean;
}

export interface ArchiveLedgerRecord {
  archiveNo: string;
  episodeId: string;
  personId: string;
  primaryIcd10Name: string;
  modalitiesMask: string;
  gateDeidPass: boolean;
  gateQcPass: boolean;
  gateStdPass: boolean;
  gateFusionPass: boolean;
  sm3CertHash: string;
  status: "ARCHIVED" | "REVOKED";
  revokeReason?: string;
  archivedAt: string;
  archivedBy: string;
}

export interface ArchiveCommitRequest {
  episodeId: string;
  operatorId?: string;
}

export interface ArchiveRevokeRequest {
  reason: string;
  operatorId?: string;
}

/* ==================== 8. 系统管理 ==================== */

export interface WorkspaceTenant {
  tenantId: string;
  tenantCode: string;
  hospitalName: string;
  orgCode: string;
  deployMode: "PRIVATE_XINCHUANG" | "SELF_USE" | "MULTICENTER_SAAS";
  sm4KeyAlias: string;
  licenseFingerprint: string;
  expireAt: string;
  status: "ACTIVE" | "EXPIRING_SOON" | "SUSPENDED";
}

export interface PlatformTaskRecord {
  taskId: string;
  taskName: string;
  moduleCode: string;
  engine: string;
  status: "RUNNING" | "SUCCESS" | "WARNING" | "FAILED";
  progressPct: number;
  processedRows: number;
  startedAt: string;
  durationSec: number;
  operatorId: string;
}

export interface Sm3AuditRecord {
  auditId: number;
  tenantId: string;
  moduleCode: string;
  actionName: string;
  targetKey: string;
  operatorId: string;
  changePayload: string;
  prevSm3Hash: string;
  currSm3Hash: string;
  createdAt: string;
}
