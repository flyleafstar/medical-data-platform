import { useMemo, useState } from "react";
import type { Patient, Source, Value } from "../../types/oncology";
import { display, eventTitle, fieldLabel, termName } from "./terms";
import "../../styles/evidence.css";

type Entry = {day:number; group:string; index:number; row:Value[]};
type Props = {patient:Patient;source:Source;focus?:string|null;frozen?:boolean};
const day=(v:number)=>(v>0?"+":"")+v+" 天";
const verdict:Record<string,string>={Y:"提示进展",N:"未提示进展",Indeterminate:"无法确定"};
const kind=(r:Entry)=>String(r.row[2]||"检查类型未提供");

function Result({entry:r,source}:{entry:Entry;source:Source}){
  const {row:v,group:k}=r;
  if(k==="progression")return <span className="ev-result"><b>{display(v[2],"PROCEDURE_TYPE")}</b>
    <span data-value={v[1]}>{verdict[String(v[1])]||display(v[1])}</span></span>;
  if(k==="treatment")return <span>{display(v[3],"AGENT")} · {termName(v[2],"SUBTYPE")}
    {v[1]!=null&&" 至 "+day(Number(v[1]))}</span>;
  const keys=source.schema[k].fields;
  const values=v.slice(1).flatMap((x,i)=>x==null||keys[i+1].includes("PROBABILITY")?[]:[termName(x,keys[i+1])]);
  return <span>{values.join(" · ")||"来源未填写"}</span>;
}

export function EventSource({entry,source,frozen}:{entry:Entry;source:Source;frozen?:boolean}){
  const {group,index,row}=entry;
  const filename="data_timeline_"+group+".txt";
  const file=!frozen&&source.study==="msk"&&source.manifest.find(m=>m.relativePath.split("/").pop()===filename);
  return <details className="ev-source">
    <summary>第 {index+1} 条 · 查看依据</summary>
    <p>{source.name} · {eventTitle(group,source.schema[group].title)} · 患者内本类记录序号 {index+1}</p>
    {file&&<p>来源表 {filename}</p>}
    {frozen?<p>依据来自数据集内容快照</p>:source.manifest.length>0&&<p>接入批次 {source.batch}</p>}
    <dl>{source.schema[group].fields.map((key,i)=><div key={key}>
      <dt>{fieldLabel(key)} <small>{key==="DAY"?"START_DATE":key}</small></dt>
      <dd>{key==="DAY"?day(Number(row[i])):display(row[i],key)}{row[i]!=null&&display(row[i],key)!==String(row[i])&&
        !display(row[i],key).includes(String(row[i]))&&<small>　原值 {row[i]}</small>}</dd>
    </div>)}</dl>
  </details>;
}

function Interval({drug,assessments,source,jump}:{drug:Entry;assessments:Entry[];source:Source;jump:(d:number)=>void}){
  const stop=drug.row[1];
  if(stop==null)return <small>未记录结束日，无法按用药时段归集评估。</small>;
  const rows=assessments.filter(r=>r.day>=drug.day&&r.day<=Number(stop));
  const days=Array.from(new Set(rows.map(r=>r.day)));
  if(!days.length)return <small>此时段内无可见影像评估。</small>;
  return <details className="ev-interval">
    <summary>用药时段内 · {days.length} 个评估日 · {rows.length} 条检查记录</summary>
    <small>按起止日筛选，重叠时段可含同一次评估。仅供时间对照。</small>
    <div>{days.map(d=><button type="button" className="ev-date" key={d} onClick={()=>jump(d)}>
      <b>{day(d)}</b><span className="ev-results">{rows.filter(r=>r.day===d).map(r=>
        <Result key={r.index} entry={r} source={source}/>)}</span><small>核对 →</small>
    </button>)}</div>
  </details>;
}

export function Evidence({patient,source,focus,frozen}:Props){
  const groups=Object.keys(patient.events).filter(k=>patient.events[k].length);
  const entries=useMemo(()=>groups.flatMap(group=>patient.events[group].map((row,index)=>({
    day:Number(row[0]),group,index,row}))).sort((a,b)=>a.day-b.day),[patient]);
  const start=entries.find(r=>r.group+"."+r.index===focus);
  const [group,pick]=useState(start?.group||(["progression","treatment","diagnosis"].find(k=>groups.includes(k))??groups[0]));
  const [chosen,choose]=useState(start?.day);
  const [origin,remember]=useState<{group:string;date:number}>();
  if(!groups.length)return <p className="onc-caption">当前范围没有可核对的时间记录。</p>;
  const items=entries.filter(r=>r.group===group);
  const days=Array.from(new Set(items.map(v=>v.day)));
  const date=chosen!=null&&days.includes(chosen)?chosen:days[days.length-1];
  const today=items.filter(r=>r.day===date);
  const other=entries.filter(r=>r.day===date&&r.group!==group);
  const at=days.indexOf(date);
  const offset=Math.max(0,Math.min(at-2,days.length-5));
  const assessments=group==="progression";
  const firstDrug=patient.course?.drugDay;
  const history=items.filter(r=>r.day<date);
  const previous=assessments?Array.from(new Set(today.filter(r=>r.row[2]).map(kind))).flatMap(type=>{
    const rows=history.filter(r=>kind(r)===type);
    return rows.filter(r=>r.day===rows[rows.length-1]?.day);
  }):[];
  const medications=assessments?entries.filter(r=>r.group==="treatment"&&r.day<=date&&
    r.row[1]!=null&&date<=Number(r.row[1])):[];
  const label=(k:string)=>eventTitle(k,source.schema[k].title);
  const switchTo=(k:string,d?:number)=>{
    remember(d==null?undefined:{group,date});
    pick(k);choose(d);
  };
  const checks=assessments?[]:entries.filter(r=>r.group==="progression");
  const before=checks.slice().reverse().find(r=>r.day<date);
  const next=checks.find(r=>r.day>date);
  const sameDate=assessments&&new Set(today.map(r=>r.row[1])).size>1;
  const shortcut=assessments?days.find(d=>new Set(items.filter(r=>r.day===d).map(r=>r.row[1])).size>1):undefined;
  const after=firstDrug==null?undefined:days.find(d=>d>firstDrug);
  return <section className="ev-course" aria-label="逐次检查与依据">
    <div className="ev-title">
      <div><h3>{assessments?"历次影像评估":label(group)}</h3>
        <span>{days.length} 个{assessments?"评估日":"记录日"} · {items.length} 条记录</span></div>
      <select aria-label="选择核对环节" value={group} onChange={e=>switchTo(e.target.value)}>
        {groups.map(k=><option key={k} value={k}>{label(k)}（{patient.events[k].length}）</option>)}
      </select>
    </div>
    <div className="ev-switch">{["diagnosis","surgery","treatment","radiation","progression"].filter(k=>groups.includes(k))
      .map(k=><button key={k} type="button" aria-pressed={group===k} onClick={()=>switchTo(k)}>
        {({diagnosis:"诊断",surgery:"手术与取样",treatment:"用药",radiation:"放疗",progression:"影像评估"} as Record<string,string>)[k]}
        <small>{patient.events[k].length}</small></button>)}</div>
    <div className="ev-dates">
      <div className="ev-date"><span>相对日</span><span>{assessments?"检查与进展标签":"来源记录"}</span><span>间隔</span></div>
      {days.slice(offset,offset+5).map((d,i)=><button key={d} type="button" className="ev-date" aria-pressed={date===d} onClick={()=>choose(d)}>
        <b>{day(d)}</b><span className="ev-results">{items.filter(r=>r.day===d).map(r=>
          <Result key={r.index} entry={r} source={source}/>)}</span><small>{offset+i?d-days[offset+i-1]+" 天":"—"}</small>
      </button>)}
    </div>
    <div className="ev-tools">
      <button type="button" className="btn btn-sm" disabled={!at} onClick={()=>choose(days[at-1])}>上一次</button>
      <select aria-label="定位记录日" value={date} onChange={e=>choose(Number(e.target.value))}>
        {days.map((d,i)=><option key={d} value={d}>第 {i+1} / {days.length} · {day(d)}</option>)}
      </select>
      <button type="button" className="btn btn-sm" disabled={at===days.length-1} onClick={()=>choose(days[at+1])}>下一次</button>
      {assessments&&after!=null&&<button type="button" className="btn-link" onClick={()=>choose(after)}>首次用药后</button>}
      {assessments&&shortcut!=null&&<button type="button" className="btn-link" onClick={()=>choose(shortcut)}>同日标签不一</button>}
    </div>
    <div className="ev-context" key={group+date} aria-live="polite">
      <div className="ev-title"><h3>{day(date)} · {label(group)}</h3>
        {origin&&<button className="btn-link" type="button" onClick={()=>{pick(origin.group);choose(origin.date);remember(undefined);}}>
          ← 返回 {day(origin.date)} · {label(origin.group)}</button>}
        {sameDate&&<b className="ev-warn">同日标签不一，逐条保留</b>}</div>
      {today.map(r=><div key={r.index} className="ev-trace"><Result entry={r} source={source}/>
        <EventSource entry={r} source={source} frozen={frozen}/>
        {group==="treatment"&&<Interval drug={r} assessments={checks} source={source} jump={d=>switchTo("progression",d)}/>}
      </div>)}
      {(before||next)&&<div className="ev-prior"><b>相邻影像评估</b>
        {before&&<button className="btn-link" type="button" onClick={()=>switchTo("progression",before.day)}>
          前 {date-before.day} 天 · {day(before.day)} →</button>}
        {next&&<button className="btn-link" type="button" onClick={()=>switchTo("progression",next.day)}>
          后 {next.day-date} 天 · {day(next.day)} →</button>}
      </div>}
      {assessments&&<div className="ev-prior"><b>上一次同类检查</b>
        {previous.map(r=><button type="button" className="btn-link" key={r.index} onClick={()=>choose(r.day)}>
          {day(r.day)}　<Result entry={r} source={source}/> · 间隔 {date-r.day} 天 →</button>)}
        {!previous.length&&"暂无可比记录"}</div>}
      {assessments&&firstDrug!=null&&<div className="ev-prior">
        <b>相对诊断后首次用药</b>{date===firstDrug?"同日":(date>firstDrug?"后 ":"前 ")+Math.abs(date-firstDrug)+" 天"}
        {!!medications.length&&<><b>覆盖当日的用药记录</b>
          {medications.map(r=><button type="button" className="btn-link" key={r.index} onClick={()=>switchTo("treatment",r.day)}>
            {display(r.row[3],"AGENT")} · {day(r.day)} 至 {day(Number(r.row[1]))} →</button>)}
          <small>按起止日对照，实际给药需另核实。</small></>}
      </div>}
      {!!other.length&&<div className="ev-prior"><b>同日另有</b>
        {Array.from(new Set(other.map(r=>r.group))).map(k=><button className="btn-link" key={k} type="button"
          onClick={()=>switchTo(k,date)}>{label(k)} · {other.filter(r=>r.group===k).length} 条 →</button>)}</div>}
    </div>
    <p className="onc-caption">以首份样本测序为第 0 天。按记录日排列，无明确治疗周期号，同日资料不自动配对。
      {assessments&&"进展标签由原研究从报告中自动提取。本库不含对应报告全文和原片。"}</p>
  </section>;
}
