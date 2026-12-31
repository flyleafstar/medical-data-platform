import { useEffect, useState, type MouseEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { WorkDrawer } from "../components/WorkDrawer";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import type { MultimodalEpisode } from "../types/cdm";
import { ReasonLinks, Records } from "../governance/Details";
import { domains, useSummary, type Coverage, type Open, type Rule, type Selection } from "../governance/model";
import { useFlow } from "./Flow";
import { QualityEffects } from "./QualityEffects";
import { categoryOf, pendingOf, RuleAction, stateOf, useRuleList } from "../governance/RuleCatalog";

const outcomes={APPROVED:"已通过",REJECTED:"已退回",WITHDRAWN:"已撤回",PENDING:"待复核"};
export type Stats=Partial<Coverage>&{records:number; hits:number; events:number; people:number};
type Advice={id:number; model:string; code?:string; proof?:string; rationale?:string; message?:string};
type Overlap={label:string; events:number};
type Origin={code:string;id:number;revision:number};
type Decision={origin?:Origin;trialId?:number; source?:string; draftId?:number; overlap:Overlap[]; id:number; enabled:boolean; severity:string; basis:string; author:string; submitted:string;
  status:keyof typeof outcomes; coverage?:Coverage; stats:Stats; version:number; edition:string; mine:boolean; adviceId?:number;
  model?:string; rationale?:string; reason?:string; reviewed?:string; reviewer?:string};
type Sample={episodeId:string; recordId:string; hits:number};
type Term={key:string;batchId:string;name:string;local:string;unit:string;hits:number};
type Check=Pick<Rule,"code"|"name"|"domain"|"general"|"category">&{restricted?:boolean;coverage:Coverage;local:string;conflict:boolean;aims:string[];overlap:Overlap[]; advisory:boolean;top:Term[];termCount:number; guide:string; stats:Stats; samples:Sample[];
  batches:Record<string,number>; proof:string; enabled:boolean; severity?:string; quarantined:number; blockingEvents?:number;
  stale:boolean; pending?:Decision; history:Decision[]};
type Scan={items:Check[];reusable:Origin[]; recent?:Advice; version:number; model:string; edition:string; events:number; unlinked:number; published:number};
const summary=(s:Stats)=>`命中 ${count(s.hits)} / ${count(s.records)} 条 · ${count(s.events)} 次事件 · ${count(s.people)} 人`;
const status=(i:Check)=>i.pending?i.stale?"待退回":"待复核":i.enabled?"已启用":i.severity?"已停用":!i.coverage.inputs?"无资料":!i.stats.records?"无可判定":i.stats.hits?"待核对":"无命中";
const grade=(level:string)=>level==="CRITICAL"?"严重":level==="BLOCKER"?"阻断":"提示";
const action=(d:Decision)=>(d.enabled?"启用":"停用")+grade(d.severity);
const isTemplate=(i:Check)=>!i.general&&!i.local&&!i.restricted;

type Trial={origin?:Origin;trialId:number; source:string; model:string; item:Check};
type Draft={id?:number; base:string; local:string; source:string; model:string; message:string};

export function QualityAdvisor({panel}:{panel:[string,(key:string)=>void]}){
  const {tid,board,s}=useFlow();
  const [params,setParams]=useSearchParams();
  const [scan,show]=useState<Scan>();
  const [builtin,inspectBuiltin]=useState<Check>();
  const [all,expand]=useState(false);
  const [detail,inspect]=useState<Selection>();
  const [aim,choose]=useState("ALL");
  const [error,warn]=useState("");
  const [busy,wait]=useState(false);
  const [advice,suggest]=useState<Advice>();
  const [code,open]=useState(params.has("trial")?"":params.get("rule")||"");
  const [dialog,display]=panel;
  const [trial,preview]=useState<Trial>();
  const [attempt,retry]=useState(0);
  const trialId=params.get("trial"),rule=params.get("rule");
  useEffect(()=>{
    const stop=new AbortController();
    const {signal}=stop;
    warn("");show(undefined);suggest(undefined);preview(undefined);inspectBuiltin(undefined);open(trialId?"":rule||"");
    void api.data<Scan>("qc/scan",undefined,signal).then(async v=>{
      if(signal.aborted)return;
      if(rule&&!trialId&&!v.items.some(i=>i.code===rule)){
        const result=await api.data<Scan>("qc/builtin",{code:rule},signal);
        if(!signal.aborted)inspectBuiltin(result.items[0]);
      }
      if(trialId&&rule){
        const t=await api.data<Trial>("qc/trial",{code:rule,trialId:Number(trialId)},signal);
        if(!signal.aborted)preview(t);
      }
      if(!signal.aborted)show(v);
    }).catch(e=>{if(!signal.aborted)warn(errorMessage(e));});
    return ()=>stop.abort();
  },[tid,board,rule,trialId,attempt]);
  function closeRule(){
    open("");suggest(undefined);preview(undefined);warn("");
    if(!params.has("rule"))return;
    const next=new URLSearchParams(params);
    next.delete("rule");next.delete("trial");
    setParams(next,{replace:true});
  }
  if(!scan){
    const message=error?<p role="alert">{error} <button className="btn-link" onClick={()=>retry(n=>n+1)}>重试</button></p>:
      <span role="status">正在试跑项目质控检查，核对受影响的记录和发布版本…</span>;
    if(rule)return <WorkDrawer title="质控规则试跑" close={closeRule}>{message}</WorkDrawer>;
    if(dialog==="draft")return <WorkDrawer title="起草质控规则" close={()=>display("")}>{message}</WorkDrawer>;
    return <section className="sp-box">{message}</section>;
  }
  if(detail)return <ProjectRecords trial={trial} filter={detail} open={inspect} close={()=>inspect(undefined)}/>;
  const selected=trial?.item||(builtin?.code===code?builtin:scan.items.find(i=>i.code===code));
  const current=advice||(params.has("rule")?scan.recent:undefined);
  const available=scan.items.some(i=>isTemplate(i)&&i.aims.includes(aim));
  const general=scan.items.filter(i=>i.general).length;
  const pending=scan.items.filter(i=>i.pending).length;
  const findings=scan.items.filter(i=>i.stats.hits);
  const first=scan.items.filter((i,j)=>i.pending||i.enabled||i.blockingEvents||j<3&&i.stats.hits);
  const rows=all?scan.items:first;
  async function recommend(){
    wait(true);suggest(undefined);warn("");
    try{
      const a=await api.data<Advice>("qc/assist",{aim});
      if(a.code&&scan?.items.some(i=>isTemplate(i)&&i.code===a.code&&i.proof===a.proof)){
        suggest(a);open(a.code);
      }else warn(a.message||"范围已变化，请刷新后重试");
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <section className="sp-box sp-stack">
    <div className="sp-between">
      <div><h2>质控建议　{findings.length} 项有命中{pending>0&&<span className="sp-warn">　{pending} 项待审</span>}</h2>
        <p>全项目 · {scan.edition} · {count(scan.events)} 次事件 · 模板与原码 {scan.items.length-general} 项
          {general>0&&` · 通用规则 ${general} 项`}
          {scan.unlinked>0&&` · 另有 ${count(scan.unlinked)} 条资料待关联`}</p></div>
      <div className="sp-row">
        <button className="btn" onClick={()=>display("reuse")} disabled={busy}>复用质控规则 · {scan.reusable.length}</button>
        <button className="btn" onClick={()=>display("effects")} disabled={busy}>治理效果</button>
        {s.duty!=="REVIEW"&&<button className="btn" onClick={()=>display("draft")} disabled={busy}>起草质控规则</button>}
        {s.duty!=="REVIEW"&&scan.model&&<>
        <select aria-label="治理目标" disabled={busy} value={aim} onChange={e=>{choose(e.target.value);suggest(undefined);}}>
          <option value="ALL">全部问题</option><option value="STANDARD">标准与单位</option><option value="SOURCE">源数据完整性</option>
        </select>
        <button className="btn btn-primary" disabled={busy||!available} onClick={recommend}>{busy?"本机分析中…":"AI 推荐规则"}</button>
        </>}
      </div>
    </div>
    {error&&<p role="alert">{error}</p>}
    {s.duty!=="REVIEW"&&scan.model&&!available&&<p>当前目标没有可新增的提示建议。</p>}
    <div className="qa-list">
      {rows.map(i=>i.restricted?<div key={i.code} className="qa-item">
        <button className="qa-check" disabled={busy||!i.pending?.mine} onClick={()=>open(i.code)}>
          <span><strong>{i.name}</strong><small>{domains[i.domain]} · {i.code}</small></span>
          <span>该类资料未授权</span><span>{i.pending?.mine?"撤回申请 ›":i.enabled?"已启用":""}</span>
        </button>
      </div>:<div key={i.code} className="qa-item"><button className="qa-check" disabled={busy} onClick={()=>open(i.code)}>
        <span><strong>{i.name}</strong><small>{domains[i.domain]} {i.domain} · {categoryOf(i)} · {i.code} · 输入 {count(i.coverage.inputs)} 条</small>
          <small>{i.general&&"通用规则 · 仅提示 · "}条件不适用 {count(i.coverage.inapplicable)} · 证据不足 {count(i.coverage.insufficient)}</small></span>
        <span>命中 {count(i.stats.hits)} / 可判定 {count(i.stats.records)} 条
          <small>{count(i.stats.events)} 次事件 · {count(i.stats.people)} 人</small>
          {!!i.blockingEvents&&<small className="sp-warn">仍阻断 {count(i.blockingEvents)} 次事件</small>}</span>
        <span className={i.pending?"sp-warn":i.enabled?"sp-ok":""}>{status(i)}　›</span>
      </button>
        <div className="qa-rows">
          <button className="btn-link" disabled={!i.stats.hits} aria-label={i.name+" 查看命中记录"}
            onClick={()=>inspect({rule:i.code,group:"hits"})}>命中明细</button>
          <button className="btn-link" disabled={i.stats.records===i.stats.hits} aria-label={i.name+" 查看未命中记录"}
            onClick={()=>inspect({rule:i.code,group:"missed"})}>未命中 {count(i.stats.records-i.stats.hits)} 条 ›</button>
        </div>
      </div>)}
      {!rows.length&&<p>已授权资料暂无命中。展开全部可查看各类资料的检查范围。</p>}
    </div>
    <div className="sp-between"><p>{scan.model?"模型仅在点击起草或推荐时参与。":"本地规则试跑。"} 分母仅含可判定记录，各项命中可能重叠。点击规则可分组核对。</p>
      {scan.items.length>first.length&&<button className="btn-link" onClick={()=>expand(!all)}>{all?"收起":"全部检查与历史"}</button>}</div>
    {dialog==="effects"&&<QualityEffects close={()=>display("")} editor={s.duty!=="REVIEW"}/>}
    {dialog==="reuse"&&<Reuse scan={scan} close={()=>display("")} done={t=>{display("");preview(t);}}/>}
    {dialog==="draft"&&<Composer scan={scan} close={()=>display("")} done={t=>{display("");preview(t);}}/>}
    {selected&&<Inspector key={selected.code} item={selected} scan={scan} drill={inspect} trial={trial} advice={!trial&&isTemplate(selected)&&current?.proof===selected.proof?current:undefined}
      close={closeRule}/>}
  </section>;
}

function ProjectRecords({filter,open,close,trial}:{filter:Selection;open:Open;close:()=>void;trial?:Trial}){
  const scope=trial?{trialCode:trial.item.code,qualityTrialId:trial.trialId}:{};
  const {value:s,error}=useSummary({id:"project-qa",...scope});
  return <section className="gd" aria-label="全项目质控明细">
    <div className="gd-pad"><h2>全项目质控明细</h2>
      <p className="gd-note">合并当前项目各批次的已关联记录。可按来源批次缩小范围。</p>
      {!s&&<><button className="btn-link" onClick={close}>返回质控建议</button>
        {error?<p role="alert">{error}</p>:<p role="status">正在核对全项目记录…</p>}</>}
    </div>
    {s&&<Records s={{...s,...scope}} key={JSON.stringify(filter)+s.proof} filter={filter} compare={false} open={open} back={close}/>}
  </section>;
}

function Inspector({item:i,scan,close,advice,trial,drill}:{item:Check;scan:Scan;close:()=>void;advice?:Advice;trial?:Trial;drill:Open}){
  const {tid,board,s}=useFlow();
  const {reload,notify,openEpisodeDrawer}=usePlatform();
  const [note,write]=useState("");
  const [level,set]=useState(i.severity||"WARNING");
  const [error,warn]=useState("");
  const [busy,wait]=useState(false);
  const p=i.pending;
  const review=s.duty==="REVIEW";
  const noLocal=i.local&&!i.enabled&&i.coverage.inputs<=
    (i.coverage.reasons.otherCode?.count||0)+(i.coverage.reasons.noCode?.count||0);
  const edit=!review&&!p&&!i.quarantined&&!i.conflict&&!noLocal;
  const approve=review&&p&&!p.mine;
  const active=p?p.enabled:!i.enabled;
  const blocking=(p?.severity||level)!=="WARNING";
  async function send(decision?:keyof typeof outcomes){
    wait(true);warn("");
    try{
      if(p)await api.data("qc/review",{id:p.id,decision,reason:note});
      else await api.data("qc/propose",{code:i.code,proof:i.proof,basis:note,severity:level,adviceId:advice?.id,trialId:trial?.trialId});
      close();
      notify(!decision?"已提交，等待另一名审核人复核":decision==="APPROVED"?"质控规则已更新":outcomes[decision],"success");
      await reload();
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  async function inspect(r:Sample){
    wait(true);warn("");
    try{
      const ep=await api.data<MultimodalEpisode>("records/episode",{episodeId:r.episodeId});
      const tab=i.domain==="LIS"?"lis":i.domain==="EMR"?"emr":i.domain==="PACS"?"pacs":i.domain==="PATH"?"sources":"overview";
      close();openEpisodeDrawer({...ep,focus:{tab,id:r.recordId}});
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  if(i.restricted)return <WorkDrawer title={i.name} close={close} busy={busy}>
    <p>该类资料未授权，无法查看试跑结果或变更规则。现有规则仍按全项目执行。</p>
    {p?.mine&&<>
      <label>撤回原因<textarea value={note} maxLength={300} disabled={busy} onChange={e=>write(e.target.value)}/></label>
      <button className="btn" disabled={busy||note.trim().length<2} onClick={()=>send("WITHDRAWN")}>撤回申请</button>
    </>}
    {error&&<p role="alert">{error}</p>}
  </WorkDrawer>;
  return <WorkDrawer title="质控规则试跑" close={close} busy={busy}>
    <div><strong>{i.name}</strong><p>{scan.edition} · {i.code} · {status(i)}</p>
      {i.general&&<p>{domains[i.domain]} · {categoryOf(i)} · 通用规则，仅提示。</p>}
      <p>当前{i.enabled?"已启用":i.severity?"已停用":"仅试跑"}{i.severity&&" · "+grade(i.severity)}。下方试跑覆盖本项目全部关联记录，独立复核通过后对全部批次和后续接入生效。</p></div>
    {trial&&<div className="sp-strip">试跑 #{trial.trialId} · {trial.source} {trial.model} · 仅提示，尚未生效</div>}
    {trial?.origin&&<OriginInfo origin={trial.origin}/>}
    {noLocal&&<p className="sp-warn">项目内暂无该原码的关联检验，暂不能启用。请先核对数据范围。</p>}
    {i.conflict&&<p className="sp-warn">已有全项目规则或原码规则覆盖同一范围，请先核对正在使用或待审的规则。</p>}
    {advice&&<div className="sp-strip">本机 AI 推荐 · {advice.model} · 同组候选中{advice.rationale}。仅可建议提示规则。</div>}
    <div className="qa-impact"><strong>{summary(i.stats)}</strong>
      <p>输入 {count(i.coverage.inputs)} 条 · 可判定 {count(i.coverage.checked)} 条。{i.guide}</p>
      {!i.coverage.checked&&<p className="sp-warn">{i.coverage.inputs?"本项目暂无可判定记录，不能视为全部通过。":"本项目暂无对应的关联资料，无法评估当前影响。"}</p>}
      <div className="sp-row">
        {([["hits","命中"],["missed","未命中"],["inapplicable","条件不适用"],["insufficient","证据不足"]] as const).map(([key,label])=>
          <button className="btn-link" key={key} disabled={busy||!i.coverage[key]} onClick={()=>drill({rule:i.code,group:key})}>
            {label} {count(i.coverage[key])} 条</button>)}
      </div>
      <ReasonLinks rule={{code:i.code,reasons:i.coverage.reasons}} open={drill}/>
      {i.samples.length>0&&<div className="sp-row">{i.samples.map((r,j)=>
        <button key={r.episodeId} disabled={busy} className="btn-link" onClick={()=>inspect(r)}>事件 {j+1} · {count(r.hits)} 条</button>)}</div>}
      {!!Object.keys(i.batches).length&&<details><summary>查看命中的接入批次</summary>
        {Object.entries(i.batches).map(([b,n])=><p key={b}>{board.assets.find(a=>a.id===b)?.name||b} · {count(n)} 条</p>)}
      </details>}
    </div>
    {!!i.top.length&&<SourceTerms key={i.proof} item={i} trial={trial?.trialId}/>}
    {i.enabled&&!review&&<Link to={"/quality?"+new URLSearchParams({tenantId:tid,view:"issues",rule:i.code})}>处理本规则的质控工单 →</Link>}
    {p&&<Change row={p}/>}
    {i.stale&&<p role="alert">影响范围或依据已变化，请退回后重新试跑。</p>}
    {!!i.blockingEvents&&<p className="sp-warn">本规则仍阻断 {count(i.blockingEvents)} 次事件，含未解除的隔离和强制待核项。
      <Link to={"/quality?"+new URLSearchParams({tenantId:tid,view:"issues",rule:i.code})}>查看工单 →</Link></p>}
    {!!i.quarantined&&<p>尚有 {i.quarantined} 张隔离工单，须由其他审核人核实后解除。</p>}
    {(edit||approve||p?.mine)&&<div className="sp-stack">
      {edit&&!trial&&!i.severity&&!advice&&!i.advisory&&!i.general&&<label>执行级别
        <select value={level} disabled={busy} onChange={e=>set(e.target.value)}>
          <option value="WARNING">提示 · 保留可用数据</option><option value="BLOCKER">阻断 · 未处理事件暂停使用</option></select></label>}
      <p className="sp-warn">{active?"启用":"停用"}{grade(p?.severity||level)}{i.local&&" · 仅检查原码 "+i.local+"，区分大小写"}。{!active&&"停用后保留试跑与历史，不自动恢复已暂停的交付。"}异常范围变化需重新核验治理批次。
        {scan.published>0&&(active&&blocking&&i.overlap.length?` 与 ${i.overlap.length} 个发布版的事件重叠。阻断后，相关版本会暂停交付并撤销导出授权。`:
          ` 将重新核验 ${scan.published} 个发布版。`)}</p>
      {active&&blocking&&i.overlap.map((v,j)=><strong key={j}>{v.label} · 涉及 {count(v.events)} 次事件</strong>)}
      <label>{edit?"送审依据":p?.mine?"撤回原因":"审核意见"}<textarea value={note} maxLength={300} disabled={busy}
        placeholder="说明已核对的来源、影响和处理依据" onChange={e=>write(e.target.value)}/></label>
      <div className="sp-row">
        {edit&&<button className="btn btn-primary" disabled={busy||note.trim().length<4} onClick={()=>send()}>申请{active?"启用":"停用"}{grade(level)}</button>}
        {p?.mine&&<button className="btn" disabled={busy||note.trim().length<2} onClick={()=>send("WITHDRAWN")}>撤回申请</button>}
        {approve&&<><button className="btn" disabled={busy||note.trim().length<2} onClick={()=>send("REJECTED")}>退回规则</button>
          <button className="btn btn-primary" disabled={busy||i.stale||note.trim().length<2} onClick={()=>send("APPROVED")}>通过并{action(p)}</button></>}
      </div>
    </div>}
    {error&&<p role="alert">{error}</p>}
    {i.history.length>0&&<details><summary>变更历史 · {i.history.length} 次</summary>{i.history.map(h=><Change key={h.id} row={h}/>)}</details>}
  </WorkDrawer>;
}

function SourceTerms({item:i,trial}:{item:Check;trial?:number}){
  const {tid,board}=useFlow();
  const [terms,show]=useState<Term[]>();
  const [query,input]=useState("");
  const [page,go]=useState(1);
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const batch=new Map(board.assets.map(a=>[a.id,a.name]));
  const words=query.toLowerCase().trim().split(/\s+/);
  const rows=terms?.filter(t=>words.every(w=>[t.local,t.name,t.unit,t.batchId,batch.get(t.batchId)].join(" ").toLowerCase().includes(w)));
  const size=6;
  async function load(){
    wait(true);warn("");
    try{show(await api.data<Term[]>("qc/terms",{code:i.code,proof:i.proof}));}
    catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <div className="qa-terms">
    <div className="sp-between"><strong>优先核对的源词条</strong>
      {rows?<button className="btn-link" onClick={()=>{show(undefined);input("");go(1);}}>收起清单</button>:
        i.termCount>i.top.length&&<button className="btn-link" disabled={busy} onClick={load}>
          {busy?"正在核对…":"查看全部 "+count(i.termCount)+" 项"}</button>}
    </div>
    {rows?<><input type="search" aria-label="检索命中词条" placeholder="原编码、名称、单位或接入批次" value={query}
      onChange={e=>{input(e.target.value);go(1);}}/>
      <p>筛选出 {count(rows.length)} 项 · 命中 {count(rows.reduce((n,t)=>n+t.hits,0))} 条。按命中数从多到少排列。</p></>:
      <p>按批次和原项统计。点开可查看映射和原审核依据。</p>}
    {error&&<p role="alert">{error}</p>}
    {(rows?.slice((page-1)*size,page*size)||i.top).map(t=><Link key={t.key} to={"/governance?"+new URLSearchParams({tenantId:tid,term:t.key,rule:i.code,...(trial?{trial:String(trial)}:{})})}>
      <span>{[t.name,t.name!==t.local?t.local:"",t.unit].filter(Boolean).join(" · ")}
        {rows&&<small>{batch.get(t.batchId)||t.batchId}</small>}</span>
      <span>{count(t.hits)} 条 ›</span></Link>)}
    {rows&&<Pager page={page} size={size} total={rows.length} go={go}/>}
  </div>;
}

function Change({row:d}:{row:Decision}){
  return <div className="rb-history"><strong>#{d.id} · {action(d)} · {outcomes[d.status]}</strong>
    <p>{d.author} · {d.submitted.slice(0,10)} · {d.basis}</p>
    {d.trialId&&<p>试跑 #{d.trialId} · {d.source} {d.model}{d.draftId&&" · 草案 #"+d.draftId}</p>}
    {d.origin&&<OriginInfo origin={d.origin}/>}
    {d.adviceId&&<p>{d.model} · 建议 #{d.adviceId} · {d.rationale}</p>}
    <p>{d.edition} · 提交时 v{d.version} · {summary(d.stats)}</p>
    {d.coverage&&<p>输入 {count(d.coverage.inputs)} · 可判定 {count(d.coverage.checked)} · 条件不适用 {count(d.coverage.inapplicable)} · 证据不足 {count(d.coverage.insufficient)}</p>}
    {d.enabled&&["BLOCKER","CRITICAL"].includes(d.severity)&&d.overlap?.map((v,j)=><p key={j}>提交时涉及 {v.label} · {count(v.events)} 次事件</p>)}
    {d.reviewer&&<p>{d.reviewer} · {d.reviewed?.slice(0,10)} · {d.reason}</p>}</div>;
}

function OriginInfo({origin}:{origin:Origin}){
  return <p>原规则 {origin.code} · 已审记录 #{origin.id} · 新规则独立复核</p>;
}

function Reuse({scan,close,done}:{scan:Scan;close:()=>void;done:(trial:Trial)=>void}){
  const {s}=useFlow();
  const [id,pick]=useState(scan.reusable[0]?.id);
  const [local,input]=useState("");
  const [error,warn]=useState("");
  const [busy,wait]=useState(false);
  const origin=scan.reusable.find(r=>r.id===id);
  const current=scan.items.find(i=>i.code===origin?.code);
  const approved=current?.history.find(h=>h.id===id);
  async function run(){
    if(!origin)return;
    wait(true);warn("");
    try{done(await api.data<Trial>("qc/trial",{base:origin.code.split("@")[0],local:local.trim(),origin}));}
    catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <WorkDrawer title="复用质控规则" close={close} busy={busy}>
    <p>同项目后续批次自动执行已启用规则。给另一个检验原码增加相同提示时，在这里重新试跑。</p>
    {!current||!approved?<div className="rb-box">暂无可复用的原码规则。先在「起草质控规则」中限定检验原码，完成试跑和独立复核。全项目规则已覆盖所有原码。</div>:
      <fieldset className="mp-controls rb-form" disabled={busy}>
        <label>已启用的原规则<select value={id} onChange={e=>{pick(Number(e.target.value));input("");warn("");}}>
          {scan.reusable.map(r=><option key={r.id} value={r.id}>{scan.items.find(i=>i.code===r.code)?.name} · #{r.id}</option>)}
        </select></label>
        <div className="rb-box"><strong>{current.name}</strong>
          <p>原规则当前{summary(current.stats)}</p><p>{approved.reviewer} · {approved.reviewed?.slice(0,10)} · {approved.basis}</p></div>
        {s.duty!=="REVIEW"&&<>
          <label>新的检验原码<input value={local} maxLength={32} onChange={e=>{input(e.target.value);warn("");}} placeholder="精确填写本项目原码，区分大小写"/></label>
          <small>只复制检查条件。试跑后需重新填写依据、送审，不沿用原审批结论。</small>
          <button className="btn btn-primary" disabled={!local.trim()||local.trim()===current.local} onClick={run}>{busy?"正在试跑…":"试跑新原码"}</button>
        </>}
      </fieldset>}
    {error&&<p role="alert">{error}</p>}
  </WorkDrawer>;
}

function ExistingRules({scan,apply,leave}:{scan:Scan;apply:(item:Check,origin?:Origin)=>void;leave:(e:MouseEvent<HTMLAnchorElement>)=>void}){
  const {p}=useFlow();
  const [retry,refresh]=useState(0);
  const {value:s,error}=useSummary({id:p.governanceId||"project-qa"},retry);
  const [code,pick]=useState("");
  const [expanded,toggle]=useState(true);
  const {rows:rules,filters,result}=useRuleList(s?.rules||[],true);
  const r=rules.find(v=>v.code===code);
  const item=scan.items.find(i=>i.code===r?.code);
  const origin=scan.reusable.find(i=>i.code===r?.code);
  const general=r?.general||item?.general;
  const canUse=item&&!item.restricted&&!general&&!s?.runId&&!s?.inactive&&!s?.study&&!r?.pending&&!item.pending&&(origin||!item.enabled&&!item.conflict&&item.severity!=="BLOCKER");
  return <section className="qd-library" aria-label="已有质控规则">
    <button className="sp-between" aria-expanded={expanded} onClick={()=>toggle(!expanded)}>
      <strong>已有规则 {s&&"· "+s.rules.length+" 项"}</strong>
      <span>{expanded?"收起 ↑":"展开 ↓"}</span>
    </button>
    {expanded&&(error?<p role="alert">{error} <button className="btn-link" onClick={()=>refresh(retry+1)}>重试</button></p>:
      !s?<small role="status">正在读取规则…</small>:<>
        <small>{s.step==="project"?"全项目":s.name} · {result||"点规则看条件与结果"}</small>
        <div className="qd-filters">{filters}</div>
        <div className="qd-options" key={rules.map(v=>v.code).join(",")}>
          {rules.map(v=><div className="qd-option" key={v.code}>
            <button aria-pressed={v===r} onClick={()=>pick(v===r?"":v.code)}>
              <span>{v.name}<small>{categoryOf(v)} · {domains[v.domain]} · {v.code}</small></span>
              <span>{stateOf(v)}{v.severity&&" · "+grade(v.severity)}<small>{v.pending?pendingOf(v):v.inputs?"命中 "+count(v.hits):"无资料"}</small></span>
            </button>
            {v.kind==="强制"?<small>不可停用</small>:<RuleAction s={s} r={v} leave={leave}/>}
          </div>)}
          {!rules.length&&<small>未找到匹配规则</small>}
        </div>
        {r&&<div className="qd-picked">
          <strong>{r.name}</strong>
          <small>{general?"通用规则":r.builtin?"内置检查":r.kind==="强制"?"强制检查":r.local?"原码规则":"项目模板"} · {stateOf(r)}{r.severity&&" · "+grade(r.severity)}</small>
          <p>{r.condition}</p>
          {r.local&&<p>仅限原码 {r.local}</p>}
          <small>命中 {count(r.hits)}　未命中 {count(r.checked-r.hits)}　不适用 {count(r.inapplicable)}　证据不足 {count(r.insufficient)}</small>
          {canUse?<button className="btn btn-sm" onClick={()=>{apply(item,origin);toggle(false);}}>
            {origin?"复用至其他原码":"带入起草"}</button>:
            <small>{s.runId||s.inactive?"历史结果只读。":r.pending?pendingOf(r)+"，仍按原配置执行。":item?.conflict?"与已有规则重叠，请先核对适用范围。":
              r.kind==="强制"?"强制检查由平台执行。":general?"仅提示，按项目申请启停，条件固定。":r.kind==="正式"?"已启用，无需重复起草。":"可申请按原级别重新启用。"}</small>}
        </div>}
        <small>{s.runId||s.inactive?"历史执行只读。":"启停先试跑，独立复核通过后对全项目生效。停用后保留试跑与历史。"}</small>
      </>)}
  </section>;
}

function Composer({scan,close,done}:{scan:Scan;close:()=>void;done:(trial:Trial)=>void}){
  const [text,type]=useState("");
  const [draft,show]=useState<Draft>();
  const [origin,reuse]=useState<Origin>();
  const [base,choose]=useState("");
  const [local,limit]=useState("");
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const templates=scan.items.filter(isTemplate);
  const check=templates.find(t=>t.code===base);
  const target=local.trim()?scan.items.find(t=>t.code===base+"@"+local.trim()):check;
  const duplicate=target?.enabled||target?.pending||check?.enabled||check?.pending||target?.conflict;
  function write(value:string){
    type(value);show(undefined);reuse(undefined);choose("");limit("");warn("");
  }
  function manual(value:string,code:string,source?:Origin){
    type("");show(undefined);reuse(source);choose(value);limit(code);warn("");
  }
  async function run(generate:boolean){
    wait(true);warn("");
    try{
      if(generate){
        const d=await api.data<Draft>("qc/draft",{instruction:text});
        if(d.id){show(d);choose(d.base);limit(d.local);}
        else warn(d.message);
      }else done(await api.data<Trial>("qc/trial",{base,local:local.trim(),draftId:draft?.id,origin}));
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  function leave(e:MouseEvent<HTMLAnchorElement>){
    if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
    if(busy||((text.trim()||base||local.trim())&&!window.confirm("查看规则试跑将关闭当前草稿，是否继续？")))e.preventDefault();
    else close();
  }
  return <WorkDrawer title="起草质控规则" close={close} busy={busy}>
    <fieldset className="mp-controls rb-form" disabled={busy}>
      <ExistingRules scan={scan} leave={leave} apply={(item,source)=>manual(item.code.split("@")[0],source?"":item.local,source)}/>
      <label>用一句话描述检查<textarea value={text} maxLength={120} onChange={e=>write(e.target.value)}
        placeholder="例如，数值型检验缺少单位时提示"/></label>
      <div className="sp-row">
        {["检验缺少 LOINC 时提示","检验结果为空时提示","影像序列缺少协议编码时提示"].map(v=>
          <button key={v} className="btn-link" onClick={()=>write(v)}>{v}</button>)}
      </div>
      <small>一次描述一项检查。可写“原码 50868 的检验缺少 LOINC 时提示”。不填写患者信息。</small>
      <div className="sp-row"><button className="btn" disabled={!text.trim()} onClick={()=>run(true)}>
        {busy&&!base?"正在起草…":scan.model?"本机 AI 起草":"用本地模板起草"}</button>
        <small>{scan.model||"未调用模型"}</small></div>
      {draft&&<p className="sp-strip" role="status">{draft.message} {draft.source} · 草案 #{draft.id}，请核对条件。</p>}
      <label>检查类型<select value={base} onChange={e=>manual(e.target.value,"")}>
        <option value="">也可手工选择</option>
        {templates.map(t=><option key={t.code} value={t.code}>{t.name}</option>)}</select></label>
      {origin&&<OriginInfo origin={origin}/>}
      {check?.domain==="LIS"&&<label>{origin?"新的检验原码":"限定检验原码（选填）"}<input value={local} maxLength={32}
        onChange={e=>manual(base,e.target.value,origin)} placeholder={origin?"填写另一个原码，区分大小写":"不填时检查项目内全部检验"}/></label>}
      {check&&<div className="qa-impact"><b>{check.name}</b>
        <p>{local.trim()?"仅检查原码 "+local.trim()+"，区分大小写。":origin?"请指定新原码。":"本项目对应类型的全部资料。"}适用于全部批次和后续接入，仅提示。</p>
        <small>修改条件后按人工选择试跑。完成独立复核才会生效。</small></div>}
      {error&&<p role="alert">{error}</p>}
      {duplicate&&<p className="sp-warn">该范围已有启用、待复核或重叠的规则，请在上方核对已有规则。</p>}
      <button className="btn btn-primary" disabled={!check||!!duplicate||!!origin&&(!local.trim()||base+"@"+local.trim()===origin.code)} onClick={()=>run(false)}>试跑并核对影响</button>
    </fieldset>
  </WorkDrawer>;
}
