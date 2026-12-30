import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { errorMessage } from "../pilot/api";
import type { Paged } from "../types/batches";
import { useFlow } from "./Flow";
import { overview } from "./model";
import { AssetLink, type Asset } from "./AssetLink";

const names:Record<string,string>={CANDIDATE:"有候选",PENDING:"待复核",LINKED:"已关联就诊",RECHECK:"依据变化",
  KEPT:"已确认独立",INDEPENDENT:"暂无候选",APPROVED:"通过",RETURNED:"已退回"};
type Entry=Asset&{personId:string;status:string;proof:string;
  target:string;canReview:boolean;canPropose:boolean;stale:boolean;outside:boolean;
  candidates:{episodeId:string;label:string;start:string;end:string;before:number;after:number}[];
  history:{id:number;target:string;hidden:boolean;status:string;basis:string;created:string;reviewed?:string}[]};
type Result=Paged<Entry>&{counts:Record<string,number>;basis:string[];keep:string[]};

function Association({entry:r,data,refresh}:{entry:Entry;data:Result;refresh:()=>void}){
  const {tid,p,run,board}=useFlow();
  const [target,set]=useState(""),[basis,note]=useState("");
  const pending=r.status==="PENDING"?r.history[0]:undefined;
  const change=(action:string)=>run(async()=>{
    await api.data("fusion/associations",{batchId:p.governanceId,asset:r.asset,action,target:target==="keep"?"":target,basis,proof:r.proof});
    refresh();
  },action==="propose"?"已提交，待另一位审核人核对":action==="approve"?"归属已复核，请核对治理范围和任务状态":"已退回，原归属不变");
  return <article className="sp-divider sp-stack">
    <div className="sp-between">
      <strong>{r.domain==="PACS"?"影像检查":r.domain==="SLIDE"?"病理或图像":"文书"}　{r.date||"日期未展示"}　{r.personId||"患者未确认"}</strong>
      <span>{names[r.status]}</span>
    </div>
    <div className="sp-row"><small>{board.assets.find(a=>a.id===r.batchId)?.name} · {r.asset}</small>
      {(!r.outside||r.status!=="LINKED")&&<AssetLink tid={tid} row={r}/>}</div>
    {r.candidates.map(v=><div className="sp-between" key={v.episodeId}>
      <span>{v.label}　{v.start&&v.start+" 至 "+(v.end||"未提供")}　{v.episodeId}
        {r.target===v.episodeId&&<b> · 当前归属</b>}</span>
      <span className="sp-row">前 {v.before} 天 / 后 {v.after} 天
        <Link to={overview(tid,"browse")} state={{tenantId:tid,episode:v.episodeId,patient:true}}>患者 360° →</Link></span>
    </div>)}
    {r.outside&&<p className="sp-warn">有候选就诊超出当前批次或授权范围，请核对项目授权及接入批次后再确认。</p>}
    {r.status==="RECHECK"&&<p className="sp-warn">原依据已变化，当前按独立资料展示，请重新核对。</p>}
    {r.canPropose&&<div className="sp-row">
      <select aria-label="选择资料归属" value={target} onChange={e=>{set(e.target.value);note("");}}>
        <option value="">选择处理方式</option>
        <option value="keep">保留为独立资料</option>
        {!r.outside&&r.candidates.map(v=><option key={v.episodeId} value={v.episodeId} disabled={v.episodeId===r.target}>
          {v.episodeId} · {v.label}</option>)}
      </select>
      <select disabled={!target} aria-label="关联证据" value={basis} onChange={e=>note(e.target.value)}>
        <option value="">选择已核实的依据</option>
        {(target==="keep"?data.keep.filter(b=>r.personId||b!=="仅能确认患者"):data.basis).map(b=><option key={b}>{b}</option>)}
      </select>
      <button className="btn btn-sm" disabled={!target||!basis} onClick={()=>change("propose")}>提交归属复核</button>
    </div>}
    {pending&&<div className="sp-row">
      <strong>拟{pending.hidden?"关联范围外就诊":pending.target?"关联 "+pending.target:"独立保留"} · {pending.basis}</strong>
      {r.stale&&<span className="sp-warn">依据已变化，请退回</span>}
      {r.canReview&&<><button className="btn btn-primary btn-sm" disabled={r.stale} onClick={()=>change("approve")}>确认归属</button>
        <button className="btn btn-sm" onClick={()=>change("return")}>退回核查</button></>}
    </div>}
    {!!r.history.length&&<details><summary>归属历史 · {r.history.length} 单</summary>
      {r.history.map(h=><p key={h.id}>#{h.id} · {names[h.status]} · {h.hidden?"原就诊已超出候选范围":h.target||"独立资料"} · {h.basis} · {h.reviewed||h.created}</p>)}
    </details>}
  </article>;
}

export function Associations({dedicated=false}:{dedicated?:boolean}){
  const {p,s,board,tid}=useFlow();
  const [status,filter]=useState(""),[page,go]=useState(1),[query,find]=useState("");
  const [data,show]=useState<Result>(),[error,warn]=useState(""),[version,set]=useState(0);
  const scope=s.scope;
  const supported=scope&&!scope.start&&!scope.end&&!scope.department&&["images","notes","slides"].some(k=>
    scope.fields[k]?.includes("personId")&&scope.fields[k]?.includes("episodeId"));
  const batchId=p.governanceId;
  useEffect(()=>{
    if(!supported||!batchId)return;
    const c=new AbortController();
    show(undefined);warn("");
    api.data<Result>("fusion/associations",{batchId,status,page,query,size:5},c.signal)
      .then(d=>{if(!c.signal.aborted)show(d);}).catch(e=>{if(!c.signal.aborted)warn(errorMessage(e));});
    return ()=>c.abort();
  },[batchId,tid,supported,status,page,query,version,board]);
  if(!supported||!batchId||!error&&data&&!Object.keys(data.counts).length)return dedicated?
    <p className="sp-box">{!supported?"当前项目未获准按患者和就诊查看独立影像、文书或切片。":
      !batchId?"请先由项目负责人在数据接入中选择批次，建立治理任务。":"当前治理批次没有独立影像、文书或切片。"}</p>:null;
  return <section className="sp-box sp-stack" aria-label="独立资料归属">
    <div className="sp-between"><h2>独立资料与候选就诊</h2>
      <button className="btn-link" onClick={()=>set(v=>v+1)}>重新核对</button></div>
    <p>日期已平移。前窗从入院日向前计算，后窗从出院日向后计算，含边界。仅有时间接近不能确认归属，需核对来源证据。</p>
    <div className="sp-row">
      <select aria-label="归属状态" value={status} onChange={e=>{filter(e.target.value);go(1);}}>
        <option value="">全部状态</option>{Object.keys(names).slice(0,6).map(k=>
          <option key={k} value={k}>{names[k]} {data?.counts[k]??0}</option>)}
      </select>
      <input type="search" placeholder="患者代号或资料代号" aria-label="筛选独立资料" maxLength={80}
        value={query} onChange={e=>{find(e.target.value);go(1);}}/>
    </div>
    {error?<div role="alert">{error}</div>:!data?<p>正在核对候选就诊…</p>:<>
      {!data.total&&<p>当前条件下没有资料。</p>}
      {data.rows.map(r=><Association key={r.proof} entry={r} data={data} refresh={()=>set(v=>v+1)}/>)}
      <Pager {...data} go={go}/>
    </>}
  </section>;
}
