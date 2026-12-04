/**
 * 医院全域多模态数据治理与融合平台 (Production v1.0)
 * 严格对齐后端达梦 DM8 与 Apache Doris (WS/T 445 + OMOP MI-CDM) 的前端核心领域契约
 */

export type ModalityDomain = "HIS" | "LIS" | "EMR" | "PACS";

export type IngestionChannel = "MIDDLE_PLATFORM" | "DB_READONLY_REPLICA" | "OFFLINE_PACKAGE_ZIP";

export type PipelineStage = "STAGED" | "DEIDENTIFIED" | "BLOCKED" | "CLEANED" | "FUSED" | "ARCHIVED";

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
}

export interface CrossModalSearchRequest {
  naturalLanguageQuery: string;
  mode: "HYBRID_QWEN3" | "SEMANTIC_ONLY" | "LEXICAL_ONLY";
  excludeNegatedAndFamilyHistory: boolean;
  requireModalities: ModalityDomain[];
  pacsModality?: string;
  maxSliceThicknessMm?: number;
  minHba1c?: number;
}
