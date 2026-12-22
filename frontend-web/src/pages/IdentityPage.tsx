import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { WorkDrawer } from "../components/WorkDrawer";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import type { RecordSummary } from "../types/records";

const actions = {KEEP:"保留现状", MERGE:"合并", SPLIT:"拆分", UNDO:"撤销"};
const states = {PENDING:"待复核", APPROVED:"已通过", REJECTED:"已退回"};
type Proposal = {action:keyof typeof actions; source?:string; target?:string; episodeIds?:string[]; changeId?:number; case?:string};
type Alert = {key:string; people:string[]; reason:string};
type Plan = {
  people:string[]; alert?:string;
  action:keyof typeof actions; undo?:number; version:number; affected:number; members:number; warnings:string[];
  moves:{episodeId:string; from:string; to:string}[];
};
type Change = Plan & {
  id:number; status:keyof typeof states; reason:string; author:string; reviewer:string; comment:string;
  submitted:string; reviewed:string; canReview:boolean; canUndo:boolean;
};
type Preview = Plan & {token:string};
type Person = {id:string; rows:RecordSummary[]};
const date = (s:string) => new Date(s).toLocaleString();
const label = (ep:RecordSummary) => [ep.anchorEventDate,ep.deptName,ep.primaryIcd10Name,ep.episodeId].filter(Boolean).join(" · ");

export default function IdentityPage(){
  const {index,canEdit,reload,notify,release,refreshTrigger} = usePlatform();
  const [params] = useSearchParams();
  const [cases,setCases] = useState<Alert[]>([]);
  const [history,setHistory] = useState<Change[]>([]);
  const [log,setLog] = useState(!canEdit);
  const [query,setQuery] = useState(params.get("person")||"");
  const [page,setPage] = useState(1);
  const [person,setPerson] = useState<Person>();
  const [review,setReview] = useState<Change>();
  const [preview,setPreview] = useState<Preview>();
  const [draft,setDraft] = useState<Proposal>();
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  useEffect(()=>{
    let live = true;
    void Promise.all([api.data<Change[]>("identity"),api.data<Alert[]>("identity/alerts")])
      .then(([changes,alerts])=>{if(live){setHistory(changes);setCases(alerts);}})
      .catch(e=>{if(live)setError(errorMessage(e));});
    return ()=>{live=false;};
  },[refreshTrigger]);

  const people = useMemo(()=>{
    const grouped = new Map<string,Person>();
    for(const ep of index??[]){
      if(!grouped.has(ep.personId)) grouped.set(ep.personId,{id:ep.personId,rows:[]});
      grouped.get(ep.personId)!.rows.push(ep);
    }
    return [...grouped.values()].sort((a,b)=>Number(!!b.rows[0].identityPending)-Number(!!a.rows[0].identityPending));
  },[index]);
  const rows = people.filter(p=>[p.id,...p.rows.map(label)].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const pending = history.filter(h=>h.status==="PENDING").length;
  const plan = preview||review;
  const stale = review && review.version!==release.version;
  const dialog = !!(person||plan);
  function close(){
    setPreview(undefined);setPerson(undefined);setReview(undefined);setDraft(undefined);setError("");
  }
  async function run(action:()=>Promise<void>){
    setBusy(true);setError("");
    try {await action();} catch(e){setError(errorMessage(e));} finally {setBusy(false);}
  }
  function inspect(change:Proposal){
    void run(async()=>{
      const data = await api.data<Preview>("identity/preview",change);
      setDraft(change);setPreview(data);setReview(undefined);
    });
  }
  async function submit(data:FormData,decision?:string){
    if(preview){
      await api.data("identity/submit",{...draft,token:preview.token,reason:data.get("reason")});
      notify("纠错已提交，等待其他账号复核","success");
    } else if(review){
      await api.data("identity/review",{id:review.id,decision,comment:data.get("reason"),acknowledged:data.has("ack")});
      notify(decision==="APPROVED"?(review.alert?"已记录复核结论":"归属已更新，科研库已转回草稿"):"申请已退回","success");
    }
    close();setLog(true);setPage(1);await reload();
  }
  const size = 12;
  const start = (page-1)*size;
  const alert = error && <p role="alert" className="rb-warn">{error}</p>;
  return <>
    <div className="page-header"><div><h1 className="page-title">患者主索引纠错</h1>
      <p className="page-desc">按科研库核对伪匿名就诊。合并、拆分和撤销须由其他账号复核，保留原始记录和审批历史。</p>
    </div></div>
    <section className="panel rb">
      <div className="rb-line rb-tabs">
        <button aria-pressed={!log} onClick={()=>{setLog(false);setPage(1);}}>患者索引 · {people.length}</button>
        <button aria-pressed={log} onClick={()=>{setLog(true);setPage(1);}}>纠错记录 · {pending} 待复核</button>
      </div>
      {!log && !!cases.length && <details className="rb-options id-alerts">
        <summary>需要人工核对的关联 · {cases.length} 项</summary>
        {cases.map(c=><div className="rb-line" key={c.key}>
          <span>{c.reason}</span>{c.people.map(id=>
            <button key={id} className="btn-link mono" onClick={()=>setPerson(people.find(p=>p.id===id))}>{id}</button>)}
          {canEdit && <button className="btn btn-sm" disabled={busy}
            onClick={()=>inspect({action:"KEEP",case:c.key})}>确认保留现状</button>}
        </div>)}
      </details>}
      <div className="rb-line rb-search">
        {log ? <span>共 {history.length} 条申请</span> :
          <input type="search" aria-label="检索主索引" value={query} placeholder="主索引、事件号、科室或诊断"
            onChange={e=>{setQuery(e.target.value);setPage(1);}}/>}
        <Pager page={page} size={size} total={log?history.length:rows.length} go={setPage}/>
        {!dialog && alert}
      </div>
      {!log ? !rows.length ? <p className="empty-state">未找到匹配的就诊</p> :
      <div className="table-wrap"><table className="data-table rb-table">
        <thead><tr><th>患者主索引</th><th>就诊</th><th>性别 / 年龄段</th><th>就诊摘要（日期已平移）</th><th>操作</th></tr></thead>
        <tbody>{rows.slice(start,start+size).map(p=>{
          const first = p.rows[0];
          return <tr key={p.id}>
            <td data-field="主索引" className="mono">{p.id}{first.identityPending && <small className="rb-warn">新增就诊待核实</small>}</td>
            <td data-field="就诊">{p.rows.length}</td><td data-field="人群">{first.patientGender} · {first.patientAgeBand}</td>
            <td data-field="就诊摘要">{label(first)}</td>
            <td data-field="操作"><button className="btn-link" onClick={()=>{setError("");setPerson(p);}}>{canEdit?"核对归属":"查看就诊"}</button></td>
          </tr>;
        })}</tbody>
      </table></div> : !history.length ? <p className="empty-state">暂无纠错申请</p> :
      <div className="table-wrap"><table className="data-table rb-table">
        <thead><tr><th>申请</th><th>原主索引 → 新主索引</th><th>提交人 / 时间</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>{history.slice(start,start+size).map(h=><tr key={h.id}>
          <td data-field="申请">#{h.id} · {actions[h.action]}</td><td data-field="归属">{h.alert?h.people.join("、"):h.moves[0].from+" → "+h.moves[0].to}<small>{h.moves.length} 次就诊变更</small></td>
          <td data-field="提交人">{h.author}<small>{date(h.submitted)}</small></td>
          <td data-field="状态">{states[h.status]}<small>{h.reviewer}</small></td>
          <td data-field="操作"><button className="btn-link" onClick={()=>{setError("");setReview(h);}}>
            {h.status==="PENDING" && h.canReview?"复核":"详情"}</button></td>
        </tr>)}</tbody>
      </table></div>}
    </section>
    {dialog && <WorkDrawer title={plan?actions[plan.action]+" · "+(preview?"预览影响":"申请 #"+review?.id):"核对就诊归属"}
      busy={busy} close={close}>
      {person && !plan && <Assignment person={person} people={people} canEdit={canEdit} busy={busy} inspect={inspect}/>}
      {plan && <>
        <strong>变更 {plan.moves.length} / {plan.members} 次就诊 · 涉及 {plan.affected} 个数据集版本</strong>
        {plan.alert && <p>核对索引　{plan.people.join("、")}</p>}
        <p>科研库第 {plan.version} 版 {plan.undo && " · 撤销申请 #"+plan.undo}</p>
        <div className="rb-preview">{plan.moves.map(m=><p key={m.episodeId}><strong>{m.from} → {m.to}</strong>
          <small>{index?.find(e=>e.episodeId===m.episodeId) ? label(index.find(e=>e.episodeId===m.episodeId)!) : m.episodeId}</small></p>)}</div>
        {plan.warnings.map(w=><p className="rb-warn" key={w}>{w}</p>)}
        {review && <><p>{review.author} · {date(review.submitted)} · {review.reason}</p>
          {review.reviewed && <p>{review.reviewer} · {date(review.reviewed)} · {states[review.status]} · {review.comment}</p>}
          {review.canUndo && <button className="btn" disabled={busy} onClick={()=>inspect({action:"UNDO",changeId:review.id})}>申请撤销</button>}
        </>}
        {(preview || review?.status==="PENDING" && review.canReview) && <form className="rb-form" onSubmit={e=>{
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          const decision = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value");
          void run(()=>submit(data,decision??undefined));
        }}>
          {plan.alert ? <p>此项只记录人工结论，原就诊归属和授权保持不变。</p> :
            <p className="rb-warn">通过后按新归属重算，旧导出授权失效。归属已变的快照需另存或重新分组。</p>}
          <label>{preview?"纠错原因":"复核意见"}<textarea name="reason" minLength={preview?4:2} maxLength={500} required placeholder="请勿填写姓名、证件号等身份信息"/></label>
          {review && !!plan.warnings.length && <label><input name="ack" type="checkbox"/>已核对冲突与分组影响</label>}
          {stale && <p className="rb-warn">科研库已更新，请退回后重新核对。</p>}
          <div className="rb-links">{preview ? <button className="btn btn-primary" disabled={busy}>提交纠错</button> : <>
            <button className="btn" value="REJECTED" disabled={busy}>退回</button>
            <button className="btn btn-primary" value="APPROVED" disabled={busy||stale}>通过并生效</button>
          </>}</div>
        </form>}
      </>}
      {alert}
    </WorkDrawer>}
  </>;
}

function Assignment({person,people,inspect,canEdit,busy}:{
  person:Person; people:Person[]; inspect:(data:Proposal)=>void; canEdit:boolean; busy:boolean;
}) {
  const [split,setSplit] = useState(false);
  const [target,setTarget] = useState("");
  const [ids,setIds] = useState<string[]>([]);
  const choices = people.filter(p=>p.id!==person.id && !p.rows[0].identityPending);
  const other = choices.find(p=>p.id===target);
  return <section className="rb">
    <strong>{person.id} · {person.rows.length} 次就诊</strong>
    {canEdit && person.rows[0].identityPending && <p>
      新增就诊因来源键有歧义已隔离。可选择保留的主索引，或
      <button className="btn-link" disabled={busy} onClick={()=>inspect({
        action:"SPLIT",source:person.id,episodeIds:person.rows.map(e=>e.episodeId),
      })}>核实为独立患者</button>
    </p>}
    {canEdit && <div className="rb-line rb-tabs">
      <button aria-pressed={!split} onClick={()=>setSplit(false)}>合并到已有主索引</button>
      <button disabled={person.rows.length<2} aria-pressed={split} onClick={()=>setSplit(true)}>拆出部分就诊</button>
    </div>}
    <div className="rb-preview">{person.rows.map(e=><p key={e.episodeId}><label>
      {split && <input type="checkbox" checked={ids.includes(e.episodeId)} onChange={ev=>setIds(ev.target.checked ?
        [...ids,e.episodeId] : ids.filter(id=>id!==e.episodeId))}/>}{label(e)}
    </label></p>)}</div>
    {canEdit && <div className="rb-form">
      {split ? <p>已选 {ids.length} 次，拆出后使用独立主索引。原索引至少保留一次就诊。</p> :
        <label>保留的主索引<select value={target} onChange={e=>setTarget(e.target.value)}>
          <option value="">请选择另一主索引</option>
          {choices.map(p=><option key={p.id} value={p.id}>{p.id} · {p.rows.length} 次 · {p.rows[0].patientGender} · {p.rows[0].patientAgeBand}</option>)}
        </select></label>}
      {!split && other && <div className="rb-preview">{other.rows.map(e=><p key={e.episodeId}>{label(e)}</p>)}</div>}
      <button className="btn btn-primary" disabled={busy || (split ? !ids.length || ids.length===person.rows.length : !other)}
        onClick={()=>inspect(split ? {action:"SPLIT",source:person.id,episodeIds:ids} : {action:"MERGE",source:person.id,target})}>预览纠错影响</button>
    </div>}
  </section>;
}
