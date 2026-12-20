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
  findings?: string;
  impression?: string;
  studyDateShifted?: string;
  alignmentSource?: string;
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
  localCode?: string;
  refRange?: string;
  alignmentSource?: string;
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

export interface ImageRoiBBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface ImageFeatureFinding {
  imageFeatureId: string;
  imageOccurrenceId: string;
  sliceIndex?: number;
  geometryType?: "BBOX" | "POLYGON" | "RULER";
  bbox?: ImageRoiBBox;
  polygon?: number[][];
  rulerMm?: number | null;
  huMean?: number | null;
  findingTypeStd: string;
  anatomicSiteStd: string;
  lateralityStd: "LEFT" | "RIGHT" | "BILATERAL" | "UNPAIRED";
  maxDiameterMm: number | null;
  solidRatioPct: number | null;
  stenosisPct: number | null;
  radsGrade: string | null;
  extractorProvenance: "QWEN3_REPORT_NLP" | "MONAI_SEG_MODEL" | "MEDSAM_PROMPT" | "RADIOLOGIST_QC" | string;
  annotator?: string;
  note?: string;
  updatedAt?: string;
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
  annotationStage?: string;
  rawSyxh?: string;
  localDiagName?: string;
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
  archivedOnly?: boolean;
  annotatedOnly?: boolean;
}

export interface CrossModalSearchResponse {
  total: number;
  uniquePatients?: number;
  negatedFilteredCount?: number;
  intentConcepts?: string[];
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

export interface BatchFileManifestItem {
  relativePath: string;
  ext?: string;
  size: number;
  modality: string;
  mappingStatus: string;
  headers?: string[];
  unmappedColumns?: string[];
  rowCount?: number;
  detail: string;
}

export interface ImportBatchRecord {
  batchId: string;
  packageName: string;
  sourceType?: string;
  sourceDept: string;
  storagePath?: string;
  modalitiesIncluded: string[];
  fileCount: number;
  parsedRecordCnt: number;
  hasForeignApplyNo: boolean;
  parseStatus: "UPLOADING" | "PARSING" | "STAGED" | "FAILED";
  templateName?: string;
  manifest?: BatchFileManifestItem[];
  unmappedColumns?: Array<{ file: string; domain: string; columns: string[] }>;
  ingestedCounts?: { visits: number; labs: number; emrDocs: number; pacsSeries: number };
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
  deptMatchHint?: string;
}

export interface OrphanModalityRecord {
  modality: "LIS" | "EMR" | "PACS";
  recordId: string;
  personId: string;
  eventDate: string;
  summary: string;
  reason: string;
  candidateEpisodeIds: string[];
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
  deployMode: "PRIVATE_XINCHUANG" | "SELF_USE" | "MULTICENTER_SAAS" | "LOCAL_RESEARCH_DB";
  sm4KeyAlias: string;
  licenseFingerprint: string;
  expireAt: string;
  status: "ACTIVE" | "EXPIRING_SOON" | "SUSPENDED";
  ownerName?: string;
  description?: string;
  caseCount?: number;
  datasetCount?: number;
}

/* ==================== 9. 临床多模态标注工作台 ==================== */

export type EntityAssertion = "AFFIRMED" | "NEGATED" | "HISTORICAL" | "FAMILY_HISTORY";

export interface AnnotationEntitySpan {
  id: string;
  start: number;
  end: number;
  text: string;
  label: string;
  assertion: EntityAssertion;
  stdCode?: string;
  source?: string;
}

export interface AnnotationEntitySchemaItem {
  label: string;
  color: string;
  bg: string;
  stdVocab: string;
}

export interface AnnotationRelationSchemaItem {
  code: string;
  label: string;
  fromLabels: string[];
  toLabels: string[];
  color: string;
}

export interface AnnotationRelationItem {
  id: string;
  fromSpanId: string;
  toSpanId: string;
  fromText: string;
  toText: string;
  relationType: string;
  relationLabel: string;
  source?: string;
}

export interface PathologySlideRecord {
  slideId: string;
  episodeId: string;
  specimenNo: string;
  stainType: string;
  objectiveMag: string;
  organSite: string;
  histologyDiag: string;
  widthPx: number;
  heightPx: number;
  mppUm: number;
  imageUrl: string;
}

export interface PathologyAnnotationRecord {
  pathAnnoId: string;
  episodeId: string;
  slideId: string;
  geometryType: "POLYGON" | "POINT";
  coordinates: number[][];
  cellClass: string;
  qupathColor: string;
  positivePct: number | null;
  areaUm2: number | null;
  provenance: string;
  annotator: string;
  note: string;
  updatedAt: string;
}

export interface PreannotationEngineRecord {
  engineId: string;
  engineCode: string;
  engineName: string;
  protocolType: string;
  modalityScope: string;
  licenseSpdx: string;
  endpointUrl: string;
  modelName: string;
  hasAuthToken?: boolean;
  enabled: boolean;
  fallbackMode: string;
  lastStatus: string;
  lastLatencyMs: number;
  updatedAt: string;
  probeDetail?: string;
}

export interface PacsSeriesViewerMetadata {
  pacsId: string;
  sourceMode: "HOSPITAL_UPLOADED_DICOM" | "BUILTIN_CLINICAL_SAMPLE_DICOM" | "SYNTHETIC_FALLBACK";
  isUploadedMultiSlice: boolean;
  sliceCount: number;
  nominalSliceCount: number;
  modality: string;
  transferSyntaxUid: string;
  isCompressed: boolean;
  rows: number;
  cols: number;
  pixelSpacingMm: number;
  sliceThicknessMm: number | null;
  bitsAllocated: number;
  bitsStored: number;
  windowCenter: number;
  windowWidth: number;
  rescaleIntercept: number;
  rescaleSlope: number;
  manufacturer: string;
  modelName: string;
  protocolName: string;
  imageType: string;
}

export interface ImagePresegmentationResult {
  engineCode: string;
  mode: string;
  latencyMs: number;
  geometryType: "POLYGON" | "BBOX";
  bbox?: ImageRoiBBox;
  polygon?: number[][];
  coordinates?: number[][];
  maxDiameterMm?: number | null;
  solidRatioPct?: number | null;
  huMean?: number | null;
  laterality?: "LEFT" | "RIGHT" | "BILATERAL" | "UNPAIRED";
  findingType?: string;
  anatomicSite?: string;
  radsGrade?: string;
  cellClass?: string;
  qupathColor?: string;
  positivePct?: number | null;
  areaUm2?: number | null;
}

export interface AnnotationTaskRecord {
  taskId: string;
  episodeId: string;
  personId: string;
  docId: string;
  deptName: string;
  primaryIcd10Code: string;
  primaryIcd10Name: string;
  patientGender: string;
  patientAgeBand: string;
  anchorEventDate: string;
  stage: "PRE_LABELED" | "IN_REVIEW" | "ARBITRATING" | "APPROVED";
  deidText: string;
  allowlistHits: string[];
  aiSpans: AnnotationEntitySpan[];
  annotatorASpans: AnnotationEntitySpan[];
  annotatorBSpans: AnnotationEntitySpan[];
  finalSpans: AnnotationEntitySpan[];
  relations?: AnnotationRelationItem[];
  phenotype: {
    riskStratification?: string;
    primaryOutcomeConfirmed?: boolean;
    cohortEligible?: string;
    clinicalNote?: string;
  };
  iaaF1: number;
  annotatorA: string;
  annotatorB: string;
  arbitrator: string;
  note: string;
  updatedAt: string;
  pacsSeriesList: DicomSeriesOccurrence[];
  imageFeatures: ImageFeatureFinding[];
  pathologySlides?: PathologySlideRecord[];
  pathologyAnnotations?: PathologyAnnotationRecord[];
  lisDetails: LisMeasurementDetail[];
}

export interface AnnotationWorkspaceData {
  entitySchema: AnnotationEntitySchemaItem[];
  relationSchema?: AnnotationRelationSchemaItem[];
  assertionOptions: Array<{ code: EntityAssertion; label: string }>;
  preannotationEngines?: PreannotationEngineRecord[];
  summary: {
    totalTasks: number;
    approvedCount: number;
    arbitratingCount: number;
    avgIaaF1: number;
    totalImageRois: number;
    totalPathologyAnnotations?: number;
    totalRelations?: number;
  };
  tasks: AnnotationTaskRecord[];
}

/* ==================== 10. 版本化科研数据集与导出 ==================== */

export interface DatasetSplitConfig {
  trainRatio: number;
  valRatio: number;
  testRatio?: number;
  seed: number;
}

export interface ResearchDatasetStats {
  patientCount: number;
  episodeCount: number;
  trainPatients: number;
  valPatients: number;
  testPatients: number;
  trainEpisodes: number;
  valEpisodes: number;
  testEpisodes: number;
  crossSplitPatientOverlap: number;
  annotatedEpisodes: number;
  pacsEpisodes: number;
  roiCount: number;
}

export interface ResearchDatasetRecord {
  datasetId: string;
  name: string;
  versionTag: string;
  description: string;
  filterCriteria: Record<string, unknown>;
  splitConfig: DatasetSplitConfig;
  episodeIds: string[];
  splits: Record<string, "TRAIN" | "VAL" | "TEST">;
  stats: ResearchDatasetStats;
  sm3Fingerprint: string;
  createdBy: string;
  createdAt: string;
}

export interface ResearchDatasetDetail extends ResearchDatasetRecord {
  samples: Array<MultimodalEpisode & { split: "TRAIN" | "VAL" | "TEST" }>;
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
