import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import { useFlow } from "./Flow";
import { PatientLabs } from "./PatientLabs";
import { LabCorrections, type Correction } from "./LabCorrections";

type Group={batch:string; batchId:string; kind:string; label:string; count:number};
type Decision=Group&{id:number; action:"EXCLUDE"|"LINK"|"PATIENT_ONLY"; status:string; reason:string; comment?:string; created:string;
  recheckCount:number; superseded:number};
type Impact={count:number; cohorts?:string[]; tasks:{id:string;title:string}[]; versions:{datasetId:string;name:string;versionTag:string}[]};
type Backlog={batchId:string;batch:string;count:number};
type Preview={proof:string;groups:Record<string,number>;patientIssues:Record<string,number>;eligible:number;anchors:number};
type Queue={backlog?:Backlog[];patientLabs?:boolean;groups:Group[];history:Decision[];impact?:Impact;corrections:Correction[];restricted?:boolean};
type Row={ref:string; line:number; table?:number; code?:string; unit?:string; value?:number; episodeId?:string; personId?:string;
  date?:string;canPatientOnly?:boolean;patientIssue?:string;name?:string;concept?:string;previousPatientDecision?:number;previousPersonId?:string;
  minutesFromAdmission?:number;previousDecision?:number;previousEpisodeId?:string;candidates?:string[];candidateCount?:number};
type Detail={rows:Row[]; proof:string; total:number; page:number; size:number; canLink:boolean; canPatientOnly:boolean;
  patientOnlyCount:number;stale:boolean;paused:boolean;patientFilter:string;available:number;groupCount:number};
const states:Record<string,string>={PENDING:"待复核",LINKED:"已关联就诊",PATIENT_ONLY:"仅关联患者",RECHECK:"关联依据已变化",RETURNED:"已退回",EXCLUDED:"已排除"};
const action={LINK:"关联到就诊",PATIENT_ONLY:"仅关联患者",EXCLUDE:"排除并留档"};

function Retained({source}:{source:Backlog}){
  const {run}=useFlow();
  const [data,show]=useState<Preview>();
  const batchId=source.batchId;
  return <section className="sp-box sp-stack" aria-label="历史检验补登记">
    <div className="sp-between">
      <h2>仅留原件的检验 · {count(source.count)} 条</h2>
      {data?<button className="btn-link" onClick={()=>show(undefined)}>收起预览</button>:
        <button className="btn btn-sm" onClick={()=>run(async()=>{
          show(await api.data<Preview>("intake/backlog",{batchId,action:"preview"}));
        })}>预览补登记</button>}
    </div>
    <p>{source.batch} · 从已核实的 MIMIC-IV Demo 原件核对未登记行，预览不更改数据。</p>
    {data&&<>
      {Object.entries(data.groups).map(([reason,n])=><div key={reason} className="sp-between">
        <span>{reason}</span><b>{count(n)} 条</b></div>)}
      <p>其中 {count(data.eligible)} 条可申请仅关联患者。
        {!!data.anchors&&"将依据原件补齐 "+count(data.anchors)+" 次住院的入出院时刻。"}
        确认后进入接入复核，不自动关联患者或就诊。治理人员提单后由另一位审核人核对。</p>
      {Object.entries(data.patientIssues).map(([issue,n])=><small key={issue}>暂不能仅关联患者 · {issue}，共 {count(n)} 条</small>)}
      <div><button className="btn btn-primary" onClick={()=>run(async()=>{
        await api.data("intake/backlog",{batchId,action:"register",proof:data.proof});
      },"已补登记至异常复核，保留原件及既有版本")}>确认补登记至异常复核</button></div>
    </>}
  </section>;
}

export function IntakeReview({dedicated=false}:{dedicated?:boolean}){
  const {s,board,run}=useFlow();
  const [params,change]=useSearchParams();
  const batch=params.get("reviewBatch")||"";
  const [raw,show]=useState<Queue>(),[error,warn]=useState("");
  const [detail,open]=useState<{group:Group|Decision; page:Detail}>();
  const [reason,note]=useState(""),[checked,choose]=useState<Row[]>([]);
  const selected=checked.map(r=>r.ref);
  const reviewer=s.duty==="REVIEW";
  useEffect(()=>{open(undefined);note("");choose([]);},[board,batch]);
  useEffect(()=>{
    const c=new AbortController();
    api.data<Queue>("intake/issues",undefined,c.signal).then(q=>{if(!c.signal.aborted){show(q);warn("");}})
      .catch(e=>{if(!c.signal.aborted)warn(errorMessage(e));});
    return ()=>c.abort();
  },[board]);
  useEffect(()=>{
    if(raw&&batch)document.getElementById("review-scope")?.scrollIntoView({block:"center"});
  },[raw,batch]);
  if(error)return <div role="alert">异常清单加载失败　{error}</div>;
  if(!raw)return dedicated?<p role="status">正在核对接入批次与复核记录…</p>:null;
  const include=(r:{batchId:string})=>!batch||r.batchId===batch;
  const data={...raw,groups:raw.groups.filter(include),history:raw.history.filter(include)};
  const corrections=<>{batch&&<div className="sp-strip" id="review-scope">
    <span>异常复核 · {board.assets.find(a=>a.id===batch)?.name||"未找到选中批次"}</span>
    <button className="btn-link" onClick={()=>{params.delete("reviewBatch");change(params);}}>查看全部批次 →</button>
  </div>}{raw.backlog?.filter(include).map(b=><Retained source={b} key={b.batchId+board.version}/>)}
    <LabCorrections items={(raw.corrections||[]).filter(include)}/></>;
  if(!data.history.length&&!data.groups.length)return <>{corrections}
    {dedicated&&(raw.restricted||!raw.corrections?.some(include))&&<p className="sp-box">{raw.restricted?
      "当前项目限定了科室或日期。无法确认归属的异常记录已隐藏，原复核单仍保留。":"当前范围暂无异常复核单或检验更正申请。"}</p>}</>;
  const {impact}=data;
  const pending=data.history.filter(d=>d.status==="PENDING");
  const queue:(Decision|Group)[]=[...pending,...data.groups];
  const done=data.history.filter(d=>d.status!=="PENDING");
  const reset=()=>{open(undefined);note("");choose([]);};
  function inspect(group:Group|Decision,n=1,patientFilter=""){
    void run(async()=>{
      const match="id" in group?{decisionId:group.id}:{batchId:group.batchId,kind:group.kind};
      const page=await api.data<Detail>("intake/inspect",{...match,page:n,size:10,patientFilter});
      if(group!==detail?.group||page.proof!==detail.page.proof)reset();
      open({group,page});
    });
  }
  const group=detail?.group,page=detail?.page;
  const ticket=group&&"id" in group?group:undefined;
  const patientOnly=checked.length?checked.every(r=>r.canPatientOnly):page?.canPatientOnly;
  const eligiblePage=page?.rows.filter(r=>r.canPatientOnly&&!selected.includes(r.ref))||[];
  const propose=(action:string)=>run(async()=>{
    await api.data("intake/propose",{batchId:group?.batchId,kind:group?.kind,proof:page?.proof,action,reason,
      patientFilter:page?.patientFilter,selected:selected.length?selected:undefined});
    reset();show(undefined);
  },"已交由另一名审核人复核");
  const decide=(decision:string)=>run(async()=>{
    await api.data("intake/review",{decisionId:ticket?.id,proof:page?.proof,comment:reason,decision});
    reset();show(undefined);
  },"异常复核已记录");
  return <>{corrections}<section className="sp-box sp-stack">
    <div className="sp-between"><h2>异常数据复核</h2>
      <span>待处理 {count(data.groups.reduce((n,g)=>n+g.count,0))} 条 · 待复核 {pending.length} 单</span></div>
    {impact&&<div className="qa-impact sp-stack" role="status">
      <strong className="sp-warn">项目内 {count(impact.count)} 条已关联检验需重新核验</strong>
      <p>就诊或患者归属已变化。复核前暂停使用这些记录，原快照和审批保留。</p>
      {!!impact.tasks.length&&<p>受影响的治理任务　{impact.tasks.map(t=>t.title).join("、")}</p>}
      {!!impact.cohorts?.length&&<p>相关入组名单　{impact.cohorts.join("、")}</p>}
      {!!impact.versions.length&&<p>暂停取数和下载的版本　{impact.versions.map(v=>v.name+" · "+v.versionTag).join("、")}</p>}
    </div>}
    {!!(data.groups.length+pending.length)&&<p>隔离记录不进入科研取数。可按批次和原因成组处理，也可勾选部分记录。排除后保留原件和复核历史。</p>}
    {queue.map(g=><button key={"id" in g?g.id:g.batchId+g.kind} className="qa-check"
      onClick={()=>inspect(g)}>
      <span>{g.label}<small>{g.batch}{"id" in g?" · "+action[g.action]:""}</small></span>
      <span>{count(g.count)} 条</span><span>{"id" in g?"复核申请":"查看明细"} →</span>
    </button>)}
    {page&&group&&<div className="qa-impact sp-stack">
      <div className="sp-between"><strong>{group.batch} · {group.label}</strong>
        <button className="btn btn-sm" onClick={reset}>收起明细</button></div>
      {ticket&&<p>申请{action[ticket.action]} · {ticket.reason}</p>}
      {group.kind==="PRECISION"&&<p>请核对入院、出院和采样的原始时间。只有日期、仅精确到分钟或时区不明时，不能据此关联住院。</p>}
      {!ticket&&(!!page.patientFilter||page.available>0&&page.available<page.groupCount)&&<div className="sp-row">
        {Object.entries({"":"全部 "+count(page.groupCount),eligible:"可仅关联患者 "+count(page.available),
          other:"暂不能关联 "+count(page.groupCount-page.available)}).map(([k,name])=>
          <button className={"btn btn-sm"+(page.patientFilter===k?" btn-primary":"")} key={k}
            aria-pressed={page.patientFilter===k} onClick={()=>inspect(group,1,k)}>{name}</button>)}
      </div>}
      {page.stale&&<p className="sp-warn">申请内容、岗位权限或关联依据已变化，请退回后再核对。</p>}
      {page.paused?<p>来源批次已归档。恢复后需重新核对，已送审的申请可退回。</p>:
        !page.canLink&&!ticket&&!page.patientOnlyCount&&<p>当前证据或项目授权不足以申请关联。请核对原表和患者归属，确认排除时{page.patientFilter&&"切回全部并勾选对应记录，"}填写理由，由另一名审核人复核。</p>}
      {!!page.patientOnlyCount&&(!ticket||ticket.action==="PATIENT_ONLY")&&<p>
        {page.patientOnlyCount<page.total&&"其中 "+count(page.patientOnlyCount)+" 条可仅关联患者，勾选后申请。"}
        患者归属明确且有检验结果，尚不能确认就诊。仅关联患者后不计入住院检验，也不进入科研取数。
      </p>}
      {!ticket&&!reviewer&&!page.canPatientOnly&&!!eligiblePage.length&&<div>
        <button className="btn-link" disabled={checked.length+eligiblePage.length>500}
          onClick={()=>choose([...checked,...eligiblePage])}>勾选本页可仅关联患者的记录</button>
      </div>}
      {page.rows.map(r=><label key={r.ref} className="sp-check">
        {!page.paused&&!ticket&&!reviewer&&page.patientFilter!=="other"&&<input type="checkbox" checked={selected.includes(r.ref)} disabled={checked.length>=500&&!selected.includes(r.ref)}
          onChange={()=>choose(selected.includes(r.ref)?checked.filter(i=>i.ref!==r.ref):[...checked,r])}/>}
        <span>{r.table!=null&&`第 ${r.table} 张表`}第 {r.line} 行
          {(r.name||r.code!=null||r.value!=null||r.concept)&&<>　{r.name} {r.code}　{r.value??r.concept??"结果未展示"} {r.unit}</>}
          {r.date&&<small>　平移日期 {r.date}</small>}
          {r.patientIssue&&<small>　{r.patientIssue}</small>}
          {r.previousPatientDecision&&<small>　原患者复核单 #{r.previousPatientDecision} {r.previousPersonId}</small>}
          {r.previousDecision&&<small>　原复核单 #{r.previousDecision}{r.previousEpisodeId&&" · 原就诊 "+r.previousEpisodeId}</small>}
          {r.episodeId?(page.canLink?"　候选就诊 ":"　来源事件 ")+[r.personId,r.episodeId].filter(Boolean).join(" / "):
            r.canPatientOnly?<strong className="sp-ok">　可仅关联患者 {r.personId}</strong>:r.personId&&"　患者 "+r.personId}
          {r.minutesFromAdmission!=null&&" · 入院后 "+r.minutesFromAdmission+" 分钟"}
          {r.candidates&&<small>　命中 {r.candidateCount} 次住院 · {r.candidates.join("、")}{r.candidates.length!==r.candidateCount?" 等":""}</small>}</span>
      </label>)}
      {page.total>page.size&&<div className="sp-row">
        <button className="btn btn-sm" disabled={page.page===1} onClick={()=>inspect(group,page.page-1,page.patientFilter)}>上一页</button>
        第 {page.page} / {Math.ceil(page.total/page.size)} 页
        <button className="btn btn-sm" disabled={page.page*page.size>=page.total} onClick={()=>inspect(group,page.page+1,page.patientFilter)}>下一页</button>
      </div>}
      {!page.paused&&!ticket&&!reviewer&&page.patientFilter!=="other"&&page.total>0&&<>
        <label>处理理由<input maxLength={300} value={reason} onChange={e=>note(e.target.value)}/></label>
        <div className="sp-row"><span>本次处理{selected.length?"选中 "+selected.length:(page.patientFilter?"筛选内全部 ":"整组 ")+count(page.total)} 条</span>
          {!!selected.length&&<button className="btn-link" onClick={()=>choose([])}>清除勾选</button>}
          {page.canLink&&<button className="btn btn-primary" disabled={reason.trim().length<4} onClick={()=>propose("LINK")}>申请关联就诊</button>}
          {!!page.patientOnlyCount&&<button className="btn btn-primary" disabled={!patientOnly||reason.trim().length<4}
            onClick={()=>propose("PATIENT_ONLY")}>申请仅关联患者</button>}
          {!page.patientFilter&&<button className="btn" disabled={reason.trim().length<4} onClick={()=>propose("EXCLUDE")}>申请排除并留档</button>}
        </div>
      </>}
      {ticket&&reviewer&&<>
        <label>异常复核意见<input maxLength={300} value={reason} onChange={e=>note(e.target.value)}/></label>
        <div className="sp-row">
          <button className="btn btn-primary" disabled={page.stale||reason.trim().length<2||ticket.action==="PATIENT_ONLY"&&!page.canPatientOnly} onClick={()=>decide("APPROVE")}>同意{action[ticket.action]}</button>
          <button className="btn" disabled={reason.trim().length<2} onClick={()=>decide("RETURN")}>退回处理</button>
        </div>
      </>}
    </div>}
    {!!done.length&&<details><summary>复核历史 · {done.length} 单</summary>
      {done.map(d=><div key={d.id} className="sp-divider">#{d.id} · {d.created} · {d.batch} · {d.label} · {count(d.count)} 条　{states[d.status]}
        {d.recheckCount>0?" · "+count(d.recheckCount)+" 条待重核":d.superseded>0?" · 其中 "+count(d.superseded)+" 条已另行处理":""}
        <p>{d.reason} · {d.comment}</p></div>)}
    </details>}
  </section>{raw.patientLabs&&<PatientLabs batchId={batch}/>}</>;
}
