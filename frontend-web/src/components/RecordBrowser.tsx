import { useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { ImageMode, ImagePanel } from "../spaces/ImageBrowser";
import { scopedReport, type SearchStage } from "./searchStage";
import { stageBody } from "../spaces/StageScope";
import { withStage } from "../spaces/StagePicker";
import { overview } from "../spaces/model";
import { canInspect, imageTitle, LabFlag, labValue, noteTitle, RecordId, reference, sourceName } from "./RecordEvidence";
import "./episodeEvidence.css";
import type { MultimodalEpisode, ResearchDatasetRecord } from "../types/cdm";
import type { RecordPage, RecordSummary, View } from "../types/records";

const tabs = {events:"事件", labs:"检验", notes:"文书", series:"影像", slides:"病理与图像"};
const hints = {
  events:"主索引、事件编号、诊断、手术、检验或文书关键词",
  labs:"检验名称、本地编码、LOINC、结果或单位",
  notes:"文书类型或已去标识正文", series:"模态、部位、协议或报告关键词", slides:"图像编号或主索引",
};
const splits = { TRAIN:"训练集", VAL:"验证集", TEST:"测试集" };
const count = (n: number) => n.toLocaleString("zh-CN");

function describe(row: RecordSummary) {
  const r = row.detail;
  if (r && "measurementId" in r) return {
    tab:"lis", id:r.measurementId, date:r.measureTimeShifted,
    title:r.displayName||r.localItemName, source:[r.localCode, r.displayName&&r.localItemName, r.specimen, r.method].filter(Boolean).join(" · "),
    value:<><b>{labValue(r)} {r.unitStd}</b>
      <small><LabFlag flag={r.abnormalFlag}/> {reference(r)}</small></>,
    standard:!r.loincCode ? r.loincStdName||"当前范围未提供" : r.loincCode === "LOINC-UNMAPPED" ? "未映射" :
      <>{r.loincCode}<small>{r.loincStdName===r.localItemName&&r.displayName||r.loincStdName} · {r.mappingRevision ? "已复核 "+(r.standardEdition||r.standardVersion) : "来源声明"}</small></>,
  } as const;
  if (r && "noteChunkId" in r) return {
    tab:"emr", id:r.noteChunkId, date:r.docDateShifted, title:noteTitle(r), source:r.pdfPages ? r.pdfPages+" 页" : "去标识正文",
    value:r.deidCleanText || "无可见正文", standard:r.pdfPages ? "扫描件" : "文书",
  } as const;
  if (r && "imageOccurrenceId" in r) return {
    tab:"pacs", id:r.imageOccurrenceId, date:r.studyDateShifted, title:imageTitle(r),
    source:r.rawSeriesDesc, value:<>{r.instanceSliceCount} 帧<small>{r.sliceThicknessMm != null && r.sliceThicknessMm+" mm"}</small></>,
    standard:<>{r.stdProtocolName}<small>{r.stdProtocolCode}</small></>,
  } as const;
  if (r && "slideId" in r) return {
    tab:"sources", id:r.slideId, title:r.tiled ? "分层切片" : "图像", source:r.slideId,
    value:r.widthPx+" × "+r.heightPx+" px", standard:"第 "+r.pageNumber+" / "+r.pageCount+" 页",
  } as const;
  return {
    tab:"overview", id:row.episodeId, date:row.anchorEventDate, title:row.diagnosisLabel||row.primaryIcd10Name,
    source:[row.primaryIcd10Code, row.diagnosisLabel&&row.primaryIcd10Name,
      row.localDiagCode&&row.localDiagCode!==row.primaryIcd10Code&&"原码 "+row.localDiagCode,
      row.localDiagName!==row.primaryIcd10Name&&row.localDiagName,row.primaryProcName&&"手术 / 操作 "+row.primaryProcName,
      row.primaryProcIcd9,row.localProcCode&&row.localProcCode!==row.primaryProcIcd9&&"操作原码 "+row.localProcCode,
      sourceName(row.deptLabel,row.deptName)].filter(Boolean).join(" · "),
    value:row.evidence, standard:<>{row.modalitiesBitmap.join(" · ")}<small>{[
      row.lisMetricCount && count(row.lisMetricCount)+" 项检验", row.emrDocumentCount && row.emrDocumentCount+" 份文书",
      row.seriesCount && row.seriesCount+" 个序列", row.pathologySlideCount && row.pathologySlideCount+" 张图像",
    ].filter(Boolean).join(" · ")}</small><small>{[row.diagnosisEdition,row.procedureEdition].filter(Boolean).join(" · ")}</small></>,
  } as const;
}

export function Pager({page, size, total, go}: {page:number; size:number; total:number; go:(page:number)=>void}) {
  const pages = Math.ceil(total/size);
  return pages > 1 ? <div className="rb-pager">
    <button className="btn btn-sm" disabled={page===1} onClick={()=>go(page-1)}>上一页</button>
    <form key={page} onSubmit={e=>{e.preventDefault(); go(Number(new FormData(e.currentTarget).get("page")));}}>
      <input aria-label="跳转页码" type="number" name="page" min={1} max={pages} required defaultValue={page}/> / {count(pages)}
    </form>
    <button className="btn btn-sm" disabled={page>=pages} onClick={()=>go(page+1)}>下一页</button>
  </div> : null;
}

type Filters = Record<string,string|boolean|string[]>;
function fields(form: HTMLFormElement): Filters {
  const data = new FormData(form);
  return {...Object.fromEntries([...data].map(([k,v])=>[k,String(v).trim()])),
    excludeNegatedAndFamilyHistory:data.has("excludeNegatedAndFamilyHistory"),
    requireModalities:data.getAll("requireModalities").map(String)};
}

export function RecordBrowser({dataset,searchStage}: {dataset?:ResearchDatasetRecord;searchStage?:SearchStage}) {
  const {activeTenant,session,release,reload,canEdit,openEpisodeDrawer,reportError,notify} = usePlatform();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const form = useRef<HTMLFormElement>(null);
  const staff = canInspect(session.user.role,activeTenant.projectDuty);
  const scope=searchStage?.scope;
  const intake=scope?.stage==="intake";
  const originals = staff && !dataset?.stats.snapshot;
  const allowed = staff || release.status === "PUBLISHED";
  const tenantId = activeTenant.tenantId;
  const termKey = staff && !dataset && !scope ? params.get("term") || undefined : undefined;
  const batchId = termKey ? params.get("batchId") ?? undefined : undefined;
  const {state} = useLocation();
  const target = !dataset && !termKey && state?.tenantId===tenantId ? state : null;
  const initial = params.get("view");
  const [view, setView] = useState<View>(initial && Object.keys(tabs).includes(initial) && (originals || initial!=="slides") ? initial as View : "events");
  const [table, setTable] = useState(!dataset || params.get("mode")==="table");
  const [kind, setKind] = useState(params.get("kind") || "");
  const canRead = staff && !activeTenant.isSample && !scope;
  const imaging = canRead && !termKey && (view==="series" || view==="slides");
  const preview = imaging && !table;
  const [filters, setFilters] = useState<Filters>({query:target?.person||"",includeBlocked:staff, mode:"LEXICAL_ONLY", excludeNegatedAndFamilyHistory:true});
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(20);
  const [split, setSplit] = useState("");
  const [result, setResult] = useState<RecordPage>();
  const [error, setError] = useState("");
  const [selected, select] = useState<string[]>([]);
  const [save, setSave] = useState(false);
  const [busy, setBusy] = useState(false);
  const version = searchStage?.version??release.version;
  const datasetId = dataset?.datasetId;
  const selectable = canEdit && !scope && !dataset && !activeTenant.projectId;
  const browse=withStage(overview(tenantId,"browse"),scope);
  const focus = useRef(0);
  useLayoutEffect(()=>{
    const request=new AbortController();
    setResult(undefined);
    setError("");
    if (allowed) void api.data<RecordPage>("records", {...filters, view, page, size, version,
      ...(scope?stageBody(scope):termKey?{termKey,batchId}:{datasetId,split}),
      ...(preview ? {layout:"preview", modality:view==="slides"?"slides":kind} : {})},request.signal)
      .then(r=>{
        if(request.signal.aborted||api.getTenantId()!==tenantId)return;
        const origin = r.term?.batchId;
        if(termKey && (!origin || batchId && origin!==batchId || r.rows.some(row=>row.batchId!==origin)))
          throw new Error("来源批次已变化，请重新选择词条。");
        setResult(r);
      })
      .catch(e=>{if (!request.signal.aborted) setError(errorMessage(e));});
    return ()=>{request.abort();focus.current++;};
  }, [allowed, view, page, size, version, filters, datasetId, split, termKey, batchId, preview, kind,scope,tenantId]);

  useLayoutEffect(()=>{
    if(!target?.episode||!allowed)return;
    const request=new AbortController();
    void inspect(target.episode,target.tab||"overview",target.item||target.episode,false,request.signal);
    return ()=>request.abort();
  },[target,allowed,version,scope]);

  function search(next:Filters) {
    setFilters(next); setPage(1); select([]); setSave(false);
  }
  function open(row:RecordSummary, dest?:"sources"|"pacs"|"lis"|"emr") {
    const {id,tab} = describe(row);
    return inspect(row.episodeId,dest||tab,id,!!row.seriesCount);
  }
  async function inspect(episodeId:string,tab:"overview"|"lis"|"emr"|"pacs"|"sources",id:string,hasSeries=true,signal?:AbortSignal) {
    const current = ++focus.current;
    const source = hasSeries && canRead && !!dataset?.stats.snapshot;
    try {
      const ep = await api.data<MultimodalEpisode>("records/episode",{episodeId,version,evidence:true,
        ...(scope?stageBody(scope):termKey?{termKey,batchId:result?.term?.batchId}:signal?{}:{datasetId,split,source})},signal);
      if (signal?.aborted||current!==focus.current||api.getTenantId()!==tenantId) return;
      if(ep.episodeId!==episodeId)throw new Error("返回的就诊与所选记录不一致，请重新选择。");
      if(termKey && (!ep.batchId || ep.batchId!==result?.term?.batchId || ep.labsDeferred))
        throw new Error("无法核对本批明细，请重新选择词条。");
      if(scope&&tab==="sources")tab=ep.pacsSeriesList.length?"pacs":"overview";
      if (tab==="sources" && (source||id===episodeId) && !ep.pacsSeriesList.some(s=>s.hasPixels && (id===episodeId || s.imageOccurrenceId===id))) {
        notify(source?"快照保留了序列信息，当前来源原片不可用":"当前事件仅有影像索引，原片不可用","warning");
        tab="pacs";
      }
      const destination={tab,id,searchStage,sourceDataset:dataset?.stats.snapshot?datasetId:undefined};
      openEpisodeDrawer({...ep,focus:destination});
    } catch (e) { if(!signal?.aborted&&current===focus.current) reportError(e); }
  }
  async function create(data:FormData) {
    if (scope || !selected.length || busy) return;
    setBusy(true);
    try {
      const {data: ds} = await api.createDataset({
        expectedVersion:version, name:String(data.get("name")).trim(), versionTag:String(data.get("versionTag")).trim(),
        description:"从检索结果选取质控通过的完整事件", episodeIds:selected, filterCriteria:{...filters,view,termKey},
        splitConfig:{trainRatio:Number(data.get("train"))/100,valRatio:Number(data.get("val"))/100,seed:2026},
      });
      await reload();
      navigate("/datasets?"+new URLSearchParams({tenantId, datasetId:ds.datasetId}));
      notify("已保存数据集，成员与分组已固定","success");
    } catch (e) {reportError(e);} finally {setBusy(false);}
  }

  if (!allowed) return <p className="panel empty-state">科研库尚未发布或已撤回，没有可浏览数据。</p>;
  return <section className="panel rb rb-records" aria-label={dataset?"数据集明细":"检索明细"}>
    <div className="rb-line rb-tabs">
      {Object.entries(tabs).map(([k,label])=>(originals || k!=="slides") && <button key={k} aria-pressed={view===k}
        disabled={!!termKey && k!==view} onClick={()=>{setKind(""); setView(k as View); search(fields(form.current!));}}>{label}</button>)}
      {dataset && <select aria-label="数据集分组" value={split} onChange={e=>{setSplit(e.target.value);setPage(1);}}>
        <option value="">全部分组</option>{Object.entries(splits).map(([k,v])=><option key={k} value={k}>{v}</option>)}
      </select>}
      {termKey && <Link to={"/governance?"+new URLSearchParams({tenantId})}>返回标准映射</Link>}
    </div>
    {dataset&&<p className="rb-note">{dataset.stats.snapshot ?
      "冻结快照 · 明细按保存时的可发布字段展示，不补入当前库的报告或其他记录。" :
      "历史成员名单 · 未冻结明细，以下内容来自当前库。"}</p>}
    {result?.term && <p className="rb-note">限定来源　{result.term.rawName} · {result.term.localCode} {result.term.unit} · {result.term.batchId} · 共 {count(result.term.count)} 条源记录，仅展示已关联部分</p>}
    <form ref={form} onSubmit={e=>{e.preventDefault();search(fields(e.currentTarget));}}>
      <div className="rb-line rb-search">
        {imaging && <ImageMode preview={preview} slides={view==="slides"} change={v=>{setTable(!v);setPage(1);select([]);setSave(false);}}/>}
        <input name="query" defaultValue={target?.person||""} type="search" aria-label="检索关键词" maxLength={160} placeholder={hints[view]}/>
        <button className="btn btn-primary">检索</button>
        <button type="button" className="btn" onClick={()=>{form.current!.reset();setKind("");search(fields(form.current!));}}>重置</button>
      </div>
      <details className="rb-options">
        <summary>更多筛选　<span>科室、诊断、日期、检验数值与影像</span></summary>
        <div className="rb-grid">
          <label>科室<input name="deptName"/></label>
          <label>ICD-10 前缀<input name="icd10Prefix"/></label>
          <label>事件起始日期<input type="date" name="fromDate"/></label>
          <label>事件结束日期<input type="date" name="toDate"/></label>
          <label>检验编码或全名<input name="labItem" placeholder="精确匹配原码或标准码"/></label>
          <label>原始单位<input name="labUnit" placeholder="区分大小写"/></label>
          <label>检验下限（含）<input type="number" step="any" name="minValue"/></label>
          <label>检验上限（含）<input type="number" step="any" name="maxValue"/></label>
          <label>影像模态<input name="pacsModality" placeholder="如 CT、MR"/></label>
          <label>最大层厚（mm）<input type="number" step="any" min="0" name="maxSliceThicknessMm"/></label>
          <label>糖化血红蛋白下限（%）<input type="number" step="any" name="minHba1c" min="0"/></label>
          <label>事件匹配方式<select name="mode">
            <option value="LEXICAL_ONLY">关键词</option><option value="HYBRID_QWEN3">关键词和本地词典</option>
            <option value="SEMANTIC_ONLY">仅本地词典</option>
          </select></label>
        </div>
        <div className="rb-line">须同时包含
          {["HIS","LIS","EMR","PACS","PATHOLOGY"].map(m=><label key={m}><input type="checkbox" name="requireModalities" value={m}/>{m}</label>)}
        </div>
        <div className="rb-line">
          {originals && !intake && <label><input name="includeBlocked" type="checkbox" defaultChecked/>含质控阻断</label>}
          <label><input name="abnormalOnly" type="checkbox"/>异常检验</label>
          {!intake&&<label><input name="mappedOnly" type="checkbox"/>已复核检验</label>}
          {!scope&&<label><input name="archivedOnly" type="checkbox"/>已归档事件</label>}
          <label><input name="excludeNegatedAndFamilyHistory" type="checkbox" defaultChecked/>排除否定语境</label>
          <button className="btn btn-sm">应用筛选</button>
        </div>
      </details>
    </form>
    {error && <p className="rb-note rb-warn" role="alert">{error} <button className="btn btn-sm" onClick={()=>void reload().catch(reportError)}>刷新</button></p>}
    {!result && !error && <p className="empty-state" role="status">正在查询记录…</p>}
    {result && <>
      <div className="rb-line rb-stats">
        <span role="status">
          {view!=="events"&&!preview&&<><strong>{count(result.total)}</strong> {view==="series"?"个序列":"条"+tabs[view]} · </>}
          <strong>{count(result.episodes)}</strong> {view==="events"?"条事件":"个事件"}
          {!!result.patients&&" · "+count(result.patients)+(result.independent?" 名关联患者":" 个主索引")}
          {!!result.independent&&" · 独立资料 "+count(result.independent)+" 项"+(!result.patients?"（未关联患者）":"")}
        </span>
        {!!result.series && (canRead && view==="events" && !termKey ?
          <button className="btn-link" onClick={()=>{setView("series");setTable(false);setKind("");search(fields(form.current!));}}>查看影像 · {count(result.series)} 个序列 · {count(result.frames)} 帧</button> :
          <span>{count(result.frames)} 帧</span>)}
        {!!result.series&&!!dataset?.stats.snapshot&&<small>快照只保存序列信息。{canRead&&"阅片时核对当前来源，原片不随版本导出。"}</small>}
        {selectable && !preview && <>
          <button className="btn-link" disabled={!result.eligible.length} onClick={()=>select(selected.length===result.eligible.length?[]:result.eligible)}>
            {selected.length && selected.length===result.eligible.length?"清空选择":"全选通过质控的事件"}</button>
          <button className="btn btn-sm" disabled={!selected.length} onClick={()=>setSave(!save)}>保存为数据集（{selected.length}）</button>
        </>}
        {!result.gallery && <Pager {...result} go={setPage}/>}
      </div>
      {result.missing>0 && <p className="rb-note rb-warn">所选范围有 {result.missing} 个历史成员当前不可用。请先核对来源。</p>}
      {!!result.concepts.length && <p className="rb-note">本地词典扩展　{result.concepts.join("、")}</p>}
      {save && selected.length>0 && <form className="rb-options rb-save" onSubmit={e=>{
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        if (!String(data.get("name")).trim() || !String(data.get("versionTag")).trim()) return notify("请输入名称和版本","warning");
        if (Number(data.get("train"))+Number(data.get("val"))>95) return notify("训练组和验证组合计不能超过 95%","warning");
        void create(data);
      }}>
        <p>保存 {selected.length} 个完整事件，含关联的全部可用明细。按患者互斥分组，剩余比例分配给测试集。</p>
        <div className="rb-grid">
          <label>数据集名称<input name="name" required maxLength={100}/></label>
          <label>版本号<input name="versionTag" required defaultValue="v1" maxLength={32}/></label>
          <label>训练集占比（%）<input name="train" type="number" min={10} max={90} defaultValue={70} required/></label>
          <label>验证集占比（%）<input name="val" type="number" min={0} max={50} defaultValue={15} required/></label>
        </div>
        <div className="rb-line"><button className="btn btn-primary" disabled={busy}>确认保存数据集</button>
          <button className="btn-link" type="button" onClick={()=>setSave(false)}>取消</button></div>
      </form>}
      {!scope&&result.gallery ? <ImagePanel data={result.gallery} kind={view==="slides"?"slides":kind}
        report={!dataset&&result.reportDomains?.includes("images")?{tenantId,version}:undefined}
        change={(k,n)=>{setKind(k);setPage(n);}} action={(e,id)=>e.episode&&<>
          {id&&!dataset&&result.reportDomains?.includes("images")&&<Link {...scopedReport(scope,tenantId,"images",{item:id})}>报告列表 →</Link>}
          <button className="btn-link"
          onClick={()=>void inspect(e.episode!,id?"pacs":e.image?"sources":"overview",id||e.image?.slideId||e.episode!)}>查看事件明细 →</button></>}/> :
      result.total===0 ? <div className="empty-state">当前范围没有匹配记录。可重置筛选或切换数据类型。</div> :
        <div className="table-wrap"><table className="data-table rb-table"><thead><tr>
          <th>{dataset?"分组":selectable?"选事件":"状态"}</th><th>事件 / 主索引</th><th>{view==="events"?"诊断或资料":"项目与来源"}</th>
          <th>{view==="events"?"记录摘要":"内容"}</th><th>{view==="labs"?"LOINC":view==="series"?"协议":view==="events"?"关联数据":"类型"}</th>
          <th>{view==="labs" || view==="series" ? "检查日期":view==="notes"?"文书日期":"事件日期"}</th><th>查看</th>
        </tr></thead><tbody>
          {result.rows.map(row=>{
            const item = describe(row);
            const id = row.episodeId;
            const record = row.detail;
            const hit = row.evidenceFocus;
            const report = !dataset && staff && record && "reportAvailable" in record && record.reportAvailable;
            const study = !dataset && staff && record && "imageSheetAvailable" in record && record.imageSheetAvailable;
            const original = record && (("hasPixels" in record && record.hasPixels) || ("pdfPages" in record && record.pdfPages));
            return <tr key={id+"-"+item.id}>
              <td data-field={dataset?"分组":selectable?"选择":"状态"}>
                {row.split && splits[row.split]}
                {selectable && row.crossModalQcStatus==="PASS" && <input type="checkbox" aria-label={"选择事件 "+id}
                  checked={selected.includes(id)} onChange={e=>select(e.target.checked?[...selected,id]:selected.filter(x=>x!==id))}/>}
                {intake?"已接入":row.crossModalQcStatus!=="PASS" ? <small className="rb-warn">已阻断</small> : !selectable && !dataset && "通过"}
              </td>
              <td data-field="事件"><button className="btn-link mono" onClick={()=>void open(row)}>{id}</button>
                {row.independent?<small>独立资料</small>:<><small className="mono">{row.personId}</small><small>{[row.patientGender,row.patientAgeBand].filter(Boolean).join(" · ")}</small></>}</td>
              <td data-field="项目"><strong>{item.title}</strong><small>{item.source}</small>
                {record&&!("slideId" in record)&&<RecordId id={item.id}/>}</td>
              <td data-field="内容"><div className="rb-excerpt">{item.value}</div>
                {hit&&<button className="btn-link" onClick={()=>void inspect(id,hit.tab,hit.id,!!row.seriesCount)}>
                  定位{hit.tab==="lis"?"检验":hit.tab==="emr"?"文书":"影像"} →</button>}</td>
              <td data-field="标准或类型">{item.standard}</td>
              <td data-field="日期">{"date" in item ? item.date || "未提供" : row.anchorEventDate}</td>
              <td data-field="查看"><div className="rb-links">
                <button className="btn-link" onClick={()=>void open(row)}>{view==="slides"&&!scope?"查看图像":"查看明细"}</button>
                {report&&view==="labs"&&<Link {...scopedReport(scope,tenantId,"labs",{item:item.id})}>看整单</Link>}
                {((view==="series"&&study)||(row.radiology&&report))&&
                  <Link {...scopedReport(scope,tenantId,"images",{item:item.id})}>{view!=="series"?"影像报告":report?"影像与报告":"查看检查"}</Link>}
                {!dataset&&!termKey&&!row.independent&&!row.identityPending&&<Link to={browse}
                  state={{tenantId,episode:id,patient:true,measurement:view==="labs"?item.id:undefined,
                    series:view==="series"||view==="slides"?item.id:undefined,doc:view==="notes"?item.id:undefined}}>患者 360°</Link>}
                {!dataset&&!scope&&staff&&view==="notes"&&<Link to={browse}
                  state={{tenantId,episode:id,doc:item.id,patient:!row.independent&&!row.identityPending}}>核验证据</Link>}
                {view==="events"&&!!row.lisMetricCount&&<button className="btn-link" onClick={()=>void open(row,"lis")}>查看检验</button>}
                {view==="events"&&!!row.emrDocumentCount&&<button className="btn-link" onClick={()=>void open(row,"emr")}>查看文书</button>}
                {view==="events"&&!!row.seriesCount&&<button className="btn-link" onClick={()=>void open(row,"pacs")}>查看 {row.seriesCount} 个序列</button>}
                {canRead&&!!row.seriesCount&&(view==="events"||(view==="series"&&!!dataset?.stats.snapshot))&&
                  <button className="btn-link" onClick={()=>void open(row,"sources")}>{dataset?.stats.snapshot?"核对来源原片":"查看原片"}</button>}
                {!scope&&originals && !!original && <button className="btn-link" onClick={()=>void open(row,"sources")}>查看原件</button>}
              </div></td>
            </tr>;
          })}
        </tbody></table></div>}
      {!result.gallery && result.total>0 && <div className="rb-line rb-stats">
        <select aria-label="每页条数" value={size} onChange={e=>{setSize(Number(e.target.value));setPage(1);}}>
          {[10,20,50,100].map(n=><option key={n} value={n}>每页 {n} 条</option>)}</select>
        <span>第 {count((result.page-1)*size+1)} – {count(Math.min(result.total,result.page*size))} 条</span>
        <Pager {...result} go={setPage}/>
      </div>}
    </>}
  </section>;
}
