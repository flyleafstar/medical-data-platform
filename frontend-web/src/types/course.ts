export type ServiceStatus = "matched" | "outside" | "unknown" | "conflict";
export type LabService = {service?:string; serviceStatus?:ServiceStatus};
export type SourceRef = {table:string; batch:string; line:number; source:string};
export type ServiceSource = SourceRef & {kind:"service"; code:string; value:"START"; seconds:number|null};
export type CourseEvent = SourceRef & {
  kind:"treatment"|"diagnosis"|"followup"|"service"; code:string; value:string|number|null; seconds:number|null;
};
export type ServiceSegment = {code:string;start:number;end:number;count:number};
export type Course = {
  grants?:string[];
  duration?:number;
  truncated?:boolean;
  events?:CourseEvent[];
  segments?:ServiceSegment[];
  counts?:Record<ServiceStatus,number>;
};

export const statuses = {matched:"已归科",outside:"住院外",unknown:"科室未知",conflict:"归属冲突"};
export function department(code:string){
  return code==="CARD"?"心内科（CARD）":code==="OTHER"?"其他科室（OTHER）":code;
}
export function serviceText(lab:LabService){
  if(lab.serviceStatus==="matched"&&lab.service)return department(lab.service);
  return lab.serviceStatus&&lab.serviceStatus!=="matched"?statuses[lab.serviceStatus]:"科室未知";
}
export function relativeTime(seconds?:number|null,anchor="入院"){
  if(seconds==null||!Number.isFinite(seconds))return "时刻未核定";
  const s=Math.abs(seconds), days=Math.floor(s/86400);
  const time=[Math.floor(s/3600)%24,Math.floor(s/60)%60,s%60].map(v=>String(v).padStart(2,"0")).join(":");
  return anchor+(seconds<0?"前 ":"后 ")+(days?days+" 天 ":"")+time;
}
