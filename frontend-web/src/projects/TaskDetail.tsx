import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import type { MultimodalEpisode } from "../types/cdm";
import { count, type Paged } from "../types/batches";
import { active, batchLink, canReview, closed, link, titles, type Project, type Task } from "./model";
import { Empty, History, Pager, Progress, Status, useCenter } from "./shared";

type Inspection = {ref:string;pass:boolean;inScope:boolean;flagged:boolean};

export function InspectionList({p,t}:{p:Project;t:Task}){
  const {openEpisodeDrawer,reportError,board,activeTenant}=usePlatform();
  const tid=activeTenant.tenantId,study=activeTenant.oncologyStudy;
  const [opening,setOpening]=useState("");
  const [data,setData]=useState<Paged<Inspection>>();
  const [term,search]=useState("");
  const [page,move]=useState(1);
  const [filter,scope]=useState("");
  const [error,setError]=useState("");
  useEffect(()=>{
    let live=true;
    setData(undefined);setError("");
    const timer=window.setTimeout(()=>{
      void api.projects<Paged<Inspection>>("inspect",{projectId:p.id,taskId:t.id,token:p.token,
        query:term.trim(),page,filter,size:5}).then(resp=>{if(live)setData(resp);})
        .catch(e=>{if(live)setError(errorMessage(e));});
    },160);
    return ()=>{live=false;window.clearTimeout(timer);};
  },[p.id,p.token,t.id,term,page,filter]);
  const cohort=board?.assets.find(a=>a.id===t.batchId)?.cohort;
  async function openRecord(ref:string){
    setOpening(ref);
    try{
      const record=await api.projects<MultimodalEpisode>("inspect",{
        projectId:p.id,taskId:t.id,token:p.token,member:ref,
      });
      openEpisodeDrawer(record);
    }catch(e){reportError(e);}
    finally{setOpening("");}
  }
  return <div className="pc-inspection">
    <div className="pc-toolbar">
      <input type="search" aria-label="查找任务成员" placeholder="查找脱敏编号" value={term}
        onChange={e=>{search(e.target.value);move(1);}} maxLength={120}/>
      <select aria-label="核对范围" value={filter} onChange={e=>{scope(e.target.value);move(1);}}>
        <option value="">全部明细</option>
        <option value="target">拟入组</option><option value="excluded">已排除</option>
        <option value="flagged">有质控提示</option>
      </select>
    </div>
    {error?<p className="pc-warn" role="alert">{error}</p>:!data?<p role="status">正在核对明细…</p>:<>
      {!data.total&&<Empty title="当前条件下没有明细"/>}
      {data.rows.map(row=>{
        const params={jobId:t.id,ref:row.ref,cohort};
        return <div className="pc-kind" key={row.ref}>
          <div><strong className="pc-id">{row.ref}</strong>
            <small>{row.pass?"质控通过":"质控阻断"}{row.flagged&&" · 有提示"} · {row.inScope?"拟入组":"已排除"}</small>
          </div>
          {study?<Link to={link("oncology",tid,p.id,params)}>查看病程</Link>:
              <button className="pc-text" disabled={!!opening} onClick={()=>void openRecord(row.ref)}>
                {opening===row.ref?"正在读取…":"查看档案"}</button>}
        </div>;
      })}
      <Pager total={data.total} size={5} page={data.page} onPage={move}/>
    </>}
  </div>;
}

export function TaskDetail({project:p,task:t}:{project:Project;task:Task}){
  const {board,open,user,reviewer,editor,tid,study,manager,busy,save}=useCenter();
  const {reportError}=usePlatform();
  const [details,show]=useState(t.state==="SUBMITTED");
  const asset=board.assets.find(a=>a.id===t.batchId);
  const mine=t.assigneeId===user;
  const review=reviewer&&canReview(t,user);
  const live=active(p)&&!closed(t);
  const locked=t.state==="SUBMITTED";
  const allowed=t.complete&&!p.errors.length;
  const canWork=!t.risk&&t.state!=="CANCELLED"&&asset;
  const params={jobId:t.id,batchId:t.batchId,cohort:asset?.cohort};
  function simple(action:"start"|"claim"){
    void save("task",{projectId:p.id,taskId:t.id,action,token:p.token},
      action==="claim"?"已领取任务":"任务已开始").catch(reportError);
  }
  return <aside className="pc-card pc-inspector" aria-label="任务详情">
    <div className="pc-heading"><h2>{t.title}</h2><Status state={t.state} task/></div>
    <Link to={link("projects",tid,p.id)}>{p.title} →</Link>
    <div className="pc-two pc-summary">
      <span>执行人<strong>{t.assignee||"待领取"}</strong></span>
      <span>截止日期<strong>{t.due||"未设置"}</strong></span>
      <span>质控通过<Progress done={t.done} total={t.total} label="任务完成情况"/></span>
      <span>预计入组<strong>{count(p.target)} 项</strong></span>
    </div>
    {t.instructions&&<p>{t.instructions}</p>}
    {t.feedback&&<div className={t.state==="RETURNED"?"pc-warn":"pc-preview"}>复核意见　{t.feedback}</div>}
    {t.state==="OUTDATED"&&<p className="pc-warn">先前复核的范围或材料已改变，需重新处理并提交。</p>}
    {active(p)&&!closed(t)&&(t.risk||p.errors[0])&&<p className="pc-warn">{t.risk||p.errors[0]}</p>}
    {!active(p)&&<p className="pc-warn">项目已暂停或归档。恢复后可继续操作。</p>}
    {live&&<>
      <div className="pc-actions">
        {editor&&t.state==="OPEN"&&<button className="btn btn-primary" disabled={busy} onClick={()=>simple("claim")}>领取任务</button>}
        {editor&&mine&&["ASSIGNED","RETURNED","OUTDATED"].includes(t.state)&&
          <button className="btn btn-primary" disabled={busy} onClick={()=>simple("start")}>
            {t.state==="ASSIGNED"?"开始任务":"重新处理"}</button>}
        {editor&&mine&&t.state==="WORKING"&&
          <button className="btn btn-primary" disabled={busy||!allowed}
            onClick={()=>open({type:"submit",task:t,project:p})}>提交复核</button>}
        {review&&<>
          <button className="btn btn-primary" disabled={busy||!allowed} onClick={()=>open({type:"approve",task:t,project:p})}>复核通过</button>
          <button className="btn" disabled={busy} onClick={()=>open({type:"return",task:t,project:p})}>退回修改</button>
        </>}
        {manager(p)&&!locked&&<>
          <button className="btn" onClick={()=>open({type:"assign",task:t,project:p})}>调整分工</button>
        </>}
      </div>
      {locked&&!review&&<p className="pc-help">等待另一位审核员复核，提交人不能自审。</p>}
    </>}
    <div className="pc-section"><h3>{titles[t.kind]}工具与明细</h3>
      <div className="pc-actions">
        {canWork&&(study?
          <Link className="btn" to={link("oncology",tid,p.id,params)}>核对病程</Link>:editor&&
          Object.entries({privacy:"查看脱敏",quality:"核对质控",fusion:"核对融合"}).map(([path,title])=>
            <Link className="btn" key={path} to={link(path,tid,p.id,params)}>{title}</Link>))}
        {asset&&<Link className="btn" to={batchLink(asset,tid,p.id,t.id)}>查看原批次</Link>}
      </div>
      {t.state!=="CANCELLED"&&<>
        <button className="pc-text" aria-expanded={details} onClick={()=>show(!details)}>{details?"收起":"展开"}核对清单</button>
        {details&&<InspectionList p={p} t={t}/>}
      </>}
    </div>
    <div className="pc-section"><h3>处理记录</h3><History project={p} taskId={t.id}/></div>
  </aside>;
}
