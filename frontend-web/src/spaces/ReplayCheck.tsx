import { useState } from "react";
import { Pager } from "../components/RecordBrowser";
import { count } from "../types/batches";

export type Replay={restricted?:boolean;duplicates:number; historical?:number; unkeyed:number; suspected:number; legacy:number; defaultSource:number;
  batches:string[]; positions:[table:number, line:number, batch:number, priorTable:number|null, priorLine:number|null][]};

export function ReplayCheck({replay,independent,confirm,batchName}:{
  replay:Replay; independent:boolean; confirm:(v:boolean)=>void; batchName:(id:string)=>string|undefined
}){
  const [page,go]=useState(1);
  const size=20;
  return <>
    {!!replay.historical&&<p>重复记录中有 {count(replay.historical)} 条与更正前的历史结果一致，已跳过，保留当前获批结果。</p>}
    {replay.defaultSource>0&&<p>有 {count(replay.defaultSource)} 条按本项目默认检验来源核对。多套检验系统请分别填写来源系统。</p>}
    {replay.unkeyed>0&&<p className="sp-warn">{count(replay.unkeyed)} 条缺少可靠的来源系统或记录编号，无法自动去重，请核对原件。</p>}
    {replay.suspected>0&&<div className="sp-stack">
      <p className="sp-warn">{count(replay.suspected)} 条疑似重传，将保留全部疑似记录。
        {replay.legacy>0&&"历史记录缺少来源键，只能按已有字段提示。"}请对照采样记录。若属于重传，请移除重复行后重新预览。</p>
      {replay.restricted?<p>当前授权无法核实来源，请由具备完整检验来源权限的人员复核后接入。</p>:<>
      <div aria-label="疑似重传位置" role="group">
        <Pager page={page} size={size} total={replay.suspected} go={go}/>
        {replay.positions.slice((page-1)*size,page*size).map(([table,line,index,original,prior],i)=>{
          const b=replay.batches[index];
          return <p key={i}>第 {table} 张表第 {line} 行 · 核对{b==="本批"?b:"原批次「"+(batchName(b)||b)+"」"}
            {prior?` 第 ${original} 张表第 ${prior} 行`:"（旧记录未留行号）"}</p>;
        })}
      </div>
      <label className="sp-check"><input type="checkbox" checked={independent} onChange={e=>confirm(e.target.checked)}/>
        我已核对原件，确认疑似重传的检验均为独立记录</label></>}
    </div>}
  </>;
}
