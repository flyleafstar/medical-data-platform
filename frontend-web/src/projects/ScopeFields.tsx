import { useEffect, useMemo, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { count, revision } from "../types/batches";
import { type Asset, type Preview, type Project } from "./model";
import { useCenter } from "./shared";

export type ScopeInput = {sources:ReturnType<typeof revision>[];
  govern?:ReturnType<typeof revision>; reference?:ReturnType<typeof revision>; cohort:string};

export function ScopeFields({source,project,onReady}:{source?:Asset;project?:Project;onReady:(v?:ScopeInput)=>void}){
  const {board,unit}=useCenter();
  const usable=board.assets.filter(a=>!a.inactive&&!a.stale);
  const inputs=usable.filter(a=>a.step==="ingest"&&a.origin!=="PENDING_MAPPING");
  const groups=usable.filter(a=>a.step==="govern");
  const datasets=usable.filter(a=>a.step==="dataset");
  const initial=source?.step==="govern"?source:groups.find(g=>g.id===project?.governanceId);
  const [method,choose]=useState(initial?"govern":source||project?"sources":"later");
  const [batch,setBatch]=useState(initial?.id||"");
  const [selected,select]=useState<string[]>(()=>inputs.filter(i=>source?.sources.includes(i.id)).map(i=>i.id));
  const [cohort,setCohort]=useState(source?.cohort||initial?.cohort||board.defaultCohort);
  const [reference,setReference]=useState(source?.step==="dataset"?source.id:project?.referenceId||"");
  const [preview,setPreview]=useState<Preview>();
  const [loading,loadingPreview]=useState(false);
  const [issue,setIssue]=useState("");
  const [query,filter]=useState("");
  const visible=inputs.filter(a=>[a.name,a.label,a.owner].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const group=groups.find(a=>a.id===batch);
  const ref=datasets.find(a=>a.id===reference);
  const sources=method==="sources"?inputs.filter(a=>selected.includes(a.id)):[];
  const selection:ScopeInput={sources:sources.map(revision),cohort,
    govern:method==="govern"&&group?revision(group):undefined,reference:method!=="later"&&ref?revision(ref):undefined};
  const key=JSON.stringify(selection);
  const request=useMemo(()=>JSON.parse(key) as ScopeInput,[key]);
  useEffect(()=>{
    onReady(undefined);
    setPreview(undefined);setIssue("");loadingPreview(false);
    if(method==="later"){onReady(request);return;}
    if(!request.govern&&!request.sources.length)return;
    let current=true;
    loadingPreview(true);
    const timer=window.setTimeout(()=>{
      void api.projects<Preview>("preview",{...request,version:board.version})
        .then(value=>{if(current){setPreview(value);onReady(request);}})
        .catch(e=>{if(current)setIssue(errorMessage(e));})
        .finally(()=>{if(current)loadingPreview(false);});
    },250);
    return ()=>{current=false;window.clearTimeout(timer);};
  },[method,request,board.version,onReady]);

  function selectVersion(id:string){
    setReference(id);
    if(!id||method!=="sources")return;
    const a=datasets.find(d=>d.id===id);
    if(!a)return;
    select(inputs.filter(i=>a.sources.includes(i.id)).map(i=>i.id));
    if(a.cohort)setCohort(a.cohort);
  }
  const all=visible.every(i=>selected.includes(i.id));
  return <>
    <fieldset>
      <legend>数据范围</legend>
      <p className="pc-help">按关联批次汇总数据。质控通过的成员经独立复核后，可冻结为科研数据集。</p>
      <div className="pc-radio">
        {!project&&<label><input type="radio" name="scope" checked={method==="later"} onChange={()=>choose("later")}/>稍后接入</label>}
        <label><input type="radio" name="scope" checked={method==="sources"} onChange={()=>choose("sources")}/>选择接入批次</label>
        <label><input type="radio" name="scope" checked={method==="govern"} onChange={()=>choose("govern")}/>沿用治理批次</label>
      </div>
      {method==="later"?<p className="pc-help">先保存项目。关联批次后会自动给负责人派发治理核验任务。</p>:<>
        {!!datasets.length&&<label className="pc-field">按已有科研集限定成员（可选）
          <select value={reference} onChange={e=>selectVersion(e.target.value)}>
            <option value="">不限制，使用批次全部成员</option>
            {datasets.map(a=><option key={a.id} value={a.id}>{a.name} · {a.version} · {count(a.counts.cases)} {unit}</option>)}
          </select>
          {method==="sources"&&reference&&<small>已按科研集匹配来源，仍可调整。旧版本与审核记录原样保留。</small>}
        </label>}
        {method==="sources"?<>
          {board.defaultCohort&&<label className="pc-field">研究队列
            <select value={cohort} onChange={e=>setCohort(e.target.value)}>
              {Object.entries(board.cohorts).map(([k,title])=><option value={k} key={k}>{title}</option>)}
            </select>
          </label>}
          <div className="pc-source-bar">
            <input type="search" aria-label="查找接入批次" placeholder="查找接入批次" value={query} onChange={e=>filter(e.target.value)}/>
            <button className="btn btn-sm" type="button" disabled={!visible.length}
              onClick={()=>select(all?selected.filter(s=>!visible.some(v=>v.id===s)):
                Array.from(new Set([...selected,...visible.map(a=>a.id)])))}>{all?"取消全选":"全选当前结果"}</button>
            <span>已选 {selected.length} 批</span>
          </div>
          <div className="pc-source-list">{visible.map(a=><label key={a.id}>
            <input type="checkbox" checked={selected.includes(a.id)}
              onChange={e=>select(e.target.checked?[...selected,a.id]:selected.filter(k=>k!==a.id))}/>
            <span>{a.name}<small>{a.label} · {count(a.counts.files)} 份文件 · {a.created.slice(0,10)}</small></span>
          </label>)}
          {!visible.length&&<p>{inputs.length?"未找到相符的接入批次":"暂无可选的接入批次，请先接入并完成映射。"}</p>}</div>
        </>:<label className="pc-field">治理批次
          <select value={batch} onChange={e=>setBatch(e.target.value)}>
            <option value="">请选择治理批次</option>
            {groups.map(g=><option key={g.id} value={g.id}>{g.name} · {count(g.counts.passed)} 通过</option>)}
          </select>
        </label>}
        {loading&&<p role="status">正在核对成员、材料与质控状态…</p>}
        {issue&&<p className="pc-warn" role="alert">{issue}</p>}
        {preview&&<div className="pc-preview" role="status">
          <strong>预计入组 {count(preview.target)} {unit}</strong>
          <p>范围内 {count(preview.total)} · 质控通过 {count(preview.passed)} · 排除 {count(preview.total-preview.target)}</p>
          <p>待关联 {count(preview.inventory.unlinked)} 项 · 有质控提示 {count(preview.inventory.flagged)} {unit}</p>
          {preview.errors.length>0&&<p className="pc-warn">{preview.errors.join("。")}。保存后需处理才能提交复核。</p>}
        </div>}
      </>}
    </fieldset>
  </>;
}
