import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { type Board, type CenterName, type FormSpec, type Project, type Person,
  type Evidence, type Outcome, phase, link, taskNames, type Params } from "./model";
import { count, type Paged } from "../types/batches";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";

export type AppState = {
  board:Board; people:Person[]; tid:string; project?:Project; name:CenterName; user:string;
  editor:boolean; reviewer:boolean; study:boolean; busy:boolean; unit:string;
  manager:(p:Project)=>boolean;
  open:(spec:FormSpec)=>void;
  save:(path:string, body:object, message:string, targetId?:string)=>Promise<Outcome>;
  refresh:()=>Promise<void>;
};
export const Context=createContext<AppState|null>(null);
export function useCenter(){
  const value=useContext(Context);
  if(!value) throw new Error("项目上下文未就绪");
  return value;
}

export function ProjectPicker(){
  const {board,tid,project,name}=useCenter();
  const navigate=useNavigate();
  return <label className="pc-pick">项目范围
    <select aria-label="选择项目范围" value={project?.id||""} onChange={e=>navigate(link(name,tid,e.target.value))}>
      <option value="">当前库全部项目</option>
      {board.projects.map(p=><option key={p.id} value={p.id}>{p.title}{p.state==="ACTIVE"?"":" · "+phase[p.state]}</option>)}
    </select>
  </label>;
}

export function History({project:p,taskId}:{project:Project;taskId?:string}){
  const [page,move]=useState(taskId?1:0);
  const [data,setData]=useState<Paged<Evidence>>();
  const [error,setError]=useState("");
  const [attempt,retry]=useState(0);
  const preview=p.history.slice(0,8);
  useEffect(()=>{
    let current=true;
    setData(undefined);
    setError("");
    if(page)void api.projects<Paged<Evidence>>("history",{
      projectId:p.id,revision:p.revision,taskId,page,size:8,
    }).then(result=>{if(current)setData(result);})
      .catch(e=>{if(current)setError(errorMessage(e));});
    return ()=>{current=false;};
  },[p.id,p.revision,taskId,page,attempt]);
  const event=(entry:Evidence,i:number)=><li key={i}>
    <strong>{entry.detail}</strong>
    {entry.comment&&<p>{entry.comment}</p>}
    <small>{entry.by} · {entry.date}</small>
  </li>;
  if(page&&error)return <p className="pc-warn" role="alert">{error} <button type="button"
    className="btn btn-sm" onClick={()=>retry(n=>n+1)}>重试读取记录</button></p>;
  if(page&&!data)return <p className="pc-help" role="status">正在读取记录…</p>;
  const rows=page&&data?data.rows:preview;
  return rows.length?<div className="pc-activity">
    <ol className="pc-history">{rows.map(event)}</ol>
    <Pager page={page||1} size={8} total={page&&data?data.total:p.revision} onPage={move}/>
  </div>:<p className="pc-help">暂无操作记录</p>;
}

export function Status({state,task=false,text}:{state:string;task?:boolean;text?:string}){
  return <span className="pc-badge" data-status={state}>{text||(task?taskNames:phase)[state]||state}</span>;
}

export function Metric({title,value,note,to}:{title:string;value:ReactNode;note?:ReactNode;to?:string}){
  const inside=<><span>{title}</span><strong>{value}</strong>{note!==undefined&&<small>{note}</small>}</>;
  return to?<Link className="pc-metric" to={to}>{inside}</Link>:<div className="pc-metric">{inside}</div>;
}
export function Empty({title,children}:{title:string;children?:ReactNode}){
  return <div className="pc-empty"><strong>{title}</strong>{children}</div>;
}

export function Progress({done,total,label}:{done:number;total:number;label:string}){
  return <span className="pc-progress"><progress max={total||1} value={done} aria-label={label}/>
    <small>{count(done)} / {count(total)}</small></span>;
}
export function Pager({total,page,onPage,size=8}:{total:number;page:number;onPage:(p:number)=>void;size?:number}){
  if(total<=size)return null;
  const max=Math.ceil(total/size);
  return <div className="pc-pager">
    <button className="btn btn-sm" onClick={()=>onPage(page-1)} disabled={page<=1}>上一页</button>
    <span>{page} / {max} · {count(total)} 条</span>
    <button className="btn btn-sm" onClick={()=>onPage(page+1)} disabled={page>=max}>下一页</button>
  </div>;
}
export function useQuery(){
  const {search,pathname}=useLocation();
  const navigate=useNavigate();
  const params=new URLSearchParams(search);
  function update(changes:Params,replace=false){
    const next=new URLSearchParams(search);
    for(const [key,value] of Object.entries(changes)){
      if(value) next.set(key,value);
      else next.delete(key);
    }
    navigate(pathname+"?"+next,{replace});
  }
  return {params,update};
}
export function DeliveryLink({project:p,children,primary=false}:{project:Project;children?:ReactNode;primary?:boolean}){
  const {tid}=useCenter();
  const datasetId=p.stage==="REQUEST"?p.versions[0]:undefined;
  return <Link className={"btn"+(primary?" btn-primary":"")} to={link("release",tid,p.id,{datasetId})}>
    {children||({PUBLISH:"前往发布审核",REQUEST:"申请导出",APPROVAL:"查看导出审批",DOWNLOAD:"查看下载授权",
                DELIVERED:"查看交付记录"} as Record<string,string>)[p.stage]||"发布与导出"}
  </Link>;
}
