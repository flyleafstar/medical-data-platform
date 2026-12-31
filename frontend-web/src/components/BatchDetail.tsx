import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { deskUrl } from "../governance/model";
import { link } from "../projects/model";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { batchActions, catalogLink, count, countNames, revision, stateNames, steps,
  type Batch, type Catalog, type Members } from "../types/batches";
import type { MultimodalEpisode } from "../types/cdm";
import type { BatchFormSpec } from "./BatchForm";

function Roster({row}:{row:Batch}){
  const {activeTenant,openEpisodeDrawer}=usePlatform();
  const [data,setData]=useState<Members>();
  const [page,setPage]=useState(1);
  const [term,setTerm]=useState("");
  const [query,setQuery]=useState("");
  const [filter,setFilter]=useState("");
  const [error,setError]=useState("");
  const tid=activeTenant.tenantId;
  useEffect(()=>{
    let live=true;
    setData(undefined);setError("");
    void api.batches<Members>("detail",{id:row.id,filter,query,page,size:8})
      .then(r=>{if(live)setData(r);}).catch(e=>{if(live)setError(errorMessage(e));});
    return ()=>{live=false;};
  },[row.id,filter,page,query,row.signature]);
  async function openEpisode(id:string) {
    if(row.step==="dataset"){
      try {
        const item = await api.data<MultimodalEpisode>("records/episode",{datasetId:row.id,episodeId:id});
        openEpisodeDrawer({...item,focus:{tab:"overview"}});
      } catch(e){setError(errorMessage(e));}
      return;
    }
    const ep=api.getEpisodesSnapshot().find(x=>x.episodeId===id);
    if(ep) openEpisodeDrawer(ep);
  }
  return <section className="batch-roster">
    <form className="work-search" onSubmit={e=>{e.preventDefault();setQuery(term.trim());setPage(1);}}>
      <input aria-label="检索成员" placeholder="输入脱敏编号" maxLength={120} type="search" value={term} onChange={e=>setTerm(e.target.value)}/>
      <button className="btn btn-sm">检索</button>
    </form>
    <select value={filter} aria-label="成员状态" onChange={e=>{setFilter(e.target.value);setPage(1);}}>
      <option value="">全部成员</option><option value="passed">质控通过</option>
      <option value="blocked">质控阻断</option><option value="flagged">含质控提示</option>
    </select>
    {error?<p role="alert" className="research-error">{error}</p>:!data?<p>载入中…</p>:<>
      {!data.rows.length&&<p>暂无符合条件的成员。</p>}
      {data.rows.map(m=><div key={m.ref}>
        <strong className="mono">{m.ref}</strong>
        <div className="batch-line"><span>{row.step==="dataset"?"当前质控 · ":""}{m.pass?"通过":"阻断"}{m.flagged?" · 有提示":""} · {m.sources.length} 个来源</span>
          {activeTenant.oncologyStudy?
            <Link to={"/oncology?"+new URLSearchParams({tenantId:tid,ref:m.ref,...(row.step==="dataset"?{datasetId:row.id}:{}),...(row.cohort?{cohort:row.cohort}:{})})}>查看病程</Link>:
            <button className="btn-link" onClick={()=>void openEpisode(m.ref)}>查看档案</button>}</div>
      </div>)}
      <div className="work-pager">
        <button className="btn btn-sm" disabled={data.page===1} onClick={()=>setPage(data.page-1)}>上一页</button>
        {count(data.total)} 条 · {data.page}/{Math.max(1,Math.ceil(data.total/data.size))}
        <button className="btn btn-sm" disabled={data.page*data.size>=data.total} onClick={()=>setPage(data.page+1)}>下一页</button>
      </div>
    </>}
  </section>;
}

export function BatchDetail({row,catalog,open,save,busy,back}:{row:Batch;catalog:Catalog;open:(s:BatchFormSpec)=>void;
  save:(action:string,body:object)=>Promise<void>;busy:boolean;back:()=>void}) {
  const {activeTenant,canEdit}=usePlatform();
  const tid=activeTenant.tenantId;
  const study=activeTenant.oncologyStudy;
  const [tab,setTab]=useState("概览");
  const ready=!row.inactive&&!row.stale;
  const find=(id:string)=>catalog.items.find(x=>x.id===id);
  function group(label:string,ids:string[]) {
    if(!ids.length) return null;
    return <div className="batch-lineage"><h4>{label} · {ids.length}</h4>
      {ids.map(id=>{const b=find(id);return b?<Link key={id} to={catalogLink(tid,b.step,b.id)}>
        <small>{steps[b.step]}{b.inactive?" · 已暂停":""}</small>
        {b.name}{b.version?" · "+b.version:""} <span aria-hidden>↗</span></Link>:<p key={id}>{id}</p>;})}
    </div>;
  }
  const url="?"+new URLSearchParams({tenantId:tid,batchId:row.id});
  const nextActions = <>
    {row.step!=="dataset"&&<Link className="btn btn-primary" to={deskUrl(tid,row.id)}>规则与数据追溯</Link>}
    {row.step!=="dataset"&&!study&&<Link className="btn" to={deskUrl(tid,row.id,"balance")}>治理对账</Link>}
    {row.projectJobs?.map(job=>
      <Link key={job.taskId} className="btn btn-primary" to={link("tasks",tid,job.projectId,{jobId:job.taskId})}>
        项目任务 · {job.project}
      </Link>)}
    {row.step==="ingest" && <>
      {canEdit && ready && row.origin!=="PENDING_MAPPING" &&
        <button className="btn btn-primary" onClick={()=>open({action:"govern",item:row})}>建立治理批次</button>}
      {(canEdit||study)&&<>
        <Link className="btn" to={"/"+url+"&tab=browse"}>预览数据</Link>
        <Link className="btn" to={"/ingestion"+url}>查看接入清单</Link></>}
    </>}
    {row.step==="govern" && !row.inactive && <>
      {canEdit&&<button className="btn" disabled={busy} onClick={()=>void save("change",{...revision(row),action:"check"})}>重新核验</button>}
      {study?<Link className="btn" to={"/oncology?"+new URLSearchParams({tenantId:tid,cohort:row.cohort})}>查看病程</Link>:
        ready&&canEdit&&<><Link className="btn" to={"/privacy"+url}>查看脱敏</Link>
          <Link className="btn" to={"/quality"+url}>处理质控</Link><Link className="btn" to={"/fusion"+url}>查看融合</Link></>}
    </>}
    {ready&&canEdit&&!row.projectJobs?.length&&row.step==="govern"&&
      <button className="btn" disabled={!row.counts.eligible}
        onClick={()=>open({action:"dataset",item:row})}>生成科研数据集</button>}
    {row.step==="dataset" && <>
      {ready&&!row.counts.blocked&&<Link className="btn btn-primary" to={"/release?"+new URLSearchParams({tenantId:tid,datasetId:row.id})}>发布与导出</Link>}
      <Link className="btn" to={"/datasets?"+new URLSearchParams({tenantId:tid,datasetId:row.id})}>查看版本</Link>
    </>}
  </>;
  return <aside className="panel batch-detail" aria-label="所选项目详情">
    <div className="batch-detail-top">
      <div className="batch-line"><span>{steps[row.step]}{row.version?" · "+row.version:""}</span>
        <button type="button" className="btn-link batch-back" onClick={back}>返回列表</button>
        <em data-state={row.status}>{stateNames[row.status]}</em></div>
      <h3>{row.name}</h3><p className="mono">{row.id}</p>
      <div className="work-toolbar">{nextActions}</div>
    </div>
    <nav className="batch-minitabs" aria-label="详情页签">{["概览","成员","流转与记录"].map(x=>
      <button key={x} type="button" aria-pressed={tab===x} onClick={()=>setTab(x)}>{x}</button>)}</nav>
    <div className="batch-detail-body">
      {tab==="概览"?<>
        {!!row.projectJobs?.length&&<p>此批次已关联项目。请从项目任务查看分工、复核进度和交付版本。</p>}
        {row.stale&&<p className="batch-warning">{row.step==="govern"?"批次范围或质控状态已变化，请重新核验。":"上游发生变化，请核验来源。材料已移出范围时需重新建批。"}</p>}
        {row.status==="PAUSED"&&<p className="batch-warning">上游已归档，请在流转记录中恢复上游。</p>}
        <dl className="batch-meta">
          <dt>负责人</dt><dd>{row.owner||"未分派"}</dd>
          <dt>创建时间</dt><dd>{row.created}</dd>
          {row.label&&<><dt>{row.step==="dataset"?"冻结名称":"数据来源"}</dt><dd>{row.label}</dd></>}
          {row.cohortName&&<><dt>研究队列</dt><dd>{row.cohortName}</dd></>}
          {row.automatic&&<><dt>分组方式</dt><dd>随接入来源更新</dd></>}
          {row.note&&<><dt>备注</dt><dd>{row.note}</dd></>}
          {row.step==="dataset"&&<><dt>版本指纹</dt><dd className="mono">{row.digest}</dd></>}
        </dl>
        <div className="batch-counts">{Object.entries(countNames).filter(([k])=>
          k in row.counts && !(row.step==="dataset"&&k==="units") && (row.counts[k]||["finished","blocked","passed","orphans","cases"].includes(k)))
          .map(([k,label])=><div key={k}><span>{k==="cases"?(study?"患者数":"融合事件"):label}</span><b>{count(row.counts[k])}</b></div>)}</div>
        {row.step==="govern"&&<p>{row.check?"最近核验 "+row.check.date+" · "+row.check.operator+" · 工作空间第 "+row.check.version+" 版":"按当前来源实时汇总，重新核验可保存记录。"}
          {study?" 质控提示单独列示。":" 各来源的关联事件可能重叠，合并时按事件去重。"}</p>}
        {row.step==="dataset"&&<p>{row.frozenContent?"已冻结成员、分组和可发布内容。":"旧版本只固定成员与分组，明细按当前库显示。"} 下载需独立双审。</p>}
        {canEdit&&<div className="work-toolbar">
          <button className="btn" disabled={busy} onClick={()=>open({action:"edit",item:row})}>编辑管理信息</button>
          <button className="btn" disabled={busy} onClick={()=>open({action:row.archived?"restore":"archive",item:row})}>
            {row.archived?"恢复":"归档"}</button>
        </div>}
      </>:tab==="成员"?<Roster row={row}/>:<>
        {group("上游",row.parents)}{group("下游",row.children)}
        {row.step==="dataset"&&group("同名其他版本",catalog.items.filter(d=>d.step==="dataset"&&d.id!==row.id&&
          d.label?.toLowerCase()===row.label?.toLowerCase()).map(d=>d.id))}
        {row.step==="dataset"&&group("关联接入批次",row.sources)}
        <h4>最近管理记录</h4>
        {row.history.map((e,i)=><div className="batch-log" key={i}><strong>{batchActions[e.action]||e.action}</strong>
          <span>{e.operator} · {e.date}</span>{e.detail&&<p>{e.detail}</p>}</div>)}
        {!row.history.length&&<p>暂无手工管理操作。</p>}
      </>}
    </div>
  </aside>;
}
