import type { WorkspaceTenant } from "../types/cdm";
import type { Person } from "../projects/model";
import { count } from "../types/batches";

export const duties = {OWNER:"负责人", GOVERN:"治理人员", REVIEW:"审核人", RESEARCH:"研究人员", READ:"查询人员"};
export type Duty = keyof typeof duties;
export const domains:Record<string,string> = {visits:"就诊", labs:"检验", notes:"脱敏文书", images:"影像索引", slides:"病理索引", study:"全病程专题", analysis:"科研变量表"};
export const fields:Record<string,string> = {
  personId:"患者代号", episodeId:"事件代号", anchorEventDate:"事件日期", deptName:"科室", patientGender:"性别",
  patientAgeBand:"年龄段", primaryIcd10Code:"主要诊断编码", primaryIcd10Name:"主要诊断", primaryProcIcd9:"手术编码",
  primaryProcName:"手术名称", measureTimeShifted:"检验时间", localCode:"项目编码", localItemName:"检验名称",
  valueAsNumber:"数值结果", valueAsConcept:"定性结果", unitStd:"单位", loincCode:"LOINC 编码", loincStdName:"LOINC 名称",
  specimen:"标本", method:"方法", rangeLow:"参考下限", rangeHigh:"参考上限", abnormalFlag:"异常标记",
  noteDomain:"文书类型", deidCleanText:"脱敏正文", studyDateShifted:"检查日期", modalityCode:"设备类型",
  bodyPartStdName:"检查部位", lateralityStd:"侧别", instanceSliceCount:"切片数", alignmentSource:"关联依据", pixelDeidVerified:"原片像素核验", pixelCopyId:"脱敏影像副本（PNG）",
  widthPx:"宽度", heightPx:"高度", pageNumber:"页码", pageCount:"总页数", sex:"性别", age_band:"年龄段",
  stage:"分期", outcome:"结局", event_count:"事件数", followups:"随访次数", has_diagnosis:"诊断", has_drug:"用药",
  has_surgery:"手术", has_radiation:"放疗", has_path:"病理",
};
export const rows:Record<string,string> = {hit:"仅命中记录", item:"入组事件内的同项同单位检验", all:"入组事件内该类全部记录"};
export type Schema = Record<string,string[]>;
export type Scope = {fields:Schema; variables?:string[]; start:string; end:string; department:string};
export type Staff = Person & {role:string};
export type Member = Staff & {duty:Duty};
export const picks={first:"首次有效值",last:"末次有效值",any:"任一次符合",min:"最低值",max:"最高值"};
export const windows={hours:"入院后指定时段",stay:"实际住院期间",linked:"同次住院关联记录"};
export type Encounter={window:keyof typeof windows;pick:keyof typeof picks;fromHour?:number;toHour?:number};
export type Criteria = {domain:string; start:string; end:string; query?:string; code?:string; unit?:string; profile?:string; minimum?:number; maximum?:number;encounter?:Encounter};
export const stayFields=["personId","episodeId","measureTimeShifted","localCode","unitStd","valueAsNumber"];
export const canScreen=(scope?:Scope|null)=>stayFields.every(f=>scope?.fields.labs?.includes(f));
export type LabGroup={code:string; unit:string; profile?:string; key:string; metrics:string[]};
export type VariablePlan={labs:LabGroup[]; treatment:string; firstHours:number; beforeHours:number; afterHours:number;
  diagnosis:boolean; outcome:string; days:number; service?:string};
export type Column={label:string; rule:string; unit:string; type:string};
export type Selection = {domain:string; rows:string; fields:string[]; period:string; start:string; end:string;
  plan?:VariablePlan; dictionary?:Record<string,Column>};
type Population = {patients:number; events:number; unlinked?:number};
export function population({patients,events,unlinked=0}:Population){
  if(unlinked && unlinked===events)return `${count(unlinked)} 份独立资料 · 未关联患者`;
  return `${count(patients)} 人 · ${count(events)} 次事件`+(unlinked?`（含 ${count(unlinked)} 份独立资料）`:"");
}
export type Cohort = Population & {id:string; name:string; criteria:Criteria; hits:number; screening?:{rows:Record<string,number>}; valid:boolean; createdAt:string; by:string};
export type Table = {fields:string[]; rows:Record<string,unknown>[]; total:number; page?:number; size?:number;
  labels?:Record<string,string>[]; previewCopies?:boolean};
export type DeliveryCheck={purpose:string; numeric?:number; mixed?:number; variants?:number; missing?:number;
  notes?:string[]; blocked?:string[]; groups?:{count:number;localCode?:string;localItemName?:string;unitStd?:string;specimen?:string;method?:string;loincCode?:string}[]};
export type Preview = Table & Population & {proof:string; delivery?:DeliveryCheck};
export type Version = Population & {
  datasetId:string; name:string; versionTag:string; createdAt:string; status:string; revision:number; records:number;
  selection:Selection; cohortId?:string; cohortName?:string; batchId?:string; reviewer?:string; comment?:string;
  sha256?:string; criteria?:Criteria; canPublish?:boolean; mappings?:number; delivery?:DeliveryCheck;
};
export type Space = {
  id:string; title:string; duty:Duty; state:string; authorization:string; available:boolean; revision:number;
  scope:Scope|null; members:Member[]; cohorts:Cohort[]; versions:Version[]; schema:Schema;
};
export type Entry = WorkspaceTenant & {
  projectId:string; projectDuty:Duty; stayScreen?:boolean; projectStatus:string; authorization:string; available:boolean; due:string;
  publishedCount:number; draftCount:number; batchCount:number; job?:string; jobState?:string; jobPhase:string; exportReviews:number; mappingReviews:number; qualityReviews:number; intakeReviews:number; pixelReviews:number; associationReviews?:number;
};
export type Home = {workspaces:Entry[]; schema:Schema};
export const stages = {manage:"项目管理", intake:"数据接入", govern:"数据治理", fusion:"数据融合", extract:"科研取数", versions:"科研数据集", delivery:"发布与导出"};
export type Step = keyof typeof stages;
export const auth:Record<string,string> = {PENDING:"范围待审", APPROVED:"已批准", RETURNED:"已退回", ARCHIVED:"已归档", PAUSED:"已暂停"};

export function path(tid:string, step:Step, more:Record<string,string> = {}) {
  return "/flow?" + new URLSearchParams({tenantId:tid,step,...more});
}

export function eventPeriod(c:Criteria|undefined, mode:string){
  if(!c?.encounter)return "入组事件全程";
  return mode==="hit"?"沿用入组时间窗":"按住院号关联";
}

export function describe(c:Criteria) {
  const e=c.encounter;
  const period=e&&(e.window==="hours"?(e.fromHour===0?"入院后前 "+e.toHour+" 小时":"入院后 "+e.fromHour+" 小时起至 "+e.toHour+" 小时前"):windows[e.window]);
  return [period, e&&picks[e.pick],domains[c.domain], c.query, c.code, c.minimum != null && "≥ "+c.minimum, c.maximum != null && "≤ "+c.maximum,
    c.unit, c.profile&&"检测条件 "+c.profile.slice(0,6), (c.start || c.end) && `${c.start||"起始"} 至 ${c.end||"末次"}`].filter(Boolean).join(" · ");
}

export const access:Record<Duty,Step[]>={
  OWNER:["manage","intake","govern","fusion","extract","versions","delivery"],
  GOVERN:["manage","intake","govern","fusion"],
  RESEARCH:["manage","extract","versions","delivery"],
  REVIEW:["manage","govern","fusion","versions","delivery"],
  READ:["versions","delivery"],
};

export type Menu = [string,string][];
export const journeyStages:Step[]=["intake","govern","fusion","extract","delivery"];
export function overview(tid:string,tab="overview"){
  return "/?"+new URLSearchParams({tenantId:tid,tab});
}
export function projectSteps(w:WorkspaceTenant):Step[]{
  return w.available&&!w.sourceUnavailable?access[w.projectDuty as Duty]||[]:["manage"];
}
export const panels={coverage:"来源对账与补采",feed:"院内增量",review:"异常复核",independent:"独立资料"};
export type Panel=keyof typeof panels;
function panelSteps(w:WorkspaceTenant):Partial<Record<Panel,Step>>{
  const steps=projectSteps(w);
  if(w.projectStudy||w.oncologyStudy||!steps.includes("govern"))return {};
  return {review:"govern",independent:"fusion",coverage:steps.includes("intake")?"intake":"govern",
    feed:steps.includes("intake")?"intake":undefined};
}
export function selectedPanel(w:WorkspaceTenant,step:Step,q:URLSearchParams){
  const key=q.get("panel") as Panel;
  return key&&panelSteps(w)[key]===step?key:undefined;
}
export function projectGroups(w:WorkspaceTenant):Record<string,Menu>{
  const steps=projectSteps(w);
  const tid=w.tenantId;
  const extra=panelSteps(w);
  const group=(...keys:(Step|Panel)[]):Menu=>keys.flatMap<Menu[number]>(key=>{
    if(key in panels){
      const k=key as Panel,step=extra[k];
      return step?[[panels[k],path(tid,step,{panel:k})]]:[];
    }
    const k=key as Step;
    return steps.includes(k)?[[stages[k],path(tid,k)]]:[];
  });
  const data:Menu=[["数据总览",overview(tid)]];
  if(steps.includes("govern"))data.push(["数据浏览",overview(tid,"browse")]);
  return {数据空间:data,数据采集:group("intake","coverage","feed"),治理与融合:group("govern","review","fusion"),
    科研交付:group("extract","versions","delivery"),项目协作:group("manage")};
}
