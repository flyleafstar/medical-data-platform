import { useMatch } from "react-router-dom";
import type { Role } from "../pilot/api";
import { centers, link } from "../projects/model";
import type { Picked } from "../types/batches";
import type { WorkspaceTenant } from "../types/cdm";
import { invalidStage, stageParams, withStage } from "./StagePicker";
import { overview, panels, projectGroups, projectSteps, selectedPanel, stages, type Menu, type Step } from "./model";

export const tabs:Record<string,string>={projects:"我的项目",tasks:"我的任务",history:"历史科研库",new:"新建项目"};
export const canCreate=(role:Role)=>role==="ADMIN"||role==="OPERATOR";
export const canOpen=(w:WorkspaceTenant,role:Role)=>!w.sourceUnavailable&&
  (w.projectId?!!w.available:role!=="VIEWER"||!!w.caseCount||!!w.datasetCount);

export function homeTab(tab:string,role:Role,first="projects"){
  if(tab==="work")return first;
  if(tab==="new"&&!canCreate(role))return "overview";
  return tab==="browse"||Object.keys(tabs).includes(tab)?tab:"overview";
}

export function useResearchPage(){
  return (useMatch("/*")?.params["*"]||"").replace(/\/+$/,"").toLowerCase();
}

export const isProjectAlias=(page:string)=>Object.keys(centers).includes(page)||page.split("/")[0]==="annotation";
export function flowStep(q:URLSearchParams){
  const step=q.get("step")||"manage";
  if(step==="ingest")return "intake";
  if(step==="dataset")return "versions";
  return step as Step;
}

export function projectSection(page:string,q:URLSearchParams,w:WorkspaceTenant):Step|"browse"{
  if(page==="flow"||isProjectAlias(page))return flowStep(q);
  if(page==="release")return "delivery";
  if(page==="datasets")return "versions";
  if(page==="search"&&w.projectDuty==="RESEARCH")return "extract";
  if((page==="search"&&!q.has("term"))||(page==="oncology"&&!q.get("projectId")))return "browse";
  if(page==="batches"&&projectSteps(w).includes("intake")){
    if(q.get("step")==="govern")return "govern";
    if(q.get("step")==="dataset"&&projectSteps(w).includes("versions"))return "versions";
  }
  if(page==="ingestion"||page==="batches")return "intake";
  return ["identity","fusion","oncology"].includes(page)?"fusion":"govern";
}

const legacy:Record<string,string>={...centers,batches:"批次管理",ingestion:"数据接入",identity:"主索引纠错",
  privacy:"隐私保护",quality:"质量校验",governance:"标准映射",fusion:"数据融合",archive:"数据归档",
  datasets:"科研数据集",search:"数据检索",release:"发布与导出",system:"系统管理",oncology:"全病程专题",evidence:"批次治理工作台"};
export function toolName(page:string,study?:string){
  if(study&&page==="ingestion")return "接入与质控";
  if(study&&page==="datasets")return "专题数据集";
  return legacy[page];
}

export type Navigation = {source?:WorkspaceTenant;first?:string;projectId?:string;batchId?:string;checked?:Picked & {key:string}};
type Groups=Record<string,Menu>;

export const isSourceStep=(step?:string)=>step==="ingest"||step==="govern";

const scoped=["privacy","quality","fusion"];
export function invalidBatch(page:string,q:URLSearchParams){
  if(page!=="evidence"&&page!=="governance"&&!scoped.includes(page))return false;
  const ids=q.getAll("batchId");
  return ids.length ? ids.length!==1||!ids[0].trim() : page==="evidence";
}

export function batchScope(id?:string,checked?:Picked){
  if(!id)return {};
  if(checked?.id!==id||!isSourceStep(checked.step))return {pending:true};
  return {batchId:checked.step==="govern"?id:undefined};
}

export function navigation({source:w,first,projectId,batchId,checked}:Navigation,role:Role,page:string,q:URLSearchParams){
  const tid=q.get("tenantId")||w?.tenantId||"";
  const staff=role!=="VIEWER";
  const editor=canCreate(role);
  const tab=homeTab(q.get("tab")||"",role,first);
  let current=tab==="overview"?"数据总览":tab==="browse"?"数据浏览":tabs[tab];
  const home=!page||page==="home";
  const groups:Groups=w?.projectId?projectGroups(w):{数据空间:[["数据总览",overview(tid)]]};
  if(w?.projectId){
    if(q.get("tenantId")===tid&&!invalidStage(q,true)&&q.has("stage"))
      groups.数据空间=groups.数据空间.map(([name,to])=>[name,withStage(to,stageParams(q))]);
    const step=projectSection(page,q,w);
    const panel=page==="flow"&&step!=="browse"&&selectedPanel(w,step,q);
    if(!home)current=panel&&panel!=="independent"?panels[panel]:step==="browse"?"数据浏览":stages[step];
  }else if(w&&!w.sourceUnavailable){
    const project=staff?q.get("projectId")||undefined:undefined;
    const jobId=project?q.get("jobId")||undefined:undefined;
    const verify=page==="evidence"||page==="governance";
    const requested=((verify||scoped.includes(page))&&q.get("batchId"))||undefined;
    const scope=verify?batchScope(requested,checked):{batchId:requested||(project===projectId?batchId:undefined)};
    const locked=invalidBatch(page,q)?[...scoped,"governance"]:scope.pending?scoped:[];
    const study=w.oncologyStudy;
    function tools(...pages:string[]):Menu{
      return pages.map(key=>{
        if(locked.includes(key))return [toolName(key,study),""];
        const center=Object.keys(centers).includes(key);
        return [toolName(key,study),link(key,tid,key==="projects"?undefined:project,{
          jobId:center||key==="release"?undefined:jobId,
          batchId:scoped.includes(key)?scope.batchId:key==="governance"?requested:undefined,
        })];
      });
    }
    if(canOpen(w,role))groups.数据空间.push(["数据浏览",overview(tid,"browse")]);
    if(!study)groups.数据空间.push(...tools("search"));
    const feed=editor&&!study&&!w.isSample;
    if(staff){
      groups.数据采集=editor||study?tools("ingestion"):[];
      if(feed)groups.数据采集.push([panels.feed,link("ingestion",tid,project,{jobId})+"&tab=incremental"]);
      groups.数据采集.push(...tools("batches"));
      if(!study)groups.治理与融合=editor?tools("quality","governance","identity","fusion","privacy"):tools("quality","governance","identity","fusion");
    }
    groups.科研交付=study?tools("oncology","datasets","release"):tools(...(editor?["archive"]:[]),"datasets","release");
    if(!home)current=feed&&page==="ingestion"&&q.get("tab")==="incremental"&&!q.has("batchId")?panels.feed:
      toolName(page==="oncology"&&q.has("datasetId")?"datasets":page==="evidence"?"batches":page,study);
    groups.项目协作=[];
    if(staff)groups.本库管理=tools(...Object.keys(centers),...(study?[]:["system"]));
  }
  groups.项目协作??=[];
  for(const k of Object.keys(tabs))if(editor||k!=="new")groups.项目协作.push([tabs[k],overview(tid,k)]);
  return {groups,current,tid};
}
