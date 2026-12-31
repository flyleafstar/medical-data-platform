import { lazy, Suspense, useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { stageBody, useStage } from "./StageScope";
import { errorMessage } from "../pilot/api";

type Diagnosis={rank:number;code:string;version:string;name:string;label?:string;line:number};
type Service={line:number;code:string;date:string;label?:string};
export type Proof={
  batchId?:string;visitOccurrenceId?:string;localDiagName?:string;localDiagCode?:string;
  localProcName?:string;localProcCode?:string;diagnosisRevision?:string;procedureRevision?:string;
  stay?:{diagnoses:Diagnosis[];services:Service[];discharged:string;line:number}|null;
};
const Paper=lazy(()=>import("../components/source/SourceViewer").then(m=>({default:m.Paper})));
type Document={id:string;title:string;kind?:string;text:string;date?:string;pages?:number;
  batch?:string;independent:boolean;revision?:number};
type Props={tenant:string;version:number;episode:string;document:string;batchId?:string};

export function DocumentEvidence({tenant,version,episode,document,batchId}:Props){
  const [show,set]=useState(false);
  const [result,load]=useState<{key:string;data?:Document;error?:string}>();
  const body=JSON.stringify({...stageBody(useStage()),version,episodeId:episode,document,...(batchId?{batchId}:{})});
  const key=tenant+body;
  const current=result?.key===key?result:undefined;
  const d=current?.data;
  useEffect(()=>{
    const request=new AbortController();
    set(false);
    if(api.getTenantId()!==tenant){load({key,error:"数据范围已变化，请返回重新选择。"});return;}
    api.data<Document>("records/episode",JSON.parse(body),request.signal).then(data=>{
      if(request.signal.aborted)return;
      if(data.id!==document||api.getTenantId()!==tenant)throw new Error("文书已变化，请刷新后核对。");
      load({key,data});
    }).catch(e=>{if(!request.signal.aborted)load({key,error:errorMessage(e)});});
    return ()=>request.abort();
  },[tenant,body,key,document]);
  if(current?.error)return <p role="alert">{current.error}</p>;
  if(!d)return <p role="status">正在读取脱敏文书…</p>;
  return <article className="jr-document">
    <div className="sp-between"><h2>{d.title} {d.kind&&<small>（{d.kind}）</small>}</h2>
      {!!d.pages&&<button className="btn btn-sm" aria-expanded={show} onClick={()=>set(!show)}>{show?"收起原页":"核对原页 · "+d.pages+" 页"}</button>}</div>
    <p>{d.independent?"独立文书 · 未关联到患者":"就诊事件 "+episode}{d.date&&"　日期已平移 "+d.date}</p>
    <div className={show?"film-pair":""}>
      {show&&d.pages&&<div className="src-preview"><p>原页可能含身份信息，仅限授权核对。</p>
        <Suspense fallback={<p role="status">正在打开原页…</p>}><Paper key={d.id} id={d.id} pages={d.pages}/></Suspense>
      </div>}
      <div><b>脱敏正文</b><div className="jr-fulltext">{d.text||"来源没有可显示的正文。"}</div></div>
    </div>
    <div className="jr-origin">{d.batch&&<span>接入批次 {d.batch}</span>}<span>文书编号 {d.id}</span>
      {!!d.revision&&<span>识别修订 {d.revision}</span>}{!d.pages&&<span>当前范围无可核对的原页</span>}</div>
  </article>;
}

export function Admission({proof:p,primary,date}:{proof:Proof;primary:string;date:string}){
  const [q,search]=useState("");
  const stay=p.stay;
  const term=q.trim().toLowerCase();
  const rows=stay?.diagnoses.filter(r=>[r.code,r.name,r.label].join(" ").toLowerCase().includes(term));
  return <div className="jr-admit">
    <div className="sp-between"><h2>就诊依据 · HIS</h2>
      {stay&&<span>入院 {date}　出院 {stay.discharged} · 已平移</span>}</div>
    {stay&&rows?<>
      <div className="jr-depts">{stay.services.map(s=><span key={s.line}>
        {s.date}　{s.label||"科别待核"}（{s.code}）<small> · 服务记录第 {s.line} 行</small></span>)}</div>
      <div className="sp-between"><b>本次住院诊断　{rows.length} / {stay.diagnoses.length} 条</b>
        <input type="search" placeholder="中文、原名或 ICD 编码" aria-label="筛选本次住院诊断" value={q} onChange={e=>search(e.target.value)}/></div>
      <div className="rp-scroll"><table className="rp-table">
        <thead><tr><th>来源顺序</th><th>诊断名称</th><th>原始编码</th><th>诊断表行号</th></tr></thead>
        <tbody>{rows.map(r=><tr key={r.line}><td data-name="来源顺序">{r.rank===1?"1 · 首位":r.rank}</td>
          <td data-name="诊断名称"><b>{r.label||"中文待核"}</b><small>{r.name}</small></td>
          <td data-name="原始编码"><b>{r.code}</b><small>ICD-{r.version}</small></td>
          <td data-name="诊断表行号">第 {r.line} 行</td></tr>)}</tbody>
      </table></div>
      {!rows.length&&<p>本次住院没有匹配的诊断。</p>}
      <small>按来源顺序保留。原始编码与标准映射分别显示，顺序不代表确诊时间。</small>
      <div className="jr-origin">住院表 admissions 第 {stay.line} 行 · 服务表 services · 诊断表 diagnoses_icd · 字典 d_icd_diagnoses</div>
    </>:<>
      <p>可见诊断　{primary||"未提供诊断"}</p>
      {p.stay===null&&<p className="sp-warn">当前无法核实配套原表，仅显示已入库资料。</p>}
      {!p.batchId&&<p>当前授权范围不含原表追溯。</p>}
    </>}
    <div className="jr-origin">{p.visitOccurrenceId&&<span>就诊编号 {p.visitOccurrenceId}</span>}{p.batchId&&<span>接入批次 {p.batchId}</span>}
      {p.localDiagName&&<span>来源诊断 {p.localDiagCode} {p.localDiagName}</span>}
      {p.diagnosisRevision&&<span>诊断映射 {p.diagnosisRevision}</span>}
      {p.localProcName&&<span>来源操作 {p.localProcCode} {p.localProcName}</span>}
      {p.procedureRevision&&<span>操作映射 {p.procedureRevision}</span>}
    </div>
  </div>;
}
