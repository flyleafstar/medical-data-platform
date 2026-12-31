import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { governanceClient as api, type ResearchExport } from "../api/governanceClient";
import { exportNames, releaseNames } from "../projects/model";
import { count } from "../types/batches";
import { useFlow } from "./Flow";
import { deskUrl } from "../governance/model";
import { VariableGrid } from "./VariableGrid";
import { department } from "../types/course";
import { Contents, LabCheck } from "./DataTable";
import { describe, domains, eventPeriod, fields, path, population, rows, type Version } from "./model";

function VersionDetails({v}:{v:Version}){
  const {tid,s,run}=useFlow();
  const [params]=useSearchParams();
  const [open,show]=useState(params.get("datasetId")===v.datasetId);
  const [comment,note]=useState("");
  const published=v.status==="PUBLISHED";
  const spec=v.selection;
  const table=spec.domain==="analysis";
  const action=published?"revoke":"publish";
  return <article className="sp-box sp-stack">
    <div className="sp-between"><h2>{v.name}　{v.versionTag}</h2>
      <strong className={published?"sp-ok":"sp-warn"}>{releaseNames[v.status]||"已暂停"}</strong></div>
    <div className="sp-between">
      <strong>{population(v)} · {count(v.records)} 行</strong>
      <span>冻结于 {v.createdAt}</span>
    </div>
    <div>
      {v.criteria&&<p>入组　{v.cohortName} · {describe(v.criteria)}</p>}
      {table?<p>科研变量表 · 每次住院一行 · {spec.fields.length-2} 个变量{spec.plan?.treatment&&" · 首次执行 "+spec.plan.treatment}
        {spec.plan?.service?(s.scope?.variables?.includes("service")?" · 采样时科室 "+department(spec.plan.service):" · 已限定采样科室"):" · 全住院检验"}</p>:
        <p>记录　{domains[spec.domain]} · {rows[spec.rows]} · {spec.period==="event"?(eventPeriod(v.criteria,spec.rows)):spec.start+" 至 "+spec.end}</p>}
      <p>字段　{spec.fields.map(k=>spec.dictionary?.[k]?.label||fields[k]||k).join("、")}</p>
      <LabCheck review={v.delivery}/>
      {v.batchId&&["OWNER","REVIEW"].includes(s.duty)&&spec.domain!=="study"&&<Link to={deskUrl(tid,v.batchId,"balance")}>来源批次治理对账 →</Link>}
      {v.reviewer&&<p>处理记录　{v.reviewer} · {v.comment}</p>}
      {v.sha256&&<details><summary>版本依据</summary>
        <p>批次　{v.batchId}</p><p>快照　{v.sha256}</p><p>映射依据　{v.mappings||0} 条 · 发布修订号 {v.revision}</p>
      </details>}
    </div>
    <div className="sp-row">
      <button className="btn" aria-expanded={open} onClick={()=>show(!open)}>{open?"收起数据":"查看数据"}</button>
      {v.criteria?.encounter&&v.cohortId&&(s.duty==="RESEARCH"||s.duty==="OWNER")&&
        <Link className="btn" to={path(tid,"extract",{mode:"stay",cohortId:v.cohortId})}>追溯入组名单</Link>}
      {table&&v.cohortId&&(s.duty==="RESEARCH"||s.duty==="OWNER")&&
        <Link className="btn" to={path(tid,"extract",{mode:"variables",cohortId:v.cohortId,version:v.datasetId})}>复用变量定义</Link>}
      {published&&<Link to={path(tid,"delivery",{datasetId:v.datasetId})} className="btn btn-primary">申请导出</Link>}
    </div>
    {open&&spec.domain==="images"&&(!spec.fields.includes("pixelCopyId")?
      <small>本版仅含所选影像字段，不含原片或脱敏图像。</small>:!published&&<small>本版尚未发布，暂不提供脱敏图像预览。</small>)}
    {open&&(table?<VariableGrid body={{datasetId:v.datasetId}}/>:<Contents id={v.datasetId}/>)}
    {s.duty==="REVIEW"&&!published&&!v.canPublish&&v.status==="DRAFT"&&<p className="sp-warn">请由未参与资料编辑或版本冻结的审核人发布。</p>}
    {s.duty==="REVIEW"&&(published||v.canPublish)&&<div className="sp-row sp-divider">
      <label className="sp-grow">{published?"撤回理由":"发布意见"}<input value={comment} maxLength={500} onChange={e=>note(e.target.value)}
        placeholder={published?"仅撤销本版的导出和访问":"确认入组、明细、字段及授权范围"}/></label>
      <button className={published?"btn":"btn btn-primary"} disabled={!comment.trim()}
        onClick={()=>run(()=>api.versionRelease(action,v.datasetId,v.revision,comment),
          published?"已撤回本版并撤销本版授权":"此版本已发布")}>{published?"撤回本版":"发布本版"}</button>
    </div>}
  </article>;
}

export function Versions(){
  const {s,tid}=useFlow();
  const [params]=useSearchParams();
  const selected=params.get("datasetId");
  const [term,search]=useState("");
  const [status,filter]=useState("");
  const list=s.versions.filter(v=>(!status||v.status===status)&&(v.name+" "+v.versionTag).toLowerCase().includes(term.trim().toLowerCase()));
  if(selected)list.sort((a,b)=>Number(b.datasetId===selected)-Number(a.datasetId===selected));
  return <>
    <div className="sp-between">
      <div className="sp-row">
        <input type="search" aria-label="查找数据集" value={term} onChange={e=>search(e.target.value)} placeholder="名称或版本号"/>
        {s.duty!=="READ"&&<select value={status} aria-label="版本状态" onChange={e=>filter(e.target.value)}>
          <option value="">全部状态</option>
          {Object.entries({...releaseNames,SUSPENDED:"已暂停"}).map(([k,v])=><option key={k} value={k}>{v}</option>)}
        </select>}
      </div>
      {(s.duty==="OWNER"||s.duty==="RESEARCH")&&<Link to={path(tid,"extract")}>取数并冻结新版 →</Link>}
    </div>
    {!list.length&&<div className="sp-box sp-empty">暂无符合条件的数据集版本</div>}
    {list.map(v=><VersionDetails key={v.datasetId+v.revision} v={v}/>)}
  </>;
}

function Ticket({r}:{r:ResearchExport}){
  const {run}=useFlow();
  const [comment,note]=useState("");
  const action=(decision:"APPROVE"|"REJECT"|"REVOKE")=>run(()=>api.reviewExport(r.id,decision,comment),"申请已更新");
  return <article className="sp-line sp-stack">
    <div className="sp-between"><strong>{r.datasetName} · {r.versionTag}　{r.format.toUpperCase()}</strong>
      <span>{exportNames[r.status]} · 已下载 {r.downloadCount}/{r.maxDownloads} 次</span></div>
    <div><p>{r.requestedByName} · {r.purpose}</p>
      <p>有效期至 {new Date(r.expiresAt).toLocaleString("zh-CN")} · 修订 {r.version}</p>
      {r.reviewComments.map((c,i)=><p key={i}>{c}</p>)}</div>
    {r.canDownload&&<div><button className="btn btn-primary" onClick={()=>run(()=>api.download(r),"已下载核准文件")}>下载文件</button></div>}
    {(r.canRevoke||r.canReview)&&<div className="sp-row">
      <label className="sp-grow">操作意见<input value={comment} maxLength={500} onChange={e=>note(e.target.value)}/></label>
      {r.canReview?<><button className="btn" disabled={!comment.trim()} onClick={()=>action("REJECT")}>驳回</button>
        <button className="btn btn-primary" disabled={!comment.trim()} onClick={()=>action("APPROVE")}>
          {r.status==="PENDING_FIRST"?"初审通过":"复审通过"}</button></>:
        <button className="btn" disabled={!comment.trim()} onClick={()=>action("REVOKE")}>撤销申请</button>}
    </div>}
  </article>;
}

export function Delivery(){
  const {s,run,tid,board}=useFlow();
  const [params]=useSearchParams();
  const versions=s.versions.filter(v=>v.status==="PUBLISHED");
  const [key,select]=useState(params.get("datasetId")||"");
  const [items,set]=useState<ResearchExport[]>([]);
  const [mine,filter]=useState(s.duty==="REVIEW");
  const v=versions.find(v=>v.datasetId===key);
  useEffect(()=>{
    let active=true;
    api.exportRequests().then(rows=>{if(active)set(rows);}).catch(err=>{
      if(active)void run(()=>Promise.reject(err));
    });
    return ()=>{active=false;};
  },[board]);
  const visible=items.filter(r=>!mine||r.canReview);
  function apply(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    if(!v)return;
    const d=Object.fromEntries(new FormData(e.currentTarget));
    void run(()=>api.applyForExport({datasetId:v.datasetId,revision:v.revision,purpose:String(d.purpose),
      format:d.format as ResearchExport["format"],expiresInHours:Number(d.hours),maxDownloads:Number(d.max)}),"导出申请已提交，等待两名审核人审批");
  }
  return <>
    <form className="sp-box sp-stack" onSubmit={apply}>
      <div className="sp-between"><h2>受控导出</h2><Link to={path(tid,"versions")}>按版本查看与发布 →</Link></div>
      <label>已发布版本<select required value={v?.datasetId||""} onChange={e=>select(e.target.value)}>
        <option value="">{versions.length?"选择要交付的版本":"还没有可导出的版本"}</option>
        {versions.map(item=><option key={item.datasetId} value={item.datasetId}>{item.name} · {item.versionTag} · {count(item.records)} 行</option>)}
      </select></label>
      {v&&<>
        <p>{v.selection.fields.map(f=>v.selection.dictionary?.[f]?.label||fields[f]||f).join("、")}</p>
        <LabCheck review={v.delivery}/>
        {v.selection.domain==="analysis"&&<p>建议选择 ZIP，内含 CSV、JSONL、变量字典和逐格追溯编号。缺失值留空，诊断编码按文本读取。</p>}
        <div className="sp-grid">
          <label>格式<select name="format"><option value="zip">ZIP · 数据与清单</option>
            <option value="csv">CSV</option><option value="jsonl">JSONL</option></select></label>
          <label>有效小时<input required name="hours" type="number" min={1} max={72} defaultValue={24}/></label>
          <label>最多下载次数<input required name="max" type="number" min={1} max={5} defaultValue={1}/></label>
        </div>
        <div className="sp-row">
          <label className="sp-grow">导出用途<input name="purpose" required minLength={4} maxLength={500} placeholder="说明用途和接收范围"/></label>
          <button className="btn btn-primary">提交双审</button>
        </div>
      </>}
    </form>
    <section className="sp-box">
      <div className="sp-between"><h2>申请记录 · {visible.length}</h2>
        {s.duty==="REVIEW"&&<label className="sp-check"><input type="checkbox" checked={mine} onChange={e=>filter(e.target.checked)}/>只看待我审批</label>}
      </div>
      {!visible.length&&<p className="sp-empty">暂无申请</p>}
      {visible.map(r=><Ticket key={r.id+r.status} r={r}/>)}
    </section>
  </>;
}
