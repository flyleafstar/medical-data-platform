import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import { useFlow } from "./Flow";
import { toggle } from "./Scope";

type Group={batch:string; batchId:string; kind:string; label:string; count:number};
type Decision=Group&{id:number; action:"EXCLUDE"|"LINK"; status:string; reason:string; comment?:string; created:string};
type Queue={groups:Group[];history:Decision[]};
type Row={ref:string; line:number; code:string; unit:string; value?:number; episodeId?:string; personId?:string; minutesFromAdmission?:number};
type Detail={rows:Row[]; proof:string; total:number; page:number; size:number; canLink:boolean; stale:boolean};
const states:Record<string,string>={PENDING:"待复核",LINKED:"已关联",RETURNED:"已退回",EXCLUDED:"已排除"};
const action={LINK:"关联到就诊",EXCLUDE:"排除并留档"};

export function IntakeReview(){
  const {s,board,run}=useFlow();
  const [data,show]=useState<Queue>(),[error,warn]=useState("");
  const [detail,open]=useState<{group:Group|Decision; page:Detail}>();
  const [reason,note]=useState(""),[selected,choose]=useState<string[]>([]);
  const reviewer=s.duty==="REVIEW";
  useEffect(()=>{
    let live=true;
    api.data<Queue>("intake/issues").then(q=>{if(live){show(q);warn("");}}).catch(e=>{if(live)warn(errorMessage(e));});
    return ()=>{live=false;};
  },[board]);
  if(error)return <div role="alert">异常清单加载失败　{error}</div>;
  if(!data||!data.history.length&&!data.groups.length)return null;
  const pending=data.history.filter(d=>d.status==="PENDING");
  const queue:(Decision|Group)[]=[...pending,...data.groups];
  const done=data.history.filter(d=>d.status!=="PENDING");
  const reset=()=>{open(undefined);note("");choose([]);};
  function inspect(group:Group|Decision,n=1){
    void run(async()=>{
      const match="id" in group?{decisionId:group.id}:{batchId:group.batchId,kind:group.kind};
      const page=await api.data<Detail>("intake/inspect",{...match,page:n,size:10});
      if(group!==detail?.group||page.proof!==detail.page.proof)reset();
      open({group,page});
    });
  }
  const group=detail?.group,page=detail?.page;
  const ticket=group&&"id" in group?group:undefined;
  const propose=(action:string)=>run(async()=>{
    await api.data("intake/propose",{batchId:group?.batchId,kind:group?.kind,proof:page?.proof,action,reason,
      selected:selected.length?selected:undefined});
    reset();show(undefined);
  },"已交由另一名审核人复核");
  const decide=(decision:string)=>run(async()=>{
    await api.data("intake/review",{decisionId:ticket?.id,proof:page?.proof,comment:reason,decision});
    reset();show(undefined);
  },"异常复核已记录");
  return <section className="sp-box sp-stack">
    <div className="sp-between"><h2>异常数据复核</h2>
      <span>待处理 {count(data.groups.reduce((n,g)=>n+g.count,0))} 条 · 待复核 {pending.length} 单</span></div>
    {!!(data.groups.length+pending.length)&&<p>待核记录不进入科研取数。可按同一批次和原因成组处理，也可勾选部分记录。</p>}
    {queue.map(g=><button key={"id" in g?g.id:g.batchId+g.kind} className="qa-check"
      onClick={()=>inspect(g)}>
      <span>{g.label}<small>{g.batch}{"id" in g?" · "+action[g.action]:""}</small></span>
      <span>{count(g.count)} 条</span><span>{"id" in g?"复核申请":"查看明细"} →</span>
    </button>)}
    {page&&group&&<div className="qa-impact sp-stack">
      <div className="sp-between"><strong>{group.batch} · {group.label}</strong>
        <button className="btn btn-sm" onClick={reset}>收起明细</button></div>
      {ticket&&<p>申请{action[ticket.action]} · {ticket.reason}</p>}
      {page.stale&&<p className="sp-warn">候选关联已变化，请退回后再核对。</p>}
      {page.rows.map(r=><label key={r.ref} className="sp-check">
        {!ticket&&!reviewer&&<input type="checkbox" checked={selected.includes(r.ref)} onChange={()=>choose(toggle(selected,r.ref))}/>}
        <span>第 {r.line} 行　{r.code}　{r.value??"数值未提供"} {r.unit}
          {r.episodeId?(page.canLink?"　候选就诊 ":"　来源事件 ")+r.personId+" / "+r.episodeId:"　无唯一就诊"}
          {r.minutesFromAdmission!=null&&" · 入院后 "+r.minutesFromAdmission+" 分钟"}</span>
      </label>)}
      {page.total>page.size&&<div className="sp-row">
        <button className="btn btn-sm" disabled={page.page===1} onClick={()=>inspect(group,page.page-1)}>上一页</button>
        第 {page.page} / {Math.ceil(page.total/page.size)} 页
        <button className="btn btn-sm" disabled={page.page*page.size>=page.total} onClick={()=>inspect(group,page.page+1)}>下一页</button>
      </div>}
      {!ticket&&!reviewer&&<>
        <label>处理理由<input maxLength={300} value={reason} onChange={e=>note(e.target.value)}/></label>
        <div className="sp-row"><span>本次处理{selected.length?"选中 "+selected.length:"整组 "+count(page.total)} 条</span>
          {page.canLink&&<button className="btn btn-primary" disabled={reason.trim().length<4} onClick={()=>propose("LINK")}>申请关联就诊</button>}
          <button className="btn" disabled={reason.trim().length<4} onClick={()=>propose("EXCLUDE")}>申请排除并留档</button>
        </div>
      </>}
      {ticket&&reviewer&&<>
        <label>异常复核意见<input maxLength={300} value={reason} onChange={e=>note(e.target.value)}/></label>
        <div className="sp-row">
          <button className="btn btn-primary" disabled={page.stale||reason.trim().length<2} onClick={()=>decide("APPROVE")}>同意{action[ticket.action]}</button>
          <button className="btn" disabled={reason.trim().length<2} onClick={()=>decide("RETURN")}>退回处理</button>
        </div>
      </>}
    </div>}
    {!!done.length&&<details><summary>复核历史 · {done.length} 单</summary>
      {done.map(d=><div key={d.id} className="sp-divider">{d.created} · {d.batch} · {d.label} · {count(d.count)} 条　{states[d.status]}
        <p>{d.reason} · {d.comment}</p></div>)}
    </details>}
  </section>;
}
