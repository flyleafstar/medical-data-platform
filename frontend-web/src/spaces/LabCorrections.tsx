import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { deskUrl } from "../governance/model";
import { count, type Paged } from "../types/batches";
import { useFlow } from "./Flow";

type Row={batchId:string; oldTable:number; oldLine:number; table:number; line:number; fields:string[]};
type Change={before:string; after:string; revision:number};
type Detail=Paged<Row>&{proof:string;changes:(Change|null)[]};
type Preview=Detail&{batches:number; tickets:number; existing:number[]};
type Review=Detail&{opinions:Record<string,string[]>; ready:boolean};
export type Correction={id:number; batchId:string; count:number; status:string; created:string; reviewed?:string; comment?:string};
const decisions:Record<string,string>={REJECTED:"驳回",SOURCE_RETURNED:"退回来源更正",APPLIED:"批准并应用更正"};
const states:Record<string,string>={PENDING:"待复核",REJECTED:"已驳回",SOURCE_RETURNED:"已退回来源更正",APPLIED:"已应用更正"};

function Differences({data,go}:{data:Detail;go:(n:number)=>void}){
  const {tid}=useFlow();
  return <>
    {data.rows.map((r,i)=>{
      const change=data.changes[i];
      return <div key={i}>
        <Link to={deskUrl(tid,r.batchId)}>原批次 · {r.batchId.slice(-8)} ↗</Link>
        <p>原表 {r.oldTable} 第 {r.oldLine} 行　新表 {r.table} 第 {r.line} 行</p>
        <strong>差异字段　{r.fields.join("、")}</strong>
        {change?<p>第 {change.revision} 次更正申请　原结果 <strong>{change.before}</strong> → 申请值 <strong>{change.after}</strong></p>:
          <p className="sp-warn">超出可更正范围或无法核实，未展示原值和申请值。</p>}
      </div>;
    })}
    {data.total>data.size&&<div className="sp-row">
      <button className="btn btn-sm" disabled={data.page===1} onClick={()=>go(data.page-1)}>上一页</button>
      第 {data.page} / {Math.ceil(data.total/data.size)} 页
      <button className="btn btn-sm" disabled={data.page*data.size>=data.total} onClick={()=>go(data.page+1)}>下一页</button>
    </div>}
  </>;
}

export function CorrectionRequest({files,options,done}:{files:File[];options:object;done:()=>void}){
  const {run}=useFlow();
  const [data,show]=useState<Preview>();
  const inspect=(page:number)=>run(async()=>{
    show(await api.prepare<Preview>(files,{...options,mode:"correctionPreview",page,size:10}));
  });
  const submit=()=>run(async()=>{
    await api.prepare(files,{...options,mode:"correctionPropose",proof:data?.proof});
    done();
  },"已按原批次提交更正复核，新文件未入库");
  return <div className="qa-impact sp-stack">
    <strong>来源编号冲突 · 整批未接入</strong>
    <p>仅比对同号异值的检验。送审会保留位置、字段和可核验的结果差异，不保存新文件。新增记录需另行接入。</p>
    {!data?<div><button className="btn" onClick={()=>inspect(1)}>核对更正差异</button></div>:<>
      {!!data.existing.length&&<p>已有更正单 #{data.existing.join("、#")}，相同差异不再建单。请在下方查看复核记录。</p>}
      {!!data.total&&<>
        <strong>{count(data.total)} 条差异 · {count(data.batches)} 个原批次 · 共 {count(data.tickets)} 单</strong>
        <Differences data={data} go={inspect}/>
        <p>可更正和需退回核实的差异分开送审。仅当归属、项目、时间和单位等均一致，且所有差异均为获准的检验结果时才能应用。</p>
        <div><button className="btn btn-primary" onClick={submit}>提交更正复核</button></div>
      </>}
    </>}
  </div>;
}

export function LabCorrections({items}:{items:Correction[]}){
  const {run,board}=useFlow();
  const [view,show]=useState<{id:number;data:Review;seen:Set<number>}>();
  const [comment,choose]=useState("");
  const [confirmed,confirm]=useState(false);
  useEffect(()=>{show(undefined);choose("");confirm(false);},[board]);
  if(!items.length)return null;
  const pending=items.filter(d=>d.status==="PENDING");
  const ticket=items.find(d=>d.id===view?.id);
  const inspect=(id:number,page=1)=>run(async()=>{
    const data=await api.data<Review>("intake/inspect",{decisionId:id,page,size:10});
    const seen=new Set(view?.data.proof===data.proof?view.seen:[]);
    choose("");confirm(false);show({id,data,seen:seen.add(data.page)});
  });
  const status=Object.entries(view?.data.opinions||{}).find(([,values])=>values.includes(comment))?.[0];
  const apply=status==="APPLIED";
  const seenAll=view&&view.seen.size===Math.ceil(view.data.total/view.data.size);
  const decide=()=>run(async()=>{
    await api.data("intake/review",{decisionId:view?.id,proof:view?.data.proof,decision:status,comment,confirmed});
    show(undefined);
  },apply?"更正已生效，已重新核验相关治理任务和版本":"复核意见已记录，原检验未改动");
  const row=(d:Correction)=><button className="qa-check" key={d.id} onClick={()=>inspect(d.id)}>
    <span>检验更正单 #{d.id}<small>原批次 · {d.batchId.slice(-8)}　{d.created}</small></span>
    <span>{count(d.count)} 条</span><span>{states[d.status]} →</span>
  </button>;
  return <section className="sp-box sp-stack">
    <div className="sp-between"><h2>检验更正复核</h2><span>待复核 {count(pending.length)} 单</span></div>
    <p>按来源逐行核对。批准后当前结果生效，原件、原始值和冻结内容保留。退回来源的意见仅在项目内记录。</p>
    {pending.map(row)}
    {pending.length<items.length&&<details><summary>更正复核历史 · {items.length-pending.length} 单</summary>
      {items.filter(d=>d.status!=="PENDING").map(row)}</details>}
    {view&&ticket&&<div className="qa-impact sp-stack">
      <div className="sp-between"><strong>更正单 #{ticket.id} · {states[ticket.status]} · 共 {count(ticket.count)} 条</strong>
        <button className="btn btn-sm" onClick={()=>show(undefined)}>收起明细</button></div>
      <Differences data={view.data} go={page=>inspect(ticket.id,page)}/>
      {ticket.comment&&<p>{ticket.reviewed}　复核意见 · {ticket.comment}</p>}
      {ticket.status==="PENDING"&&!view.data.ready&&<p className="sp-warn">
        本单有结果无法核验、超出授权或依据已变化，只能驳回或退回来源核实。</p>}
      {ticket.status==="PENDING"&&!!Object.keys(view.data.opinions).length&&<>
        <label>更正复核意见<select value={comment} onChange={e=>{choose(e.target.value);confirm(false);}}>
          <option value="">请选择复核结论和依据</option>
          {Object.entries(view.data.opinions).map(([key,values])=><optgroup key={key} label={decisions[key]}>
            {values.map(v=><option value={v} key={v}>{v}</option>)}</optgroup>)}
        </select></label>
        {apply&&<>
          <p className="sp-warn">受影响的任务将退回治理，相关发布版本将暂停，旧下载授权会撤销。重新发布后需另行申请下载。</p>
          {!seenAll?<p>请先逐页核对全部结果，再确认应用。</p>:<label className="sp-check">
            <input type="checkbox" checked={confirmed} onChange={e=>confirm(e.target.checked)}/>
            已核对 {count(ticket.count)} 条结果并确认更正影响
          </label>}
        </>}
        <div><button className="btn btn-primary" disabled={!status||apply&&(!confirmed||!seenAll)} onClick={decide}>
          {status?decisions[status]:"提交复核意见"}</button></div>
      </>}
    </div>}
  </section>;
}
