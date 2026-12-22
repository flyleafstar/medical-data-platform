import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { centers, link, type CenterName, type FormSpec, type Person, type Outcome } from "./model";
import { Context, Empty, ProjectPicker, useQuery, type AppState } from "./shared";
import { Portfolio, ProjectView } from "./Projects";
import { Tasks } from "./Tasks";
import { Assets } from "./Assets";
import { Workbench } from "./Workbench";
import { ProjectDialog } from "./ProjectDialog";
import "../styles/projects.css";

export default function Center(){
  const {activeTenant,session,canEdit,notify,reload,board}=usePlatform();
  const tid=activeTenant.tenantId;
  const name=useLocation().pathname.split("/")[1] as CenterName;
  const user=session.user.id;
  const reviewer=["ADMIN","REVIEWER"].includes(session.user.role);
  const {params}=useQuery();
  const projectId=params.get("projectId");
  const navigate=useNavigate();
  const [people,setPeople]=useState<Person[]>([]);
  const [modal,open]=useState<FormSpec>();
  const [busy,setBusy]=useState(false);
  const [message,error]=useState("");
  const serial=useRef(0);
  const pending=useRef(false);

  const refresh=useCallback(async(initial=false)=>{
    const n=++serial.current;
    error("");setBusy(true);
    try {
      const [,users]=await Promise.all([initial?undefined:reload(),canEdit?api.projects<Person[]>("people"):[]]);
      if(n===serial.current)setPeople(users);
    }catch(e){
      if(n===serial.current)error(errorMessage(e));
    }finally{ if(n===serial.current)setBusy(false); }
  },[canEdit,reload]);
  useEffect(()=>{void refresh(true);return ()=>{serial.current++;};},[refresh]);
  useEffect(()=>{
    const content=document.querySelector(".app-content");
    if(content)content.scrollTop=0;
  },[name,projectId]);
  const project=board?.projects.find(p=>p.id===projectId);
  const study=Boolean(activeTenant.oncologyStudy);
  const save:AppState["save"]=async(path,body,success,targetId)=>{
    if(pending.current||busy)throw new Error("正在更新，请稍后再试");
    pending.current=true;
    setBusy(true);
    try{
      const result=await api.projects<Outcome>(path,body,targetId);
      notify(success,"success");
      open(undefined);
      await refresh();
      if(path==="create")navigate(link("projects",tid,result.projectId));
      return result;
    }finally{pending.current=false;setBusy(false);}
  };
  if(message||!board)return message?<div className="inline-banner danger" role="alert">{message}
    <button className="btn" onClick={()=>void refresh()}>重新加载</button></div>
    :<p role="status">正在读取项目、批次与交付记录…</p>;
  if(projectId&&!project)return <div className="pc"><Empty title="当前科研库未找到这个项目">
    <Link to={link(name,tid)}>返回当前库</Link></Empty></div>;
  const value:AppState={board,people,tid,project,name,user,reviewer,editor:canEdit,study,busy,open,save,refresh,
    manager:p=>canEdit&&(p.ownerId===user||session.user.role==="ADMIN"),unit:study?"位患者":"个事件"};
  return <Context.Provider value={value}>
    <div className="pc" aria-busy={busy}>
      <header className="pc-header">
        <div>
          {name==="projects"&&project&&<Link className="pc-back" to={link("projects",tid)}>← 全部项目</Link>}
          <h1 className="page-title">{name==="projects"&&project?project.title:centers[name]}</h1>
          <div className="pc-subtitle">{activeTenant.hospitalName}
            {name==="projects"&&project&&<> · 负责人 {project.owner}{project.due&&" · "+project.due+" 截止"}</>}
            {name!=="projects"&&project&&<> · <Link to={link("projects",tid,project.id)}>返回项目</Link></>}
          </div>
        </div>
        <div className="pc-actions">
          {name!=="projects"&&<ProjectPicker/>}
          <button className="btn" disabled={busy} onClick={()=>void refresh()}>{busy?"正在更新…":"刷新"}</button>
          {canEdit&&name==="projects"&&!project&&<button className="btn btn-primary" onClick={()=>open({type:"create"})}>新建项目</button>}
          {canEdit&&name==="assets"&&!study&&<Link className="btn btn-primary" to={link("ingestion",tid,projectId||"")}>接入数据</Link>}
        </div>
      </header>
      {name==="projects"?(project?<ProjectView project={project}/>:<Portfolio/>):
       name==="tasks"?<Tasks/>:name==="assets"?<Assets/>:<Workbench/>}
      {modal&&<ProjectDialog spec={modal} close={()=>open(undefined)}/>}
    </div>
  </Context.Provider>;
}
