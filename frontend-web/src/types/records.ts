import type { DicomSeriesOccurrence, EmrStructuredNote, LisMeasurementDetail, MultimodalEpisode, SourceImage } from "./cdm";

export type View = "events" | "labs" | "notes" | "series" | "slides";
export type RecordSummary = Pick<MultimodalEpisode,
  "episodeId" | "personId" | "visitOccurrenceId" | "patientGender" | "patientAgeBand" | "deptName" |
  "anchorEventDate" | "modalitiesBitmap" | "crossModalQcStatus" | "primaryIcd10Code" | "primaryIcd10Name" |
  "primaryProcIcd9" | "primaryProcName" | "localDiagCode" | "localDiagName" | "matchedHighlights" |
  "localProcCode" | "localProcName" | "diagnosisLabel" | "deptLabel" |
  "batchId" | "lisMetricCount" | "emrDocumentCount" | "pathologySlideCount"> & {
    seriesCount: number;
    independent?: boolean;
    radiology?: boolean;
    identityPending?: boolean;
    diagnosisEdition?: string;
    procedureEdition?: string;
    evidence?: string;
    evidenceFocus?: {tab:"lis"|"emr"|"pacs"; id:string};
    split?: "TRAIN" | "VAL" | "TEST";
    detail?: LisMeasurementDetail | EmrStructuredNote | DicomSeriesOccurrence | SourceImage;
  };

export type RecordPage = {
  reportDomains?: import("../spaces/reportLink").Domain[];
  gallery?: import("../spaces/ImageBrowser").Gallery;
  page: number;
  size: number;
  total: number;
  patients: number;
  episodes: number;
  series: number;
  frames: number;
  independent?: number;
  missing: number;
  term?: { rawName:string; localCode:string; unit:string; count:number; batchId:string };
  eligible: string[];
  concepts: string[];
  rows: RecordSummary[];
};
