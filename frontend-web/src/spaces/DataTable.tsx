import { sourceLabel } from "../components/Alignment";
import { useEffect, useRef, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { Pager } from "../projects/shared";
import { count } from "../types/batches";
import { fields, type Table } from "./model";
import type { Project } from "../projects/model";

type CopyFrame={frame:number;frames:number;png:string};

function ApprovedImage({datasetId,row,close}:{datasetId:string;row:Record<string,unknown>;close:()=>void}){
  const copyId=String(row.pixelCopyId);
  const box=useRef<HTMLElement>(null);
  useEffect(()=>{box.current?.scrollIntoView({block:"start"});},[copyId]);
  const [frame,move]=useState(1);
  const [image,show]=useState<CopyFrame>();
  const [error,warn]=useState("");
  useEffect(()=>{
    let active=true;
    show(undefined);warn("");
    api.projects<CopyFrame>("content",{datasetId,copyId,frame})
      .then(d=>{if(active)show(d);}).catch(e=>{if(active)warn(errorMessage(e));});
    return ()=>{active=false;};
  },[datasetId,copyId,frame]);
  return <section ref={box} className="sp-stack film-copy" aria-label="已核准脱敏图像">
    <div className="sp-between"><strong>脱敏影像副本 · 仅供科研核对</strong>
      <button className="btn btn-sm" onClick={close}>收起图像</button></div>
    <small title={copyId}>{[row.modalityCode,row.bodyPartStdName,row.studyDateShifted,row.personId,"副本 "+copyId.slice(0,12)].filter(Boolean).join(" · ")}　导出需另行审批。</small>
    {error?<p role="alert">{error}</p>:image?.frame===frame?<><img alt={"脱敏副本第 "+frame+" 帧"} src={"data:image/png;base64,"+image.png}/>
      <div className="sp-row"><button className="btn btn-sm" disabled={frame===1} onClick={()=>move(frame-1)}>上一帧</button>
        <span>第 {frame} / {image.frames} 帧</span>
        <button className="btn btn-sm" disabled={frame===image.frames} onClick={()=>move(frame+1)}>下一帧</button></div></>:
      <p role="status">正在核对版本与副本…</p>}
  </section>;
}

type Inspect={evidence?:(id:string)=>void};

export function DataTable({data,open,evidence}:Inspect & {data:Table;open?:(key:string)=>void}){
  return <div className="sp-scroll" tabIndex={0} role="region" aria-label="数据明细">
    <table><thead><tr>{open&&<th>影像</th>}{evidence&&<th>入组依据</th>}{data.fields.map(f=><th key={f}>{fields[f]||f}</th>)}</tr></thead>
      <tbody>{data.rows.map((row,i)=><tr key={i}>
        {open&&<td><button className="btn-link" onClick={()=>open(String(row.pixelCopyId))}>查看脱敏图</button></td>}
        {evidence&&<td><button className="btn-link" onClick={()=>evidence(String(row.episodeId))}>看依据</button></td>}
        {data.fields.map(f=><td key={f}>
        {row[f]===null?"—":f==="alignmentSource"?sourceLabel(String(row[f])):typeof row[f]==="boolean"?row[f]?"是":"否":String(row[f])}
      </td>)}</tr>)}</tbody>
    </table>
  </div>;
}

export function Contents({id,participants:p,evidence}:Inspect & {id:string;participants?:Project}){
  const [page,move]=useState(1);
  const [data,load]=useState<Table & {previewCopies?:boolean}>();
  const [copy,select]=useState("");
  const [error,warn]=useState("");
  const token=p?.token;
  useEffect(()=>{
    let active=true;
    load(undefined);warn("");select("");
    const body=p?{cohortId:id,projectId:p.id,token}:{datasetId:id};
    api.projects<Table>(p?"participants":"content",{...body,page,size:15})
      .then(d=>{if(active)load(d);}).catch(e=>{if(active)warn(errorMessage(e));});
    return ()=>{active=false;};
  },[page,id,token,p?.id]);
  if(error)return <p role="alert">{error}</p>;
  if(!data)return <p role="status">正在核对范围并读取明细…</p>;
  const row=data.previewCopies&&copy&&data.rows.find(r=>r.pixelCopyId===copy);
  return <div className="sp-stack">
    <div className="sp-between">
      <strong>{p?"名单明细 · 每行一次入组事件":"版本内容"} · {count(data.total)} 行</strong>
      <Pager page={page} size={15} total={data.total} onPage={move}/>
    </div>
    {row&&<ApprovedImage key={id+copy} datasetId={id} row={row} close={()=>select("")}/>}
    <DataTable data={data} open={data.previewCopies?select:undefined} evidence={evidence}/>
  </div>;
}
