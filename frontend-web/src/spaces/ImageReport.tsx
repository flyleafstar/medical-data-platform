import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { stageBody, useStage } from "./StageScope";
import { errorMessage } from "../pilot/api";

export type Reading={
  kind:string; textAllowed?:boolean;
  sections?:{findings?:string;impression?:string;narrative?:string;doc?:string;sequences?:number[]}[];
};
export type ReportScope={tenantId:string;version:number;batchId?:string};

export function ImageReport({data,sequence}:{data:Reading;sequence?:number}){
  const sections=data.sections?.filter(s=>!sequence||!s.sequences?.length||s.sequences.includes(sequence));
  return <aside className="film-report" aria-label="影像报告正文">
    <div className="film-heading"><b>{data.kind==="findings"?"放射科关键所见":"影像报告"}</b>
      {data.textAllowed!==false&&!!sections?.length&&<span>脱敏原文</span>}</div>
    {data.textAllowed===false?<p>当前授权范围不含报告正文。</p>:
      !sections?.length?<p className="film-empty">{data.kind==="index"?"本次检查没有可核实配对的报告。":"当前序列未提供对应的报告正文。"}</p>:
      sections.map((section,i)=><div key={i} className="rp-text">
        {!sequence&&!!section.sequences?.length&&<small>对应序列 {section.sequences.join("、")}</small>}
        {section.narrative&&<p className="film-narrative">{section.narrative}</p>}
        {section.findings&&<>{data.kind!=="findings"&&<h3>检查所见</h3>}<p>{section.findings.replace(/^findings\s*:\s*/i,"")}</p></>}
        {section.impression&&<><h3>{/^comment\b/i.test(section.impression)?"报告评论":"诊断意见"}</h3><p>{section.impression.replace(/^(?:comment|impression)\s*:\s*/i,"")}</p></>}
        {section.doc&&<small>文书编号 {section.doc}</small>}
      </div>)}
    {data.kind==="findings"&&<small>来源为 TCIA AR 公开检查所见，未提供单独的诊断意见。</small>}
  </aside>;
}

// A live gallery may show only part of a study. Resolve the source sequence before choosing its text.
export function LinkedReport({scope,series}:{scope:ReportScope;series:string}){
  const stage=useStage();
  const {tenantId,version,batchId}=scope;
  const [data,set]=useState<{selected:Reading&{exam?:{series:{seriesKey:string}[]}};textAllowed?:boolean}>();
  const [error,warn]=useState("");
  const [retry,again]=useState(0);
  useEffect(()=>{
    const request=new AbortController();
    if(api.getTenantId()!==tenantId){warn("项目已切换，请重新打开检查。");return;}
    api.data<NonNullable<typeof data>>("records/reports",{...stageBody(stage),domain:"images",item:series,version,size:1,...(batchId?{batchId}:{})},request.signal)
      .then(r=>{if(!request.signal.aborted)set(r);})
      .catch(e=>{if(!request.signal.aborted)warn(errorMessage(e));});
    return ()=>request.abort();
  },[tenantId,version,batchId,series,retry,stage]);
  if(error)return <div className="film-report" role="alert">{error} <button className="btn-link" onClick={()=>{warn("");again(n=>n+1);}}>重试</button></div>;
  if(!data)return <p className="film-report" role="status">正在核对配套报告…</p>;
  const index=data.selected?.exam?.series.findIndex(s=>s.seriesKey===series)??-1;
  if(index<0)return <p className="film-report" role="alert">报告与当前序列不匹配。</p>;
  return <ImageReport data={{...data.selected,textAllowed:data.textAllowed}} sequence={index+1}/>;
}
