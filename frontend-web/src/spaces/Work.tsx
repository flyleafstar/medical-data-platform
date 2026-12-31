import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { BatchDesk } from "../governance/Desk";
import { deskUrl } from "../governance/model";
import { governanceClient as api } from "../api/governanceClient";
import { ImportStudy } from "../components/oncology/ImportStudy";
import { usePlatform } from "../context/PlatformContext";
import { History } from "../projects/shared";
import { InspectionList } from "../projects/TaskDetail";
import { link, taskNames } from "../projects/model";
import { count, revision } from "../types/batches";
import { overview, path, panels, type Panel } from "./model";
import { toggle } from "./Scope";
import { useFlow } from "./Flow";
import { QualityAdvisor } from "./QualityAdvisor";
import { BatchPreview, useData } from "./Dashboard";
import { matchesStage, withStage } from "./StagePicker";
import { Associations } from "./Associations";
import { Collection } from "./Collection";
import { HospitalFeed } from "../components/HospitalFeed";
import { IntakeFiles } from "./IntakeFiles";
import { IntakeReview } from "./IntakeReview";
import { PixelReview } from "./PixelReview";
import { PatientLabs } from "./PatientLabs";

export function Intake({panel}:{panel?:Panel}){
  const {p,s,tid,board,post}=useFlow();
  const prior=board.assets.find(a=>a.id===p.governanceId);
  const [query,changeTab]=useSearchParams();
  function choose(key:string){
    const next=new URLSearchParams(query);
    if(key)next.set("panel",key);else next.delete("panel");
    changeTab(next);
  }
  const [ids,pick]=useState<string[]>(()=>prior?.stale?prior.sources:[]);
  const [preview,show]=useState<{id:string;name:string}>();
  const [reason,explain]=useState("");
  const incoming=board.assets.filter(a=>a.step==="ingest");
  const selected=incoming.filter(a=>ids.includes(a.id)&&!a.inactive);
  const change=!!p.governanceId;
  const owner=s.duty==="OWNER";
  return <>
    {s.scope?.fields.study?(!incoming.length&&<ImportStudy/>):
    <section className="sp-box sp-stack">
      <div className="sp-between"><h2>接入本项目的数据</h2>
        <Link to={link("ingestion",tid,p.id)}>院内增量、AI 字段映射与文件夹接入 →</Link></div>
      <nav className="rp-nav" aria-label="采集方式">
        {Object.entries({"":"文件接入",coverage:panels.coverage,feed:panels.feed}).map(([k,name])=>
          <button type="button" key={k} aria-pressed={(panel||"")===k}
            className={"btn btn-sm"+((panel||"")===k?" btn-primary":"")} onClick={()=>choose(k)}>{name}</button>)}
      </nav>
      <div hidden={!!panel}><IntakeFiles onImport={(id,name)=>show({id,name})}/></div>
      {panel==="coverage"&&<Collection key={tid}/>}
      {panel==="feed"&&<HospitalFeed key={tid}/>}
    </section>}
    {!panel&&preview&&<section className="sp-box"><BatchPreview key={preview.id} tid={tid} batchId={preview.id} name={preview.name}/></section>}
    {!panel&&!s.scope?.fields.study&&incoming.length>0&&<IntakeReview/>}
    <section className="sp-box">
      <div className="sp-between"><h2>接入批次 · {incoming.length}</h2>
        <Link to={link("batches",tid,p.id,{step:"ingest"})}>批次管理 →</Link></div>
      {prior?.stale&&owner&&<p className="sp-warn">来源内容发生变化，已勾选原治理范围内的可用批次。请核对后填写变更原因，再建立新任务。</p>}
      {!incoming.length&&<p className="sp-empty">本项目尚未接入数据。已发布的其他课题不会自动加入。</p>}
      {incoming.map(a=><div className="sp-list-row" key={a.id}>
        <div><label className="sp-check">{owner&&<input type="checkbox" disabled={a.inactive} checked={ids.includes(a.id)}
          onChange={()=>pick(toggle(ids,a.id))}/>}{a.name} {a.inactive&&" · 已停用"}</label>
          <p>{a.created} · {a.owner}</p></div>
        <div>{count(a.counts.records)} 条记录<p>{count(a.counts.cases)} 次关联事件</p></div>
        <div className="sp-row">
          <button type="button" className="btn-link" onClick={()=>show(a)}>预览数据</button>
          <Link to={deskUrl(tid,a.id)}>规则与追溯</Link>
          {!s.scope?.fields.study&&<Link to={deskUrl(tid,a.id,"balance")}>治理对账</Link>}
          <Link to={link("batches",tid,p.id,{step:"ingest",id:a.id})}>查看明细</Link>
        </div>
      </div>)}
      {owner&&incoming.length>0&&<div className="sp-stack sp-divider">
        {change&&<p>更换范围会关闭当前任务并保留历史。旧版本的内容与发布状态单独管理。</p>}
        {change&&selected.length>0&&<label>变更原因<input value={reason} onChange={e=>explain(e.target.value)} maxLength={300}/></label>}
        <div className="sp-between"><span>选中 {selected.length} 批，合为一个治理批次</span>
          <button className="btn btn-primary" disabled={!selected.length||change&&reason.trim().length<2}
            onClick={()=>post("bind",{sources:selected.map(revision),version:board.version,replace:change,comment:reason},
              "已生成治理批次和任务","govern")}>{change?"确认更换治理范围":"建立治理批次"}</button>
        </div>
      </div>}
    </section>
    {change&&<Link to={path(tid,"govern")}>查看当前治理任务 →</Link>}
  </>;
}

function Actions({fusion}:{fusion:boolean}){
  const {task:t,p,s,user,post,tid,board}=useFlow();
  const [comment,note]=useState("");
  const [who,pick]=useState(t?.assigneeId||"");
  if(!t)return null;
  const source=board.assets.find(a=>a.id===t.batchId);
  const invalid=source?.stale||source?.inactive;
  const mine=t.assigneeId===user;
  const active=t.state==="WORKING";
  const reviewing=t.state==="SUBMITTED";
  const ready=t.complete&&!p.errors.length;
  const send=(action:string,message:string,go?: "govern"|"fusion")=>post("task",{taskId:t.id,action,comment},message,go);
  const needsReview=reviewing&&s.duty==="REVIEW"&&fusion;
  return <section className="sp-box sp-stack">
    <div className="sp-between"><h2>{t.assignee||"待领取"} · {taskNames[t.state]}</h2>
      <span>同一治理批次，融合后统一复核</span></div>
    {t.feedback&&<p>上次复核　{t.feedback}</p>}
    {p.errors.map(msg=><p className="sp-warn" key={msg}>{msg}</p>)}
    {invalid&&<div className="sp-row">
      <span>{source.inactive?"批次已暂停，先在批次管理中核对来源。":"来源已变化，需由负责人重新确认批次，旧任务会留档。"}</span>
      {s.duty==="OWNER"&&<Link className="btn btn-primary" to={path(tid,"intake")}>核对原接入批次 →</Link>}
    </div>}
    {s.duty==="OWNER"&&!invalid&&!reviewing&&!p.ready&&<div className="sp-row">
      <label>治理负责人<select value={who} onChange={e=>pick(e.target.value)}>
        <option value="">待领取</option>
        {s.members.filter(m=>m.duty==="OWNER"||m.duty==="GOVERN").map(m=><option key={m.id} value={m.id}>{m.name}</option>)}
      </select></label>
      <button className="btn" disabled={who===t.assigneeId} onClick={()=>post("task",{taskId:t.id,action:"assign",assigneeId:who,
        comment:comment||"调整治理分工",due:p.due},"已更新分工","govern",who)}>转派任务</button>
    </div>}
    {((active&&mine&&fusion)||needsReview)&&<label>{needsReview?"复核意见":"融合说明"}
      <input value={comment} maxLength={500} onChange={e=>note(e.target.value)} placeholder="说明异常、处理依据或排除范围"/></label>}
    <div className="sp-row">
      {t.state==="OPEN"&&s.duty!=="REVIEW"&&<button className="btn" onClick={()=>send("claim","已领取任务","govern")}>领取任务</button>}
      {mine&&!invalid&&["ASSIGNED","RETURNED","OUTDATED"].includes(t.state)&&<button className="btn btn-primary"
        onClick={()=>send("start","已开始治理","govern")}>{t.state==="ASSIGNED"?"开始治理":"重新治理"}</button>}
      {active&&mine&&t.phase==="GOVERN"&&!fusion&&<button className="btn btn-primary" disabled={!!t.risk||!!p.errors.length}
        onClick={()=>send("govern","治理完成，继续核对同批次融合结果","fusion")}>完成治理，进入融合</button>}
      {fusion&&active&&t.phase==="GOVERN"&&<Link to={path(tid,"govern")}>请先完成治理 →</Link>}
      {active&&mine&&fusion&&t.phase==="FUSION"&&<button className="btn btn-primary" disabled={!ready}
        onClick={()=>send("submit","已提交治理与融合统一复核")}>提交统一复核</button>}
      {!fusion&&(t.phase==="FUSION"||reviewing||p.ready)&&<Link className="btn btn-primary" to={path(tid,"fusion")}>进入融合工作台</Link>}
      {needsReview&&<>
        <button className="btn" disabled={!comment.trim()} onClick={()=>send("return","已退回治理任务","govern")}>退回治理</button>
        <button className="btn btn-primary" disabled={!ready||!comment.trim()} onClick={()=>send("approve","统一复核通过")}>统一复核通过</button>
      </>}
      {p.ready&&s.duty==="OWNER"&&<Link className="btn" to={path(tid,"extract")}>按需科研取数 →</Link>}
    </div>
  </section>;
}

function FusionResult(){
  const {tid,p}=useFlow();
  const scope={stage:"fusion",stageBatch:p.governanceId} as const;
  const {data,pending}=useData(tid,{...scope,view:"visits",size:1});
  if(!data)return <section className="sp-box">{pending}</section>;
  const current=data.dataScope;
  if(!current?.available||current.stageVersion||!matchesStage(current,scope))
    return <p className="sp-box sp-warn" role="alert">当前融合范围已变化，请刷新并核对批次。</p>;
  const browse=withStage(overview(tid,"browse"),scope);
  const metrics=[["patients","患者人数"],["visits","就诊次数"],["labs","关联检验"],["series","影像序列"],["notes","文书"],["slides","病理与图像"]];
  return <section className="sp-box sp-stack" aria-label="本批融合成果">
    <div className="sp-between">
      <div><h2>融合成果 · 统一复核已通过</h2><p>仅统计已归入就诊的授权记录。点击数字查看明细，科研取数按需进行。</p></div>
      <div className="sp-row">
        <Link className="btn" to={withStage(overview(tid),scope)}>数据总览</Link>
        <Link className="btn btn-primary" to={browse}>查看融合成果 →</Link>
      </div>
    </div>
    <div className="sp-metrics">
      {metrics.filter(([key],i)=>i<2||data.counts[key]).map(([key,name])=>
        <Link key={key} to={browse+"&view="+key}><p>{name} ↗</p><strong>{count(data.counts[key]||0)}</strong></Link>)}
    </div>
  </section>;
}

export function Work({fusion,view}:{fusion:boolean;view?:Panel}){
  const {task,p,tid,s,board,run,busy}=useFlow();
  const {activeTenant}=usePlatform();
  const [details,show]=useState(false);
  const [query,search]=useSearchParams();
  const toolsPanel=useRef<HTMLElement>(null);
  const panel=useState("");
  const [historyOpen,setHistoryOpen]=useState(false);
  const [prepared,prepare]=useState("");
  useEffect(()=>{
    if(fusion||view||busy||prepared===tid)return;
    // 快速切页或领取任务时，避免已离开的页面继续占用整批质控计算。
    const timer=window.setTimeout(()=>prepare(tid),250);
    return ()=>window.clearTimeout(timer);
  },[tid,prepared,view,fusion,busy]);
  const batches=board.assets.filter(a=>a.step!=="dataset");
  const requested=query.getAll("batchId");
  if(requested.length&&(requested.length!==1||!batches.some(a=>a.id===requested[0])||fusion&&requested[0]!==p.governanceId))
    return <div className="scope-bar" role="alert">批次与当前项目或任务不符，请重新选择。
      <Link to={path(tid,"govern")}>返回当前治理任务 →</Link></div>;
  if(view==="coverage")return <section className="sp-box sp-stack"><Collection/></section>;
  if(view==="review")return <IntakeReview dedicated/>;
  const independent=fusion&&!activeTenant.oncologyStudy&&!s.scope?.fields.study;
  const tabs=independent&&<nav className="rp-nav" aria-label="融合工作">
    <Link to={path(tid,"fusion")} aria-current={!view?"page":undefined}>融合核对</Link>
    <Link to={path(tid,"fusion",{panel:"independent"})} aria-current={view==="independent"?"page":undefined}>独立资料归属</Link>
  </nav>;
  if(view==="independent")return <>{tabs}
    <p>这里核对尚未归入就诊的资料。确认归属前，资料单独保留，不计入该次就诊的融合成果。</p>
    <Associations dedicated/><PatientLabs governanceId={p.governanceId||undefined}/></>;
  const ready=prepared===tid||query.has("rule")||query.has("batchId");
  const batchId=requested[0]||p.governanceId||batches[0]?.id;
  const desk=!fusion&&batchId&&(!ready?<p role="status">正在准备本批质控…</p>:<BatchDesk key={batchId} id={batchId}
    onDraft={s.duty!=="REVIEW"&&batchId===p.governanceId?()=>panel[1]("draft"):undefined}
    onWork={task&&batchId===p.governanceId?()=>toolsPanel.current?.scrollIntoView({block:"start"}):undefined} selector={
    <select className="gd-batch" aria-label="选择治理范围" value={batchId}
      onChange={e=>search({tenantId:tid,step:"govern",batchId:e.target.value})}>
      {(["govern","ingest"] as const).map(k=><optgroup label={k==="govern"?"治理批次":"接入批次"} key={k}>
        {batches.filter(b=>b.step===k).map(b=><option key={b.id} value={b.id}>
          {b.id===p.governanceId?"当前任务 · ":b.step==="ingest"?"接入 · ":"治理 · "}{b.name}{b.inactive&&" · 已暂停"}</option>)}
      </optgroup>)}
    </select>}/>);
  const advisor=ready&&!fusion&&!activeTenant.oncologyStudy&&!s.scope?.fields.study&&board.assets.some(a=>a.step==="ingest")&&<>
    <IntakeReview/><PixelReview/><QualityAdvisor key={tid} panel={panel}/>
  </>;
  if(!task)return <>{tabs}{desk}{advisor}<div className="sp-box">还没有治理批次。{s.duty==="OWNER"?<Link to={path(tid,"intake")}>请选择接入批次 →</Link>:"请等待负责人分配任务。"}</div></>;
  if(!fusion&&batchId!==p.governanceId)return <>{desk}{query.has("rule")&&<QualityAdvisor key={tid} panel={panel}/>}<Link to={path(tid,"govern")}>返回当前治理任务 →</Link></>;
  const gov=board.assets.find(a=>a.id===p.governanceId);
  const params={batchId:p.governanceId,jobId:task.id};
  const i=p.inventory;
  const study=activeTenant.oncologyStudy;
  const metrics=fusion?[[study?"病程事件":"关联检验",study?i.events:i.labs],["影像序列",i.series],["文书",i.documents],["病理",i.slides],["入库待关联",i.unlinked]]:
    [["来源批次",i.sources],["质控通过",i.passed],["已有异常的事件",i.flagged],["阻断",i.blocked]];
  const tools=study?[["oncology","查看专题病程"]]:fusion?[["fusion","关联明细与时间窗"],["identity","主索引纠错"]]:
    [["privacy","核对脱敏"],["governance","标准映射"],["quality","处理质控问题"]];
  return <>
    {tabs}
    {independent&&p.ready&&<FusionResult/>}
    {desk}
    <section className="sp-box sp-stack" ref={toolsPanel}>
      <div className="sp-between"><h2>{independent?"治理批次核对 · 含独立资料":fusion?"融合核对":"本批处理"}</h2>
        {fusion&&!study&&p.governanceId&&<Link to={deskUrl(tid,p.governanceId,"balance")}>本批治理对账 →</Link>}
        {!fusion&&<span>{task.assignee||"待领取"} · {taskNames[task.state]}</span>}</div>
      {fusion&&<div className="sp-metrics">{metrics.map(([k,v])=><div key={k}><p>{k}</p><strong>{count(Number(v||0))}</strong></div>)}</div>}
      {fusion&&!study&&<p>共 {count(p.total)} 次事件，其中 {count(i.linked)} 次关联到其他资料。同一事件可对应多条记录。</p>}
      <div className="sp-row">
        {tools.filter(([k])=>s.duty!=="REVIEW"||k==="governance"||k==="quality").map(([k,label])=><Link key={k} className="btn" to={link(k,tid,p.id,params)}>{label}</Link>)}
        {!study&&!!i.documents&&<Link className="btn" to={withStage(overview(tid,"browse")+"&view=notes",independent&&p.ready?{stage:"govern",stageBatch:p.governanceId}:undefined)}>文书证据核验</Link>}
        {!study&&!fusion&&<Link className="btn" to={link("governance",tid,p.id,{...params,scope:"knowledge"})}>项目映射库</Link>}
        <button className="btn" aria-expanded={details} onClick={()=>show(!details)}>{details?"收起清单":"核对事件清单"}</button>
      </div>
      {gov?.stale&&!gov.inactive&&s.duty!=="REVIEW"&&<div className="sp-row">
        <span>来源或质控结果已变化，请核对上方清单后重新核验。</span>
        <button className="btn" onClick={()=>run(()=>api.batches("change",{...revision(gov),action:"check"}),
          "已核验当前治理批次","govern")}>重新核验批次</button>
      </div>}
      {details&&<InspectionList p={p} t={task}/>}
    </section>
    <Actions fusion={fusion}/>
    {advisor}
    <details className="sp-box" onToggle={e=>setHistoryOpen(e.currentTarget.open)}>
      <summary>来源批次和处理记录</summary>
      {board.assets.filter(a=>gov?.sources.includes(a.id)).map(a=><p key={a.id}>{a.name} · {a.created}</p>)}
      {historyOpen&&<History project={p} taskId={task.id}/>}
    </details>
  </>;
}
