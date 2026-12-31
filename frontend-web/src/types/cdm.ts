/**
 * 医院全域多模态数据治理与融合平台 (Production v1.0)
 * 严格对齐后端达梦 DM8 与 Apache Doris (WS/T 445 + OMOP MI-CDM) 的前端核心领域契约
 */

import type { Course, LabService } from "./course";

export type ModalityDomain = "HIS" | "LIS" | "EMR" | "PACS" | "PATHOLOGY";

export type IngestionChannel = "MIDDLE_PLATFORM" | "DB_READONLY_REPLICA" | "OFFLINE_PACKAGE_ZIP";

export type PipelineStage = "STAGED" | "DEIDENTIFIED" | "BLOCKED" | "CLEANED" | "FUSED" | "ARCHIVED";


export interface DicomSeriesOccurrence {
  batchId?: string;
  imageSheetAvailable?: boolean;
  reportAvailable?: boolean;
  modalityLabel?: string;
  bodyPartLabel?: string;
  mappingRevision?: number;
  standardVersion?: string;
  standardEdition?: string;
  hasPixels?: boolean;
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

export interface LisMeasurementDetail extends LabService {
  sampleSeconds?: number;
  batchId?: string;
  reportAvailable?: boolean;
  mappingRevision?: number;
  standardVersion?: string;
  standardEdition?: string;
  measurementId: string;
  specimen?: string;
  method?: string;
  measureTimeShifted: string;
  loincCode: string;
  loincStdName: string;
  localItemName: string;
  displayName?: string;
  displayValue?: string;
  valueAsNumber: number | null;
  valueAsConcept: string | null;
  resultTextWithheld?: boolean;
  unitStd: string;
  rangeLow: number | null;
  rangeHigh: number | null;
  abnormalFlag: "NORMAL" | "HIGH" | "LOW" | "CRITICAL_PANIC" | "ABNORMAL" | "UNKNOWN";
  localCode?: string;
  refRange?: string;
  alignmentSource?: string;
}

export interface EmrStructuredNote {
  batchId?: string;
  reportAvailable?: boolean;
  noteLabel?: string;
  noteChunkId: string;
  docDateShifted?: string;
  noteDomain: "EMR_PDF_OCR" | "EMR_NOTE" | "EMR_ADMIT" | "EMR_DISCHARGE" | "EMR_SURGERY" | "PACS_REPORT" | "PATHOLOGY_REPORT";
  sectionStdCode: string;
  deidCleanText: string;
  pdfPages?: number;
  ocrRevision?: number;
  redactionCount?: number;
}

export interface SourceImage {
  slideId: string;
  widthPx: number;
  heightPx: number;
  pageNumber: number;
  pageCount: number;
  tiled: boolean;
}

export interface EpisodeLineageNode {
  stage: PipelineStage;
  timestamp: string;
  operator: string;
  detail: string;
  sm3Digest: string;
}

export interface MultimodalEpisode {
  course?: Course;
  sourceIcd?: [string, string];
  episodeId: string;
  independent?: boolean;
  identityPending?: boolean;
  diagnosisLabel?: string;
  deptLabel?: string;
  reportDomains?: import("../spaces/reportLink").Domain[];
  snapshotId?: string;
  sourceDatasetId?: string;
  personId: string;
  visitOccurrenceId: string;
  episodeCategory: string;
  anchorEventDate: string;
  alignmentMethod: "EXACT_APPLY_NO" | "REVIEWED_WINDOW" | "REVIEWED_VISIT" | "STUDY_TIMELINE" | "SAME_DAY_STUDY" | "TEMPORAL_WINDOW" | "MANUAL_LINK" | "STANDALONE" | "VISIT_ONLY";
  alignmentConfidence: number | null;
  modalitiesBitmap: ModalityDomain[];
  crossModalQcStatus: "PASS" | "CONFLICT_BLOCKED";
  primaryIcd10Code: string;
  primaryIcd10Name: string;
  lisMetricCount: number;
  emrDocumentCount: number;
  pathologySlideCount?: number;
  sourceImages?: SourceImage[];
  pacsSeriesList: DicomSeriesOccurrence[];
  archiveNo?: string;
  // 扩展临床展示与检索属性（向后兼容）
  deptName?: string;
  visitTypeStd?: "INPATIENT" | "OUTPATIENT" | "EMERGENCY" | "独立资料";
  patientGender?: string;
  patientAgeBand?: string;
  primaryProcIcd9?: string;
  primaryProcName?: string;
  conflictDetail?: string;
  hba1cValue?: number | null;
  pipelineStage?: PipelineStage;
  rawSyxh?: string;
  localDiagName?: string;
  localDiagCode?: string;
  localProcName?: string;
  localProcCode?: string;
  batchId?: string;
  diagnosisRevision?: number;
  diagnosisVersion?: string;
  diagnosisEdition?: string;
  procedureEdition?: string;
  procedureRevision?: number;
  procedureVersion?: string;
  focus?: { tab: "overview" | "lis" | "emr" | "pacs" | "sources"; id?: string; sourceDataset?: string };
  lisDetails?: LisMeasurementDetail[];
  labsDeferred?: boolean;
  emrNotes?: EmrStructuredNote[];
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
  fieldMapping?: Record<string,string>;
  templateId?: string;
  sheets?: {name:string; fieldMapping?:Record<string,string>; templateId?:string}[];
  unmappedColumns?: string[];
  rowCount?: number;
  detail: string;
}

export interface ImportBatchRecord {
  batchId: string;
  packageName: string;
  increment?: {source:string; start:number; end:number; added:number; updated:number; deleted:number; skipped:number};
  sourceType?: string;
  sourceDept: string;
  storagePath?: string;
  modalitiesIncluded: string[];
  fileCount: number;
  parsedRecordCnt: number;
  hasForeignApplyNo: boolean;
  parseStatus: "UPLOADING" | "PARSING" | "STAGED" | "PENDING_MAPPING" | "FAILED";
  templateName?: string;
  manifest?: BatchFileManifestItem[];
  unmappedColumns?: Array<{ file: string; domain: string; columns: string[] }>;
  ingestedCounts?: {
    visits: number; labs: number; emrDocs: number; pacsSeries: number;
    frames: number; slides: number; fileEvents: number;
  };
  mimic?: {
    admissions: number; labRows: number; linkedLabs: number; noAdmissionId: number; unmatchedVisit: number;
    unmatchedInvalid?: number;
  };
  createdBy: string;
  createdAt: string;
}

export interface ColumnMappingItem {
  sourceColumn: string;
  sampleValue: string;
  targetField: string;
  autoMatched: boolean;
  adviceId?: number;
  strict?: boolean;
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
  executable?: boolean;
  ruleCode: string;
  targetDomain: ModalityDomain | "CROSS_MODAL";
  dimension: "完整性" | "一致性" | "合理性" | "规范性" | "跨模态融合一致性";
  ruleName: string;
  engineExprType: "LOCAL" | "DORIS_SQL" | "AVIATOR_EXPR" | "QWEN3_SEMANTIC_CHECK" | "DICOM_TAG_CHECK";
  ruleExpression: string;
  cleanOperatorCode: string;
  severity: "BLOCKER" | "CRITICAL" | "WARNING";
  enabled: boolean;
  hitCount: number;
  updatedAt: string;
}

export interface SaveQcRuleRequest {
  ruleCode: string;
  severity?: "WARNING" | "BLOCKER";
  expectedVersion?: number;
  enabled: boolean;
}

export interface QcIssueRecord {
  issueId: string;
  episodeId?: string;
  ruleCode: string;
  personId: string;
  recordKey: string;
  termKey?: string;
  modalitiesInvolved: string;
  severity: "BLOCKER" | "CRITICAL" | "WARNING";
  issueDetail: string;
  rawConflictSnapshot: string;
  suggestedOperator: string;
  status: "OPEN" | "AUTO_CLEANED" | "MANUAL_FIXED" | "QUARANTINED";
  canReview?: boolean;
  batchId?: string;
  detached?: boolean;
  reviewState?: "READY" | "SELF" | "UNVERIFIED" | "FORBIDDEN";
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
  imaging?: {series:number; stored:number; slides:number};
  projectId?: string;
  projectDuty?: string;
  projectStudy?: boolean;
  available?: boolean;
  oncologyStudy?: "msk" | "ispy";
  isSample?: boolean;
  sourceUnavailable?: boolean;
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
  projectCount?: number;
  myTaskCount?: number;
  reviewCount?: number;
  downloadCount?: number;
  releaseStatus?: string;
  releaseVersion?: number;
}

/* ==================== 9. DICOM 原片核对 ==================== */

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
  columnSpacingMm?: number;
  samplesPerPixel?: number;
  volumeGeometry?: {
    sourcePlane: "SAGITTAL" | "CORONAL" | "AXIAL";
    spacingBetweenSlices: number;
  } | null;
  photometricInterpretation?: string;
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

export interface DatasetSplitConfig {
  trainRatio: number;
  valRatio: number;
  testRatio?: number;
  seed: number;
}

export interface ResearchDatasetStats {
  snapshot?: {version:number; basisHash:string; sha256:string; createdAt:string; bytes:number; kind:"study"|"clinical"};
  patientCount: number;
  episodeCount: number;
  trainPatients: number;
  valPatients: number;
  testPatients: number;
  trainEpisodes: number;
  valEpisodes: number;
  testEpisodes: number;
  crossSplitPatientOverlap: number;
  sourceLabeledPatients?: number;
  sourceLabels?: number;
  pacsEpisodes: number;
}

export interface ResearchDatasetRecord {
  archived?: boolean;
  retained?: boolean;
  projectId?: string;
  projectTitle?: string;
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
