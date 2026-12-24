import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { Pager } from "../projects/shared";
import { count } from "../types/batches";
import { fields, type Table } from "./model";
import { useFlow } from "./Flow";

export function DataTable({data}:{data:Table}){
  return <div className="sp-scroll" tabIndex={0} role="region" aria-label="数据明细">
    <table><thead><tr>{data.fields.map(f=><th key={f}>{fields[f]||f}</th>)}</tr></thead>
      <tbody>{data.rows.map((row,i)=><tr key={i}>{data.fields.map(f=><td key={f}>
        {row[f]===null?"—":typeof row[f]==="boolean"?row[f]?"是":"否":String(row[f])}
      </td>)}</tr>)}</tbody>
    </table>
  </div>;
}

export function Contents({id,participants=false}:{id:string;participants?:boolean}){
  const {p}=useFlow();
  const [page,move]=useState(1);
  const [data,load]=useState<Table>();
  const [error,warn]=useState("");
  const token=participants?p.token:"";
  useEffect(()=>{
    let active=true;
    load(undefined);warn("");
    const body=participants?{cohortId:id,projectId:p.id,token}:{datasetId:id};
    api.projects<Table>(participants?"participants":"content",{...body,page,size:15})
      .then(d=>{if(active)load(d);}).catch(e=>{if(active)warn(errorMessage(e));});
    return ()=>{active=false;};
  },[page,id,participants,token,p?.id]);
  if(error)return <p role="alert">{error}</p>;
  if(!data)return <p role="status">正在核对范围并读取明细…</p>;
  return <div className="sp-stack">
    <div className="sp-between">
      <strong>{participants?"名单明细 · 每行一次入组事件":"版本内容"} · {count(data.total)} 行</strong>
      <Pager page={page} size={15} total={data.total} onPage={move}/>
    </div>
    <DataTable data={data}/>
  </div>;
}
