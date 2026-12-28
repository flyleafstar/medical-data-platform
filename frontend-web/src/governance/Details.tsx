import { useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { actions, describe, MappingLab, type Preset, type Features } from "../components/MappingLab";
import { Pager } from "../components/RecordBrowser";
import { WorkDrawer } from "../components/WorkDrawer";
import { usePlatform } from "../context/PlatformContext";
import type { Term as SourceTerm } from "../pages/GovernancePage";
import { errorMessage } from "../pilot/api";
import { count, type Paged } from "../types/batches";
import type { MultimodalEpisode } from "../types/cdm";
import { domains, scope, status, termDomains, useEvidence, type Open, type Row, type Selection, type Summary, type Term } from "./model";

const mappingNames:Record<string,string>={READY:"可送审",HOLD:"待核实",PENDING:"待复核",ACTIVE:"已生效"};
const display=(t:Term)=>t.target?[t.system,t.target].join(" "):t.source?"来源声明 "+t.source:t.candidate?"候选 "+t.candidate:"未映射";
const identity=(t:Term)=>[t.code,t.unit].filter(Boolean).join(" · ");
const termUrl=(tid:string,s:Summary,t:Term)=>"/governance?"+new URLSearchParams({tenantId:tid,batchId:s.step==="project"?t.batch:s.batch,term:t.key});
const sourceTitle=(s:Summary,key:string)=>s.sources[key]?.name||key;
const termGroups={all:"全部词条",mapped:"已生效",missing:"未生效",hold:"待核实",ready:"可送审",pending:"待复核"};
const recordGroups={all:"全部记录",changed:"有治理变化",formal:"正式命中",trial:"试跑命中",mapped:"已应用映射",missing:"尚未生效",pending:"映射待审",blocked:"涉及阻断事件"};
const ruleGroups={hits:"命中记录",missed:"未命中记录",checked:"全部适用",skipped:"跳过记录"};
const comparisonGroups={...ruleGroups,before:"治理前命中",resolved:"已消除",introduced:"新出现"};
type Filters=Selection&{query?:string;trialId?:number;appliedBy?:string};
type TermPage=Paged<Term>&{keys:string[];records:number;terms:number;totalRows:number;mapped:number;mappedRows:number;pending:number};
type Lab={items:SourceTerm[];features:Features;initial?:Preset};

function useList<T>(s:Summary,view:"terms"|"rows",initial:Filters){
  const [filter,select]=useState(initial);
  const [page,go]=useState(1);
  const {value,error}=useEvidence<T>({...scope(s),view,...filter,page,size:10});
  function update(next:Filters){select({...filter,...next});go(1);}
  return {filter,update,value,error,go};
}

function FiltersBar({s,filter:f,update,terms=false}:{s:Summary;filter:Filters;update:(next:Filters)=>void;terms?:boolean}){
  const [query,write]=useState(f.query||"");
  const comparable=s.rules.some(r=>r.code===f.rule&&r.beforeHits!=null);
  const groups=terms?termGroups:comparable?comparisonGroups:f.rule?ruleGroups:recordGroups;
  return <div className="gd-line gd-controls">
    <div className="gd-line">
      {!f.rule&&!f.term&&<select aria-label="资料类别" value={f.domain||""} onChange={e=>update({domain:e.target.value})}>
        <option value="">全部类别</option>
        {Object.entries(terms?termDomains:domains).filter(([k])=>terms||s.totals.domains[k]).map(([k,v])=>
          <option key={k} value={k}>{v}{!terms&&" · "+count(s.totals.domains[k])}</option>)}
      </select>}
      {!f.term&&<select aria-label="查看范围" value={f.group||(f.rule?"hits":"all")} onChange={e=>update({group:e.target.value})}>
        {Object.entries(groups).map(([k,v])=><option key={k} value={k}>{v}</option>)}
      </select>}
      {Object.keys(s.sources).length>1&&!f.term&&<select aria-label="来源批次" value={f.source||""} onChange={e=>update({source:e.target.value})}>
        <option value="">全部来源批次</option>{Object.entries(s.sources).map(([id,a])=><option key={id} value={id}>{a.name}</option>)}
      </select>}
    </div>
    <form className="gd-line" onSubmit={e=>{e.preventDefault();update({query:query.trim()});}}>
      <input aria-label={terms?"检索本批词条":s.step==="project"?"检索全项目记录":"检索本批记录"} placeholder={terms?"原码、名称、单位或标准码":"编码、名称或完整追溯号"}
        type="search" maxLength={100} value={query} onChange={e=>{write(e.target.value);if(!e.target.value)update({query:""});}}/>
      <button className="btn btn-sm">查询</button>
      {(f.query||f.source||f.domain)&&<button type="button" className="btn-link" onClick={()=>{
        write("");update({query:"",source:"",domain:""});
      }}>清除筛选</button>}
    </form>
  </div>;
}

export function Mapping({s,open,refresh}:{s:Summary;open:Open;refresh:()=>void}){
  const {activeTenant,canEdit,reload,notify}=usePlatform();
  const {filter,update,value:p,error,go}=useList<TermPage>(s,"terms",{domain:s.totals.domains.LIS?"MEASUREMENT_LIS":""});
  const [selected,pick]=useState<Term>();
  const [lab,show]=useState<Lab>();
  const [busy,wait]=useState(false);
  const [warning,warn]=useState("");
  const editable=canEdit&&!s.runId&&!s.stale;
  const trial=s.trials.find(t=>t.id===filter.trialId);
  const [prior,remember]=useState<Filters>();
  function focus(appliedBy?:string,trialId?:number){
    if(!appliedBy&&!trialId)return update({appliedBy,trialId,...prior});
    if(!filter.appliedBy&&!filter.trialId)remember(filter);
    update({appliedBy,trialId,domain:"",group:"all",source:"",query:""});
  }
  async function begin(initial?:Preset){
    if(!p?.keys.length)return;
    wait(true);warn("");
    try{
      const catalog=await api.data<Lab>("standards/catalog");
      const keys=new Set(p.keys);
      const items=catalog.items.filter(t=>keys.has(t.key));
      if(items.length!==keys.size||items.reduce((n,t)=>n+t.count,0)!==p.records)
        throw new Error("词条范围与来源记录有差异，请刷新或从标准映射核查待关联资料");
      show({...catalog,items,initial});
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  if(!s.totals.terms)return <div className="gd-pad"><p>{s.study?"本专题按研究来源和队列定义治理，没有通用检验映射。":"本批没有可核对的诊断、手术、检验或影像协议词条。"}</p>
    <button className="btn-link" onClick={()=>open({})}>查看本批资料与来源 →</button></div>;
  return <div className="gd-pad">
    <div className="gd-line gd-controls"><div><h3>映射条件与生效结果</h3>
      <p className="gd-note">条件控制试跑范围。映射通过复核后生效，保留来源单位和原值。</p></div>
      {editable&&<button className="btn btn-primary btn-sm" disabled={busy||!p?.keys.length} onClick={()=>begin()}>新建规则与试跑</button>}
    </div>
    <div className="gd-plans">
      <div><b>生效依据</b>{s.applied.length?s.applied.map(g=>
        <button key={g.name} className="btn-link" aria-pressed={filter.appliedBy===g.name}
          onClick={()=>focus(filter.appliedBy===g.name?undefined:g.name)}>
          {g.name}　{count(g.terms)} 项 · {count(g.rows)} 行 {filter.appliedBy===g.name?"×":"›"}</button>):
        <span>本批还没有通过复核的映射。</span>}</div>
      <div><b>可用动作</b><span>{Object.entries(actions).filter(([k])=>activeTenant.projectId||!["LEARN","REUSE"].includes(k)).map(([,v])=>v).join("　·　")}</span></div>
      {activeTenant.projectId&&<div><b>项目模板 {s.presets.length}</b>{s.presets.length?s.presets.map(t=>
        <button className="btn-link" key={t.id} disabled={!editable||busy||!p?.keys.length} title={t.author+" · "+t.created}
          onClick={()=>begin(t)}>{t.name} · {describe(t.rule)} {editable?"›":""}</button>):<span>暂无已保存条件。{editable&&"选定下方词条后试跑，再命名保存。"}</span>}</div>}
      <div><b>本批试跑 {s.trials.length}</b>{s.trials.length?<select value={filter.trialId||""} aria-label="映射试跑记录"
        onChange={e=>focus(undefined,Number(e.target.value)||undefined)}>
        <option value="">查看全部词条</option>{s.trials.map(t=><option value={t.id} key={t.id}>#{t.id} · {describe(t.rule)} · {t.date} · {t.author}</option>)}
      </select>:<span>暂无可核对到本批词条的试跑记录</span>}</div>
    </div>
    {trial&&<p className="gd-caution">试跑时匹配 {count(trial.matched)} 项 · {count(trial.rows)} 行。下表关联同一词条，状态和条数以所选治理结果为准。</p>}
    <FiltersBar key={filter.appliedBy||filter.trialId} s={s} filter={filter} update={update} terms/>
    {(error||warning)&&<p role="alert">{error||warning}</p>}
    {!p?!error&&<p role="status">正在读取映射词条…</p>:<>
      <div className="gd-line gd-summary"><strong>已生效 {count(p.mapped)} / {count(p.terms)} 项　覆盖 {count(p.mappedRows)} / {count(p.totalRows)} 行
        {p.totalRows>0&&" · "+(100*p.mappedRows/p.totalRows).toFixed(2)+"%"}</strong>
        <span>待复核 {count(p.pending)} 项　当前筛选 {count(p.total)} 项 · {count(p.records)} 行</span>
      </div>
      {p.total>1000&&<p className="gd-note">请先筛选至 1,000 个词条以内再试跑。</p>}
      <div className="gd-map gd-header"><span>来源项目 / 原码</span><span>来源单位</span><span>标准码或候选</span><span>审核状态</span><span>涉及行数 ›</span></div>
      {!p.total&&<p className="gd-empty">当前筛选下没有匹配的词条。</p>}
      {p.rows.map(t=><div className="gd-map" key={t.key}>
        <button className="gd-name" onClick={()=>pick(t)}><strong>{t.name||t.code}</strong><small>{t.code} · {termDomains[t.domain]}</small></button>
        <span>{t.unit||"—"}</span><button className="gd-name" onClick={()=>pick(t)}>{display(t)}
          <small>{t.targetName||t.reason}</small></button>
        <span><small className={"gd-badge "+(t.pending?"past":t.target?"ok":"idle")}>{mappingNames[t.state]||"未生效"}</small></span>
        <button className="gd-number" onClick={()=>open({term:t.key})}>{count(t.count)} ›</button>
      </div>)}
      <Pager {...p} go={go}/>
    </>}
    {selected&&<WorkDrawer title="映射依据与历史" close={()=>pick(undefined)}>
      <Item t={selected} s={s}/><button className="btn btn-primary" onClick={()=>{pick(undefined);open({term:selected.key});}}>查看 {count(selected.count)} 条记录</button>
    </WorkDrawer>}
    {lab&&<MappingLab rows={lab.items} features={lab.features} initial={lab.initial}
      presets={presets=>show({...lab,features:{...lab.features,presets}})}
      close={()=>{show(undefined);refresh();}} submitted={async n=>{show(undefined);notify("已提交复核 · "+count(n)+" 行","success");await reload();}}/>}
  </div>;
}

function Item({t,s}:{t:Term;s:Summary}){
  const {activeTenant}=usePlatform();
  return <div className="gd-item">
    <h3>{t.name||t.code}</h3>
    <p>{sourceTitle(s,t.batch)}　{identity(t)} → <strong>{display(t)}</strong>　{t.targetName}</p>
    <p>{t.system} · {t.version||"无生效版本"}{t.source&&" · 来源声明 "+t.source}</p>
    {t.domain==="MEASUREMENT_LIS"&&<p>标本 {t.specimen||"待核实"} · 方法 {t.method||"未提供"} · UCUM {t.ucum||"待核对"}</p>}
    <p>{t.reason} {t.caution}</p>
    {t.trialState&&<p>试跑时 {mappingNames[t.trialState]||"仅供参考"} · {count(t.trialRows)} 行</p>}
    {[...t.history].reverse().map(h=><div className="gd-decision" key={h.id}>
      <strong>#{h.id}　{h.action==="CLEAR"?"撤销映射":h.stdCode} · {status[h.status]}</strong>
      <p>{h.author} · {h.submitted}　{h.presetName}</p>
      <p>{h.basis} {h.editionId}</p>
      {h.reviewer&&<p>{h.reviewer} · {h.reviewed}　{h.reason}</p>}
    </div>)}
    {!s.runId&&<Link to={termUrl(activeTenant.tenantId,s,t)}>核对词条与管理映射 →</Link>}
  </div>;
}


function Change({r}:{r:Row}){
  const t=r.mapping;
  return <>
    <span>{t?<>{t.name||t.code}<small>{identity(t)}{r.sourceCode&&" · "+r.sourceCode}</small></>:r.before||r.name}</span>
    <span>{t?.target?<><strong className="gd-good">{display(t)}</strong><small>{t.targetName}</small></>:
      r.sourceCode?"沿用 "+r.sourceCode:r.after||"保留原值 · 未映射"}
      {r.delta&&<small>{r.delta==="resolved"?"编码条件已满足":"新增编码问题"}</small>}
      {r.pixel&&<small>{r.pixel} · {r.series} 帧</small>}</span>
  </>;
}

function Comparison({s,open}:{s:Summary;open:Open}){
  const rows=s.rules.filter(r=>r.beforeHits!=null&&r.checked);
  return <>
    <div className="gd-line"><h3>来源与治理结果</h3><span>共 {count(s.totals.rows)} 条 · 变化 {count(s.totals.changed)} 条</span></div>
    <div className="gd-breakdown">{Object.entries(domains).map(([domain,label])=>s.totals.domains[domain]?
      <button className="btn-link" key={domain} onClick={()=>open({domain})}>{label} {count(s.totals.domains[domain])} ›</button>:null)}</div>
    {!!rows.length&&<div className="gd-effects">
      {rows.map(r=><div key={r.code}>
        <strong>{r.name}</strong>
        <div className="gd-line">
          {([["before","治理前",r.beforeHits],["hits","治理后",r.hits],["resolved","已消除",r.resolved],["introduced","新出现",r.introduced]] as const).map(
            ([group,label,n])=><button key={group} disabled={!n} onClick={()=>open({rule:r.code,group})}>
              <small>{label}</small>{count(n)}{n?" ›":""}</button>)}
        </div>
      </div>)}
    </div>}
    <p className="gd-note">{rows.length>0&&"同一批记录按同一编码条件核算，数量表示问题条数。格式通过不代表语义正确。"}
      变化包括已审映射、文书去标识或修订、影像复核副本。原件、原文和直接身份信息不在此展示。</p>
  </>;
}

type ReturnTo=(tab:"rules"|"mapping"|"trace"|"compare")=>void;
export function Records({s,filter:initial,compare,fromCompare,open,back}:{s:Summary;filter:Selection;compare:boolean;fromCompare:boolean;open:Open;back:ReturnTo}){
  const {filter,update,value:p,error,go}=useList<Paged<Row>>(s,"rows",initial);
  const [row,inspect]=useState<Row>();
  const rule=s.rules.find(r=>r.code===filter.rule);
  const source=Object.keys(s.sources);
  const total=rule&&filter.group==="missed"?rule.checked-rule.hits:rule&&filter.group==="hits"?rule.hits:null;
  const [which,set]=useState(source[0]);
  const origin=s.sources[which];
  return <div className="gd-pad">
    {fromCompare&&<button className="btn-link" onClick={()=>back("compare")}>← 返回治理前后对比</button>}
    {rule&&<div className="gd-line gd-summary"><div><strong>{rule.name}</strong><p>{rule.condition}</p></div>
      <button className="btn-link" onClick={()=>back("rules")}>{s.step==="project"?"返回质控建议":"返回质控规则"}</button></div>}
    {filter.term&&<div className="gd-line gd-summary"><strong>当前词条　{p?.rows[0]?.mapping?.name} · {p?.rows[0]?.mapping?.code}</strong>
      <button className="btn-link" onClick={()=>back("mapping")}>返回映射规则</button></div>}
    {compare?<Comparison s={s} open={open}/>:
      !rule&&!filter.term&&origin&&<details className="gd-source">
        <summary>接入来源与字段映射 · {source.length} 批</summary>
        {source.length>1&&<select aria-label="核对接入清单" onChange={e=>set(e.target.value)} value={which}>
          {source.map(key=><option key={key} value={key}>{sourceTitle(s,key)}</option>)}</select>}
        <p>{origin.name} · {origin.operator} · {origin.created}　{origin.template}</p>
        {origin.files.map((f,i)=><div key={i}><p>{f.modality} {f.detail||"清单未提供明细"}</p>
          {f.fieldMapping&&Object.entries(f.fieldMapping).map(([key,v])=><small key={key}>{String(v)} → {key}　</small>)}
          {!!f.unmappedColumns?.length&&<p>待核实字段　{f.unmappedColumns.join("、")}</p>}</div>)}
        <p className="gd-note">来源清单中的原件差额保留历史口径。下表仅含当前有逐条索引的资料。</p>
      </details>}
    {rule&&filter.group==="missed"&&<p className="gd-note">仅含适用且未触发本规则的记录，不含跳过项。{rule.code.startsWith("STD-LAB")?"编码格式通过仍须核对检验项目、标本和单位。":"其他规则可能仍有命中。"}</p>}
    <FiltersBar s={s} filter={filter} update={update}/>
    {error?<p role="alert">{error}</p>:!p?<p role="status">正在定位明细…</p>:<>
      <div className="gd-line gd-summary"><strong>{total!=null&&total!==p.total&&"当前筛选 "+count(p.total)+" 条 / 共 "}{count(total??p.total)} 条 · {rule?comparisonGroups[filter.group as keyof typeof comparisonGroups||"hits"]:filter.term?"词条记录":recordGroups[filter.group as keyof typeof recordGroups||"all"]}</strong>
        {s.step!=="project"&&(rule||filter.term||initial.group||initial.domain)&&<button className="btn-link" onClick={()=>back("trace")}>查看本批全部记录</button>}</div>
      <div className="gd-record gd-header"><span>来源与事件</span><span>治理前</span><span>治理后</span><span>{s.runId?"留存结果":"数值 / 研究日期"}</span><span>命中与追溯</span></div>
      {!p.total&&<p className="gd-empty">该范围没有记录。可切换查看范围或清空搜索条件。</p>}
      {p.rows.map(r=><button key={r.id} className="gd-record" onClick={()=>inspect(r)}>
        <span>{domains[r.domain]} · {r.name||r.case?.alias||"未关联"}<small>{r.ref||sourceTitle(s,r.batch)}</small></span>
        <Change r={r}/>
        <span>{r.current?.value!=null?r.current.value+" "+(r.mapping?.unit||""):r.changed?"已处理":r.current?.date?"无数值":"—"}
          <small>{r.current?.date||""}</small></span>
        <span className="gd-action">{r.hits.length?r.hits.length+" 项命中":"查看追溯"} ›<small>{r.hits.slice(0,2).join(" · ")}{r.case&&!r.case.passed&&" 事件阻断"}</small></span>
      </button>)}
      <Pager {...p} go={go}/>
    </>}
    {row&&<Trace s={s} row={row} close={()=>inspect(undefined)} open={open}/>}
  </div>;
}

const links:Record<string,string>={VISIT_ONLY:"仅就诊",STANDALONE:"独立资料",EXACT_APPLY_NO:"来源键匹配",MANUAL_LINK:"人工关联",TEMPORAL_WINDOW:"时间窗匹配"};
function Trace({s,row:r,close,open}:{s:Summary;row:Row;close:()=>void;open:Open}){
  const {activeTenant,openEpisodeDrawer}=usePlatform();
  const tid=activeTenant.tenantId;
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const src=s.sources[r.batch], current=r.current;
  async function visit(){
    wait(true);warn("");
    try{
      const ep=await api.data<MultimodalEpisode>("records/episode",{episodeId:r.ref});
      const tab=r.domain==="LIS"?"lis":r.domain==="EMR"?"emr":r.domain==="PACS"?"pacs":r.domain==="PATH"?"sources":"overview";
      close();openEpisodeDrawer({...ep,focus:{tab,id:current?.recordId}});
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  const related=s.rules.filter(q=>q.domain===r.domain);
  return <WorkDrawer title="记录追溯" close={close} busy={busy}>
    <div className="gd-trace">
      <strong>{domains[r.domain]} · {r.mapping?.name||r.name||r.ref}</strong>
      <small>追溯号 {r.id}　{s.runId?"执行 #"+s.runId:"当前重算"}</small>
      <section><h3>01　来源批次</h3><p>{src?.name} · {src?.created} · {src?.operator}</p>
        <p>{r.batch}　{src?.template}</p>
        {current?.recordId&&<small>本地记录 {current.recordId}</small>}</section>
      <section><h3>02　治理前后</h3><div className="gd-delta"><Change r={r}/></div>
        {current?.date&&<p>{current.date} · 研究日期　{current.value!=null?current.value+" "+(r.mapping?.unit||""):"无数值"}</p>}
        {r.mapping&&<Item t={r.mapping} s={s}/>}</section>
      <section><h3>03　适用与命中 · {r.hits.length} 项命中</h3>
        {related.map(q=>{
          const issue=r.issues?.[q.code];
          const group=r.hits.includes(q.code)?"hits":r.checked.includes(q.code)?"missed":"skipped";
          return <div key={q.code} className="gd-decision">
            <button className="btn-link" onClick={()=>{close();open({rule:q.code,group});}}>
              {q.name} · {q.kind} · {group==="hits"?"命中":group==="missed"?"未命中":"跳过"} ›</button>
            <small>{q.condition}{q.local&&"　限定原码 "+q.local}</small>
            {issue&&<p>关联工单　{status[issue.status]||issue.status} {issue.by} {issue.at}</p>}
          </div>;
        })}
        {!related.length&&<p>此类型未进入当前质控检查。</p>}
      </section>
      <section><h3>04　关联与取数</h3>
        {r.case?<><p>{r.case.alias} · {r.ref} · {r.case.passed?"事件通过":"事件阻断"}</p>
          <small>{current?.alignment||links[r.case.link]||r.case.link}</small>
          {r.case.datasets?.length?<><p>包含同一事件或患者的版本，具体取数以冻结内容为准。</p>
            {r.case.datasets.map(v=><p key={v.id}>{v.name} · {v.version}</p>)}</>:<p>此时未关联科研数据集。</p>}
          {!s.runId&&(s.study?<Link to={"/oncology?"+new URLSearchParams({tenantId:tid,ref:r.ref,cohort:r.case.cohort||""})}>查看专题病程 →</Link>:
            <button className="btn btn-primary" disabled={busy} onClick={visit}>查看本项目完整就诊 →</button>)}
        </>:<p>这条资料尚未进入关联就诊范围。</p>}
        {error&&<p role="alert">{error}</p>}
      </section>
    </div>
  </WorkDrawer>;
}
