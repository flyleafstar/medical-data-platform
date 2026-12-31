import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { WorkDrawer } from "../components/WorkDrawer";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import { department, relativeTime, serviceText, type LabService, type ServiceSource, type SourceRef } from "../types/course";
import { useFlow } from "./Flow";
import type { Column, Table } from "./model";
import "../styles/research-table.css";

export type Grid=Table & {page:number; size:number; people:number; count:number; complete:number; missing:Record<string,number>;
  dictionary:Record<string,Column>};
type Source=SourceRef&LabService&{kind?:string;value?:string|number;code?:string;unit?:string;seconds?:number;serviceSource?:ServiceSource};
type Cell={episodeId:string; personId:string; field:string; column:Column; value:string|number|null;
  reason:string; traceId:string; anchor?:Source; sources:Source[]; alternatives:Source[];candidateCount:number};
const kinds:Record<string,string>={lab:"检验结果",treatment:"治疗执行",diagnosis:"出院主诊断",readmission:"再次入院",followup:"随访登记",service:"科室开始"};
const types:Record<string,string>={number:"数值",string:"文本",integer:"整数"};

function Location({item:r}:{item:SourceRef}){
  return <><p>{r.table==="增量"?"增量 · 变更序号 "+r.line+" · 回执标记":r.table+" · 第 "+count(r.line)+" 行 · 文件标记"} {r.source}</p>
    <small>接入批次　{r.batch}</small></>;
}

function Evidence({cell:c,close}:{cell:Cell;close:()=>void}){
  const service=!!useFlow().s.scope?.variables?.includes("service");
  const refs=[...(c.anchor?[c.anchor]:[]),...c.sources.filter(r=>r.kind),...c.alternatives].filter(r=>service||r.kind!=="service");
  const [before,after]=c.sources.filter(r=>r.kind==="lab");
  const change=before&&after&&c.value!=null?String(after.value)+" − ("+before.value+")":"";
  return <WorkDrawer title="变量取值依据" close={close}>
    <div className="sp-stack vr-evidence">
      <div><h2>{c.column.label} · {c.field}</h2><p>{c.personId}　{c.episodeId}</p></div>
      <div className="sp-strip"><strong>{c.value===null?"缺失":String(c.value)+" "+c.column.unit}</strong>
        {(c.reason||c.value===null)&&<span className="sp-warn">{c.value===null&&"缺失原因 · "}{c.reason||"来源未提供原因"}</span>}</div>
      <div><strong>取值规则</strong><p>{c.column.rule}</p>
        {change&&<p>{c.field.endsWith("_pct")?"("+change+") ÷ ("+before.value+") × 100%":change} = {c.value} {c.column.unit}</p>}
      </div>
      <strong>原始记录 · 文件行号含表头，增量按来源变更序号定位</strong>
      {refs.map((r,i)=><div key={i} className="vr-source">
        {c.alternatives.includes(r)&&<p className="sp-warn">待核对的候选记录 · 未采用</p>}
        <div className="sp-between"><strong>{r.kind?kinds[r.kind]:"本次住院"}　{r.code}</strong>
          {r.value!=null&&<b>{r.value} {r.unit}</b>}</div>
        {r.seconds!=null&&<p>{relativeTime(r.seconds,r.kind==="readmission"||r.kind==="followup"?"出院":"入院")}</p>}
        <Location item={r}/>
        {service&&r.kind==="lab"&&r.serviceStatus&&<div className="sp-divider">
          <strong>采样时科室 · {serviceText(r)}</strong>
          {r.serviceStatus==="matched"&&r.serviceSource&&r.serviceSource.code===r.service&&<>
            <p>转科依据 · {department(r.serviceSource.code)} 自{relativeTime(r.serviceSource.seconds)}开始</p>
            <Location item={r.serviceSource}/>
          </>}
          {r.serviceStatus==="matched"&&(!r.serviceSource||r.serviceSource.code!==r.service)&&<p>未返回可核对的科室开始记录。</p>}
        </div>}
      </div>)}
      {c.candidateCount>c.alternatives.length&&<p>候选共 {count(c.candidateCount)} 条，列出前 {c.alternatives.length} 条。</p>}
      <small>追溯编号　{c.traceId} · 时间按住院相对位置展示</small>
    </div>
  </WorkDrawer>;
}

export function VariableGrid({body,initial}:{body:object;initial?:Grid}){
  const {s,run}=useFlow();
  const [data,set]=useState(initial);
  const [error,warn]=useState("");
  const [search,find]=useState("");
  const [missing,filter]=useState("");
  const [cell,show]=useState<Cell>();
  const [single,layout]=useState(()=>matchMedia("(max-width:700px)").matches);
  const [index,pick]=useState(0);
  const trace=s.duty!=="READ";
  const action=initial?"preview-extract":"content";
  useEffect(()=>{
    const screen=matchMedia("(max-width:700px)");
    function adapt(){layout(screen.matches);}
    screen.addEventListener("change",adapt);
    return ()=>screen.removeEventListener("change",adapt);
  },[]);
  useEffect(()=>{
    if(initial)return;
    let live=true;
    api.projects<Grid>("content",body).then(x=>{if(live)set(x);}).catch(e=>{if(live)warn(errorMessage(e));});
    return ()=>{live=false;};
  },[]);
  function load(page:number,query=search,field=missing){
    void run(async()=>{
      const test=field.startsWith("+")?{filled:field.slice(1)}:{missing:field};
      const grid=await api.projects<Grid>(action,{...body,page,search:query,...test});
      set(grid);find(query);filter(field);pick(0);
    });
  }
  function open(field:string,episodeId:unknown){
    void run(async()=>show(await api.projects<Cell>(action,{...body,field,episodeId})));
  }
  if(error)return <p role="alert">{error}</p>;
  if(!data)return <p role="status">正在核验版本与来源…</p>;
  const {fields,dictionary:dict}=data;
  const gaps=fields.filter(k=>data.missing[k]);
  const current=data.rows[index];
  function value(row:Grid["rows"][number],field:string){
    const text=String(row[field]??"缺失");
    return trace?<button aria-label={dict[field].label+" · "+text} onClick={()=>open(field,row.episodeId)}>{text}</button>:text;
  }
  return <div className="sp-stack vr-results">
    <div className="sp-metrics">
      <div><p>住院行数</p><strong>{count(data.count)}</strong></div>
      <div><p>研究变量</p><strong>{fields.length-2}</strong></div>
      <div><p>全列完整</p><strong className="sp-ok">{count(data.complete)}</strong></div>
      <div><p>含缺失的行</p><strong className="sp-warn">{count(data.count-data.complete)}</strong></div>
    </div>
    <details><summary>变量字典与缺失分布 · 含两列研究代号</summary>
      <div className="vr-defs">{fields.map(k=><div key={k}>
        <span><b>{dict[k].label}</b><small>{k} · {types[dict[k].type]} {dict[k].unit}</small></span>
        <span>{dict[k].rule}</span>
        {data.missing[k]?<button className="btn btn-sm" onClick={()=>load(1,"",k)}>缺失 {count(data.missing[k])} 行</button>:<span className="sp-ok">完整</span>}
      </div>)}</div>
    </details>
    <div className="sp-between">
      <form className="sp-row" key={search} onSubmit={e=>{e.preventDefault();load(1,String(new FormData(e.currentTarget).get("q")).trim());}}>
        <input name="q" type="search" defaultValue={search} placeholder="患者代号或事件代号" aria-label="研究表检索" maxLength={80}/>
        <button className="btn">查找</button>
        <select aria-label="按变量完整度筛选" value={missing} onChange={e=>load(1,search,e.target.value)}>
          <option value="">所有住院</option><option value="+*">全部变量完整 · {data.complete}</option>
          <optgroup label="有值">{fields.slice(2).map(k=><option key={k} value={"+"+k}>{dict[k].label} 有值 · {data.count-data.missing[k]}</option>)}</optgroup>
          {!!gaps.length&&<optgroup label="缺失">{gaps.map(k=><option key={k} value={k}>{dict[k].label} 缺失 · {data.missing[k]}</option>)}</optgroup>}
        </select>
        {(search||missing)&&<button type="button" className="btn" onClick={()=>load(1,"","")}>清除筛选</button>}
      </form>
      <div className="sp-row"><strong>显示 {count(data.total)} 行 · {count(data.people)} 人</strong>
        <button className="btn btn-sm" onClick={()=>layout(!single)}>{single?"整表查看":"按次查看"}</button>
      </div>
    </div>
    <p>{trace?"点击数值或「缺失」查看依据。":"查询岗仅可查阅已发布数值。"}筛选只影响当前显示。</p>
    {!current?<p className="sp-empty">未找到匹配的住院，请调整筛选。</p>:single?<div className="vr-visit">
      <label>本页住院<select value={index} onChange={e=>pick(Number(e.target.value))}>
        {data.rows.map((r,i)=><option key={i} value={i}>{i+1} · {String(r.episodeId)} · {String(r.personId)}</option>)}
      </select></label>
      {fields.map(k=><div key={k} data-field={k} className={current[k]==null?"vr-null":""}>
        <span>{dict[k].label}<small>{k} {dict[k].unit}</small></span>{value(current,k)}</div>)}
    </div>:<div className="sp-scroll vr-grid" tabIndex={0}>
      <table aria-label="研究表"><thead><tr>{fields.map(k=><th key={k}>{dict[k].label}<small>{k} {dict[k].unit}</small></th>)}</tr></thead>
        <tbody>{data.rows.map(r=><tr key={String(r.episodeId)}>{fields.map(k=><td key={k} data-field={k} className={r[k]==null?"vr-null":""}>
          {value(r,k)}
        </td>)}</tr>)}</tbody></table>
    </div>}
    <Pager {...data} go={page=>load(page)}/>
    {cell&&<Evidence cell={cell} close={()=>show(undefined)}/>}
  </div>;
}
