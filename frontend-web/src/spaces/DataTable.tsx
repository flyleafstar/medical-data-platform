import { sourceLabel } from "../components/Alignment";
import { useEffect, useRef, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { Pager } from "../projects/shared";
import { count } from "../types/batches";
import { fields, type DeliveryCheck, type Table } from "./model";
import type { Project } from "../projects/model";

type CopyFrame={frame:number;frames:number;png:string};

export function LabCheck({review:r}:{review?:DeliveryCheck}){
  if(!r)return null;
  return <div className="sp-lab-check">
    <div className="sp-strip"><strong>{r.purpose}</strong>{!!r.numeric&&<span>{count(r.numeric)} 条含数值 · 同码多单位 {count(r.mixed||0)} 项 ·
      同码同单位多条件 {count(r.variants||0)} 组 · 缺单位 {count(r.missing||0)} 条</span>}</div>
    {r.blocked?.map(text=><p role="alert" className="sp-warn" key={text}>暂不能冻结。{text}</p>)}
    {r.notes?.map(text=><p key={text}>{text}</p>)}
    {!!r.groups?.length&&<details><summary>核对差异与缺口 · {count(r.groups.length)} 组</summary>
      <div>{r.groups.map((g,i)=><p key={i}>{[g.localItemName,g.localCode,g.unitStd||"单位缺失或未授权",g.specimen,
        g.method,g.loincCode==="LOINC-UNMAPPED"?"未映射":g.loincCode,count(g.count)+" 条"].filter(Boolean).join(" · ")}</p>)}</div>
    </details>}
  </div>;
}

function ApprovedImage({datasetId,data,index,close}:{datasetId:string;data:Table;index:number;close:()=>void}){
  const row=data.rows[index], copyId=String(row.pixelCopyId);
  const caption=["modalityCode","bodyPartStdName","studyDateShifted","personId"].filter(f=>data.fields.includes(f)).map(f=>row[f]);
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
    <small title={copyId}>{[...caption,"副本 "+copyId.slice(0,12)].filter(Boolean).join(" · ")}　导出需另行审批。</small>
    {error?<p role="alert">{error}</p>:image?.frame===frame?<><img alt={"脱敏副本第 "+frame+" 帧"} src={"data:image/png;base64,"+image.png}/>
      <div className="sp-row"><button className="btn btn-sm" disabled={frame===1} onClick={()=>move(frame-1)}>上一帧</button>
        <span>第 {frame} / {image.frames} 帧</span>
        <button className="btn btn-sm" disabled={frame===image.frames} onClick={()=>move(frame+1)}>下一帧</button></div></>:
      <p role="status">正在核对版本与副本…</p>}
  </section>;
}

type Inspect={evidence?:(id:string)=>void};

const paired:Record<string,string>={localCode:"localItemName",primaryIcd10Code:"primaryIcd10Name",primaryProcIcd9:"primaryProcName"};

function cell(data:Table,i:number,f:string){
  const row=data.rows[i], value=row[f];
  if(value==null||value==="")return "—";
  const raw=String(value);
  const name=f==="alignmentSource"?sourceLabel(raw):typeof value==="boolean"?(value?"是":"否"):data.labels?.[i]?.[f];
  if(name&&name!==raw)return <><strong>{name}</strong><br/><small>{raw}</small></>;
  const codeOnly=paired[f]&&(!data.fields.includes(paired[f])||!row[paired[f]])||f==="modalityCode"||
    f==="loincCode"&&!data.fields.includes("localCode")&&!data.fields.includes("loincStdName");
  return <>{raw}{codeOnly&&<small className="sp-warn"> · 仅有编码</small>}</>;
}

export function DataTable({data,datasetId,participants,evidence}:Inspect & {data:Table;datasetId?:string;participants?:boolean}){
  const [index,select]=useState(-1);
  const [image,show]=useState(false);
  const panel=useRef<HTMLElement>(null);
  const copies=datasetId&&data.previewCopies&&data.fields.includes("pixelCopyId");
  const row=data.rows[index], labels=data.labels?.[index];
  const line=((data.page||1)-1)*(data.size||0)+index+1;
  function inspect(i:number,withImage=false){select(i);show(withImage);}
  useEffect(()=>{if(index>=0)panel.current?.focus();},[index]);
  return <>
    {row&&<section ref={panel} tabIndex={-1} className="sp-stack" aria-label="本行依据">
      <div className="sp-strip">
        <strong>{datasetId?"冻结版本":"取数预览"} · 第 {count(line)} 行</strong>
        <div className="sp-row">
          <button type="button" className="btn btn-sm" disabled={index===0} onClick={()=>inspect(index-1)}>上一条</button>
          <button type="button" className="btn btn-sm" disabled={index+1===data.rows.length} onClick={()=>inspect(index+1)}>下一条</button>
          <button type="button" className="btn btn-sm" onClick={()=>inspect(-1)}>收起依据</button>
        </div>
      </div>
      <div className="sp-fields">{data.fields.map(f=><div key={f} style={f==="deidCleanText"?{gridColumn:"1 / -1"}:undefined}>
        <small>{fields[f]||f}</small><div style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{cell(data,index,f)}</div>
      </div>)}</div>
      <small>仅列本行获准字段。{labels?.localCode?"中文名依据 MIMIC-IV 2.2 已复核的项目编码、单位与 LOINC 2.83 对照。":""}
        {labels&&Object.keys(labels).length>0&&"中文说明仅供核对，不改变原值或导出。"}
        {data.fields.some(f=>f==="measureTimeShifted"||f==="studyDateShifted"||f==="anchorEventDate")&&"日期已平移。"}
      </small>
      {datasetId&&copies&&!!row.pixelCopyId&&(image?
        <ApprovedImage key={datasetId+row.pixelCopyId} datasetId={datasetId} data={data} index={index} close={()=>show(false)}/>:
        <div><button type="button" className="btn btn-sm" onClick={()=>show(true)}>核对此行脱敏图</button></div>)}
    </section>}
    <div className="sp-scroll" tabIndex={0} role="region" aria-label="数据明细">
      <table><thead><tr>{!participants&&<th>核对</th>}{copies&&<th>影像</th>}{evidence&&<th>入组依据</th>}
        {data.fields.map(f=><th key={f}>{fields[f]||f}</th>)}</tr></thead>
        <tbody>{data.rows.map((r,i)=><tr key={i}>
          {!participants&&<td><button type="button" className="btn-link" aria-expanded={index===i}
            onClick={()=>inspect(index===i?-1:i)}>{index===i?"收起":"查看依据"}</button></td>}
          {copies&&<td>{!!r.pixelCopyId&&<button type="button" className="btn-link" onClick={()=>inspect(i,true)}>查看脱敏图</button>}</td>}
          {evidence&&<td><button type="button" className="btn-link" onClick={()=>evidence(String(r.episodeId))}>看依据</button></td>}
          {data.fields.map(f=><td key={f}>{cell(data,i,f)}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
  </>;
}

export function Contents({id,participants:p,evidence}:Inspect & {id:string;participants?:Project}){
  const [page,move]=useState(1);
  const [data,load]=useState<Table>();
  const [error,warn]=useState("");
  const token=p?.token;
  useEffect(()=>{
    let active=true;
    load(undefined);warn("");
    const body=p?{cohortId:id,projectId:p.id,token}:{datasetId:id};
    api.projects<Table>(p?"participants":"content",{...body,page,size:15})
      .then(d=>{if(active)load(d);}).catch(e=>{if(active)warn(errorMessage(e));});
    return ()=>{active=false;};
  },[page,id,token,p?.id]);
  if(error)return <p role="alert">{error}</p>;
  if(!data)return <p role="status">正在核对范围并读取明细…</p>;
  return <div className="sp-stack">
    <div className="sp-between">
      <strong>{p?"名单明细 · 每行一次入组事件":"版本内容"} · {count(data.total)} 行</strong>
      <Pager page={page} size={15} total={data.total} onPage={move}/>
    </div>
    <DataTable data={data} datasetId={p?undefined:id} participants={!!p} evidence={evidence}/>
  </div>;
}
