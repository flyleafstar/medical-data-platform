import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import type { Filters, Overview, Patient, Source } from "../types/oncology";
import { display, termName, number as fmt } from "../components/oncology/ClinicalEvents";
import { ImagePanel, type Gallery } from "../spaces/ImageBrowser";
import { PatientRecord } from "../components/oncology/PatientRecord";
import { NewWorkspaceButton } from "../components/NewWorkspaceButton";
import { SnapshotTools } from "../components/SnapshotTools";
import { SaveCohort, StudyDatasets, StudySource } from "../components/oncology/StudyViews";
import "../styles/oncology.css";
import { catalogLink } from "../types/batches";

type View = "timeline" | "datasets" | "source";
const presets = [
  ["path","诊断 → 用药 → 评估"], ["repeat","至少两次明确评估"], ["single","仅单癌种样本"],
  ["progressed","用药后有进展记录"], ["surgery","手术或取样"], ["radiation","放疗"], ["medicated","有用药"], ["assessed","有评估"],
];
const imaging = [["path","四期长径与结局"],["allPhases","四期原片齐全"],["matched","四期原片、长径与结局"]];
const styles = [["hasSourceData","有来源评估"]];

function StudyFilters({source, result, change, filters: f, busy, scoped}: {
  source:Source; result?:Overview; filters:Filters; change:(value:Filters)=>void; busy:boolean; scoped:boolean;
}) {
  const isLung = source.study==="msk";
  const isStrict = f.criteria.includes("repeat") && f.criteria.includes("single");
  const more = Boolean(f.site || f.agent || f.sex || f.pcr || f.rfsEvent);
  const [draft,setDraft] = useState({gene:f.gene || "", ref:f.ref || ""});
  const main = isLung ? presets : imaging;
  function update(next:Partial<Filters>) {
    const updated = {...f,...next};
    setDraft({gene:updated.gene||"",ref:updated.ref||""});
    change(updated);
  }
  const issues = isLung ? ["NO_DIAGNOSIS","NO_ASSESSMENT","MULTIPLE_PRIMARIES","INDETERMINATE"] :
    ["NO_CLINICAL","UNCONFIRMED_PHASE","REPEATED_PHASE","MISSING_LD","MISSING_PCR","LD_WITHOUT_PHASE",
      "VARIABLE_SIZES","RGB_CAPTURE","DICOM_CHARSET","UNCONFIRMED_SEX"];
  return <fieldset className="onc-filter" disabled={busy}>
    <legend className="onc-sr">筛选专题库</legend>
    <div className="onc-row">
      {isLung && !scoped && <select aria-label="选择病种" value={f.cohort} onChange={e=>{
        setDraft({gene:"",ref:""}); change({cohort:e.target.value,criteria:[]});
      }}>
        {Object.entries(source.stats.cohorts).map(([k,v])=><option key={k} value={k}>{source.cohorts[k]} · {fmt(v)} 人</option>)}
      </select>}
      <select value={f.subtype||""} aria-label="亚型" onChange={e => update({subtype:e.target.value})}>
        <option value="">全部亚型</option>{result?.subtypes.map(v=><option key={v.subtype} value={v.subtype}>{display(v.subtype,"subtype")} ({fmt(v.n)})</option>)}
      </select>
      {isLung && <select aria-label="最高分期" value={f.stage||""} onChange={e=>update({stage:e.target.value})}>
        <option value="">全部分期</option>{["Stage 1-3","Stage 4","Unknown"].map(x=><option key={x} value={x}>{display(x)}</option>)}
      </select>}
      <select aria-label="随访状态" value={f.outcome||""} onChange={e=>update({outcome:e.target.value})}>
        <option value="">全部结局</option>{(isLung ? ["LIVING","DECEASED"] : ["LIVING","DECEASED","LOST","UNKNOWN"])
          .map(x=><option key={x} value={x}>{display(x)}</option>)}
      </select>
      <select aria-label="质控提示" value={f.issue||""} onChange={e=>update({issue:e.target.value})}>
        <option value="">全部质控提示</option>{issues.map(x=><option key={x} value={x}>{source.issues[x]}</option>)}
      </select>
      <form className="onc-row" onSubmit={e=>{e.preventDefault();update({ref:draft.ref.trim().toUpperCase(),gene:draft.gene.trim().toUpperCase()});}}>
        {isLung && <input aria-label="突变基因" value={draft.gene} placeholder="基因，如 EGFR" maxLength={24} size={13}
          onChange={e=>setDraft({...draft,gene:e.target.value})}/>}
        <input aria-label="患者编号" value={draft.ref} placeholder="患者编号或片段" maxLength={20} size={16}
          onChange={e=>setDraft({...draft,ref:e.target.value})}/>
        <button className="btn btn-sm">检索</button>
      </form>
    </div>
    <details className="onc-filter-more" open={more || undefined}>
      <summary>{isLung ? "按用药、肿瘤部位或性别筛选" : "按病理缓解与随访事件筛选"}{more && " · 已启用"}</summary>
      <div className="onc-row">
        {isLung ? <>
          <select aria-label="用药记录" value={f.agent||""} onChange={e => update({agent:e.target.value})}>
            <option value="">全部用药</option>{result?.facets.agent?.map(v=>
              <option key={v.value} value={v.value}>{display(v.value,"AGENT")} ({fmt(v.n)})</option>)}
          </select>
          <select aria-label="报告提示肿瘤部位" value={f.site||""} onChange={e => update({site:e.target.value})}>
            <option value="">全部肿瘤部位</option>{result?.facets.site?.map(v=>
              <option key={v.value} value={v.value}>{display(v.value,"TUMOR_SITE")} ({fmt(v.n)})</option>)}
          </select>
          <select aria-label="性别" value={f.sex||""} onChange={e=>update({sex:e.target.value})}>
            <option value="">全部性别</option>{["Female","Male","Unknown"].map(x=><option key={x} value={x}>{display(x)}</option>)}
          </select>
        </> : <>
          <select aria-label="病理完全缓解" value={f.pcr||""} onChange={e=>update({pcr:e.target.value})}>
            <option value="">全部病理结果</option><option value="1">病理完全缓解</option><option value="0">未达病理完全缓解</option>
          </select>
          <select aria-label="复发进展或死亡事件" value={f.rfsEvent||""} onChange={e=>update({rfsEvent:e.target.value})}>
            <option value="">全部随访事件</option><option value="1">复发、进展或死亡</option><option value="0">截至末次随访删失</option>
          </select>
        </>}
      </div>
      <p>{isLung ? "括号内为本癌种人数。用药按患者任一用药记录筛选，肿瘤部位来自报告自动提取，不能据此判定转移或特定药物的疗效。" :
        "结果明确为 0 或 1 的患者才参与对应筛选。缺失值单独保留。"}</p>
    </details>
    <div className="onc-row onc-filter-tags">
      {f.cohort==="NSCLC" && <button type="button" className="onc-strict" aria-label="肺癌严格队列" aria-pressed={isStrict}
        title="仅单癌种样本，且诊断后用药、用药后至少两个不同日期有明确评估"
        onClick={() => update({criteria:[...f.criteria.filter(k=>k!=="repeat" && k!=="single"),
          ...(isStrict ? [] : ["repeat","single"])]})}>肺癌严格队列</button>}
      {[...main,...styles].map(([key,desc])=><button type="button" key={key} aria-label={desc}
        aria-pressed={f.criteria.includes(key)} onClick={()=>update({criteria:f.criteria.includes(key)
          ? f.criteria.filter(c=>c!==key) : [...f.criteria,key]})}>{desc}</button>)}
      <button type="button" onClick={()=>{setDraft({gene:"",ref:""});change({cohort:f.cohort,criteria:[]});}}>重置条件</button>
    </div>
    {isLung && isStrict && <p className="onc-filter-note">只保留单癌种样本，要求诊断后有用药记录，且用药后至少两个不同日期有明确的进展评估。</p>}
  </fieldset>;
}

export function OncologyPage({view}: {view:View}) {
  const {activeTenant, session, canEdit} = usePlatform();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const msk = activeTenant.oncologyStudy==="msk";
  const projectId = view==="timeline" ? params.get("projectId") || undefined : undefined;
  const datasetId = view==="timeline" ? params.get("datasetId") : null;
  const snapshot = datasetId !== null;
  const current = snapshot ? api.getDatasetsSnapshot().find(d=>d.datasetId===datasetId) : undefined;
  const [split, setSplit] = useState("");
  const jobId = params.get("jobId");
  const base = "?"+new URLSearchParams({tenantId:activeTenant.tenantId,
    ...(projectId?{projectId,...(jobId?{jobId}:{})}:{}), ...(snapshot?{datasetId}:{})});
  const [source,setSource] = useState<Source>();
  const [filters,setFilters] = useState<Filters>(() => {
    const saved = api.getDatasetsSnapshot().find(d => d.datasetId===params.get("cohortId"));
    if (!snapshot && !projectId && saved?.filterCriteria.cohort && !saved.filterCriteria.fromBatch && view==="timeline")
      return {criteria:[],...saved.filterCriteria,cohort:String(saved.filterCriteria.cohort)};
    return {cohort:params.get("cohort") || (msk ? "NSCLC" : "ISPY"), criteria:[],
      ref:params.get("ref") || "",issue:params.get("issue") || ""};
  });
  const canRead = view==="timeline" && !msk && session.user.role!=="VIEWER";
  const [preview,showImages] = useState(canRead && params.get("view")==="series");
  const [kind,setKind] = useState(params.get("kind")||"");
  const [expanded,expand] = useState(false);
  const [sequence,selectSeries] = useState<string>();
  const [result,setResult] = useState<Overview & {gallery?:Gallery}>();
  const [page,setPage] = useState(1);
  const [ref,setRef] = useState("");
  const [patient,setPatient] = useState<Patient>();
  const [error,setError] = useState("");
  const [loading,setLoading] = useState(true);
  const [saving,setSaving] = useState(false);
  const busy = loading;
  const detail = useRef<HTMLDivElement>(null);
  const read = useCallback((ref:string) => snapshot
    ? api.oncology<Patient>("record", {ref, datasetId, split})
    : api.oncology<Patient>("patients/"+encodeURIComponent(ref)), [datasetId, snapshot, split]);

  useEffect(()=>{
    let active=true;
    void api.oncology<Source>("summary").then(v=>{if(active)setSource(v);}).catch(e=>{if(active)setError(errorMessage(e));});
    return ()=>{active=false;};
  },[]);
  useEffect(()=>{
    if (view==="datasets") return;
    let active=true;
    setLoading(true);setError("");
    const scope = snapshot ? { datasetId, split, filters: {...filters, cohort: undefined} } : { filters };
    void api.oncology<Overview>("search",{...scope,page,pageSize:15,projectId,...(preview?{layout:"preview",modality:kind}:{})}).then(v=>{
      if (!active) return;
      setResult(v);
      if (!preview && view!=="source") setRef(prev=>v.patients.some(p=>p.ref===prev)?prev:v.patients[0]?.ref||"");
    }).catch(e=>{if(active){setResult(undefined);setError(errorMessage(e));}}).finally(()=>{if(active)setLoading(false);});
    return ()=>{active=false;};
  },[filters,page,view,projectId,datasetId,split,snapshot,preview,kind]);
  useEffect(()=>{
    if (!ref) {setPatient(undefined);return;}
    let active=true;
    setPatient(undefined);
    void read(ref).then(p=>{
      if(p.ref!==ref)throw new Error("患者范围已变化，请重新选择。");
      if(active)setPatient(p);
    }).catch(e=>{if(active)setError(errorMessage(e));});
    return ()=>{active=false;};
  },[read,ref]);

  function change(next:Filters) {
    setFilters(next);setPage(1);setSaving(false);setRef("");setPatient(undefined);setResult(undefined);
    if (params.has("ref")||params.has("issue")||params.has("cohortId"))
      navigate({search:base+"&cohort="+encodeURIComponent(next.cohort)},{replace:true});
  }
  function show(preview:boolean,k=kind,n=1){
    showImages(preview);setKind(k);setPage(n);setSaving(false);
    setRef("");setPatient(undefined);setResult(undefined);
  }
  const stat=result?.stats;
  const title = view==="datasets" ? "专题数据集" : view==="source" ? "接入与质控" :
    snapshot ? result?.datasetName || "专题数据集" :
    msk ? (filters.cohort==="NSCLC" ? "肺癌全病程专题库" : (source?.cohorts[filters.cohort]||"肿瘤")+"全病程专题库") : "乳腺癌多期影像与随访";
  const points = msk ? [["total","匹配患者"],["events","患者级事件"],["path","诊断、用药及评估"],["repeat","两次以上明确评估"]] :
    [["total","匹配患者"],["phases","四期原片齐全"],["path","四期测量与结局"],["matched","四期原片、测量与结局"]];
  const timeline = view==="timeline";
  const pages = result ? Math.max(1,Math.ceil(result.stats.total/result.pageSize)):1;
  const event=ref===params.get("ref")?params.get("event"):null;
  const seriesKey=preview?sequence:ref===params.get("ref")?params.get("series")||undefined:undefined;
  const patientProps = patient && source ? {source,patient,busy} : null;
  const history=<div className="panel onc-detail" ref={detail}>
          {patientProps && patient?.ref===ref ? <PatientRecord key={[datasetId,split,ref,event,seriesKey].join("/")} {...patientProps}
            focus={event} frozen={!!current?.stats.snapshot}
            seriesKey={seriesKey} allowPixels={session.user.role!=="VIEWER"}/> : !error && <p role="status">正在读取患者病程…</p>}
        </div>;
  return <div className="onc">
    <div className="page-header">
      <div><h1 className="page-title">{title}</h1>
        <p className="page-desc">{source?.name}　{msk ? "依据测序样本确定癌种。影像评估按用药后不同日期统计，本库未接入对应原片。" : "按受试者关联 MRI、病灶长径、病理缓解与复发随访。"}</p></div>
      {view==="source" && canEdit && <div className="page-actions">
        <Link className="btn" to={catalogLink(activeTenant.tenantId,"ingest")}>管理接入批次</Link>
        <NewWorkspaceButton /></div>}
      {view==="datasets" && session.user.role!=="VIEWER" &&
        <Link className="btn" to={catalogLink(activeTenant.tenantId,"dataset")}>管理科研数据集</Link>}
      {timeline && <div className="page-actions">
        <Link className="btn" to={"/datasets?tenantId="+encodeURIComponent(activeTenant.tenantId)}>{snapshot?"返回数据集":"查看数据集"}</Link>
        {canEdit && !projectId && !snapshot && <button className="btn btn-primary" disabled={busy||loading||!stat?.total} onClick={()=>setSaving(!saving)}>保存当前队列</button>}
      </div>}
    </div>
    {error && <div className="onc-warning" role="alert">{error} <button className="btn btn-sm" onClick={()=>window.location.reload()}>重新加载</button></div>}
    {!source && !error && <p role="status">正在读取来源清单…</p>}
    {source && view==="datasets" && <StudyDatasets source={source}/>}
    {source && view==="source" && result && <StudySource source={source} result={result} inspect={issue=>
      navigate("/oncology"+base+"&issue="+encodeURIComponent(issue)+"&cohort="+encodeURIComponent(result.cohort))}/>}
    {source && timeline && <>
      {current && <SnapshotTools dataset={current} key={current.datasetId}/>}
      <div className="panel onc-controls">
        {(canRead||snapshot)&&<div className="rb-line rb-tabs onc-tabs">
          {canRead&&<>
            <button aria-pressed={!preview} onClick={()=>{if(preview)show(false);}}>患者与病程</button>
            <button aria-pressed={preview} onClick={()=>{if(!preview)show(true);}}>影像</button>
          </>}
          {snapshot&&<><span>{result && source.cohorts[result.cohort]} · 固定成员</span>
            <select aria-label="数据集分组" value={split} disabled={busy} onChange={e=>{setSplit(e.target.value);change(filters);}}>
              <option value="">全部分组</option><option value="TRAIN">训练集</option><option value="VAL">验证集</option><option value="TEST">测试集</option>
            </select></>}
        </div>}
        {preview&&<div className="onc-row onc-filter-summary">
          <strong>匹配 {fmt(stat?.total)} 人</strong>
          {snapshot&&<small>按本版本成员与分组核对来源影像，原片不随版本导出。</small>}
          <button className="btn-link" aria-expanded={expanded} onClick={()=>expand(!expanded)}>{expanded?"收起筛选与统计":"展开筛选与统计"}</button>
        </div>}
        {projectId&&<p className="onc-caption" role="status">
          {result?.projectTitle?"项目核验 · "+result.projectTitle+" · "+source.cohorts[result.cohort]:"项目核验"}
          {"　"}筛选与统计限定在项目治理范围内。请回到项目派工或冻结交付版本。</p>}
        <div hidden={preview&&!expanded}>
        <div className="onc-metrics">{points.map(([key,label])=><div key={key}><span>{label}</span>
          <strong>{fmt(stat?.[key])}</strong></div>)}</div>
        <StudyFilters source={source} result={result} filters={snapshot && result ? {...filters,cohort:result.cohort} : filters} busy={busy} change={change} scoped={!!projectId || snapshot}/>
        </div>
      </div>
      {!snapshot && !projectId && saving && result && <SaveCohort source={source} result={result} filters={filters} close={()=>setSaving(false)}/>}
      {loading && !result && <p role="status">{preview?"按当前范围查询检查…":"查询患者中…"}</p>}
      {result?.gallery&&<>
        <div className="panel" hidden={!!ref}>
          <ImagePanel data={result.gallery} kind={kind} change={(k,n)=>show(true,k,n)}
            action={(e,id)=><button className="btn-link" onClick={()=>{selectSeries(id);setRef(e.person);}}>查看患者病程与多期对照 →</button>}/>
        </div>
        {ref&&<><button className="btn btn-sm" onClick={()=>setRef("")}>← 返回本次检查</button>{history}</>}
      </>}
      {!preview && result && result.patients.length===0 && <div className="panel empty-state">没有匹配患者，请调整筛选条件。</div>}
      {!preview && result && result.patients.length>0 && <div className="onc-main">
        <section className="panel onc-people" aria-label="患者列表">
          <div className="onc-row"><h2>{source.cohorts[result.cohort]}</h2><span>{fmt(result.stats.total)} 人</span></div>
          <div className="onc-person-list" key={page}>
            {result.patients.map(p=><button type="button" key={p.ref} disabled={busy || loading}
              aria-current={ref===p.ref ? "true" : undefined} onClick={()=>{
                setRef(p.ref);setError("");
                if(window.matchMedia("(max-width: 1020px)").matches)detail.current?.scrollIntoView({block:"start"});
              }}>
              <span className="onc-row"><b>{p.ref}</b><small>{p.split && ({TRAIN:"训练",VAL:"验证",TEST:"测试"})[p.split]} {p.eventCount} 条</small></span>
              <span title={display(p.subtype,"subtype")}>{termName(p.subtype,"subtype")} · {termName(p.sex)} · {p.ageBand==="未提供"?"年龄未提供":p.ageBand+" 岁"}</span>
              <span className="onc-row">
                {msk ? <small title={display(p.stage)}>{termName(p.stage)}</small> : <small>{p.phases?"四期原片":"部分阶段"}</small>}
                {p.path ? <em>{msk ? "用药后评估" : "测量及结局"}</em> : <small>部分记录</small>}
              </span>
            </button>)}
          </div>
          <div className="onc-row onc-pager">
            <button className="btn btn-sm" disabled={busy||loading||page===1} onClick={()=>setPage(page-1)}>上一页</button>
            <span>{page} / {pages}</span>
            <button className="btn btn-sm" disabled={busy||loading||page>=pages} onClick={()=>setPage(page+1)}>下一页</button>
          </div>
        </section>
        {history}
      </div>}
    </>}
  </div>;
}
