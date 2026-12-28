export const steps = {ingest:"数据接入批次",govern:"治理批次",dataset:"科研数据集"} as const;
export type Step = keyof typeof steps;
export const stateNames:Record<string,string> = {
  INGESTED:"已接入", READY:"已核验", BLOCKED:"有待处理项", REVIEW:"有提示", STALE:"需重新核验",
  TODO:"未开始", WORKING:"进行中", FINISHED:"已完成", FROZEN:"已冻结", ARCHIVED:"已归档", PAUSED:"上游已归档",
};
export const countNames:Record<string,string> = {
  files:"清单文件", records:"接入记录", aliases:"化名索引", cases:"关联记录", passed:"质控通过", blocked:"质控阻断",
  flagged:"含提示",orphans:"尚未融合",text:"文书或病程资料",image:"影像资料",pathology:"病理资料",deidDocs:"脱敏文书",
  missing:"材料不可用",indexOnly:"仅影像索引",pixelReview:"像素待复核",series:"影像序列",
  units:"材料总数",
  trainEpisodes:"训练组",valEpisodes:"验证组",testEpisodes:"测试组",patientCount:"患者数",
};
export const batchActions:Record<string,string> = {BATCH_CREATE:"创建",BATCH_ASSIGN:"调整分工",BATCH_EDIT:"编辑",BATCH_ARCHIVE:"归档",BATCH_RESTORE:"恢复",
  BATCH_CHECK:"核验",BATCH_FINISH:"完成任务",BATCH_REOPEN:"重新打开"};
type Counts = Record<string,number>;
export interface Batch {
  id:string; step:Step; name:string; owner:string; note:string; updated:string; created:string;
  automatic:boolean; archived:boolean; inactive:boolean; stale:boolean; status:string;
  signature:string; revision:number; counts:Counts; parents:string[]; sources:string[]; children:string[];
  history:{action:string;operator:string;date:string;detail:string}[];
  projectJobs?:{projectId:string;taskId:string;project:string;assignee:string}[];
  check:null|{date:string;operator:string;counts:Counts;version:number};
  cohort:string;cohortName:string;version?:string;label?:string;digest?:string;frozenContent?:boolean;origin?:string;
}
export type Catalog = {items:Batch[];version:number;cohorts:Record<string,string>;defaultCohort:string};
export type Picked = {id:string;step:Step};
export interface Paged<T> {rows:T[];size:number;page:number;total:number}
export type Members=Paged<{ref:string;pass:boolean;flagged:boolean;sources:string[]}>;
export function revision(item:Batch) {return {id:item.id,revision:item.revision,signature:item.signature};}
export function catalogLink(tid:string,step:Step,id=""){
  return "/batches?" + new URLSearchParams({tenantId:tid,step,...(id?{id}:{})});
}
export function count(n=0){return n.toLocaleString("zh-CN");}
