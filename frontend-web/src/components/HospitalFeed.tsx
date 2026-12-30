import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api, saveBlob } from "../api/governanceClient";
import { BatchPreview } from "../spaces/Dashboard";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { FeedCoverage, type Coverage } from "./FeedCoverage";
import "./hospitalFeed.css";

const labels = {PREVIEW:"预检通过", BLOCKED:"已阻断", APPLIED:"已接入", UNCHANGED:"无变化"};
type Mode = "manual"|"catchup"|"repair";
type Run = {
  mode:Mode; after?:string; manual?:boolean; repairSeq?:string;
  review?:{NO_UNIT:number;EMPTY:number;WITHHELD:number};
  source:string; start:number; end:number; time:string; status:keyof typeof labels; operator:string;
  added:number; updated:number; skipped:number; deleted:number; token?:string; error?:string; more:boolean; batchId?:string;
};
type Catalog = {
  canEdit:boolean; canCatchup:boolean; columns:string[]; extended:string[]; typed:string[]; timed?:string[]; course?:string[]; manifest:string[];
  sources:{name:string;watermark:number;lastSuccess?:string}[]; history:Run[];
};
const counts = (r:Run) => r.error || <>
  {r.repairSeq && <>原行补采 #{r.repairSeq} · </>}新增 {r.added} · 更正 {r.updated} · 撤回 {r.deleted} · 跳过 {r.skipped}
  {r.review && <small className="rb-warn">缺失待核 · 无单位数值 {r.review.NO_UNIT} · 未提供结果 {r.review.EMPTY} · 已隐藏 {r.review.WITHHELD}</small>}
</>;

async function decode(file?:File){
  if(!file)return;
  if(file.size>24_000_000)throw new Error("文件过大，请核对行数和格式。");
  try{return new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());}
  catch{throw new Error("文件无法读取，请检查 UTF-8 编码。");}
}

export function HospitalFeed(){
  const {activeTenant:t,session} = usePlatform();
  return <Feed key={[t.tenantId,t.projectDuty,session.user.id,session.user.role].join("/")}/>;
}

function Feed(){
  const {activeTenant, reload, refreshTrigger} = usePlatform();
  const tid=activeTenant.tenantId;
  const lifetime=useRef<AbortController>();
  const loop=useRef<{pages:number;checks:number;timer?:number;after?:string}>();
  const [watch,setWatch] = useState(false);
  const [notice,setNotice] = useState("");
  const [manifest,setManifest] = useState<File>();
  const [report,setReport] = useState<Coverage>();
  const [info,setInfo] = useState<Catalog>();
  const [source,setSource] = useState("CSV");
  const [file,setFile] = useState<File>();
  const [result,setResult] = useState<Run>();
  const [error,setError] = useState("");
  const [catalogError,warn] = useState("");
  const [busy,setBusy] = useState(false);
  function pause(reason:string){
    if(!loop.current)return;
    window.clearTimeout(loop.current.timer);
    loop.current=undefined;
    setWatch(false);
    setNotice(reason);
  }
  useEffect(()=>{
    const ctl=new AbortController();
    void api.data<Catalog>("feeds",undefined,ctl.signal).then(items=>{
      if(!ctl.signal.aborted && api.getTenantId()===tid){setInfo(items);warn("");}
    }).catch(e=>{
      if(ctl.signal.aborted)return;
      setInfo(undefined);warn(errorMessage(e));pause("来源读取失败，连续采集已暂停。");
    });
    return ()=>ctl.abort();
  },[tid,refreshTrigger]);
  useEffect(()=>{
    const ctl=new AbortController();
    lifetime.current=ctl;
    const hidden=()=>{if(document.hidden)pause("页面已隐藏，连续采集已暂停。");};
    document.addEventListener("visibilitychange",hidden);
    return ()=>{
      ctl.abort();
      window.clearTimeout(loop.current?.timer);
      loop.current=undefined;
      document.removeEventListener("visibilitychange",hidden);
    };
  },[tid]);
  const current=info?.sources.find(s=>s.name===source);
  const locked=busy||watch||!info?.canEdit;
  const query = "?tenantId="+encodeURIComponent(tid);
  const csv = source==="CSV";
  const course=info?.course;
  const validCourse=course?.length===30 && !!info?.timed && info.timed.length===26 &&
    [...info.timed,"event_kind","event_code","event_time","event_value"].every((field,i)=>course[i]===field);
  function template(headers:string[],label:string,bom=true) {
    return <button className="btn-link" onClick={()=>saveBlob(new Blob([(bom?"\uFEFF":"")+headers.join(",")+"\n"],
      {type:"text/csv;charset=utf-8"}),"院内"+label+".csv")}>下载{label}</button>;
  }
  function reset(){setResult(undefined);setError("");setNotice("");}
  function active(){return !lifetime.current?.signal.aborted && api.getTenantId()===tid;}
  async function request<T>(path:Parameters<typeof api.data>[0],body?:object){
    if(!active())throw new Error("工作空间已切换，请重新选择来源。");
    const data=await api.data<T>(path,body&&{...body,projectId:activeTenant.projectId},lifetime.current?.signal);
    if(!active())throw new Error("工作空间已切换，请重新选择来源。");
    return data;
  }
  async function coverage(kind="issues",domain="all",page=1){
    const data=await request<Coverage>("feeds/reconcile",{source,kind,domain,page,manifest:await decode(manifest)});
    setReport(data);
  }
  async function reconcile(kind?:string,domain?:string,page?:number){
    reset(); setBusy(true);
    try{await coverage(kind,domain,page);}
    catch(e){setReport(undefined);setError(errorMessage(e));}
    finally{setBusy(false);}
  }
  async function check(mode:Mode="manual",token?:string,repairSeq?:string){
    const job=loop.current;
    if(!job)reset();
    else if(token)setResult(undefined);
    setBusy(true);
    try {
      const body={source,mode,token,repairSeq,after:job?.after,csv:csv?await decode(file):undefined,
        manifest:mode==="repair"?await decode(manifest):undefined};
      if(job && document.hidden){pause("页面已隐藏，连续采集已暂停。");return;}
      let run=await request<Run>(token?"feeds/run":"feeds/preview",body);
      if(job && run.token && run.start!==run.end && loop.current===job && !document.hidden){
        run=await request<Run>("feeds/run",{...body,token:run.token});
      }
      setResult(job?{...run,token:undefined}:run);
      if(run.status!=="PREVIEW"){
        if(run.status==="APPLIED")await reload();
        else setInfo(await request<Catalog>("feeds"));
        if(report && (!job || !run.more))await coverage();
        else if(job)setReport(undefined);
      }
      if(!job || loop.current!==job)return;
      if(run.manual || run.status==="BLOCKED"){pause("已暂停，请核实后人工预检。");return;}
      job.after=run.after;
      job.checks++;
      if(run.start!==run.end)job.pages++;
      if(job.pages>=10 || job.checks>=60){pause("本轮已结束，已提交 "+job.pages+" 页。");return;}
      setNotice("连续采集中 · 已提交 "+job.pages+" 页 · "+run.time+" 核对"+(run.more?"，即将续采":"，30 秒后再查"));
      job.timer=window.setTimeout(()=>void check("catchup"),run.more?750:30_000);
    } catch(e){
      pause("连续采集已暂停，请核对进度。");
      setReport(undefined);setError(errorMessage(e));
      if(active())await request<Catalog>("feeds").then(setInfo).catch(()=>{});
    } finally {setBusy(false);}
  }
  function confirm(run:Run){
    if(run.mode==="catchup"){
      loop.current={pages:0,checks:0};
      setWatch(true);setNotice("连续采集中，正在核对本页…");
    }
    void check(run.mode,run.token,run.repairSeq);
  }
  return <section className="panel rb feed-panel">
    <div className="panel-header"><div>
      <h2 className="panel-title">院内增量接入</h2>
      <p className="panel-subtitle">按来源连续读取{validCourse?"就诊、检验和病程事件":"就诊与检验"}，每批最多 5,000 行。预检不改变数据和进度。</p>
    </div></div>
    {(catalogError||error) && <p role="alert" className="rb-line rb-warn">{catalogError||error}</p>}
    {info && <>
      <div className="rb-line rb-search">
        <select aria-label="增量来源" value={source} disabled={busy||watch}
          onChange={e=>{setSource(e.target.value);setFile(undefined);setManifest(undefined);setReport(undefined);reset();}}>
          {info.sources.map(s=><option value={s.name} key={s.name}>{s.name==="CSV"?"CSV 变更文件":"只读视图 · "+s.name}</option>)}
        </select>
        <span>已处理至 <strong>#{current?.watermark??"—"}</strong></span>
        <span>最近成功 {current?.lastSuccess||"暂无"}</span>
        {csv && <>
          <label className="btn rb-file">选择变更文件<input type="file" accept=".csv" aria-label="选择变更文件" disabled={locked}
            onChange={e=>{const f=e.target.files?.[0];reset();setFile(f);e.target.value="";}}/></label>
          {file && <span className="feed-name">{file.name}</span>}
        </>}
        <button className="btn btn-primary" disabled={locked || (csv && !file)}
          onClick={()=>void check()}>{busy&&!watch?"处理中…":"预检增量"}</button>
        {!csv && info.canCatchup && !watch && <button className="btn" disabled={locked}
          onClick={()=>void check("catchup")}>预检连续采集</button>}
        {watch && <button className="btn" onClick={()=>pause("已暂停，已提交的当前页仍会完成处理。")}>暂停采集</button>}
      </div>
      <div className="rb-line rb-links rb-note">
        {csv&&template(info.columns,"增量模板")}
        {template(info.extended,"扩展模板")}{template(info.typed,"完整检验模板")}
        {!!info.timed?.length&&template(info.timed,"住院时点模板")}
        {validCourse&&template(course,"全病程模板（v5 · 30 列）",false)}
        {course&&!validCourse&&<span className="rb-warn" role="alert">全病程表头与 v5 约定不符，请核对接口版本。</span>}
        {!!info.timed?.length&&<span>住院取数请用住院时点模板{validCourse?"或全病程模板。含 EVENT 事件时须用全病程模板。":"。"}</span>}
      </div>
      {notice && <p role="status" className="rb-line rb-note">{notice}</p>}
      {!csv && info.canEdit && <p className="rb-line rb-note">{info.canCatchup?
        "连续采集仅在本页开启。按序自动提交新增和更正，空闲时每 30 秒检查，最多 10 页或 60 次检查。隐藏页面、遇撤回或缺失结果时暂停。":
        "已有发布版本，请逐批预检并确认。连续采集已停用。"}</p>}
      {activeTenant.isSample ? <p className="rb-line rb-warn">示例库只支持查看。请在独立科研库接入。</p>
        : info.sources.length===1 && <p className="rb-line rb-note">本库未配置院内只读视图，可用同一格式的变更文件接入。</p>}
      <details className="rb-options"><summary>查看接入规则</summary>
        <p>新增和更正须提供来源主键、就诊键、患者键及业务日期（YYYY-MM-DD）。就诊须有科室，检验须有项目编码和名称。必填项不能用 NULL、未知等占位符代替。</p>
        <p>扩展模板还包括来源变更时间 updated_at、标本、方法、参考区间和医嘱、标本、报告的关联键。updated_at 须带时区，缺少关联键时请留空。</p>
        {!!info.timed?.length&&<>
          <p>住院时点模板在完整检验模板上增加四列。HIS 住院记录的 visit_type 填 INPATIENT 或住院，必填入院时刻 admitted_at，未出院时 discharged_at 可留空。LIS 填采样时刻 sampled_at。</p>
          <p>入院、出院和采样时刻均按同一院区当地时间填写（YYYY-MM-DD HH:MM:SS）。event_date 须与对应日期一致，HIS 填入院日，LIS 填采样日。</p>
        </>}
        {validCourse&&<>
          <p>全病程模板沿用住院时点的 26 列，末尾增加 event_kind、event_code、event_time、event_value。HIS 和 LIS 留空这四列。LIS 按来源填写标本 specimen 和方法 method。</p>
          <p>domain 为 EVENT 时，仅填通用键、event_date、updated_at 和上述四列。event_time 是院区本地发生时刻，精确到秒，event_date 填同一天，updated_at 记录来源变更时间。</p>
          <p>科室开始填 service、科室编码和 START，首段从入院开始。治疗执行填 treatment、治疗编码和 GIVEN。出院诊断填 diagnosis、诊断编码和编码体系。随访填 followup、随访编码和原始 0 或 1，未观察到请勿补 0。</p>
          <p>每条事件使用独立且稳定的来源主键。更正、撤回沿用原键，来源清单按 EVENT 分域对账。</p>
        </>}
        <p>普通和扩展模板适合带单位的数值检验。完整检验模板按 result_kind 区分 NUMBER（有单位）、NO_UNIT（原表无单位）、TEXT（定性结果写入 result_text）和 WITHHELD（来源已隐藏）。仅数值填写 result_value，已隐藏的结果两列均留空。</p>
        <p>{activeTenant.projectDuty ? "项目新增和更正检验必须有来源结果。未提供结果（EMPTY）将阻断整批，不能跳过问题行。" : "原表未提供结果可声明 EMPTY，并将两列结果留空。"}</p>
        <p>每个来源的序号从 1 连续递增。新增和更正用 UPSERT，撤回用 DELETE。更正和迟到记录都要追加新序号。</p>
        <p>先提交 HIS 就诊，再提交对应 LIS 检验{validCourse?"和 EVENT 事件":""}。就诊号须与就诊主键一致。撤回就诊前先撤回关联明细。不同来源独立计数。</p>
      </details>
      {result && <div className="rb-line rb-box" role={result.status==="BLOCKED"?"alert":"status"}>
        <strong>{labels[result.status]} · #{result.start} → #{result.end}</strong>
        <span className={result.error?"rb-warn":""}>{counts(result)}
          {result.review && <small>
            {result.review.NO_UNIT>0 && "单位缺失或为占位符，请核对原表，暂不合并比较。"}
            {result.review.EMPTY+result.review.WITHHELD>0 && "缺失或已隐藏的结果仅保留状态，不能视为 0 或阴性。"}
          </small>}
        </span>
        {result.more && !watch && result.status!=="BLOCKED" && <span>还有后续记录，请完成本批后继续预检。</span>}
        {result.manual && <span className="rb-warn">涉及撤回或缺失结果，请改用人工预检。</span>}
        {(result.status==="BLOCKED" || result.manual) && <button className="btn" disabled={locked}
          onClick={()=>void check(result.repairSeq?"repair":"manual",undefined,result.repairSeq)}>
          {result.repairSeq?"重试原行补采":"从断点重试"}</button>}
        {result.status==="PREVIEW" && result.token && (result.start!==result.end||result.mode!=="manual") && <>
          {(result.added+result.updated+result.deleted)>0 && <span className="rb-warn">
            {activeTenant.projectDuty ? "提交后将复核项目版本，受影响的版本和导出授权可能暂停。" : "提交后将转回草稿，原导出授权失效。"}
          </span>}
          <button className="btn btn-primary" disabled={locked} onClick={()=>confirm(result)}>
            {result.mode==="repair"?"确认原行补采":result.mode==="catchup"?"确认连续采集":"确认接入"}</button>
        </>}
        {result.status==="PREVIEW" && result.start===result.end && !result.repairSeq &&
          <span>{csv?"文件内无新序号":"变更日志已是最新进度"}，来源覆盖请另行对账。</span>}
        {result.batchId && <Link to={"/search"+query}>查看当前数据</Link>}
      </div>}
      {info.canEdit && <>
        <div className="rb-line rb-stats">
          <strong>来源清单对账</strong>
          {!report && <span className="rb-warn">未核实</span>}
          {csv && <>
            {template(info.manifest,"来源清单模板")}
            <label className="btn rb-file">选择来源清单<input type="file" accept=".csv" aria-label="选择来源清单" disabled={locked}
              onChange={e=>{reset();setReport(undefined);setManifest(e.target.files?.[0]);e.target.value="";}}/></label>
            {manifest && <span className="feed-name">{manifest.name}</span>}
          </>}
          <button className="btn" disabled={locked} onClick={()=>void reconcile()}>核对来源清单</button>
        </div>
        {!report && <p className="rb-line rb-note">{csv?"请独立导出本库 CSV 来源的全量清单，每个业务键只列最后状态，含撤回。":
          "按信息科配置的独立清单核对。缺少清单时只显示来源进度和本地实收。"}</p>}
        {report && <FeedCoverage report={report} query={query} busy={locked} needFile={csv&&!file}
          load={reconcile} preview={seq=>void check(seq?"repair":"manual",undefined,seq)}/>}
      </>}
      {result?.batchId&&!watch&&<BatchPreview key={result.batchId} tid={activeTenant.tenantId} batchId={result.batchId} name={result.source}/>}
      <div className="rb-line rb-stats"><strong>最近 30 次执行与阻断记录</strong></div>
      {!info.history.length ? <p className="rb-line rb-note">暂无执行记录</p> :
      <div className="table-wrap"><table className="data-table rb-table">
        <thead><tr><th>执行时间</th><th>来源 / 经办人</th><th>进度</th><th>变更明细</th><th>结果</th></tr></thead>
        <tbody>{info.history.map((r,i)=><tr key={i}>
          <td data-field="执行时间">{r.time}</td><td data-field="来源">{r.source} · {r.operator}{r.mode==="catchup" && <small>连续采集</small>}</td>
          <td data-field="进度">#{r.start} → #{r.end}</td><td data-field="变更明细">{counts(r)}</td>
          <td data-field="结果">{r.batchId ?
            <Link reloadDocument to={"/ingestion"+query+"&batchId="+r.batchId}>{labels[r.status]} · 批次</Link> : labels[r.status]}</td>
        </tr>)}</tbody>
      </table></div>}
    </>}
  </section>;
}
