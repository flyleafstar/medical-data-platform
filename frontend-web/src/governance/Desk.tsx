import { useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { useNavigationBatch, usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { path } from "../spaces/model";
import { isSourceStep } from "../spaces/navigation";
import { batchActions, catalogLink, count } from "../types/batches";
import { domains, status, useSummary, type Open, type Rule, type Selection, type Summary } from "./model";
import { Mapping, ReasonLinks, Records } from "./Details";
import { Reasons } from "./QualityDetails";
import { Balance } from "./Balance";
import { categoryOf, pendingOf, RuleAction, stateOf, useRuleList } from "./RuleCatalog";
import "../styles/governance.css";

const tabs={rules:"质控规则",mapping:"映射规则",compare:"治理前后对比",trace:"数据追溯",balance:"治理对账",history:"执行历史"};
type Tab=keyof typeof tabs;

type DeskProps={id:string;selector?:ReactNode;onWork?:()=>void;onDraft?:()=>void};
export function BatchDesk({id,selector,onWork,onDraft}:DeskProps){
  const {activeTenant,canEdit}=usePlatform();
  const tid=activeTenant.tenantId;
  const [params]=useSearchParams();
  const entry=params.get("tab") as Tab;
  const [tab,show]=useState<Tab>(Object.keys(tabs).includes(entry)?entry:"rules");
  const by=params.get("by");
  const [filter,set]=useState<Selection>(entry==="trace"&&params.get("check")?
    {rule:params.get("check")!,group:params.get("group")||"hits",reason:params.get("reason")||undefined,
      ...(by==="items"||by==="patients"?{by}:{})}:{});
  const [origin,remember]=useState<Tab>();
  const [runId,select]=useState<number>();
  const [version,bump]=useState(0);
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const {value,error:failure}=useSummary({id,runId},version);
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
        <span>{s.step==="govern"?"治理批次":"接入批次"} · {Object.keys(s.sources).length} 个来源　{count(t.events)} {unit} · {count(t.passed)} 未阻断
          {t.passed<t.events&&<> · <button className="btn-link" onClick={()=>open({group:"blocked"})}>阻断 {count(t.events-t.passed)} {unit}</button></>}</span>
        {historical?<span>{historical.action} · {historical.author} · {historical.date}</span>:
          <button className="btn-link" onClick={()=>change("history")}>{s.history.length?"最近留存 "+s.history[0].date:"未留存历史执行结果"} →</button>}
      </div>
      <div className="gd-line gd-note">
        <span>{s.edition} · {t.required==null?"旧口径含强制检查，跳过原因未留存":"可判定记录包括命中和未命中，各类命中按记录去重"}</span>
        {!s.study&&t.required!=null&&<div className="gd-buttons">
          <button className="btn-link" onClick={()=>open({group:"required"})}>强制命中 {count(t.required)} 条</button>
          <button className="btn-link" onClick={()=>open({group:"allHits"})}>跨规则去重 {count(t.allHits)} 条</button>
        </div>}
      </div>
      {s.restricted&&<p className="gd-note">阻断按整批执行。只显示已授权类型的规则和当前可核实的明细，数量可能少于批次汇总。</p>}
      {s.stale&&!historical&&<p className="gd-caution">本批来源或质控结果已变，以下为当前重算。请先核验批次再留存。</p>}
      {error&&<p role="alert">{error} <button className="btn-link" onClick={refresh}>刷新范围</button></p>}
      <div className="gd-kpis">
        <button onClick={()=>change("rules")}><span>{s.study?"专题质控":"正式质控"}</span><b>{official.filter(r=>r.checked).length} <small>/ {official.length} 项有判定</small></b>
          <small>{s.study?"按导入标记核对":"另有 "+s.rules.filter(r=>r.kind==="强制").length+" 项强制检查"}</small></button>
        <button onClick={()=>open({group:"formal"})}><span>正式命中</span><b>{count(t.formal)} <small>{rowUnit}</small></b>
          <small>{t.required==null?"含强制检查":"含提示与阻断"} · 已去重</small></button>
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
        {(Object.keys(tabs) as Tab[]).filter(k=>k!=="balance"||!s.study).map(key=><button key={key} aria-current={tab===key?"page":undefined} onClick={()=>change(key)}>
          {tabs[key]}{key==="history"&&<small>{s.history.length}</small>}</button>)}
      </nav>
      {(tab==="rules"||origin==="rules")&&<div hidden={tab!=="rules"}><Rules s={s} open={open} onDraft={onDraft}/></div>}
      {(tab==="mapping"||origin==="mapping")&&<div hidden={tab!=="mapping"}><Mapping s={s} initial={filter} open={open} refresh={refresh}/></div>}
      {(tab==="compare"||tab==="trace")&&<Records key={tab+JSON.stringify(filter)} s={s} filter={filter}
        compare={tab==="compare"} from={origin==="compare"||origin==="balance"?origin:undefined} open={open} back={change}/>}
      {tab==="balance"&&<Balance s={s} open={open} change={change}/>}
      {tab==="history"&&<History s={s} inspect={inspect} mappings={()=>change("mapping")}/>}
    </div>
    {!selector&&<Link to={catalogLink(tid,s.step==="govern"?"govern":"ingest",s.batch)}>返回批次管理 →</Link>}
  </section>;
}

function Rules({s,open,onDraft}:{s:Summary;open:Open;onDraft?:()=>void}){
  const {activeTenant}=usePlatform();
  const tid=activeTenant.tenantId;
  const {rows,state,filters,result}=useRuleList(s.rules);
  const [params]=useSearchParams();
  const [selected,pick]=useState(params.get("rule")||"");
  const panel=useRef<HTMLElement>(null);
  function choose(code:string){
    pick(code);
    const el=panel.current;
    if(!el)return;
    el.scrollTop=0;
    if(getComputedStyle(el).position==="static")el.scrollIntoView({block:"start"});
  }
  const current=rows.find(r=>r.code===selected)||rows[0];
  const pending=s.rules.filter(r=>r.pending).length;
  const detail=(r:Rule,g:string)=>{
    pick(r.code);
    open({rule:r.code,group:g});
  };
  const labels=s.totals.required==null?["适用","命中","未命中","跳过"]:["命中","未命中","不适用","证据不足"];
  const columns=(r:Rule):[string,number][]=>r.insufficient==null?
    [["checked",r.checked],["hits",r.hits],["missed",r.checked-r.hits],["skipped",r.inputs-r.checked]]:
    [["hits",r.hits],["missed",r.checked-r.hits],["inapplicable",r.inapplicable!],["insufficient",r.insufficient]];
  const quality="/quality?"+new URLSearchParams({tenantId:tid,view:"issues",rule:current?.code||"",...(s.step==="govern"?{batchId:s.batch}:{})});
  return <div className="gd-pad">
    <div className="gd-line gd-controls">
      <div className="gd-line qd-filters">
        {filters}
        {onDraft&&!s.runId&&!s.inactive&&!s.study&&<button className="btn btn-primary btn-sm" onClick={onDraft}>新建质控规则</button>}
      </div>
      {state}
    </div>
    {(result||s.edition==="QC-3")&&<div className="gd-line qd-hint">{result}
      {s.edition==="QC-3"&&<span>点数量追溯原因及记录。{activeTenant.projectId&&!s.runId&&!s.inactive&&!s.study&&"启停前先核对全项目影响，独立复核通过后生效。强制检查不可停用。"}</span>}</div>}
    {pending>0&&<p className="gd-caution">有 {pending} 项规则变更待复核，仍按现行配置统计。</p>}
    {!current?<p className="gd-empty">没有匹配的规则，请调整筛选。</p>:<div className="gd-split">
      <div className="gd-grid" key={rows.map(r=>r.code).join(",")}>
        <div className="gd-check gd-header"><span>规则与检查范围</span><span>状态</span>{labels.map(label=><span key={label}>{label}</span>)}</div>
        {rows.map(r=><div className={"gd-check "+(current===r?"chosen":"")} key={r.code}>
          <button aria-pressed={current===r} className="gd-name" onClick={()=>choose(r.code)}>
            <strong>{r.name}</strong><small>{categoryOf(r)} · {domains[r.domain]} · {r.code}</small>
            <small>{r.inputs?<>输入 {count(r.inputs)} · {r.reasons?"可判定":"适用"} {count(r.checked)}</>:"无资料"}{r.pending&&" · "+pendingOf(r)}</small>
            {!!r.blockingEvents&&<small className="sp-warn">阻断 {count(r.blockingEvents)} 次事件</small>}
          </button>
          <span className="qd-state"><small className={"gd-badge "+(r.kind==="正式"?"ok":r.kind==="试跑"&&!r.configured?"":"idle")}>{stateOf(r)}</small>
            <RuleAction s={s} r={r}/></span>
          {columns(r).map(([key,n],i)=>
            <button key={key} className={"gd-number "+(key==="hits"&&n?"has-hit":"")} disabled={!n}
              title={Object.values(r.reasons||{}).filter(v=>v.group===key).map(v=>v.label+" · "+count(v.count)).join("\n")||undefined}
              aria-label={r.name+" "+labels[i]+" "+n+" 条"} onClick={()=>detail(r,key)}><small>{labels[i]} </small>{count(n)}</button>)}
        </div>)}
      </div>
      <aside key={"detail-"+current.code} ref={panel} className="gd-side">
        <div className="gd-line"><span>{categoryOf(current)} · {stateOf(current)}{current.severity&&" · "+status[current.severity]}</span>
          {current.general?<small>通用规则 · 仅提示</small>:current.builtin&&<small>内置</small>}</div>
        <h3>{current.name}</h3><p>{current.condition}</p>
        {!!current.blockingEvents&&<p className="gd-caution">本规则阻断 {count(current.blockingEvents)} 次事件，含隔离和强制待核项，按事件去重。</p>}
        {current.pending&&<p className="gd-caution">{pendingOf(current)}，仍按原配置执行。</p>}
        {current.kind==="强制"&&<p>平台强制检查，项目不可停用。</p>}
        {current.kind==="试跑"&&current.configured&&<p>已退出正式质控，保留试跑统计和变更历史。</p>}
        {current.local&&<p>仅检查原码 {current.local}，区分大小写。</p>}
        <div className="gd-ratio">{count(current.hits)} 条命中 · {count(current.events)} {s.study?"位患者":"次事件"}</div>
        <div className="gd-meter"><i style={{width:(current.checked?current.hits*100/current.checked:0)+"%"}}/></div>
        <p>输入 {count(current.inputs)} 条 · {current.reasons?"可判定":"适用"} {count(current.checked)} 条</p>
        {!current.checked&&<p>{current.inputs?"本批无可判定记录，不能视为全部通过。":"本批没有对应资料。"}</p>}
        {s.edition==="QC-3"&&current.inputs>0?<Reasons rule={current} open={open}/>:<>
        {!!current.insufficient&&<button className="btn-link" onClick={()=>detail(current,"insufficient")}>
          证据不足 {count(current.insufficient)} 条 · {count(current.eventsByGroup?.insufficient)} 次就诊 ›</button>}
        <ReasonLinks rule={current} open={open}/></>}
        <div className="gd-buttons">
          {current.hits>0&&<button className="btn btn-sm btn-primary" onClick={()=>detail(current,"hits")}>查看命中明细</button>}
          {current.checked>current.hits&&<button className="btn btn-sm" onClick={()=>detail(current,"missed")}>未命中 {count(current.checked-current.hits)} 条</button>}
          {current.checked>0&&<button className="btn btn-sm" onClick={()=>detail(current,"checked")}>{current.reasons?"可判定明细":"适用明细"}</button>}
          {current.inputs>current.checked&&<button className="btn btn-sm" onClick={()=>detail(current,"skipped")}>跳过明细</button>}
          {!s.runId&&!s.inactive&&!s.study&&activeTenant.projectId&&["正式","试跑"].includes(current.kind)&&
            <Link className="btn btn-sm" to={path(tid,"govern",{rule:current.code,batchId:s.batch})}>{current.pending?"查看复核申请":"试跑与变更"}</Link>}
          {!s.runId&&!s.inactive&&s.step==="govern"&&!s.study&&(!!current.blockingEvents||current.kind!=="试跑"&&current.hits>0)&&
            <Link to={quality}>查看事件工单 →</Link>}
        </div>
        {current.updated&&<small>配置更新于 {current.updated}</small>}
        {!!current.history?.length&&<details><summary>审批记录 · {current.history.length}</summary>
          {current.history.map(c=><p key={c.id}>#{c.id}　{c.edition}　{c.enabled?"启用":"停用"} · {status[c.status]}<br/>{c.author} · {c.basis}<br/>{c.reviewer} {c.reason}</p>)}</details>}
      </aside>
    </div>}
    <p className="gd-note">按本批关联记录计，同一记录可命中多条规则。{s.totals.required!=null&&"跳过含条件不适用和证据不足，均不计入可判定分母。"}
      {!s.study&&!s.runId&&"各项按当前规则重算，试跑不会生成正式工单。"}</p>
  </div>;
}

function History({s,inspect,mappings}:{s:Summary;inspect:(id:number)=>void;mappings:()=>void}){
  return <div className="gd-pad">
    <h3>已留存执行记录</h3>
    {!s.history.length&&<p className="gd-empty">本批没有留存的执行结果。完成治理、重新核验或点击“执行并留存”后，可按当时的规则查看明细。</p>}
    {s.history.map(r=><button className="gd-run" key={r.id} onClick={()=>inspect(r.id)}>
      <span><strong>#{r.id}　{r.action}</strong><small>{r.date} · {r.author} · {r.edition||"旧口径"}</small></span>
      <span>正式命中 {count(r.totals.formal)} 条{r.totals.required!=null&&<small>强制命中 {count(r.totals.required)} 条</small>}<small>试跑命中 {count(r.totals.trial)} 条</small></span>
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
  return <><h1 className="page-title">批次治理</h1><BatchDesk key={id+params.toString()} id={id}/></>;
}
