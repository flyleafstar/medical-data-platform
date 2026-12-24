import { type Batch, type Step } from "../types/batches";

export const centers = {
  projects:"项目管理", tasks:"任务中心", assets:"数据资产中心", workbench:"治理与融合工作台",
} as const;
export type CenterName = keyof typeof centers;
export const titles = {govern:"治理"};
export type TaskKind = keyof typeof titles;
export const phase:Record<string,string> = {
  INTAKE:"待接入", BLOCKED:"有阻塞", FUSION:"数据融合", GOVERN:"治理核验", REVIEW:"待复核",
  FREEZE:"待冻结", PUBLISH:"待发布", REQUEST:"可申请导出", APPROVAL:"导出审批中", DOWNLOAD:"待下载",
  DELIVERED:"已交付", PAUSED:"已暂停", ARCHIVED:"已归档", ARCHIVED_VERSION:"版本已归档",
};
export const taskNames:Record<string,string> = {
  OPEN:"待领取", ASSIGNED:"待开始", WORKING:"进行中", SUBMITTED:"待复核", RETURNED:"已退回",
  OUTDATED:"需重新核对", APPROVED:"已通过", CANCELLED:"已关闭",
};
export const exportNames:Record<string,string> = {
  PENDING_FIRST:"待初审", PENDING_SECOND:"待复审", APPROVED:"已授权", REJECTED:"已驳回",
  REVOKED:"已撤销", EXPIRED:"已过期",
};
export const releaseNames:Record<string,string> = {DRAFT:"待审核",PUBLISHED:"已发布",REVOKED:"已撤回"};
export type Person = {id:string; name:string};
export type Evidence = {detail:string; date:string; by:string; action:string; comment?:string; taskId?:string; datasetId?:string};
export type Delivery = {id:string; version:number; format:string; state:string; approvals:number; downloads:number; limit:number; created:string};
export type Asset = Batch & {projectId?:string; frozenAt?:number; reviewValid?:boolean; deliveries:Delivery[]};
export type Task = {
  phase?:string; id:string; projectId:string; batchId:string; title:string; kind:TaskKind; assignee:string; assigneeId:string;
  state:string; risk:string; instructions:string; due:string; complete:boolean; total:number; done:number;
  updated:string; feedback:string;
};
export type Project = {
  id:string; title:string; owner:string; ownerId:string; goal:string; due:string; revision:number; updated:string; created:string;
  governanceId:string; referenceId:string; state:string; stage:string; checked:boolean;
  total:number; passed:number; target:number; eligible:number; ready:boolean; errors:string[]; token:string;
  inventory:Inventory;
  tasks:Task[]; versions:string[]; history:Evidence[];
};
export type Inventory = {
  members:number; passed:number; blocked:number; flagged:number; sources:number; pending:number;
  unlinked:number; linked:number; series:number; documents?:number; labs?:number; slides?:number; events?:number;
  manual?:number; standalone?:number; ocr?:number;
};
export type Preview = {total:number; passed:number; target:number; errors:string[]; inventory:Inventory};
export type Board = {
  space?:import("../spaces/model").Space;
  version:number; release:string; projects:Project[]; assets:Asset[]; today:string;
  cohorts:Record<string,string>; defaultCohort:string;
  inventory:Inventory;
};
export type Outcome = {projectId:string; taskId?:string; datasetId?:string};
export type Params = Record<string,string | undefined>;
export type FormSpec =
  | {type:"edit"|"bind"|"freeze"|"pause"|"resume"|"archive"|"restore"; project:Project}
  | {type:"assign"|"submit"|"return"|"approve"; project:Project; task:Task};
export const active = (p:Project)=>p.state==="ACTIVE";
export const closed = (t:Task)=>["APPROVED","CANCELLED"].includes(t.state);
export const live = (p:Project)=>p.tasks.filter(t=>t.state!=="CANCELLED");
export const canAct = (t:Task,user:string)=>t.assigneeId===user&&["ASSIGNED","WORKING","RETURNED","OUTDATED"].includes(t.state);
export const overdue = (date:string,today:string)=>!!date && date < today;
export const canReview = (t:Task,user:string)=>t.state==="SUBMITTED"&&t.assigneeId!==user;
export const handoff = (p:Project)=>["FREEZE","PUBLISH","APPROVAL","REQUEST","DOWNLOAD"].includes(p.stage);
export function link(path:string,tid:string,projectId?:string,params:Params={}){
  const search = new URLSearchParams({tenantId:tid});
  if(projectId) search.set("projectId",projectId);
  for(const [key,value] of Object.entries(params)) if(value) search.set(key,value);
  return "/"+path+"?"+search;
}
export function batchLink(item:Pick<Asset,"step"|"id">,tid:string,pid?:string,jobId?:string){
  return link("batches",tid,pid,{step:item.step,id:item.id,jobId});
}
export function mineAssets(p:Project,assets:Asset[]){
  const batch=assets.find(a=>a.id===p.governanceId);
  return new Set([...(batch?.sources||[]),p.governanceId,p.referenceId,...p.tasks.map(t=>t.batchId),...p.versions]);
}
export function assetParams(row?:Asset,step?:Step){return {step:row?.step||step,id:row?.id};}
export function actionable(p:Project,user:string,reviewer:boolean){
  const tasks=live(p).filter(t=>!closed(t));
  return tasks.find(t=>canAct(t,user))||tasks.find(t=>reviewer&&canReview(t,user))||tasks[0];
}
