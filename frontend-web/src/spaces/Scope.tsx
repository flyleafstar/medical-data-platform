import { useState } from "react";
import { domains, fields, type Scope, type Schema } from "./model";

export function toggle(list:string[],id:string){
  return list.includes(id)?list.filter(v=>v!==id):[...list,id];
}

export function Fields({allowed,value,onChange}:{allowed:string[]; value:string[]; onChange:(names:string[])=>void}){
  return <div className="sp-fields">{allowed.map(f=><label key={f} title={f}>
    <input type="checkbox" checked={value.includes(f)} onChange={()=>onChange(toggle(value,f))}/>{fields[f]||f}
  </label>)}</div>;
}

export const empty:Scope={fields:{},start:"",end:"",department:""};

export function ScopeEditor({schema,value,onChange}:{schema:Schema; value:Scope; onChange:(v:Scope)=>void}){
  const [domain,select]=useState(Object.keys(value.fields)[0]||"labs");
  const list=value.fields[domain]||[];
  const study=domain==="study";
  const common=schema[domain].filter(f=>f!=="pixelCopyId");
  const all=common.every(f=>list.includes(f));
  function update(names:string[]){
    const next={...value.fields};
    if(names.length) next[domain]=names;
    else delete next[domain];
    onChange({...value,fields:next});
  }
  return <div className="sp-stack">
    <div className="sp-row">
      {Object.keys(schema).map(k=><button type="button" key={k} className="sp-filter" aria-pressed={k===domain}
        disabled={k==="study"?Object.keys(value.fields).some(d=>d!=="study"):!!value.fields.study}
        onClick={()=>select(k)}>{domains[k]} {value.fields[k]?.length||""}</button>)}
    </div>
    <div className="sp-between">
      <strong>申请使用的字段 · {domains[domain]}</strong>
      <button type="button" className="btn btn-sm" onClick={()=>update(all?[]:common)}>
        {all?"清空本类":domain==="images"?"全选影像目录":"全选本类"}</button>
    </div>
    <Fields allowed={schema[domain]} value={list} onChange={update}/>
    {domain==="images"&&<p>如需交付脱敏 PNG，须单独勾选副本字段。原始 DICOM 不随科研版本导出。</p>}
    {study?<p>全病程专题单独立项，按研究队列取数。切换数据类型前请清空已选字段。</p>:
      <div className="sp-grid">
        <label>限定科室<input value={value.department} placeholder="不限定" maxLength={80} onChange={e=>onChange({...value,department:e.target.value})}/></label>
        <label>记录起始日<input type="date" value={value.start} onChange={e=>onChange({...value,start:e.target.value})}/></label>
        <label>记录截止日<input type="date" value={value.end} onChange={e=>onChange({...value,end:e.target.value})}/></label>
      </div>}
    <p>只允许用获批字段筛选和取数。日期采用脱敏后的数据时间，不填表示不限定。</p>
  </div>;
}

export function ScopeSummary({scope:s}:{scope:Scope}){
  return <>
    {!s.fields.study && <p>{s.department||"不限科室"} · {s.start||"最早记录"} 至 {s.end||"最晚记录"}</p>}
    {Object.entries(s.fields).map(([d,names])=><p key={d}><strong>{domains[d]}</strong>　{names.map(n=>fields[n]||n).join("、")}</p>)}
  </>;
}
