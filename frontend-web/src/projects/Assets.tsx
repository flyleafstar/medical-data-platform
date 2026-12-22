import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { BatchForm, type BatchFormSpec } from "../components/BatchForm";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { count, countNames, revision, stateNames, steps, type Step } from "../types/batches";
import { batchLink, exportNames, link, mineAssets, type Asset } from "./model";
import { Empty, Pager, Status, useCenter, useQuery } from "./shared";

type Difference={before:number;after:number;shared:number;added:number;removed:number;splitChanged:number};
const groups=Object.keys(steps) as Step[];
function Versions({row}:{row:Asset}){
  const {board,tid,project,unit}=useCenter();
  const choices=board.assets.filter(d=>d.step==="dataset"&&d.id!==row.id);
  const [other,setOther]=useState(choices.find(d=>d.label===row.label)?.id||choices[0]?.id||"");
  const [diff,compare]=useState<Difference>();
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  async function compute(){
    setBusy(true);setError("");
    try{compare(await api.projects<Difference>("compare",{before:other,after:row.id}));}
    catch(e){setError(errorMessage(e));}finally{setBusy(false);}
  }
  return <>
    {row.reviewValid===false&&<p className="pc-warn">项目复核依据已发生变化，不能继续导出此版本。请重新核对并冻结新版本。</p>}
    {row.frozenAt&&<p>冻结于科研库第 {row.frozenAt} 版 · {row.reviewValid?"复核仍有效":"等待重核"}</p>}
    {!!choices.length&&<div className="pc-section">
      <h3>版本对比</h3>
      <div className="pc-toolbar">
        <select aria-label="选择对比基准" disabled={busy} value={other} onChange={e=>{setOther(e.target.value);compare(undefined);}}>
          {choices.map(d=><option value={d.id} key={d.id}>{d.name} · {d.version}{d.inactive?"（已归档）":""}</option>)}
        </select>
        <button className="btn" disabled={busy||!other} onClick={()=>void compute()}>{busy?"计算中…":"对比当前版本"}</button>
      </div>
      {error&&<p role="alert" className="pc-warn">{error}</p>}
      {diff&&<div className="pc-preview" role="status">
        <strong>基准 {count(diff.before)} → 当前 {count(diff.after)} {unit}</strong>
        <p>共有 {count(diff.shared)} · 新增 {count(diff.added)} · 移除 {count(diff.removed)} · 分组变化 {count(diff.splitChanged)}</p>
        <small>按成员编号和训练、验证、测试分组比较。</small>
      </div>}
    </div>}
    <div className="pc-section"><h3>导出与下载 · {row.deliveries.length} 次申请</h3>
      {row.deliveries.map(d=><div key={d.id} className="pc-kind">
        <div><strong>{d.format.toUpperCase()} · 第 {d.version} 版</strong>
          <small>{d.created.slice(0,10)} · 审核 {d.approvals} 次 · 下载 {d.downloads} / {d.limit} 次</small></div>
        <Status text={exportNames[d.state]} state={d.state}/>
      </div>)}
      <div className="pc-actions">
        {!row.inactive&&!row.counts.blocked&&row.reviewValid!==false&&board.release==="PUBLISHED"&&
          <Link className="btn btn-primary" to={link("release",tid,row.projectId,{datasetId:row.id})}>申请导出</Link>}
        <Link className="btn" to={link("release",tid,row.projectId)}>发布与导出</Link>
        <Link className="btn" to={link("datasets",tid,project?.id,{datasetId:row.id})}>版本详情</Link>
      </div>
    </div>
  </>;
}

function Detail({row,edit,onCheck}:{row:Asset;edit:(spec:BatchFormSpec)=>void;onCheck:()=>void}){
  const {tid,project,board,editor,open,study,busy}=useCenter();
  const related=board.projects.filter(p=>mineAssets(p,board.assets).has(row.id));
  const parents=row.parents.map(key=>board.assets.find(a=>a.id===key)).filter((a):a is Asset=>!!a);
  const ready=!row.inactive&&!row.stale;
  const pid=project?.id;
  const step=row.step;
  return <aside className="pc-card pc-inspector" aria-label="资产详情">
    <div className="pc-heading"><h2>{row.name}{row.version&&" · "+row.version}</h2>
      <Status text={stateNames[row.status]} state={row.status}/></div>
    <small>{row.cohortName&&row.cohortName+" · "}{row.owner||"未分派"} · {row.created}</small>
    {row.note&&<p>{row.note}</p>}
    <div className="pc-actions">
      <Link className="btn" to={batchLink(row,tid,pid)}>查看成员与流转</Link>
      {editor&&ready&&row.origin!=="PENDING_MAPPING"&&
        <button className="btn btn-primary" onClick={()=>open({type:"create",source:row})}>用此{step==="dataset"?"版本":"批次"}立项</button>}
      {step==="govern"&&editor&&!row.inactive&&<button className="btn" disabled={busy} onClick={onCheck}>重新核验</button>}
      {step==="ingest"&&(editor||study)&&<Link className="btn" to={link("ingestion",tid,pid,{batchId:row.id})}>接入清单</Link>}
    </div>
    <div className="pc-totals">{Object.entries(countNames).filter(([k])=>k in row.counts&&(row.counts[k]||
        ["passed","finished","cases","blocked","orphans"].includes(k))).map(([k,title])=>
        <span key={k}>{k==="cases"?(study?"患者数":"融合事件"):title}<b>{count(row.counts[k])}</b></span>)}</div>
    {row.step==="dataset"&&<Versions key={row.id} row={row}/>}
    <div className="pc-section">
      <h3>关联项目与来源</h3>
      {!related.length&&<p className="pc-help">尚未关联项目</p>}
      {related.map(p=>{
        const task=p.tasks.find(t=>t.batchId===row.id);
        return <div className="pc-kind" key={p.id}>
          <Link to={link("projects",tid,p.id)}>{p.title}</Link>
          {task&&<Link to={link("tasks",tid,p.id,{jobId:task.id})}>查看任务 →</Link>}
          {p.referenceId===row.id&&<small>参考成员</small>}
        </div>;
      })}
      {!!parents.length&&<details><summary>上游批次 · {parents.length}</summary>
        {parents.map(a=><Link key={a.id} className="pc-parent" to={link("assets",tid,undefined,{step:a.step,id:a.id})}>
          {steps[a.step]} · {a.name}</Link>)}
      </details>}
    </div>
    {editor&&<div className="pc-section"><div className="pc-actions">
      <button className="btn" disabled={busy} onClick={()=>edit({action:"edit",item:row})}>编辑管理信息</button>
      <button className="btn" disabled={busy} onClick={()=>edit({action:row.archived?"restore":"archive",item:row})}>
        {row.archived?"恢复资产":"归档资产"}</button>
    </div></div>}
  </aside>;
}

export function Assets(){
  const {board,project,unit,tid,refresh}=useCenter();
  const {params,update}=useQuery();
  const {notify,reportError}=usePlatform();
  const [search,query]=useState("");
  const [page,move]=useState(1);
  const [form,edit]=useState<BatchFormSpec>();
  const [issue,error]=useState("");
  const [saving,setSaving]=useState(false);
  const detail=useRef<HTMLDivElement>(null);
  const selected=params.get("id");
  const phase=params.get("step") as Step;
  const step=groups.includes(phase)?phase:"ingest";
  const ids=project&&mineAssets(project,board.assets);
  const rows=board.assets.filter(a=>!ids||ids.has(a.id));
  const sorted=rows.filter(a=>a.step===step).sort((a,b)=>Number(a.automatic)-Number(b.automatic)||b.created.localeCompare(a.created));
  const chosen=sorted.find(a=>a.id===selected);
  const filter=params.get("filter")||(chosen?.inactive?"archived":"active");
  const results=sorted.filter(a=>(filter==="all"||a.inactive===(filter==="archived"))
    &&[a.name,a.label,a.owner,a.cohortName,a.version,a.id].join(" ").toLowerCase().includes(search.trim().toLowerCase()));
  const current=chosen&&results.includes(chosen)?Math.floor(results.indexOf(chosen)/8)+1:Math.min(page,Math.max(1,Math.ceil(results.length/8)));
  const displayed=results.slice((current-1)*8,current*8);
  const row=selected?displayed.find(a=>a.id===selected):displayed[0];
  useEffect(()=>{query("");move(1);},[step,project?.id]);
  async function save(path:string,body:object){
    if(saving)return;
    setSaving(true);error("");
    try{
      const result=await api.batches<{id:string}>(path,body);
      notify("已保存资产管理记录","success");edit(undefined);query("");
      await refresh();update({filter:"",id:result.id},true);
    }catch(e){if(form)error(errorMessage(e));else reportError(e);}
    finally{setSaving(false);}
  }
  const catalog={...board,items:board.assets};
  return <div className="pc-stack">
    <nav className="pc-metrics pc-asset-steps" aria-label="资产类型">{groups.map(s=>
      <button key={s} aria-pressed={step===s} onClick={()=>update({step:s,id:"",kind:"",filter:""})}>
        {steps[s]}<strong>{count(rows.filter(a=>a.step===s).length)}</strong>
      </button>)}</nav>
    <div className="pc-split">
      <section className="pc-card pc-list">
        <div className="pc-heading"><h2>{steps[step]}</h2>
          <Link to={link("batches",tid,project?.id,{step})}>全库批次管理 →</Link></div>
        <div className="pc-toolbar">
          <input type="search" placeholder="名称、版本或负责人" aria-label="查找资产" value={search}
            onChange={e=>{query(e.target.value);move(1);update({id:"",filter},true);}}/>
          <select aria-label="资产状态" value={filter} onChange={e=>{move(1);update({filter:e.target.value,id:""});}}>
            <option value="active">使用中</option><option value="archived">归档及暂停</option><option value="all">全部状态</option>
          </select>
        </div>
        <div className="pc-asset-cols pc-col"><span>名称 / 来源</span><span>范围</span><span>状态</span></div>
        {displayed.map(a=><button key={a.id} className="pc-asset-cols pc-row" aria-pressed={a.id===row?.id}
          onClick={()=>{update({id:a.id,step,filter});if(matchMedia("(max-width:1120px)").matches)
            requestAnimationFrame(()=>detail.current?.scrollIntoView({block:"start"}));}}>
          <span><strong>{a.name}{a.version&&" · "+a.version}</strong>
            <small>{a.automatic?"随来源分组":a.owner||"未分派"} · {a.created.slice(0,10)}</small></span>
          <span>{count(a.counts.cases)+" "+unit}
            <small>{step==="dataset"?a.deliveries.length+" 次申请":step==="ingest"?count(a.counts.files)+" 份文件":
              count(a.counts.passed)+" 通过"}</small></span>
          <Status state={a.reviewValid===false?"OUTDATED":a.status} text={a.reviewValid===false?"需重核":stateNames[a.status]}/>
        </button>)}
        {!displayed.length&&<Empty title="暂无符合条件的资产">
          <button className="pc-text" onClick={()=>{query("");move(1);update({kind:"",id:"",filter:"all"});}}>查看全部状态</button></Empty>}
        <Pager total={results.length} page={current} onPage={n=>{move(n);update({id:"",filter},true);}}/>
      </section>
      <div ref={detail} className="pc-detail">{row?<Detail key={row.id} row={row}
        edit={s=>{error("");edit(s);}} onCheck={()=>void save("change",{action:"check",...revision(row)})}/>:
        <div className="pc-card">{selected?"当前范围未找到该资产。":"选择一条资产查看来源、成员和交付记录。"}</div>}</div>
    </div>
    {form&&<BatchForm {...form} catalog={catalog} busy={saving} error={issue} save={save} close={()=>edit(undefined)}/>}
  </div>;
}
