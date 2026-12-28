import { useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { useNavigationBatch, usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { path } from "../spaces/model";
import { isSourceStep } from "../spaces/navigation";
import { batchActions, catalogLink, count } from "../types/batches";
import { domains, status, useEvidence, type Open, type Rule, type Selection, type Summary } from "./model";
import { Mapping, Records } from "./Details";
import "../styles/governance.css";

const tabs={rules:"质控规则",mapping:"映射规则",compare:"治理前后对比",trace:"数据追溯",history:"执行历史"};
type Tab=keyof typeof tabs;

type DeskProps={id:string;selector?:ReactNode;onWork?:()=>void;onDraft?:()=>void};
export function BatchDesk({id,selector,onWork,onDraft}:DeskProps){
  const {activeTenant,canEdit}=usePlatform();
  const tid=activeTenant.tenantId;
  const [params]=useSearchParams();
  const entry=params.get("tab") as Tab;
  const [tab,show]=useState<Tab>(Object.keys(tabs).includes(entry)?entry:"rules");
  const [filter,set]=useState<Selection>(entry==="trace"&&params.get("check")?
    {rule:params.get("check")!,group:params.get("group")||"hits"}:{});
  const [origin,remember]=useState<Tab>();
  const [runId,select]=useState<number>();
  const [version,bump]=useState(0);
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const {value,error:failure}=useEvidence<Summary>({id,runId},version);
  const s=value?.batch===id&&isSourceStep(value.step)?value:undefined;
  useNavigationBatch(s?.batch,s?.step);
  function change(t:Tab, next:Selection={}){show(t);set(next);remember(undefined);warn("");}
  const open:Open=next=>{
    if(tab!=="trace")remember(tab);
    set(next);show("trace");warn("");
  };
  function inspect(num?:number){select(num);change("rules");}
  async function execute(){
    if(!s||busy)return;
    wait(true);warn("");
    try{
      const result=await api.batches<{runId:number}>("execute",{id,proof:s.proof});
      inspect(result.runId);
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  const refresh=()=>{bump(v=>v+1);select(undefined);warn("");};
  if(!s)return <section className="sp-box gd"><div className="gd-line">{selector}
    <button className="btn btn-sm" onClick={refresh}>重新读取</button></div>
    {failure||value?<p role="alert">{failure||"批次范围与请求不符，请重新读取。"}</p>:<p role="status">正在核对批次来源、规则与命中记录…</p>}</section>;
  const t=s.totals;
  const official=s.rules.filter(r=>r.kind==="正式"||r.kind==="专题");
  const historical=s.history.find(r=>r.id===s.runId);
  const unit=s.study?"位患者":"次就诊";
  const rowUnit=s.study?"人":"条";
  return <section className="gd" aria-label="批次治理工作台">
    <div className="gd-head">
      <div className="gd-line">
        {selector||<h2>{s.name}</h2>}
        <div className="gd-line">
          {onWork&&!historical&&<button className="btn btn-sm" onClick={onWork}>本批处理 ↓</button>}
          <span className={"gd-badge "+(historical?"past":"ok")}>{historical?"历史执行 #"+s.runId:"按当前规则重算"}</span>
          {historical?<button className="btn btn-sm" onClick={refresh} disabled={s.inactive}>返回当前</button>:
            canEdit&&<button className="btn btn-primary btn-sm" disabled={busy||s.stale} title="重新计算并保存只读执行记录，不会启用试跑规则或修改数据"
              onClick={execute}>{busy?"正在执行…":"执行并留存"}</button>}
        </div>
      </div>
      <div className="gd-line gd-note">
        <span>{s.step==="govern"?"治理批次":"接入批次"} · {Object.keys(s.sources).length} 个来源　{count(t.events)} {unit} · {count(t.passed)} 通过
          {t.passed<t.events&&<> · <button className="btn-link" onClick={()=>open({group:"blocked"})}>阻断 {count(t.events-t.passed)} {unit}</button></>}</span>
        {historical?<span>{historical.action} · {historical.author} · {historical.date}</span>:
          <button className="btn-link" onClick={()=>change("history")}>{s.history.length?"最近留存 "+s.history[0].date:"未留存历史执行结果"} →</button>}
      </div>
      {s.stale&&!historical&&<p className="gd-caution">本批来源或质控结果已变，以下为当前重算。请先核验批次再留存。</p>}
      {error&&<p role="alert">{error} <button className="btn-link" onClick={refresh}>刷新范围</button></p>}
      <div className="gd-kpis">
        <button onClick={()=>change("rules")}><span>{s.study?"专题质控":"正式质控"}</span><b>{official.filter(r=>r.checked).length} <small>/ {official.length} 项适用</small></b>
          <small>{s.study?"按导入标记核对":"另有 "+s.rules.filter(r=>r.kind==="强制").length+" 项强制检查"}</small></button>
        <button onClick={()=>open({group:"formal"})}><span>正式命中</span><b>{count(t.formal)} <small>{rowUnit}</small></b>
          <small>含提示与阻断 · 已去重</small></button>
        {s.study?<button onClick={()=>open({})}><span>专题资料</span><b>{count(t.rows)} <small>人</small></b><small>按患者查看来源</small></button>:
          <button onClick={()=>open({group:"trial"})}><span>试跑命中</span><b>{count(t.trial)} <small>条</small></b><small>仅提示核对 · 已去重</small></button>}
        <button onClick={()=>change("mapping")}><span>映射生效</span><b>{count(t.mapped)} <small>/ {count(t.terms)} 词条</small></b>
          <small>{t.terms?"覆盖 "+count(t.mappedRows)+" 条记录":"无通用映射词条"}</small></button>
        <button onClick={()=>change("compare",{group:"changed"})}><span>治理变化</span><b>{count(t.changed)} <small>条</small></b>
          <small>查看来源与结果 →</small></button>
      </div>
    </div>
    <div className="gd-surface">
      <nav aria-label="批次治理工具" className="gd-tabs">
        {(Object.keys(tabs) as Tab[]).map(key=><button key={key} aria-current={tab===key?"page":undefined} onClick={()=>change(key)}>
          {tabs[key]}{key==="history"&&<small>{s.history.length}</small>}</button>)}
      </nav>
      {(tab==="rules"||origin==="rules")&&<div hidden={tab!=="rules"}><Rules s={s} open={open} onDraft={onDraft}/></div>}
      {(tab==="mapping"||origin==="mapping")&&<div hidden={tab!=="mapping"}><Mapping s={s} open={open} refresh={refresh}/></div>}
      {(tab==="compare"||tab==="trace")&&<Records key={tab+JSON.stringify(filter)} s={s} filter={filter}
        compare={tab==="compare"} fromCompare={origin==="compare"} open={open} back={change}/>}
      {tab==="history"&&<History s={s} inspect={inspect} mappings={()=>change("mapping")}/>}
    </div>
    {!selector&&<Link to={catalogLink(tid,s.step==="govern"?"govern":"ingest",s.batch)}>返回批次管理 →</Link>}
  </section>;
}

const groups=["全部","正式","强制","试跑","专题"];
function Rules({s,open,onDraft}:{s:Summary;open:Open;onDraft?:()=>void}){
  const {activeTenant,canEdit}=usePlatform();
  const tid=activeTenant.tenantId;
  const [group,set]=useState("全部");
  const [params]=useSearchParams();
  const [selected,pick]=useState(params.get("rule")||"");
  const [q,search]=useState("");
  const rows=s.rules.filter(r=>(group==="全部"||r.kind===group)&&
    [r.name,r.domain,r.code,domains[r.domain],r.condition].join(" ").toLowerCase().includes(q.trim().toLowerCase()));
  const current=rows.find(r=>r.code===selected)||rows[0];
  const pending=s.rules.filter(r=>r.pending).length;
  const detail=(r:Rule,g:string)=>open({rule:r.code,group:g});
  const quality="/quality?"+new URLSearchParams({tenantId:tid,view:"issues",rule:current?.code||"",...(s.step==="govern"?{batchId:s.batch}:{})});
  return <div className="gd-pad">
    <div className="gd-line gd-controls">
      <div className="gd-chips">{groups.map(g=>{
        const n=g==="全部"?s.rules.length:s.rules.filter(r=>r.kind===g).length;
        return n>0&&<button key={g} aria-pressed={group===g} onClick={()=>set(g)}>{g} {n}</button>;
      })}</div>
      <div className="gd-line">
        <input aria-label="检索质控规则" type="search" value={q} onChange={e=>search(e.target.value)} placeholder="搜索规则、编码或资料类型"/>
        {onDraft&&!s.runId&&!s.study&&<button className="btn btn-primary btn-sm" onClick={onDraft}>新建质控规则</button>}
      </div>
    </div>
    {pending>0&&<p className="gd-caution">有 {pending} 项规则变更待复核，仍按现行配置统计。</p>}
    {!current?<p className="gd-empty">没有匹配的规则，请调整筛选。</p>:<div className="gd-split">
      <div className="gd-grid">
        <div className="gd-check gd-header"><span>规则与检查范围</span><span>状态</span><span>适用</span><span>命中</span><span>未命中</span><span>跳过</span></div>
        {rows.map(r=><div className={"gd-check "+(current===r?"chosen":"")} key={r.code}>
          <button aria-pressed={current===r} className="gd-name" onClick={()=>pick(r.code)}>
            <strong>{r.name}</strong><small>{domains[r.domain]} · {r.code}</small>
          </button>
          <span><small className={"gd-badge "+(r.pending?"past":r.kind==="试跑"?"":r.checked?"ok":"idle")}>
            {r.pending?"待复核":!r.checked?r.inputs?"不适用":"无资料":r.kind}</small></span>
          {([["checked","适用",r.checked],["hits","命中",r.hits],["missed","未命中",r.checked-r.hits],["skipped","跳过",r.inputs-r.checked]] as const).map(([key,label,n])=>
            <button key={key} className={"gd-number "+(key==="hits"&&n?"has-hit":"")} disabled={!n}
              aria-label={r.name+" "+label+" "+n+" 条"} onClick={()=>detail(r,key)}><small>{label} </small>{count(n)}</button>)}
        </div>)}
      </div>
      <aside className="gd-side">
        <div className="gd-line"><span>{current.kind==="试跑"?(current.configured?"已停用 · 仅试跑":"候选试跑"):current.kind+"规则"} · {current.severity?status[current.severity]:"未启用"}</span>
          {current.builtin&&<small>内置</small>}</div>
        <h3>{current.name}</h3><p>{current.condition}</p>
        {current.local&&<p>仅检查原码 {current.local}，区分大小写。</p>}
        <div className="gd-ratio">{count(current.hits)} 条命中 · {count(current.events)} {s.study?"位患者":"次就诊"}</div>
        <div className="gd-meter"><i style={{width:(current.checked?current.hits*100/current.checked:0)+"%"}}/></div>
        <p>{current.checked?"适用 "+count(current.checked)+" 条，跳过 "+count(current.inputs-current.checked)+" 条":
          current.inputs?"本批没有满足条件的输入，不能判断为全部通过。":"本批没有对应资料。"}</p>
        <div className="gd-buttons">
          {current.hits>0&&<button className="btn btn-sm btn-primary" onClick={()=>detail(current,"hits")}>查看命中明细</button>}
          {current.checked>current.hits&&<button className="btn btn-sm" onClick={()=>detail(current,"missed")}>未命中 {count(current.checked-current.hits)} 条</button>}
          {current.checked>0&&<button className="btn btn-sm" onClick={()=>detail(current,"checked")}>适用明细</button>}
          {current.inputs>current.checked&&<button className="btn btn-sm" onClick={()=>detail(current,"skipped")}>跳过明细</button>}
          {!s.runId&&activeTenant.projectId&&["正式","试跑"].includes(current.kind)&&
            <Link className="btn btn-sm" to={path(tid,"govern",{rule:current.code,batchId:s.batch})}>{current.pending?"查看复核申请":"试跑与变更"}</Link>}
          {!s.runId&&canEdit&&s.step==="govern"&&current.kind!=="试跑"&&!s.study&&current.hits>0&&
            <Link to={quality}>查看事件工单 →</Link>}
        </div>
        {current.updated&&<small>配置更新于 {current.updated}</small>}
        {!!current.history?.length&&<details><summary>审批记录 · {current.history.length}</summary>
          {current.history.map(c=><p key={c.id}>#{c.id}　{c.enabled?"启用":"停用"} · {status[c.status]}<br/>{c.author} · {c.basis}<br/>{c.reviewer} {c.reason}</p>)}</details>}
      </aside>
    </div>}
    <p className="gd-note">适用和命中按本批关联记录计，同一条记录可能被多条规则命中。{!s.study&&"每项按本批数据重新计算，试跑不会生成正式工单。"}</p>
  </div>;
}

function History({s,inspect,mappings}:{s:Summary;inspect:(id:number)=>void;mappings:()=>void}){
  return <div className="gd-pad">
    <h3>已留存执行记录</h3>
    {!s.history.length&&<p className="gd-empty">本批没有留存的执行结果。完成治理、重新核验或点击“执行并留存”后，可按当时的规则查看明细。</p>}
    {s.history.map(r=><button className="gd-run" key={r.id} onClick={()=>inspect(r.id)}>
      <span><strong>#{r.id}　{r.action}</strong><small>{r.date} · {r.author}</small></span>
      <span>正式命中 {count(r.totals.formal)} 条<small>试跑命中 {count(r.totals.trial)} 条</small></span>
      <span>映射覆盖 {count(r.totals.mappedRows)} 条<small>数据版本 {r.version}</small></span><b>查看当时结果 ›</b>
    </button>)}
    <p className="gd-note">仅保存执行时的规则、映射与去标识追溯信息，不保存原文和检验数值。历史结果不会随当前配置变化。</p>
    {!s.runId&&<div className="gd-decision">
      <h3>已有依据与管理记录</h3>
      <p className="gd-note">旧批次保留原审批和操作记录。缺少逐条结果的历史执行无法回放。</p>
      {s.totals.mapped>0&&<button className="btn-link" onClick={mappings}>查看 {count(s.totals.mapped)} 项生效映射与审批依据 →</button>}
      {s.management.map((e,i)=><p key={i} className="gd-note">
        {e.date}　{e.operator} · {batchActions[e.action]||e.action}　{e.detail}</p>)}
      {Object.entries(s.sources).map(([k,v])=><p className="gd-note" key={k}>{v.created}　{v.operator} · 接入　{v.name}</p>)}
    </div>}
  </div>;
}

export default function EvidencePage(){
  const [params]=useSearchParams();
  const id=params.get("batchId")||"";
  return <><h1 className="page-title">批次治理</h1><BatchDesk key={id} id={id}/></>;
}
