import { useState } from "react";
import { Link } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { NewWorkspaceButton } from "../components/NewWorkspaceButton";
import { count } from "../types/batches";
import { actionable, active, canAct, canReview, handoff, live, link, overdue, releaseNames,
  titles, type Asset, type Project, type Task } from "./model";
import { DeliveryLink, Empty, History, Metric, Pager, Progress, Status, useCenter } from "./shared";

function Libraries(){
  const {tenants}=usePlatform();
  const {tid,board,editor}=useCenter();
  const [all,showAll]=useState(false);
  const rows=[...tenants].sort((a,b)=>Number(b.tenantId===tid)-Number(a.tenantId===tid)||
    Number(!!a.isSample)-Number(!!b.isSample)||(b.projectCount||0)-(a.projectCount||0)||(b.caseCount||0)-(a.caseCount||0));
  const visible=rows.filter(w=>all||w.tenantId===tid||w.caseCount||w.projectCount||w.datasetCount||w.sourceUnavailable);
  return <section className="pc-card">
    <div className="pc-heading"><div><h2>科研库与历史资产</h2>
      <p>同一个库可以开展多个项目。切换科研库后再选取资料，各库独立管理。</p></div>
      {editor&&<NewWorkspaceButton/>}
    </div>
    <div className="pc-libraries">{visible.map(w=>{
      const current=w.tenantId===tid;
      const projects=current?board.projects.filter(active).length:w.projectCount;
      const release=current?board.release:w.releaseStatus||"";
      const tasks=(w.myTaskCount||0)+(w.reviewCount||0);
      return <div key={w.tenantId} className="pc-library" data-current={current}>
        <div>
          <strong>{w.hospitalName}</strong>
          <small>{current?"当前科研库 · ":""}{w.isSample?"示例库 · ":""}{w.sourceUnavailable?"关联来源已失效":
            [w.oncologyStudy==="msk"?"MSK-CHORD":w.oncologyStudy==="ispy"?"I-SPY 1":w.tenantCode,
              "第 "+(current?board.version:w.releaseVersion)+" 版",releaseNames[release]].join(" · ")}</small>
        </div>
        {!w.sourceUnavailable&&<>
          <span><b>{count(current?board.inventory.members:w.caseCount)}</b> {w.oncologyStudy?"位患者":"个事件"}
            <small>{count(w.datasetCount)} 个科研集 · {count(w.downloadCount)} 次下载</small></span>
          <span>{count(projects)} 个进行中项目{!current&&tasks>0&&<small>{count(tasks)} 项待办</small>}</span>
          <div className="pc-actions">
            {current?<Link className="btn btn-sm" to={link("assets",tid)}>查看资产</Link>:
              <a className="btn btn-sm" href={"/research"+link("projects",w.tenantId)}>进入科研库</a>}
          </div>
        </>}
      </div>;
    })}</div>
    {(visible.length!==rows.length||all)&&<button className="pc-text" onClick={()=>showAll(!all)}>{all?"收起空库":"显示其余 "+(rows.length-visible.length)+" 个空库"}</button>}
  </section>;
}

function ExistingVersions({items}:{items:Asset[]}){
  const {tid,editor,open,unit}=useCenter();
  const {activeTenant}=usePlatform();
  if(!items.length)return null;
  const all=link("assets",tid,"",{step:"dataset",filter:"all"});
  return <section className="pc-card">
    <div className="pc-heading"><div><h2>从已有科研集继续</h2>
      <p>{activeTenant.oncologyStudy==="msk"?"全库含多个癌种。请按研究队列选择肺癌成员。":
        "立项时沿用所选版本的成员，保留原版、分组和历次交付记录。"}</p></div>
      <Link to={all}>全部版本 →</Link>
    </div>
    {items.slice(0,3).map(a=><div key={a.id} className="pc-kind">
      <div><strong>{a.name} · {a.version}</strong>
        <small>{a.cohortName&&a.cohortName+" · "}{count(a.counts.cases)} {unit} · {a.sources.length} 个来源批次 ·
          {" "}{a.deliveries.reduce((n,d)=>n+d.downloads,0)} 次下载{a.inactive?" · 已归档":""}</small></div>
      <div className="pc-actions">
        <Link className="btn btn-sm" to={link("assets",tid,"",{step:"dataset",id:a.id})}>查看版本</Link>
        {editor&&!a.inactive&&!!a.sources.length&&<button className="btn btn-sm" onClick={()=>open({type:"create",source:a})}>
          用此版本立项</button>}
      </div>
    </div>)}
  </section>;
}

export function Portfolio(){
  const {board,tid,user,reviewer,editor,open,unit}=useCenter();
  const {projects,inventory:inv}=board;
  const [which,tab]=useState("active");
  const [term,search]=useState("");
  const [page,move]=useState(1);
  const running=projects.filter(active);
  const jobs=running.flatMap(live);
  const result=projects.filter(p=>(which==="all"||which==="active"&&active(p)||which==="mine"&&p.ownerId===user||
      which==="attention"&&active(p)&&(p.errors.length||p.tasks.some(t=>["OUTDATED","RETURNED"].includes(t.state)))
      ||which===p.state)
    &&[p.title,p.owner,p.goal].join(" ").toLowerCase().includes(term.trim().toLowerCase()));
  const ds=board.assets.filter(a=>a.step==="dataset");
  const downloads=ds.reduce((n,d)=>n+d.deliveries.reduce((sum,r)=>sum+r.downloads,0),0);
  const mine=jobs.filter(t=>canAct(t,user)).length;
  const reviews=jobs.filter(t=>canReview(t,user)).length;
  const go=(filter:string)=>link("tasks",tid,"",{filter});
  return <div className="pc-stack">
    {projects.length?<div className="pc-metrics">
      <Metric title="进行中项目" value={count(running.length)} note={"共 "+projects.length+" 个项目"}/>
      <Metric title="我的待办" value={count(mine)} note={"待领取 "+jobs.filter(t=>t.state==="OPEN").length+" 项"} to={go("mine")}/>
      <Metric title={reviewer?"待我复核":"已提交待审"} value={count(reviewer?reviews:jobs.filter(t=>t.state==="SUBMITTED").length)}
        note={"退回或需重核 "+jobs.filter(t=>["RETURNED","OUTDATED"].includes(t.state)).length+" 项"} to={go("review")}/>
      <Metric title="科研数据集" value={count(ds.length)} note={count(inv.members)+" "+unit+" · 全库去重"} to={link("assets",tid,"",{step:"dataset"})}/>
    </div>:<div className="pc-metrics" aria-label="当前科研库资产">
      <Metric title="接入批次" value={count(inv.sources)} note={"待关联资料 "+count(inv.unlinked)+" 项"}
        to={link("assets",tid,"",{step:"ingest",filter:"all"})}/>
      <Metric title="质控通过" value={count(inv.passed)} note={"全库 "+count(inv.members)+" "+unit}
        to={link("assets",tid,"",{step:"govern"})}/>
      <Metric title={inv.events===undefined?"跨源关联":"病程已关联"} value={count(inv.linked)}
        note={inv.events===undefined?"独立原件 "+count(inv.standalone)+" 项":"全库病程事件 "+count(inv.events)+" 条"}
        to={link("workbench",tid)}/>
      <Metric title="科研数据集" value={count(ds.length)} note={"累计下载 "+count(downloads)+" 次"}
        to={link("assets",tid,"",{step:"dataset",filter:"all"})}/>
    </div>}
    {projects.length>0?<section className="pc-card pc-list">
      <div className="pc-toolbar">
        <div className="pc-tabs">
          {Object.entries({active:"进行中",mine:"我负责",attention:"需处理",PAUSED:"已暂停",ARCHIVED:"已归档",all:"全部"}).map(([k,label])=>
            <button key={k} aria-pressed={which===k} onClick={()=>{tab(k);move(1);}}>{label}</button>)}
        </div>
        <input type="search" value={term} placeholder="查找项目、目标或负责人" aria-label="查找项目"
          onChange={e=>{search(e.target.value);move(1);}}/>
      </div>
      <div className="pc-project-row pc-col"><span>项目 / 负责人</span><span>当前阶段</span><span>任务通过</span><span>交付范围</span><span>截止日期</span></div>
      {result.slice((page-1)*8,page*8).map(p=>{
        const tasks=live(p);
        return <Link className="pc-project-row pc-row" key={p.id} to={link("projects",tid,p.id)}>
          <span><strong>{p.title}</strong><small>{p.owner} · {p.updated.slice(0,10)} 更新</small></span>
          <span><Status state={p.stage}/>{!!p.errors.length&&<small>{p.errors[0]}</small>}</span>
          <Progress total={tasks.length} done={tasks.filter(t=>t.state==="APPROVED").length} label="已通过任务"/>
          <span>{count(p.target)} {unit}<small>{p.versions.length} 个冻结版本</small></span>
          <span className={active(p)&&p.stage!=="DELIVERED"&&overdue(p.due,board.today)?"pc-late":""}>{p.due||"未设置"}</span>
        </Link>;
      })}
      {result.length===0&&<Empty title="当前筛选下没有项目">
        <button className="pc-text" onClick={()=>{tab("all");search("");move(1);}}>查看全部项目</button></Empty>}
      <Pager total={result.length} page={page} onPage={move}/>
    </section>:<section className="pc-card pc-start">
      <div><h2>{inv.sources?"用已有资料启动第一个项目":"当前库暂未建立项目"}</h2>
        <p>{editor?"选取数据范围，分派治理核验任务。复核通过后即可冻结版本。":"项目建立后，您可以在任务中心复核提交的任务。"}</p>
        <div className="pc-actions">
          {editor&&<button className="btn btn-primary" onClick={()=>open({type:"create"})}>开始立项</button>}
          <Link className="btn" to={link("assets",tid)}>浏览已有资产</Link>
          {editor&&!inv.sources&&<Link className="btn" to={link("ingestion",tid)}>接入资料</Link>}
        </div>
      </div>
      <div className="pc-start-data">
        <strong>项目按科研库管理</strong>
        <span>这里有 <b>{count(board.assets.filter(r=>!r.inactive&&r.step==="govern").length)}</b> 个在用治理批次。</span>
        <small>可以复用批次。已有版本和审批记录会保留。</small>
      </div>
    </section>}
    {!projects.length&&<ExistingVersions items={ds}/>}
    <Libraries/>
  </div>;
}

const hints:Record<string,string>={
  INTAKE:"选择已有治理批次，或接入新数据后关联到项目。",
  GOVERN:"核对来源、脱敏、质控与融合，提交后由另一位审核员复核。",
  REVIEW:"治理核验已提交，等待另一位审核员复核。",
  FREEZE:"任务已通过复核。请核对交付成员并冻结科研数据集。",
  PUBLISH:"已冻结。请由未参加本轮编辑的审核员发布整个科研库。",
  REQUEST:"当前科研库已发布。申请人可选择格式、有效期和下载次数。",
  APPROVAL:"导出申请需两名不同的审核人依次批准，申请人不能自审。",
  DOWNLOAD:"双审已通过，仅限申请人在有效期和额度内下载。",
  DELIVERED:"本版已有成功下载记录，可在数据资产中心追溯版本与交付。",
  PAUSED:"项目已暂停。任务和历史版本均已保留。",
  ARCHIVED:"项目已归档。恢复后可继续处理任务。",
  ARCHIVED_VERSION:"最新交付版本已归档。如需新申请，请先在数据资产中心恢复版本。",
};
function Next({p}:{p:Project}){
  const {tid,manager,user,reviewer,editor,open}=useCenter();
  const task=actionable(p,user,reviewer);
  const first=p.stage==="INTAKE"?0:["GOVERN","BLOCKED"].includes(p.stage)&&!p.checked?1:
    !p.ready?2:p.stage==="FREEZE"?3:p.stage==="PUBLISH"?4:5;
  const steps=["接入数据","治理核验","独立复核","冻结版本","发布审核","受控交付"];
  return <section className="pc-card pc-phase">
    <div className="pc-heading"><h2><Status state={p.stage}/> {p.errors.length?"需处理 "+p.errors.length+" 项":"按质控结果入组"}</h2>
      <div className="pc-actions">
        {manager(p)&&p.state!=="ARCHIVED"&&<button className="btn btn-sm" onClick={()=>open({type:"edit",project:p})}>编辑项目</button>}
        {manager(p)&&active(p)&&!!p.governanceId&&!p.versions.length&&
          <button className="btn btn-sm" onClick={()=>open({type:"bind",project:p})}>调整范围</button>}
        {manager(p)&&p.state!=="ARCHIVED"&&<button className="btn btn-sm" onClick={()=>open({type:active(p)?"pause":"resume",project:p})}>
          {active(p)?"暂停":"继续项目"}</button>}
        {manager(p)&&<button className="btn btn-sm" onClick={()=>open({type:p.state==="ARCHIVED"?"restore":"archive",project:p})}>
          {p.state==="ARCHIVED"?"恢复项目":"归档项目"}</button>}
      </div>
    </div>
    <p>{p.goal}</p>
    {active(p)&&<ol className="pc-steps">{steps.map((name,i)=>
      <li key={name} data-reached={i<first||p.stage==="DELIVERED"} aria-current={first===i?"step":undefined}>
        <span>{i<first||p.stage==="DELIVERED"?"✓":i+1}</span>{name}
      </li>)}</ol>}
    <div className={"pc-callout"+(p.errors.length?" blocked":"")}>
      <div><strong>{active(p)?"下一步":"项目状态"}</strong>
        <p>{p.stage==="BLOCKED"?p.errors.join("。"):hints[p.stage]}</p></div>
      <div className="pc-actions">
        {p.stage==="INTAKE"&&manager(p)&&<button className="btn btn-primary" onClick={()=>open({type:"bind",project:p})}>关联数据</button>}
        {p.stage==="INTAKE"&&editor&&<Link className="btn" to={link("ingestion",tid,p.id)}>接入资料</Link>}
        {p.stage==="BLOCKED"&&<Link className="btn" to={link("workbench",tid,p.id)}>处理上游数据</Link>}
        {active(p)&&task&&<Link className="btn btn-primary" to={link("tasks",tid,p.id,{jobId:task.id})}>
          {canReview(task,user)&&reviewer?"去复核":"查看当前任务"}</Link>}
        {p.stage==="FREEZE"&&manager(p)&&<button className="btn btn-primary" onClick={()=>open({type:"freeze",project:p})}>冻结交付版本</button>}
        {p.stage==="ARCHIVED_VERSION"&&<Link className="btn" to={link("assets",tid,p.id,{step:"dataset",id:p.versions[0]})}>查看版本</Link>}
        {(handoff(p)&&p.stage!=="FREEZE"||p.stage==="DELIVERED")&&<DeliveryLink project={p} primary/>}
      </div>
    </div>
  </section>;
}
function JobLine({task:t}:{task:Task}){
  const {tid}=useCenter();
  return <Link className="pc-task-line" to={link("tasks",tid,t.projectId,{jobId:t.id})}>
    <span><strong>{t.title}</strong><small>{titles[t.kind]} · {t.assignee||"待领取"}{t.due&&" · "+t.due+" 截止"}</small></span>
    <Progress total={t.total} done={t.done} label="质控通过"/>
    <Status state={t.state} task/>
  </Link>;
}
export function ProjectView({project:p}:{project:Project}){
  const {tid,board,unit,manager,open,study}=useCenter();
  const tasks=live(p);
  const approved=tasks.filter(t=>t.state==="APPROVED").length;
  const gov=board.assets.find(a=>a.id===p.governanceId);
  const ref=board.assets.find(a=>a.id===p.referenceId);
  const versions=p.versions.map(id=>board.assets.find(a=>a.id===id)!);
  const label=study?"患者":"事件";
  return <div className="pc-stack">
    <Next p={p}/>
    <div className="pc-metrics">
      <Metric title={"范围内"+label} value={count(p.total)} note={gov?gov.sources.length+" 个来源批次":"未关联"}
        to={link("assets",tid,p.id,{step:"ingest"})}/>
      <Metric title="质控通过" value={count(p.passed)} note={"阻断 "+count(p.total-p.passed)+" "+unit}
        to={link("assets",tid,p.id,{step:"govern",id:p.governanceId})}/>
      <Metric title="任务复核通过" value={count(approved)+" / "+count(tasks.length)} note={"待审核 "+count(tasks.filter(t=>t.state==="SUBMITTED").length)+" 项"}
        to={link("tasks",tid,p.id)}/>
      <Metric title={"可交付"+label} value={count(p.eligible)+" / "+count(p.target)} note={"已冻结 "+p.versions.length+" 个版本"}
        to={link("assets",tid,p.id,{step:"dataset"})}/>
    </div>
    <div className="pc-split">
      <div className="pc-stack">
        <section className="pc-card">
          <div className="pc-heading"><h2>数据范围与融合</h2>
            <Link to={link("workbench",tid,p.id)}>治理与融合工作台 →</Link>
          </div>
          {gov&&<p>治理批次　<Link to={link("assets",tid,p.id,{id:gov.id,step:"govern"})}>{gov.name}</Link></p>}
          {ref&&<p>参考版本　<Link to={link("assets",tid,p.id,{id:ref.id,step:"dataset"})}>{ref.name} · {ref.version}</Link></p>}
          {!gov&&<p className="pc-help">关联批次后会为负责人建立核验任务。</p>}
          {gov&&<div className="pc-preview">
            <strong>质控通过 {count(p.passed)} / {count(p.total)} {unit}</strong>
            <p>{study?"病程已关联":"跨源关联"} {count(p.inventory.linked)} {unit} ·
              待关联 {count(p.inventory.unlinked)} 项 · 有提示 {count(p.inventory.flagged)} {unit}</p>
            <Link to={link("workbench",tid,p.id)}>核对来源与融合结果 →</Link>
          </div>}
        </section>
        <section className="pc-card"><div className="pc-heading"><h2>当前任务</h2>
          <Link to={link("tasks",tid,p.id)}>全部任务与历史 →</Link></div>
          {tasks.slice(0,6).map(t=><JobLine task={t} key={t.id}/>)}
          {!tasks.length&&<p className="pc-help">尚未派发任务</p>}
        </section>
        <section className="pc-card"><div className="pc-heading"><h2>交付版本</h2>
          <Link to={link("assets",tid,p.id,{step:"dataset"})}>查看与对比 →</Link></div>
          {!versions.length&&<p className="pc-help">全部任务通过复核后，由负责人冻结交付版本。</p>}
          {versions.map(v=><Link className="pc-kind pc-row" key={v.id} to={link("assets",tid,p.id,{step:"dataset",id:v.id})}>
            <span><strong>{v.name} · {v.version}</strong>
              <small>{count(v.counts.cases)} {unit} · 冻结于科研库第 {v.frozenAt} 版</small></span>
            <span>{v.inactive?"已归档":!v.reviewValid?"依据已变更":v.deliveries.reduce((n,d)=>n+d.downloads,0)+" 次下载"}</span>
          </Link>)}
          {!!versions.length&&manager(p)&&active(p)&&p.ready&&p.stage!=="FREEZE"&&
            <button className="pc-text" onClick={()=>open({type:"freeze",project:p})}>冻结另一版本</button>}
        </section>
      </div>
      <section className="pc-card"><div className="pc-heading"><h2>项目动态</h2><small>修订 {p.revision}</small></div>
        <History key={p.id} project={p}/>
      </section>
    </div>
  </div>;
}
