import type { DicomSeriesOccurrence, EmrStructuredNote, LisMeasurementDetail, MultimodalEpisode, SourceImage } from "./cdm";

export type View = "events" | "labs" | "notes" | "series" | "slides";
export type RecordSummary = Pick<MultimodalEpisode,
  "episodeId" | "personId" | "visitOccurrenceId" | "patientGender" | "patientAgeBand" | "deptName" |
  "anchorEventDate" | "modalitiesBitmap" | "crossModalQcStatus" | "primaryIcd10Code" | "primaryIcd10Name" |
  "primaryProcIcd9" | "primaryProcName" | "localDiagCode" | "localDiagName" | "matchedHighlights" |
  "batchId" | "lisMetricCount" | "emrDocumentCount" | "pathologySlideCount"> & {
    seriesCount: number;
    identityPending?: boolean;
    diagnosisEdition?: string;
    procedureEdition?: string;
    evidence?: string;
    split?: "TRAIN" | "VAL" | "TEST";
    detail?: LisMeasurementDetail | EmrStructuredNote | DicomSeriesOccurrence | SourceImage;
  };

export type RecordPage = {
  page: number;
  size: number;
  total: number;
  patients: number;
  episodes: number;
  missing: number;
  term?: { rawName:string; localCode:string; unit:string; count:number; batchId:string };
  eligible: string[];
  concepts: string[];
  rows: RecordSummary[];
};
