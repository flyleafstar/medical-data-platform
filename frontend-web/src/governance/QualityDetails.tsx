import { useState } from "react";
import "../styles/quality-details.css";
import { count, type Paged } from "../types/batches";
import { outcomes, scope, useEvidence, type Rule, type Row, type Selection, type Summary, type UnitAssessment } from "./model";

export const noMeasurement=(key:string)=>["textOnly","empty","withheld","otherCode","noCode"].includes(key);
const hints:Record<string,string>={hits:"满足检查条件，需核对",missed:"已检查，未触发本项",inapplicable:"不在此项检查范围",insufficient:"缺少作出判定的依据"};
const units:Record<string,string>={exact:"规范写法",alias:"可规范",dimensionless:"无量纲",missing:"缺少必要单位",uncertain:"性质待核",unmapped:"对照待核"};
const views={items:"项目分布",patients:"患者明细",records:"逐条记录"};
type Counts=Record<string,number>;
type Item={name:string;code?:string;unit?:string;unitAssessment?:UnitAssessment;batch?:string};
type Stats={reasons:Counts;items:number;events:number;patients:number;independent:number};
type Bucket=Item&Stats&{key:string;count:number;mapping?:never};
type Info=Stats&{records:number;separate:number;item?:Item;patient?:string};
type Comparison={edition:string;before?:Counts;note?:string;matrix?:Record<string,Counts>};
export type Results=Paged<Row|Bucket>&{breakdown?:Info;comparison?:Comparison};
type Update=(next:Selection)=>void;
const sorted=(counts:Counts)=>Object.entries(counts).sort((a,b)=>b[1]-a[1]);
const reset={item:undefined,patient:undefined,priorGroup:undefined,reason:undefined};

export function Unit({value:u}:{value?:UnitAssessment}){
  if(!u)return null;
  return <small className="qd-unit"><b>{units[u.state]}</b> · {u.basis}</small>;
}

export function Reasons({rule,open}:{rule:Rule;open:Update}){
  return <div className="qd-reasons">
    {Object.entries(outcomes).map(([group,label])=>{
      const reasons=Object.entries(rule.reasons||{}).filter(([,r])=>r.group===group).sort((a,b)=>b[1].count-a[1].count);
      const n=rule[group as keyof typeof rule] as number;
      const selection={rule:rule.code,group};
      return <div key={group}>
        <button className="qd-total" data-group={group} disabled={!n} onClick={()=>open(selection)}>
          <strong>{label}</strong><b>{count(n)}{n?" ›":""}</b></button>
        {reasons.map(([key,r])=><button className="qd-cause" key={key} title={r.action}
          onClick={()=>open({...selection,reason:key,by:"items"})}>
          <span>{r.label}</span><span>{count(r.count)} ›</span>
        </button>)}
      </div>;
    })}
  </div>;
}

export function OutcomeBar({rule,filter:f,update}:{rule:Rule;filter:Selection;update:Update}){
  const group=f.group||"hits";
  return <div className="qd-outcomes" aria-label="按判定结果查看">
    {Object.entries(outcomes).map(([key,label])=>{
      const value=rule[key as keyof Rule] as number;
      return <button key={key} data-group={key} aria-pressed={group===key}
        disabled={!value} onClick={()=>update({...reset,group:key})}>
        <span>{label} <b>{count(value)}</b></span><small>{hints[key]}</small>
      </button>;
    })}
  </div>;
}

export function Guidance({rule,info,filter:f,update}:{rule:Rule;info:Info;filter:Selection;update:Update}){
  const all=rule.reasons||{};
  const causes=sorted(info.reasons);
  const picked=f.reason&&all[f.reason];
  return <>
    {!!causes.length&&<section className="qd-tips" aria-label="判定原因及处理建议">
      <div className="gd-line"><strong>判定原因与处理建议</strong>
        {picked?<button className="btn-link" onClick={()=>update({...reset})}>查看本类全部原因</button>:
          <small>选择原因可单独核对</small>}</div>
      {causes.map(([key,n])=>{
        const reason=all[key];
        return <div key={key}>
          <button className="btn-link" aria-pressed={key===f.reason}
            onClick={()=>update({...reset,group:reason.group,reason:key===f.reason?undefined:key})}>
            {reason.label} <b>{count(n)} 条 ›</b></button>
          <span>{reason.action}</span>
        </div>;
      })}
    </section>}
    <div className="gd-line qd-views">
      <div className="gd-chips">{(Object.keys(views) as (keyof typeof views)[]).map(k=>
        <button key={k} aria-pressed={f.by===k} onClick={()=>update({by:k,
          item:k==="items"?undefined:f.item,patient:k==="records"?f.patient:undefined})}>{views[k]}</button>)}</div>
      <span>{count(info.records)} 条 · {count(info.items)} 项 · {count(info.patients)} 人
        {rule.domain!=="STUDY"&&" · "+count(info.events)+" 次就诊"}
        {!!info.independent&&" · 独立或归属待核 "+count(info.independent)+" 条"}</span>
    </div>
    {(f.item||f.patient||f.priorGroup)&&<div className="gd-buttons qd-path">
      {f.priorGroup&&<button className="btn-link" onClick={()=>update({priorGroup:undefined})}>上次{outcomes[f.priorGroup]} ×</button>}
      {f.item&&<button className="btn-link" onClick={()=>update({item:undefined,patient:undefined,by:"items"})}>
        {info.item?.name||"已选项目"} {info.item?.code} ×</button>}
      {f.patient&&<button className="btn-link" onClick={()=>update({patient:undefined,by:"patients"})}>
        {info.patient||"已选患者或独立资料"} ×</button>}
    </div>}
  </>;
}

export function Groups({s,rule,filter:f,update,results:p}:{s:Summary;rule:Rule;filter:Selection;update:Update;results:Results}){
  const items=f.by==="items";
  const denominator=p.breakdown!.records;
  const unitsView=items&&rule.code.startsWith("LAB-U");
  return <div className="qd-table">
    <small>{items?s.study?"按专题队列分组，点击查看患者。":rule.domain==="LIS"?"同一项目按原单位和来源批次分列，点击查看对应患者。":"按检查对象或原码分组，点击查看对应患者。":
      "按患者去重，同一患者的多次就诊可一起查看。独立资料和归属待核记录分列，不计入患者数。"}</small>
    <div className="qd-line gd-header"><span>{items?"检查项目与原码":"患者或独立资料"}</span>
      <span>记录数及占比</span><span>{items?"涉及患者":"涉及项目"}</span>
      <span>{unitsView?"原单位与 UCUM 对照":"判定原因"}</span><span>查看</span></div>
    {p.rows.map(b=>{
      if(!("key" in b))return null;
      const skipped=unitsView?Object.entries(b.reasons).reduce((n,[k,c])=>noMeasurement(k)?n+c:n,0):0;
      const u=unitsView&&skipped<b.count&&b.unitAssessment;
      const share=100*b.count/denominator;
      return <button className="qd-line" key={b.key}
        onClick={()=>update(items?{item:b.key,by:"patients"}:{patient:b.key,by:"records"})}>
        <span><strong>{b.name}</strong><small>{b.code}{b.batch&&Object.keys(s.sources).length>1&&" · "+s.sources[b.batch]?.name}</small></span>
        <span><b>{count(b.count)} 条</b>　{share<.1?"<0.1":share.toFixed(1)}%
          <i className="qd-bar"><i style={{width:share+"%"}}/></i></span>
        <span>{items?count(b.patients)+" 人":count(b.items)+" 项"}
          <small>{b.independent?"独立或待核 "+count(b.independent)+" 条":!s.study&&count(b.events)+" 次就诊"}</small></span>
        <span>{u?<>{b.unit?.trim()||"空"} → {u.state==="dimensionless"?"无量纲":u.code||units[u.state]}<Unit value={u}/>{!!skipped&&<small>另有 {count(skipped)} 条未作单位检查</small>}</>:
          sorted(b.reasons).map(([key,n])=><small key={key}>{rule.reasons?.[key]?.label} · {count(n)}</small>)}</span>
        <span className="gd-action">{items?"看患者":"看记录"} ›</span>
      </button>;
    })}
  </div>;
}

export function Contrast({s,rule,filter:f,comparison:c,update}:{s:Summary;rule:Rule;filter:Selection;comparison?:Comparison;update:Update}){
  const [show,toggle]=useState(!!f.compareId);
  const prior=s.history.filter(r=>!s.runId||r.id<s.runId);
  if(s.step==="project")return null;
  return <section className="qd-compare">
    <button className="btn-link" aria-expanded={show} onClick={()=>toggle(!show)}>
      {show?"收起对比":"治理前后对比"} {show?"↑":"↓"}</button>
    {show&&<>
      {rule.beforeHits!=null&&<p>本批同一记录按来源编码与当前目标码核算　<b>治理前命中 {count(rule.beforeHits)} → 治理后 {count(rule.hits)}</b>　已消除 {count(rule.resolved)} 条 · 新出现 {count(rule.introduced)} 条</p>}
      {rule.code.startsWith("LAB-U")&&<p>可在「项目分布」查看原单位和 UCUM 对照，原始数值及单位未改写。</p>}
      {prior.length?<div className="gd-buttons">
        <select aria-label="选择对比执行记录" value={f.compareId||""} onChange={e=>update({...reset,compareId:Number(e.target.value)||undefined})}>
          <option value="">选择更早的执行记录</option>
          {prior.map(r=><option value={r.id} key={r.id}>#{r.id} · {r.date} · {r.edition||"旧版"}</option>)}
        </select><span>对比 {s.runId?"执行 #"+s.runId:"当前重算"} · 整条规则，含全部来源</span>
      </div>:<small>{s.runId?"没有更早的留存。":"本批暂无执行留存。先执行并留存，治理后即可按同一批记录查看结果变化。"}</small>}
      {c?.note&&<p className="gd-caution">{c.note} {c.before&&"当时命中 "+count(c.before.hits)+" 条"}</p>}
      {c?.matrix&&<>
        <div className="qd-matrix"><span>之前 ↓ / 之后 →</span>{Object.entries(outcomes).map(([k,v])=><span key={k}>{v}</span>)}
          {Object.entries(outcomes).map(([from,v])=><div key={from}><strong>{v}</strong>{Object.keys(outcomes).map(to=>{
            const n=c.matrix?.[from]?.[to]||0;
            return <button key={to} disabled={!n} aria-label={v+" 转为 "+outcomes[to]+" "+n+" 条"}
              aria-pressed={f.priorGroup===from&&f.group===to} onClick={()=>update({...reset,group:to,priorGroup:from,by:"records",source:"",query:"",domain:""})}>
              {count(n)}</button>;
          })}</div>)}
        </div>
        <small>已逐条核对规则、记录和患者归属。点击交叉数量查看具体记录，跳过的结果不能作为已解决。</small>
      </>}
    </>}
  </section>;
}

type Origin={status:string;sourceType?:string;locator?:string;note:string;fields:{label:string;source:string;current:string}[]};
export function Original({s,id}:{s:Summary;id:string}){
  const [version,retry]=useState(0);
  const {value:v,error}=useEvidence<Origin>({...scope(s),view:"origin",row:id},version);
  if(error)return <p role="alert">{error} <button className="btn-link" onClick={()=>retry(version+1)}>重试</button></p>;
  if(!v)return <p role="status">正在核对脱敏原始记录…</p>;
  return <div className="qd-origin">
    <div className="gd-line"><strong>原始记录 · 脱敏核对</strong>
      <span>{v.sourceType} {v.locator} · {v.status==="verified"?"已核对原件":v.status==="partial"?"部分依据":"无法回查"}</span></div>
    <small>{v.note}</small>
    {!!v.fields.length&&<table><thead><tr><th>字段</th><th>来源</th><th>治理后</th></tr></thead>
      <tbody>{v.fields.map((f,i)=><tr key={i}><td>{f.label}</td><td>{f.source}</td><td>{f.current}</td></tr>)}</tbody></table>}
  </div>;
}
