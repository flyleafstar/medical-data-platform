import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { count } from "../types/batches";
import { active, canAct, canReview, closed, handoff, link, overdue, phase, titles, type Task } from "./model";
import { DeliveryLink, Empty, Pager, Progress, Status, useCenter, useQuery } from "./shared";
import { TaskDetail } from "./TaskDetail";

export function Tasks(){
  const {board,tid,project,user,reviewer}=useCenter();
  const {tenants}=usePlatform();
  const {params,update}=useQuery();
  const [term,search]=useState("");
  const [page,move]=useState(1);
  const inspector=useRef<HTMLDivElement>(null);
  const projects=project?[project]:board.projects;
  const byId=new Map(projects.map(p=>[p.id,p]));
  const jobs=projects.flatMap(p=>p.tasks);
  const ready=projects.filter(handoff);
  const other=tenants.filter(w=>w.tenantId!==tid&&!w.sourceUnavailable&&((w.myTaskCount||0)+(w.reviewCount||0)>0));
  const tabs:Record<string,[string,(t:Task)=>boolean]>={
    active:["全部待办",()=>true],
    mine:["我执行",t=>canAct(t,user)],
    open:["待领取",t=>t.state==="OPEN"],
    review:[reviewer?"待我复核":"待复核",t=>reviewer?canReview(t,user):t.state==="SUBMITTED"],
    changes:["退回 / 重核",t=>["RETURNED","OUTDATED"].includes(t.state)],
    late:["已逾期",t=>overdue(t.due,board.today)],
    history:["历史",()=>true],
  };
  const done=(t:Task)=>closed(t)||!active(byId.get(t.projectId)!);
  const requested=params.get("jobId");
  const chosen=jobs.find(t=>t.id===requested);
  const key=params.get("filter")||"";
  const filter=Object.hasOwnProperty.call(tabs,key)?key:chosen?done(chosen)?"history":"active":
    jobs.some(t=>!done(t))?"active":jobs.length?"history":"active";
  const assignee=params.get("person");
  const base=jobs.filter(t=>(!assignee||t.assigneeId===assignee)&&
    [t.title,t.assignee,byId.get(t.projectId)?.title].join(" ").toLowerCase().includes(term.trim().toLowerCase()));
  const matches=(name:string,t:Task)=>done(t)===(name==="history")&&tabs[name][1](t);
  const results=base.filter(t=>matches(filter,t)).sort((a,b)=>filter==="history"?b.updated.localeCompare(a.updated):
    (a.due||"9999").localeCompare(b.due||"9999")||b.updated.localeCompare(a.updated));
  const selected=results.find(t=>t.id===requested);
  const current=selected?Math.floor(results.indexOf(selected)/8)+1:Math.min(page,Math.max(1,Math.ceil(results.length/8)));
  const rows=results.slice((current-1)*8,current*8);
  const job=requested?selected:rows[0];
  const people=new Map(jobs.filter(t=>t.assigneeId).map(t=>[t.assigneeId,t.assignee]));
  function pick(t:Task){
    update({jobId:t.id});
    if(matchMedia("(max-width: 1120px)").matches)requestAnimationFrame(()=>inspector.current?.scrollIntoView({block:"start"}));
  }
  function reset(change:Record<string,string>){
    move(1);update({jobId:"",...change},true);
  }
  return <div className="pc-stack">
    {!project&&other.length>0&&<div className="pc-actions pc-other">其他科研库的待办
      {other.map(w=><a key={w.tenantId} href={"/research"+link("tasks",w.tenantId)}>{w.hospitalName}（{(w.myTaskCount||0)+(w.reviewCount||0)}）</a>)}
    </div>}
    {ready.length>0&&<section className="pc-card pc-handoff"><h2>待交付 · {ready.length}</h2>
      {ready.map(p=><div className="pc-kind" key={p.id}>
        <Link to={link("projects",tid,p.id)}>{p.title}</Link>
        <div className="pc-actions"><Status state={p.stage}/>
          {p.stage==="FREEZE"?<Link className="btn" to={link("projects",tid,p.id)}>核对交付</Link>:<DeliveryLink project={p}/>}
        </div></div>)}
    </section>}
    <div className="pc-split">
      <section className="pc-card pc-list">
        <div className="pc-filters">
          <div className="pc-tabs">{Object.entries(tabs).map(([k,[name]])=>
            <button key={k} aria-pressed={filter===k} onClick={()=>reset({filter:k})}>
              {name} <b>{count(base.filter(t=>matches(k,t)).length)}</b></button>)}</div>
          <div className="pc-toolbar">
            <input type="search" placeholder="查找任务或项目" aria-label="查找任务" value={term}
              onChange={e=>{search(e.target.value);reset({});}}/>
            <select aria-label="筛选执行人" value={assignee||""} onChange={e=>reset({person:e.target.value})}>
              <option value="">全部执行人</option>
              {[...people].map(([id,label])=><option key={id} value={id}>{label}</option>)}
            </select>
          </div>
        </div>
        {requested&&!chosen&&<p role="alert" className="pc-warn">当前范围未找到指定任务。</p>}
        {chosen&&!selected&&<p className="pc-notice">任务状态或筛选范围已变更。
          <button className="pc-text" onClick={()=>{search("");update({jobId:chosen.id,kind:"",filter:"",person:""});}}>
            转到{phase[byId.get(chosen.projectId)!.state]||"原"}任务</button></p>}
        {rows.length>0?<div className="pc-task-cols pc-col"><span>任务 / 所属项目</span><span>执行人 / 截止</span><span>进度</span><span>状态</span></div>:
          <Empty title={jobs.length?"当前筛选下没有任务":"暂无项目任务"}>
            {jobs.length?<button className="pc-text" onClick={()=>{search("");reset({kind:"",person:"",filter:""});}}>清除筛选</button>:
              <><p>关联数据范围后，负责人会收到治理任务。完成治理核验并通过独立复核后即可冻结版本。</p>
                <Link to={link("projects",tid,project?.id)}>前往项目管理 →</Link></>}
          </Empty>}
        {rows.map(t=><button key={t.id} className="pc-task-cols pc-row" aria-pressed={t.id===job?.id} onClick={()=>pick(t)}>
          <span><strong><i data-kind={t.kind}>{titles[t.kind]}</i>{t.title}</strong>
            <small>{byId.get(t.projectId)?.title} {!active(byId.get(t.projectId)!)&&" · "+phase[byId.get(t.projectId)!.state]}</small></span>
          <span>{t.assignee||"待领取"}<small className={!done(t)&&overdue(t.due,board.today)?"pc-late":""}>{t.due||"未设期限"}</small></span>
          <Progress done={t.done} total={t.total} label="质控通过"/>
          <Status state={t.state} task/>
        </button>)}
        <Pager total={results.length} page={current} onPage={n=>{move(n);update({jobId:""},true);}}/>
      </section>
      <div ref={inspector} className="pc-detail">
        {job?<TaskDetail key={job.id} task={job} project={byId.get(job.projectId)!}/>:
          <div className="pc-card"><h2>任务详情</h2><p>选择一项任务查看材料、复核意见和操作历史。</p></div>}
      </div>
    </div>
  </div>;
}
