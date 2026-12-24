import { createContext, useContext, useRef, useState, type ReactNode } from "react";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import type { Board, Project, Task } from "../projects/model";
import { Episode360Drawer } from "../components/Episode360Drawer";
import { Frame } from "./Frame";
import { auth, duties, path, stages, type Duty, type Space, type Step } from "./model";
import { Manage } from "./Manage";
import { Intake, Work } from "./Work";
import { Extract } from "./Extract";
import { Versions, Delivery } from "./Delivery";
import "../styles/projects.css";

type Flow = {
  tid:string; board:Board; p:Project; s:Space; task?:Task; user:string; busy:boolean;
  run:(call:()=>Promise<unknown>,message?:string,step?:Step)=>Promise<void>;
  post:(action:string,body:object,message:string,step?:Step,target?:string)=>Promise<void>;
};
const Context=createContext<Flow|null>(null);
export function useFlow(){
  const state=useContext(Context);
  if(!state) throw new Error("缺少项目上下文");
  return state;
}

const access:Record<Duty,Step[]>={
  OWNER:["manage","intake","govern","fusion","extract","versions","delivery"],
  GOVERN:["manage","intake","govern","fusion"],
  RESEARCH:["manage","extract","versions","delivery"],
  REVIEW:["manage","govern","fusion","versions","delivery"],
  READ:["versions","delivery"],
};

export function ProjectFrame({step,children}:{step:Step;children:ReactNode}){
  const app=usePlatform();
  const w=app.activeTenant;
  const duty=w.projectDuty as Duty;
  const keys=app.board?.space&&!app.board.space.available?["manage" as const]:access[duty];
  const tid=w.tenantId;
  if(!keys.includes(step))return <Navigate to={path(tid,keys[0])} replace/>;
  return <Frame {...app} title={w.hospitalName} caption={duties[duty]} current={stages[step]}
      menu={keys.map(k=>[stages[k],path(tid,k)])}>
    {children}
    {app.drawerEpisode&&<Episode360Drawer key={app.drawerEpisode.episodeId}/>}
    <div className="toast-container" role="status">{app.toasts.map(t=>
      <div key={t.id} className={"toast-item "+t.tone}>{t.text}</div>)}</div>
  </Frame>;
}

export default function ProjectFlow(){
  const {board,activeTenant,session,notify,reload}=usePlatform();
  const [params]=useSearchParams();
  const navigate=useNavigate();
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const lock=useRef(false);
  const tid=activeTenant.tenantId;
  if(!board?.space)return <Navigate to="/" replace/>;
  const s=board.space, p=board.projects[0];
  const task=p?.tasks?.find(t=>t.state!=="CANCELLED");
  const step=(params.get("step")||"manage") as Step;
  const run:Flow["run"]=async(call,message,go)=>{
    if(lock.current)return;
    lock.current=true;wait(true);warn("");
    try {
      await call();
      if(message){await reload();notify(message,"success");}
      if(go)navigate(path(tid,go));
    } catch(e){
      if(!(e instanceof DOMException&&e.name==="AbortError"))warn(errorMessage(e));
    } finally{lock.current=false;wait(false);}
  };
  const post:Flow["post"]=(action,body,message,go,target)=>run(()=>api.projects(action,{
    projectId:s.id,revision:s.revision,token:p?.token,...body,
  },target),message,go);
  const context={tid,board,p,s,task,user:session.user.id,run,post,busy};
  return <ProjectFrame step={step}>
    <Context.Provider value={context}>
      <div className="sp-between">
        <div><h1>{stages[step]}</h1><p>{s.title} · {s.state!=="ACTIVE"?auth[s.state]:s.authorization!=="APPROVED"?auth[s.authorization]:s.available?"已获批":"已到期"}</p></div>
        <button className="btn btn-sm" disabled={busy} onClick={()=>run(reload)}>{busy?"处理中…":"刷新"}</button>
      </div>
      {error&&<div role="alert">{error} <button className="btn btn-sm" onClick={()=>warn("")}>关闭</button></div>}
      {p?.governanceId&&["govern","fusion","extract"].includes(step)&&<div className="sp-strip">
        <span>治理批次　<strong>{board.assets.find(a=>a.id===p.governanceId)?.name}</strong></span>
        <span>{task?.assignee||"待领取"} · {p.passed} / {p.total} 通过质控</span>
      </div>}
      <fieldset disabled={busy} className="sp-stack" key={step}>
        {step==="manage"&&<Manage/>}
        {step==="intake"&&<Intake/>}
        {(step==="govern"||step==="fusion")&&<Work fusion={step==="fusion"}/>}
        {step==="extract"&&<Extract/>}
        {step==="versions"&&<Versions/>}
        {step==="delivery"&&<Delivery/>}
      </fieldset>
      {step!=="manage"&&s.duty!=="READ"&&<Link to={path(tid,"manage")}>返回项目管理</Link>}
    </Context.Provider>
  </ProjectFrame>;
}
