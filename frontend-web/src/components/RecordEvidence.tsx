import type { DicomSeriesOccurrence, EmrStructuredNote, LisMeasurementDetail } from "../types/cdm";
import { StatusDot, type StatusTone } from "./StatusDot";

export function canInspect(role:string, duty?:string) {
  return role!=="VIEWER" && (!duty || ["OWNER","GOVERN","REVIEW"].includes(duty));
}

const flags:Record<string,[StatusTone,string]> = {
  HIGH:["warning","偏高"], LOW:["info","偏低"], NORMAL:["success","正常"],
  ABNORMAL:["warning","异常"], CRITICAL_PANIC:["danger","危急值"],
};
export function LabFlag({flag}:{flag:string}) {
  const status=flags[flag==="H"?"HIGH":flag==="L"?"LOW":flag];
  return status ? <StatusDot tone={status[0]} label={status[1]}/> : <>未标记</>;
}

export function labValue(r:LisMeasurementDetail) {
  return r.resultTextWithheld ? "文本已隐藏" : r.displayValue || r.valueAsConcept || (r.valueAsNumber ?? "未提供");
}

export function reference(r:LisMeasurementDetail) {
  return r.refRange || (r.rangeLow!=null && r.rangeHigh!=null ? r.rangeLow+" – "+r.rangeHigh :
    r.rangeLow!=null ? "下限 "+r.rangeLow : r.rangeHigh!=null ? "上限 "+r.rangeHigh : "");
}

export function sourceName(label?:string, raw?:string) {
  return label && raw && !label.includes(raw) ? label+"（"+raw+"）" : label || raw;
}

export function imageTitle(s:DicomSeriesOccurrence) {
  return [sourceName(s.modalityLabel,s.modalityCode),sourceName(s.bodyPartLabel,s.bodyPartStdName)].filter(Boolean).join(" · ");
}

export function noteTitle(note:EmrStructuredNote) {
  return sourceName(note.noteLabel,note.noteDomain);
}

export function RecordId({id,batch}:{id:string;batch?:string}) {
  return <small className="mono">记录编号 {id}{batch && " · 批次 "+batch}</small>;
}
