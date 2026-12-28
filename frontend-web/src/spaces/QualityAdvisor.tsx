import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { WorkDrawer } from "../components/WorkDrawer";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import type { MultimodalEpisode } from "../types/cdm";
import { Records } from "../governance/Details";
import { useEvidence, type Selection, type Summary } from "../governance/model";
import { useFlow } from "./Flow";
import { QualityEffects } from "./QualityEffects";

const outcomes={APPROVED:"已通过",REJECTED:"已退回",WITHDRAWN:"已撤回",PENDING:"待复核"};
export type Stats={records:number; hits:number; events:number; people:number};
type Advice={id:number; model:string; code?:string; proof?:string; rationale?:string; message?:string};
type Overlap={label:string; events:number};
type Origin={code:string;id:number;revision:number};
type Decision={origin?:Origin;trialId?:number; source?:string; draftId?:number; overlap:Overlap[]; id:number; enabled:boolean; severity:string; basis:string; author:string; submitted:string;
  status:keyof typeof outcomes; stats:Stats; version:number; edition:string; mine:boolean; adviceId?:number;
  model?:string; rationale?:string; reason?:string; reviewed?:string; reviewer?:string};
type Sample={episodeId:string; recordId:string; hits:number};
type Term={key:string;batchId:string;name:string;local:string;unit:string;hits:number};
type Check={local:string;conflict:boolean;aims:string[];overlap:Overlap[]; advisory:boolean;top:Term[];termCount:number;code:string; name:string; domain:string; guide:string; stats:Stats; samples:Sample[];
  batches:Record<string,number>; proof:string; enabled:boolean; severity?:string; quarantined:number;
  stale:boolean; pending?:Decision; history:Decision[]};
type Scan={items:Check[];reusable:Origin[]; recent?:Advice; version:number; model:string; edition:string; events:number; unlinked:number; published:number};
const summary=(s:Stats)=>`命中 ${count(s.hits)} / ${count(s.records)} 条 · ${count(s.events)} 次事件 · ${count(s.people)} 人`;
const status=(i:Check)=>i.pending?i.stale?"待退回":"待复核":i.enabled?"已启用":i.severity?"已停用":!i.stats.records?"无资料":i.stats.hits?"待核对":"无命中";
const grade=(level:string)=>level==="CRITICAL"?"严重":level==="BLOCKER"?"阻断":"提示";
const action=(d:Decision)=>(d.enabled?"启用":"停用")+grade(d.severity);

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
  const trialId=params.get("trial"),rule=params.get("rule");
  useEffect(()=>{
    let live=true;
    warn("");show(undefined);suggest(undefined);preview(undefined);inspectBuiltin(undefined);open(trialId?"":rule||"");
    void api.data<Scan>("qc/scan").then(async v=>{
      if(!live)return;
      if(rule&&!trialId&&!v.items.some(i=>i.code===rule)){
        try{
          const result=await api.data<Scan>("qc/builtin",{code:rule});
          if(live)inspectBuiltin(result.items[0]);
        }catch(e){if(live)warn(errorMessage(e));}
      }
      if(trialId&&rule){
        try{
          const t=await api.data<Trial>("qc/trial",{code:rule,trialId:Number(trialId)});
          if(live)preview(t);
        }catch(e){if(live)warn(errorMessage(e));}
      }
      if(live)show(v);
    }).catch(e=>{if(live)warn(errorMessage(e));});
    return ()=>{live=false;};
  },[tid,board,rule,trialId]);
  if(!scan)return <section className="sp-box">{error?<p role="alert">{error}</p>:<span role="status">正在试跑项目质控检查…</span>}</section>;
  if(detail)return <ProjectRecords filter={detail} open={inspect} close={()=>inspect(undefined)}/>;
  const selected=trial?.item||(builtin?.code===code?builtin:scan.items.find(i=>i.code===code));
  const current=advice||(params.has("rule")?scan.recent:undefined);
  const available=scan.items.some(i=>i.aims.includes(aim));
  const pending=scan.items.filter(i=>i.pending).length;
  const findings=scan.items.filter(i=>i.stats.hits);
  const first=scan.items.filter((i,j)=>i.pending||i.enabled||j<3&&i.stats.hits);
  const rows=all?scan.items:first;
  async function recommend(){
    wait(true);suggest(undefined);warn("");
    try{
      const a=await api.data<Advice>("qc/assist",{aim});
      if(a.code&&scan?.items.some(i=>i.code===a.code&&i.proof===a.proof)){
        suggest(a);open(a.code);
      }else warn(a.message||"范围已变化，请刷新后重试");
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <section className="sp-box sp-stack">
    <div className="sp-between">
      <div><h2>质控建议　{findings.length} 项有命中{pending>0&&<span className="sp-warn">　{pending} 项待审</span>}</h2>
        <p>全项目 · {count(scan.events)} 次事件 · {scan.items.length} 项检查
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
      {rows.map(i=><div key={i.code} className="qa-item"><button className="qa-check" disabled={busy} onClick={()=>open(i.code)}>
        <span><strong>{i.name}</strong><small>{i.domain} · {i.code}</small></span>
        <span>命中 {count(i.stats.hits)} / {count(i.stats.records)} 条
          <small>{count(i.stats.events)} 次事件 · {count(i.stats.people)} 人</small></span>
        <span className={i.pending?"sp-warn":i.enabled?"sp-ok":""}>{status(i)}　›</span>
      </button>
        <div className="qa-rows">
          <button className="btn-link" disabled={!i.stats.hits} aria-label={i.name+" 查看命中记录"}
            onClick={()=>inspect({rule:i.code,group:"hits"})}>命中明细</button>
          <button className="btn-link" disabled={i.stats.records===i.stats.hits} aria-label={i.name+" 查看未命中记录"}
            onClick={()=>inspect({rule:i.code,group:"missed"})}>未命中 {count(i.stats.records-i.stats.hits)} 条 ›</button>
        </div>
      </div>)}
      {!rows.length&&<p>当前项目未命中检查。展开全部可查看各类资料的检查范围。</p>}
    </div>
    <div className="sp-between"><p>{scan.model?"模型仅在点击起草或推荐时参与。":"本地规则试跑。"} 各项可能重叠，未关联资料不计入。</p>
      {scan.items.length>first.length&&<button className="btn-link" onClick={()=>expand(!all)}>{all?"收起":"全部检查与历史"}</button>}</div>
    {dialog==="effects"&&<QualityEffects close={()=>display("")} editor={s.duty!=="REVIEW"}/>}
    {dialog==="reuse"&&<Reuse scan={scan} close={()=>display("")} done={t=>{display("");preview(t);}}/>}
    {dialog==="draft"&&<Composer scan={scan} close={()=>display("")} done={t=>{display("");preview(t);}}/>}
    {selected&&<Inspector key={selected.code} item={selected} scan={scan} trial={trial} advice={!trial&&current?.proof===selected.proof?current:undefined}
      close={()=>{open("");suggest(undefined);preview(undefined);if(params.has("rule")){const next=new URLSearchParams(params);next.delete("rule");next.delete("trial");setParams(next,{replace:true});}}}/>}
  </section>;
}

function ProjectRecords({filter,open,close}:{filter:Selection;open:(f:Selection)=>void;close:()=>void}){
  const {value:s,error}=useEvidence<Summary>({id:"project-qa"});
  return <section className="gd" aria-label="全项目质控明细">
    <div className="gd-pad"><h2>全项目质控明细</h2>
      <p className="gd-note">合并当前项目各批次的已关联记录。可按来源批次缩小范围。</p>
      {!s&&<><button className="btn-link" onClick={close}>返回质控建议</button>
        {error?<p role="alert">{error}</p>:<p role="status">正在核对全项目记录…</p>}</>}
    </div>
    {s&&<Records s={s} key={JSON.stringify(filter)+s.proof} filter={filter} compare={false} fromCompare={false} open={open} back={close}/>}
  </section>;
}

function Inspector({item:i,scan,close,advice,trial}:{item:Check;scan:Scan;close:()=>void;advice?:Advice;trial?:Trial}){
  const {tid,board,s}=useFlow();
  const {reload,notify,openEpisodeDrawer}=usePlatform();
  const [note,write]=useState("");
  const [level,set]=useState(i.severity||"WARNING");
  const [error,warn]=useState("");
  const [busy,wait]=useState(false);
  const p=i.pending;
  const review=s.duty==="REVIEW";
  const edit=!review&&!p&&!i.quarantined&&!i.conflict;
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
      const tab=i.domain==="LIS"?"lis":i.domain==="EMR"?"emr":i.domain==="PACS"?"pacs":"overview";
      close();openEpisodeDrawer({...ep,focus:{tab,id:r.recordId}});
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <WorkDrawer title="质控规则试跑" close={close} busy={busy}>
    <div><strong>{i.name}</strong><p>{scan.edition} · {i.code} · {status(i)}</p>
      <p>下方试跑覆盖本项目全部关联记录。复核通过后，变更对项目内所有批次生效，不改写已留存结果。</p></div>
    {trial&&<div className="sp-strip">试跑 #{trial.trialId} · {trial.source} {trial.model} · 仅提示，尚未生效</div>}
    {trial?.origin&&<OriginInfo origin={trial.origin}/>}
    {i.conflict&&<p className="sp-warn">已有全项目规则或原码规则覆盖同一范围，请先核对正在使用或待审的规则。</p>}
    {advice&&<div className="sp-strip">本机 AI 推荐 · {advice.model} · 同组候选中{advice.rationale}。仅可建议提示规则。</div>}
    <div className="qa-impact"><strong>{summary(i.stats)}</strong><p>{i.guide}</p>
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
    {!!i.quarantined&&<p className="sp-warn">尚有 {i.quarantined} 张隔离工单，停用前请先核对并重新打开。</p>}
    {(edit||approve||p?.mine)&&<div className="sp-stack">
      {edit&&!trial&&!i.severity&&!advice&&!i.advisory&&<label>执行级别
        <select value={level} disabled={busy} onChange={e=>set(e.target.value)}>
          <option value="WARNING">提示 · 保留可用数据</option><option value="BLOCKER">阻断 · 未处理事件暂停使用</option></select></label>}
      <p className="sp-warn">适用于本项目全部批次和后续接入{i.local&&"，仅检查原码 "+i.local+"，区分大小写"}。{active?"启用":"停用"}{grade(p?.severity||level)}后，异常范围变化会要求重新核验治理批次。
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
    {d.enabled&&d.severity==="BLOCKER"&&d.overlap?.map((v,j)=><p key={j}>提交时涉及 {v.label} · {count(v.events)} 次事件</p>)}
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

function Composer({scan,close,done}:{scan:Scan;close:()=>void;done:(trial:Trial)=>void}){
  const [text,type]=useState("");
  const [draft,show]=useState<Draft>();
  const [base,choose]=useState("");
  const [local,limit]=useState("");
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const templates=scan.items.filter(t=>!t.local);
  const check=templates.find(t=>t.code===base);
  function write(value:string){
    type(value);show(undefined);choose("");limit("");warn("");
  }
  function manual(value:string,code:string){
    type("");show(undefined);choose(value);limit(code);warn("");
  }
  async function run(generate:boolean){
    wait(true);warn("");
    try{
      if(generate){
        const d=await api.data<Draft>("qc/draft",{instruction:text});
        if(d.id){show(d);choose(d.base);limit(d.local);}
        else warn(d.message);
      }else done(await api.data<Trial>("qc/trial",{base,local:local.trim(),draftId:draft?.id}));
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <WorkDrawer title="起草质控规则" close={close} busy={busy}>
    <fieldset className="mp-controls rb-form" disabled={busy}>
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
      {check?.domain==="LIS"&&<label>限定检验原码（选填）<input value={local} maxLength={32}
        onChange={e=>manual(base,e.target.value)} placeholder="不填时检查项目内全部检验"/></label>}
      {check&&<div className="qa-impact"><b>{check.name}</b>
        <p>{local.trim()?"仅检查原码 "+local.trim()+"，区分大小写。":"本项目对应类型的全部资料。"}适用于全部批次和后续接入，仅提示。</p>
        <small>修改条件后按人工选择试跑。完成独立复核才会生效。</small></div>}
      {error&&<p role="alert">{error}</p>}
      <button className="btn btn-primary" disabled={!check} onClick={()=>run(false)}>试跑并核对影响</button>
    </fieldset>
  </WorkDrawer>;
}
