import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import type { Term } from "../pages/GovernancePage";
import { WorkDrawer } from "./WorkDrawer";
import { Evidence, type DictionaryValue } from "./Terminology";
import { Pager } from "./RecordBrowser";

export const actions = {MAP:"核对映射", HOLD:"找出缺口", UNIT:"检查单位", DEVICE:"核对设备类型", REUSE:"复用项目映射", LEARN:"核对院内换码"};
const state = {READY:"可送审", HOLD:"待核实", INFO:"仅供参考", ACTIVE:"已生效", PENDING:"待复核"};
const specimens:Record<string,string>={"Ser/Plas":"血清或血浆", Bld:"全血", Urine:"尿液"};
const count = (n:number)=>n.toLocaleString("zh-CN");
export type Rule = {action:keyof typeof actions; concept:string; unit:string; specimen:string; editionId:string};
export type Preset = {id:number;name:string;author:string;created:string;rule:Rule};
type Item = {key:string; state:keyof typeof state; count:number; code:string; reason:string};
type Trial = {items:Item[]; matched:number; ready:number; excluded:number; proof:string; totals:Partial<Record<Item["state"],number>>};
type Model = {mode:"local"|"external"|"off"; model:string; host?:string; dailyLimit?:number; remaining?:number};
export type RunSummary={id:number;author:string;created:string;model:string;submitted?:string;total:number;waiting:number};
export type Learned = {key:string;proof:string;source:string;feed:string;approvals:number[];paused:boolean;
  conflict:boolean;reason:string;ready:string[];applied:string[]};
export type Features = {presets?:Preset[];vocabulary?:Learned[];runs?:RunSummary[]; retired?:Term[]; model?:Model; units:number; aliases:number; omop:number; modalities:number;
  concepts:string[]; unitCodes:string[]; recent:Rule[]};
type Suggestion = DictionaryValue & {adviceId:number};
type Advice = {remaining?:number; status:string; message:string; called:boolean; code?:string; rule?:Rule; options?:number; suggestion?:Suggestion};
type Book = {id:string; domain:string; available:boolean};
const blank:Rule={action:"MAP",concept:"",unit:"",specimen:"",editionId:""};
export const describe=(r:Rule)=>[actions[r.action],r.concept,specimens[r.specimen],r.unit,r.editionId].filter(Boolean).join(" · ");

export function NextMapping({rows,local,inspect,plan}:{rows:Term[];local:boolean;inspect:(t:Term)=>void;plan:(r:Term[])=>void}){
  const todo=rows.filter(t=>!t.active&&!t.pending&&!t.native).sort((a,b)=>b.count-a.count);
  const alias=local&&todo.find(t=>t.alternatives);
  const matched=todo.filter(t=>t.candidate?.editionId&&!t.history.length);
  const gap=todo.find(t=>t.assessment&&!t.candidate)||todo.find(t=>t.warning||t.caution);
  if(!alias&&!matched.length&&!gap)return null;
  const first=alias||(!matched.length&&gap);
  const batch=matched.slice(0,1000);
  return <div className="rb-line mp-next">
    {first?<><div><strong>{alias?"建议核对别名":"建议先补依据"}　{first.rawName} · {count(first.count)} 条</strong>
        <small>{alias?`标本、单位和方法相同的词条有 ${first.alternatives} 个，可让本机模型比较。`:first.assessment?.reason||first.warning||first.caution}</small></div>
      <button className="btn btn-sm" onClick={()=>inspect(first)}>查看这项</button></>:
    <><div><strong>优先试跑 {batch.length} 项已有词典候选的映射</strong>
      <small>按记录数排序，涉及 {count(batch.reduce((n,t)=>n+t.count,0))} 条源记录。可逐项核对后再送审。</small></div>
      <button className="btn btn-sm" onClick={()=>plan(batch)}>查看建议范围</button></>}
  </div>;
}

export function EvidenceLinks({term:t,model,preview,budget}:{term:Term;model?:Model;budget:(n:number)=>void;preview:(e:Suggestion & {basis:string})=>void}){
  const [advice,set]=useState<Advice>();
  const [busy,wait]=useState(false);
  const [err,warn]=useState("");
  const [basis,explain]=useState("");
  const remote=model?.mode==="external";
  const discover=model?.mode==="local"&&!!t.alternatives&&!t.active&&!t.pending;
  const comparison=t.domain==="MEASUREMENT_LIS"&&model&&model.mode!=="off"&&(discover||!!t.candidate?.editionId);
  async function ask(){
    wait(true);warn("");set(undefined);explain("");
    try {
      const reply=await api.data<Advice>("standards/assist",{key:t.key,revision:t.revision,confirmed:remote||discover});
      set(reply);
      if(reply.remaining!==undefined)budget(reply.remaining);
    }
    catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <>
    {t.ucum&&<p>单位写法　UCUM · <strong>{t.ucum}</strong>　保留原始单位和数值</p>}
    {t.modality&&<p>DICOM 设备类型　{t.localCode} · {t.modality}，检查协议请另行核对。</p>}
    {t.omop&&<p>历史参考　OMOP {t.omop.id} · LOINC {t.omop.loinc} {t.omop.version&&"("+t.omop.version+")"}
      <small>MIT-LCP · {t.omop.source}　仅供追溯，不写入结果。</small></p>}
    {t.caution&&<p className="rb-warn">{t.caution}{t.options?.length?"。相关词条 "+t.options.join("、"):""}</p>}
    {comparison&&<div className="rb-box">
      <div className="rb-links"><button type="button" className="btn btn-sm" disabled={busy||model.remaining===0} onClick={ask}>
        {busy?"正在核对…":remote?"同意发送标准词条并比对":discover?"用本机模型查找别名":"AI 比对候选"}</button>
        <small>{remote?"外部接口":"本机模型"} · {model.model}</small></div>
      {remote&&<p>{model.host} · 今日项目剩余 {model.remaining} / {model.dailyLimit} 次，失败也计入次数。</p>}
      <small>{discover?`只在本机比较检验名称和 ${t.alternatives} 个同标本、同单位、同方法的词条。`:remote?"只发送词典中的名称、标本、单位、方法和备选项。":"仅比较词典候选。"}不发送患者记录。</small>
      {err&&<p role="alert">{err}</p>}
      {advice&&<p role="status" className={advice.status==="HOLD"?"rb-warn":""}>{advice.code} {advice.message}{advice.options?"（"+advice.options+" 个候选）":""}</p>}
      {advice?.suggestion&&<div className="rb-form">
        <strong>{advice.suggestion.stdName}</strong><Evidence value={advice.suggestion}/>
        <label>独立核对依据<textarea maxLength={300} value={basis} onChange={e=>explain(e.target.value)}
          placeholder="填写院内词典版本、检验目录或科室核对记录，至少 8 字"/></label>
        <button type="button" className="btn" disabled={basis.trim().length<8} onClick={()=>preview({...advice.suggestion!,basis})}>预览别名映射</button>
      </div>}
    </div>}
  </>;
}

type Props={initial?:Preset;features:Features; rows:Term[]; reuse?:boolean; close:()=>void; submitted:(n:number)=>Promise<void>;
  presets:(items:Preset[])=>void};
export function MappingLab({initial,features:f,rows,reuse,close,submitted,presets}:Props){
  const learn=rows.every(t=>t.knowledge?.state==="LEARNED");
  const [rule,set]=useState<Rule>(initial?.rule||{...blank,action:learn?"LEARN":reuse?"REUSE":"MAP"});
  const [preset,choose]=useState<Preset|undefined>(initial);
  const [name,title]=useState("");
  const [retiring,confirm]=useState(false);
  const [books,load]=useState<Book[]>([]);
  const [text,input]=useState("");
  const [trial,show]=useState<Trial>();
  const [dirty,changed]=useState(false);
  const [note,tell]=useState("");
  const [err,warn]=useState("");
  const [busy,wait]=useState("");
  const [filter,pick]=useState("");
  const [page,go]=useState(1);
  useEffect(()=>{
    api.data<Book[]>("standards/editions").then(list=>load(list.filter(b=>b.available&&["CONDITION","PROCEDURE"].includes(b.domain))))
      .catch(e=>warn(errorMessage(e)));
  },[]);
  const local=f.model?.mode==="local";
  const keys=rows.map(t=>t.key);
  const byKey=new Map(rows.map(t=>[t.key,t]));
  const items=trial?.items.filter(t=>!filter||t.state===filter)||[];
  const size=8;
  const has=(domain:string)=>rows.some(t=>t.domain===domain);
  const labs=has("MEASUREMENT_LIS")&&rule.action!=="DEVICE"&&!rule.editionId;
  const mixed=has("CONDITION")||has("PROCEDURE");
  const applicable=(r:Rule)=>r.editionId?books.some(b=>b.id===r.editionId&&has(b.domain)):
    r.action==="LEARN"?rows.some(t=>t.knowledge?.state==="LEARNED"):r.action==="REUSE"?rows.some(t=>t.knowledge):r.action==="DEVICE"?has("PACS_PROTOCOL"):r.action==="UNIT"||r.concept||r.unit||r.specimen?has("MEASUREMENT_LIS"):true;
  const recent=f.recent.filter(applicable);
  function change(next:Partial<Rule>, saved?:Preset){
    choose(saved);title("");confirm(false);
    set({...rule,...next}); input("");changed(false);show(undefined);go(1);pick("");warn("");tell("");
  }
  async function manage(){
    wait("preset");warn("");
    try{
      const list=await api.data<Preset[]>("standards/presets",preset?{retire:preset.id}:{name,proof:trial?.proof});
      presets(list);
      if(preset)change(blank);
      else {change(rule,list[0]);tell("保存成功。重新试跑后可引用这份规则。");}
    }catch(e){warn(errorMessage(e));}finally{wait("");}
  }
  async function run(action:"draft"|"trial"|"submit"){
    wait(action); warn("");tell("");
    try {
      if(action==="draft"){
        show(undefined);
        const a=await api.data<Advice>("standards/assist",{instruction:text});
        if(!a.rule)warn(a.message);
        else if(!applicable(a.rule))warn("当前筛选范围没有对应类型，请切换后重试。");
        else{change(a.rule);input(text);tell(a.message);}
      } else if(action==="trial"){
        show(undefined);go(1);pick("");
        show(await api.data<Trial>("standards/trial",{keys,rule,presetId:preset?.id}));
      } else if(trial?.ready){
        const v=await api.data<{rows:number}>("standards/submit",{plan:{rule,keys,presetId:preset?.id,proof:trial.proof}});
        await submitted(v.rows);
      }
    } catch(e){warn(errorMessage(e));} finally{wait("");}
  }
  return <WorkDrawer title="映射规则试跑" close={close} busy={!!busy}>
    <p>当前筛选的 {count(keys.length)} 个词条 · {count(rows.reduce((n,t)=>n+t.count,0))} 条源记录</p>
    <fieldset className="mp-controls rb-form" disabled={!!busy}>
      {!!f.presets?.length&&<label>项目映射规则
        <select value={preset?.id||""} onChange={e=>{
          const p=f.presets?.find(t=>t.id===Number(e.target.value));change(p?.rule||blank,p);
        }}>
          <option value="">自定义条件</option>
          {f.presets.map(p=><option key={p.id} value={p.id}>{p.name} · {describe(p.rule)}</option>)}
        </select></label>}
      {preset&&<div className="rb-box"><strong>#{preset.id} · {preset.author} · {preset.created.slice(0,10)}</strong>
        <p>{applicable(preset.rule)?"仅复用条件，按当前筛选范围重新计算。":"当前范围或词库不适用，请切换后重试。"}</p>
        {retiring?<div className="rb-links"><button className="btn" onClick={manage}>确认停用此模板</button>
          <button className="btn-link" onClick={()=>confirm(false)}>取消</button></div>:
          <button className="btn-link" onClick={()=>confirm(true)}>停用模板，保留历史</button>}</div>}
      {rule.action==="LEARN"?<div className="rb-box">仅核对原码不同的院内词条。请逐项核实新旧原码、接口和检验条件，再交由另一人审批。</div>:
      rule.action==="REUSE"?<div className="rb-box">仅核对本项目同源的跨批候选。会重新核实词库版本和来源，保留原审批编号，试跑后可另行送审。</div>:local?<div className="rb-box">
        <label>用一句话起草条件<input value={text} maxLength={140} placeholder="例如，只看葡萄糖，单位 mg/dL，试跑映射"
          onChange={e=>{input(e.target.value);changed(!!e.target.value.trim());show(undefined);tell("");warn("");}}/></label>
        <div className="rb-links"><button className="btn btn-sm" disabled={!text.trim()} onClick={()=>run("draft")}>
          {busy==="draft"?"正在起草…":"AI 起草规则"}</button><small>本机 · {f.model?.model}</small></div>
        <small>仅输入一个检验项目及其条件，或要求检查单位、设备类型。请勿填写患者信息。</small>

      </div>:<small>{f.model?.mode==="external"?"外部模型只在单条详情中比对公开词条，不接收中文指令。":"未启用模型，可直接选择试跑条件。"}</small>}
      {note&&<p role="status">{note}</p>}
      {recent.length>0&&<label>最近试跑的规则<select value="" onChange={e=>change(recent[Number(e.target.value)])}>
        <option value="" disabled>选择规则，在当前范围重新计算</option>
        {recent.map((r,i)=><option key={i} value={i}>{describe(r)}</option>)}
      </select></label>}
      <div className="rb-grid">
        <label>试跑动作<select value={rule.action} onChange={e=>change({...blank,action:e.target.value as Rule["action"]})}>
          {Object.entries(actions).map(([v,n])=><option key={v} disabled={!applicable({...blank,action:v as Rule["action"]})} value={v}>{n}</option>)}</select></label>
        {mixed&&["MAP","HOLD"].includes(rule.action)&&<label>诊断或手术版本<select value={rule.editionId}
          onChange={e=>change({...blank,action:rule.action,editionId:e.target.value})}>
          <option value="">不指定，保留待核实</option>
          {books.filter(b=>has(b.domain)).map(b=><option key={b.id}>{b.id}</option>)}</select></label>}
        {labs&&<>
          <label>检验项目<select value={rule.concept} onChange={e=>change({concept:e.target.value})}>
            <option value="">不限项目</option>{f.concepts.map(v=><option key={v}>{v}</option>)}</select></label>
          <label>单位写法（UCUM）<select value={rule.unit} onChange={e=>change({unit:e.target.value})}>
            <option value="">不限单位</option>{f.unitCodes.map(v=><option key={v}>{v}</option>)}</select></label>
          <label>标本类别<select value={rule.specimen} onChange={e=>change({specimen:e.target.value})}>
            <option value="">不限标本</option>{Object.entries(specimens).map(([v,n])=><option value={v} key={v}>{n}</option>)}</select></label>
        </>}
      </div>
      <small>{rule.editionId?"只核对指定版本中编码和名称均相同的有效单码。":rule.action==="DEVICE"?"设备类型与本院检查协议分开核对。":
        labs?"不换算数值。血清和血浆同属 Ser/Plas。只有通过核对的映射候选能送审。":"明确指定词典版本后可核对编码。"}</small>
      <div className="rb-links"><button className="btn btn-primary" disabled={dirty||!!preset&&!applicable(rule)} onClick={()=>run("trial")}>{busy==="trial"?"试跑中…":"试跑当前规则"}</button>
        <button className="btn-link" onClick={()=>{input("");change(blank);}}>重置</button></div>
    </fieldset>
    {err&&<p role="alert">{err}</p>}
    {trial&&<>
      <div className="mp-result" role="status"><strong>{describe(rule)}</strong>
        <p>命中 {count(trial.matched)} 条 · 条件外 {count(trial.excluded)} 条 · 可送审 {count(trial.totals.READY||0)} 条</p>
        <small>仅试算，未更改任何映射。</small></div>
      <div className="rb-links">
        <select className="mp-select" aria-label="试跑结果" value={filter} onChange={e=>{pick(e.target.value);go(1);}}>
          <option value="">全部 {trial.items.length} 项</option>
          {Object.entries(state).map(([k,v])=>trial.totals[k as Item["state"]]&&<option key={k} value={k}>{v} · {count(trial.totals[k as Item["state"]]!)} 条</option>)}
        </select>
        <Pager total={items.length} page={page} size={size} go={go}/>
      </div>
      {items.slice((page-1)*size,page*size).map(i=>{
        const t=byKey.get(i.key)!;
        return <div className="rb-history" key={i.key}><strong>{t.localCode} {t.rawName} {t.unit} · {state[i.state]}</strong>
          <p>{i.code&&i.state!=="HOLD"&&i.code+" · "}{count(i.count)} 条　{i.reason}</p>
          <small>{t.batchId}</small></div>;
      })}
      {f.presets&&!preset&&<details className="rb-box"><summary>保存为项目映射规则</summary>
        <p>只保存条件。新批次仍需试跑和复核，请勿在名称中填写患者信息。</p>
        <div className="rb-links"><input value={name} aria-label="映射规则名称" placeholder="规则名称" maxLength={60} onChange={e=>title(e.target.value)}/>
          <button className="btn" disabled={!!busy||name.trim().length<2} onClick={manage}>保存规则模板</button></div>
      </details>}
      {trial.ready>0&&<button className="btn btn-primary" disabled={!!busy} onClick={()=>run("submit")}>
        提交全部 {trial.ready} 项候选，等待独立复核</button>}
    </>}
  </WorkDrawer>;
}
