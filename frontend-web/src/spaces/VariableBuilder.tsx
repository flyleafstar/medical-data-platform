import { useEffect, useRef, useState, type FormEvent } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { useFlow } from "./Flow";
import { toggle } from "./Scope";
import { label, standardLabel, StayNotice, type Item, type StayOptions } from "./StayCohort";
import { VariableGrid, type Grid } from "./VariableGrid";
import type { Cohort, LabGroup, VariablePlan, Version } from "./model";
import { department } from "../types/course";

type Choice={code:string;count:number;ambiguous?:number};
type Options=StayOptions&{treatment?:Choice[];diagnosis?:Choice[];followup?:Choice[];service?:Choice[]};
type Props={list:Cohort;version?:Version};
const metrics={first:"入院首次",baseline:"治疗前基线",after:"治疗后首次",delta:"变化量",pct:"变化率"};
const same=(a:Item,b:LabGroup)=>a.code===b.code&&a.unit===b.unit&&a.profile===b.profile;
const defaults={firstHours:24,beforeHours:24,afterHours:24,days:30,treatment:"",outcome:"",diagnosis:false};
function group({code,unit,loinc,profile}:Item,i:number):LabGroup{
  const key=loinc==="2345-7"?"glu":loinc==="2160-0"?"cr":"lab_"+(i+1);
  return {code,unit,profile,key:profile?"lab_"+(i+1):key,metrics:["first"]};
}

export function VariableBuilder(props:Props){
  const {p}=useFlow();
  const [options,set]=useState<Options>();
  const [error,warn]=useState("");
  const [attempt,retry]=useState(0);
  useEffect(()=>{
    let live=true;
    api.projects<Options>("preview-cohort",{projectId:p.id,token:p.token,view:"variable-options"})
      .then(x=>{if(live)set(x);}).catch(e=>{if(live)warn(errorMessage(e));});
    return ()=>{live=false;};
  },[attempt]);
  if(error)return <div role="alert">{error} <button className="btn btn-sm" onClick={()=>{warn("");retry(attempt+1);}}>重试</button></div>;
  if(!options)return <p role="status">正在核对可用的检验及事件来源…</p>;
  return <>
    <StayNotice options={options}/>
    {!!options.items.length&&<Editor {...props} options={options}/>}
  </>;
}

function Editor({list,version,options:o}:Props&{options:Options}){
  const {p,s,run,busy}=useFlow();
  const c=list.criteria;
  const [query,find]=useState("");
  const matches=(text:string)=>text.toLowerCase().includes(query.trim().toLowerCase());
  const [plan,set]=useState<VariablePlan>(()=>version?.selection.plan||{...defaults,
    labs:[group(o.items.find(x=>x.code===c.code&&x.unit===c.unit&&x.profile===c.profile)||o.items.find(x=>!x.profile)||o.items[0],0)]});
  const [preview,show]=useState<Grid&{proof:string}>();
  const result=useRef<HTMLElement>(null);
  const {labs,treatment}=plan;
  const tx=o.treatment?.find(t=>t.code===treatment);
  const example=["2345-7","2160-0"].flatMap(loinc=>o.items.filter(x=>!x.profile&&x.loinc===loinc&&x.unit==="mg/dL"&&
    x.code===(loinc==="2345-7"?"50931":"50912")));
  const available=o.items.find(x=>!labs.some(l=>same(x,l)));
  const {service,...wholeStay}=plan;
  const approved=!!s.scope?.variables?.includes("service");
  const departments=approved?o.service:undefined;
  const invalidService=!!service&&!departments?.some(item=>item.code===service);
  const body={projectId:p.id,token:p.token,cohortId:list.id,selection:{domain:"analysis",plan:service?plan:wholeStay}};
  function change(patch:Partial<VariablePlan>){
    show(undefined);set({...plan,...patch});
  }
  function edit(i:number,patch:Partial<LabGroup>){
    change({labs:labs.map((l,j)=>i===j?{...l,...patch}:l)});
  }
  function windowInput(k:"firstHours"|"beforeHours"|"afterHours"|"days",title:string){
    return <label>{title}<input type="number" min="1" max={k==="days"?3650:8760} required
      value={plan[k]||""} onChange={e=>change({[k]:Number(e.target.value)})}/></label>;
  }
  function build(e:FormEvent){
    e.preventDefault();show(undefined);
    if(invalidService)return;
    void run(async()=>{
      show(await api.projects<Grid&{proof:string}>("preview-extract",body));
      requestAnimationFrame(()=>result.current?.scrollIntoView({block:"start"}));
    });
  }
  const duplicate=new Set(labs.map(l=>l.key)).size!==labs.length;
  return <>
    <form className="sp-box sp-stack vr-editor" onSubmit={build}>
      <div className="sp-between"><h2>定义研究变量</h2>
        <input type="search" value={query} aria-label="筛选检验与治疗选项" placeholder="搜索检验、编码或治疗" onChange={e=>find(e.target.value)}/>
        {example.length===2&&o.treatment?.some(i=>i.code==="Insulin")&&!!o.diagnosis?.length&&o.followup&&
          <button type="button" className="btn btn-sm" onClick={()=>{find("");change({...defaults,treatment:"Insulin",diagnosis:true,
            outcome:"readmission",labs:example.map((x,i)=>({...group(x,i),metrics:Object.keys(metrics)}))});}}>填入公开样本示例</button>}
      </div>
      {query&&<p>匹配 {o.items.filter(x=>matches(label(x)+" "+x.loinc)).length} 个检验选项{o.treatment?"、"+o.treatment.filter(t=>matches(t.code)).length+" 个治疗选项":""}。在下拉框中选择，已选项保留。</p>}
      {version?.selection.plan&&<p>沿用 {version.name} · {version.versionTag} 的定义。预览将按当前名单和已复核资料重新计算。</p>}
      <div className="sp-grid">
        {windowInput("firstHours","入院首次 · 入院后小时数")}
        <label className="sp-wide">治疗起点 · 住院内首次明确执行
          <select disabled={!o.treatment?.length} value={treatment} onChange={e=>change({treatment:e.target.value,
            labs:e.target.value?labs:labs.map(l=>({...l,metrics:["first"]}))})}>
            <option value="">{!o.treatment?"未获批治疗执行":!o.treatment.length?"未找到已核验的执行时间":"不设治疗起点"}</option>
            {o.treatment?.filter(t=>t.code===treatment||matches(t.code)).map(t=><option key={t.code} value={t.code}>{t.code} · {t.count} 次住院有记录</option>)}
          </select>
        </label>
        {treatment&&<>{windowInput("beforeHours","基线 · 执行前小时数")}{windowInput("afterHours","复测 · 执行后小时数")}</>}
      </div>
      {tx&&<div className="sp-strip"><strong>项目内可核定首次执行　{tx.count-(tx.ambiguous||0)} / {tx.count} 次有记录的住院</strong>
        <span>{tx.ambiguous?tx.ambiguous+" 次时间并列或不完整，保留为空。":""}实际取值以入组名单为准。</span></div>}
      {treatment&&<p>取执行前末次和执行后首次有效值，不含执行当刻。变化量为后值减基线，变化率为变化量除以基线乘 100%。</p>}
      <div className="sp-row sp-divider">
        <label>采样时科室
          <select aria-label="采样时科室" value={invalidService?"unavailable":service||""}
            disabled={!invalidService&&!departments?.length} onChange={e=>change({service:e.target.value||undefined})}>
            {invalidService&&<option disabled value="unavailable">原限定已不可用，请重新选择</option>}
            <option value="">全住院 · 不限采样科室</option>
            {departments?.map(item=><option key={item.code} value={item.code}>{department(item.code)} · {item.count}</option>)}
          </select>
        </label>
        {invalidService?<p role="alert">请重新选择采样科室或明确改用全住院。</p>:
          <p>{!approved?"未获批在科与转科记录。":!departments?.length?"当前没有可核定的采样科室。":
          "仅限定检验，未命中的住院仍保留。治疗、诊断与随访不受影响。"}</p>}
      </div>
      <div className="sp-between sp-divider"><strong>检验项目 · 同项同单位</strong>
        <button type="button" className="btn btn-sm" disabled={!available||labs.length>=12}
          onClick={()=>available&&change({labs:[...labs,group(available,labs.length)]})}>添加检验</button>
      </div>
      {labs.map((lab,i)=><div key={i} className="vr-lab">
        <div className="sp-row">
          <label className="sp-grow">检验与单位 {i+1}
            <select required value={o.items.findIndex(x=>same(x,lab))} onChange={e=>{
              const x=o.items[Number(e.target.value)];edit(i,{...group(x,i),metrics:lab.metrics});
            }}>
              <option value="" disabled>请选择已核验检验</option>
              {o.items.map((x,j)=>(same(x,lab)||matches(label(x)+" "+x.loinc))&&<option key={j} value={j} disabled={labs.some((l,n)=>n!==i&&same(x,l))}>
                {label(x)}{x.loinc?" · "+standardLabel(x.loinc):""}</option>)}
            </select>
          </label>
          <label>统计列前缀 {i+1}<input required value={lab.key} maxLength={24} pattern="[a-z][a-z0-9_]{0,23}"
            title="以小写字母开头，仅用小写字母、数字或下划线" onChange={e=>edit(i,{key:e.target.value})}/></label>
          {labs.length>1&&<button type="button" className="btn" onClick={()=>change({labs:labs.filter(l=>l!==lab)})}>移除</button>}
        </div>
        <div className="sp-row">{Object.entries(metrics).map(([k,name])=><label className="sp-check" key={k}>
          <input type="checkbox" checked={lab.metrics.includes(k)} disabled={!treatment&&k!=="first"}
            onChange={()=>edit(i,{metrics:toggle(lab.metrics,k)})}/>{name}</label>)}</div>
      </div>)}
      {duplicate&&<p className="sp-warn">请为每组检验使用不同的统计列前缀。</p>}
      {labs.some(l=>!l.metrics.length)&&<p className="sp-warn">每项检验至少选择一种取值。</p>}
      <div className="sp-grid sp-divider">
        <div><label className="sp-check"><input type="checkbox" disabled={!o.diagnosis?.length} checked={plan.diagnosis}
          onChange={e=>change({diagnosis:e.target.checked})}/>出院主诊断</label>
          <p>{!o.diagnosis?"未获批出院主诊断":!o.diagnosis.length?"未找到可用主诊断":"保留原始编码与体系"}</p></div>
        <label>随访结局<select disabled={!o.followup} value={plan.outcome} onChange={e=>change({outcome:e.target.value})}>
          <option value="">{o.followup?"不纳入随访":"未获批随访与再住院"}</option>
          {o.followup&&<option value="readmission">项目内首次再住院</option>}
          {o.followup?.map(x=><option key={x.code} value={"event:"+x.code}>{x.code} · 末次登记</option>)}
        </select></label>
        {plan.outcome&&windowInput("days","出院后随访天数")}
      </div>
      {plan.outcome&&<p>{plan.outcome==="readmission"?"观察到再住院记 1，未观察到保留为空。":"取末次明确登记的 0 或 1，未登记保留为空。"}</p>}
      {(!o.treatment||!o.diagnosis||!o.followup)&&<p>补充来源需在项目申请时单独勾选并获批。当前可用已批准的字段构建研究表。</p>}
      <div className="sp-between">
        <span>预计 {labs.reduce((n,l)=>n+l.metrics.length,0)+Number(!!treatment)+(plan.diagnosis?2:0)+(plan.outcome?2:0)} 个变量 · 另含患者和事件代号</span>
        <button className="btn btn-primary" disabled={invalidService||duplicate||labs.some(l=>!l.metrics.length)}>{busy&&!preview?"正在计算…":"预览研究表"}</button>
      </div>
    </form>
    {preview&&!invalidService&&<section className="sp-box sp-stack vr-preview" ref={result}>
      <h2>研究表预览 · {service?"采样时科室 "+department(service):"全住院"}</h2>
      <VariableGrid initial={preview} body={{...body,proof:preview.proof}}/>
      <form className="sp-row sp-divider" onSubmit={e=>{
        e.preventDefault();
        const form=Object.fromEntries(new FormData(e.currentTarget));
        void run(()=>api.projects("freeze",{...body,...form,preview:preview.proof,confirm:true}),"研究表已冻结，等待独立发布","versions");
      }}>
        <label className="sp-grow">数据集名称<input required name="name" defaultValue={(list.name+" · 研究表").slice(0,80)} maxLength={80}/></label>
        <label>版本号<input required name="versionTag" maxLength={32} placeholder="如 v1.0"/></label>
        <button className="btn btn-primary">冻结全部 {preview.count} 行</button>
      </form>
    </section>}
  </>;
}
