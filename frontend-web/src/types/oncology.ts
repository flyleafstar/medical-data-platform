export type Study = "msk" | "ispy";
export type Filters = {
  cohort: string;
  criteria: string[];
  issue?: string;
  gene?: string;
  ref?: string;
  sex?: string;
  subtype?: string;
  stage?: string;
  outcome?: string;
  agent?: string;
  site?: string;
  pcr?: string;
  rfsEvent?: string;
};
export type Source = {
  study: Study;
  name: string;
  license: string;
  citation: string;
  url: string;
  clock: string;
  batch: string;
  sourceHash: string;
  cohorts: Record<string, string>;
  issues: Record<string, string>;
  schema: Record<string, { title: string; fields: string[] }>;
  stats: { cohorts: Record<string, number>; patients: number; events: number; samples: number;
    multiplePrimaries: number; mutations: number; structural: number; segments: number; timelines: number;
    series: number; instances: number; measurements: number; exams: number; MR: number; SEG: number; loaded: number;
    pixelReview: number; unknownSex: number; loadedInstances: number; outcomes: number; rawBytes: number;
    fourPhasePatients: number; fourPhaseWithOutcome: number };
  manifest: { relativePath: string; rowCount: number; size: number; sha256: string; detail: string }[];
};
export type PatientListItem = {
  ref: string;
  sex: string;
  ageBand: string;
  stage: string;
  outcome: string;
  eventCount: number;
  split?: "TRAIN" | "VAL" | "TEST";
  subtype: string;
  path: number;
  phases: number;
  labels: number;
  followups: number;
  issues: string;
};
export type Overview = {
  cohort: string;
  projectTitle?: string;
  datasetName?: string;
  page: number;
  pageSize: number;
  stats: Record<string, number>;
  patients: PatientListItem[];
  subtypes: {subtype: string; n: number}[];
  facets: Record<string, {value: string; n: number}[]>;
};
export type ImagingSeries = {
  seriesKey: string; exam: string; phase: string; modality: "MR" | "SEG"; sequence: string;
  instances: number; frames: number; rows: number; cols: number; available: number;
  frameSizes?: Record<string, [number, number]>;
  rgbFrames?: number[];
};
export type Value = string | number | null;
export type Patient = Omit<PatientListItem, "subtype" | "issues" | "phases" | "path"> & {
  path: boolean;
  issues: string[];
  profile: Record<string, Value>;
  course?: {
    diagnosisDay: number | null; drugDay: number | null; drugsOnDay: string[];
    assessmentDay: number | null; firstDefiniteDay: number | null; lastDefiniteDay: number | null;
    firstProgressionDay: number | null; definiteDays: number;
  };
  events: Record<string, Value[][]>;
  samples: {
    id: string; cohort: string; subtype: string; type: string; panel: string; tmb: string | null;
    primarySite: string; oncotree: string; msi: string | null; pdL1: string | null; purity: string | null;
    mutations: string[][]; structural: string[][]; segments: number;
    copyNumber: null | {neutral: number; unavailable: number; changes: string[][]};
  }[];
  series: ImagingSeries[];
};
