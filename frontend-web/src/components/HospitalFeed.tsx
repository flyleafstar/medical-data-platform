import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api, saveBlob } from "../api/governanceClient";
import { BatchPreview } from "../spaces/Dashboard";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";

const labels = {PREVIEW:"预检通过", BLOCKED:"已阻断", APPLIED:"已接入", UNCHANGED:"无变化"};
type Run = {
  review?:{NO_UNIT:number;EMPTY:number;WITHHELD:number};
  source:string; start:number; end:number; time:string; status:keyof typeof labels; operator:string;
  added:number; updated:number; skipped:number; deleted:number; token?:string; error?:string; more:boolean; batchId?:string;
};
type Catalog = {columns:string[]; extended:string[]; typed:string[]; sources:{name:string;watermark:number}[]; history:Run[]};
const counts = (r:Run) => r.error || <>
  新增 {r.added} · 更正 {r.updated} · 撤回 {r.deleted} · 跳过 {r.skipped}
  {r.review && <small className="rb-warn">无单位数值 {r.review.NO_UNIT} · 未提供结果 {r.review.EMPTY} · 已隐藏 {r.review.WITHHELD}</small>}
</>;

export function HospitalFeed(){
  const {activeTenant, reload} = usePlatform();
  const [info,setInfo] = useState<Catalog>();
  const [source,setSource] = useState("CSV");
  const [file,setFile] = useState<File>();
  const [result,setResult] = useState<Run>();
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  useEffect(()=>{
    let live = true;
    void api.data<Catalog>("feeds").then(items=>{if(live)setInfo(items);})
      .catch(e=>{if(live)setError(errorMessage(e));});
    return ()=>{live=false;};
  },[]);
  const checkpoint = info?.sources.find(s=>s.name===source)?.watermark;
  const query = "?tenantId="+encodeURIComponent(activeTenant.tenantId);
  const csv = source==="CSV";
  function template(headers:string[],label:string) {
    return <button className="btn-link" onClick={()=>saveBlob(new Blob(["\uFEFF"+headers.join(",")+"\n"],
      {type:"text/csv;charset=utf-8"}),"院内"+label+".csv")}>下载{label}</button>;
  }
  function reset(){setResult(undefined);setError("");}

  async function check(token?:string){
    reset(); setBusy(true);
    try {
      const body = {source,token,csv:csv && file ? new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer()) : undefined};
      const run = await api.data<Run>(token?"feeds/run":"feeds/preview",body);
      setResult(run);
      if(run.status!=="PREVIEW") setInfo(await api.data<Catalog>("feeds"));
      if(run.status==="APPLIED") await reload();
    } catch(e){setError(errorMessage(e));} finally {setBusy(false);}
  }
  return <section className="panel rb">
    <div className="panel-header"><div>
      <h2 className="panel-title">院内增量接入</h2>
      <p className="panel-subtitle">按来源连续读取就诊与检验，每批最多 5,000 行。预检不改变数据和进度。</p>
    </div></div>
    {error && <p role="alert" className="rb-line rb-warn">{error}</p>}
    {info && <>
      <div className="rb-line rb-search">
        <select aria-label="增量来源" value={source} disabled={busy} onChange={e=>{setSource(e.target.value);setFile(undefined);reset();}}>
          {info.sources.map(s=><option value={s.name} key={s.name}>{s.name==="CSV"?"CSV 变更文件":"只读视图 · "+s.name}</option>)}
        </select>
        <span>已处理至 <strong>#{checkpoint}</strong></span>
        {csv && <>
          {template(info.columns,"增量模板")}
          <label className="btn rb-file">选择变更文件<input type="file" accept=".csv" aria-label="选择变更文件" disabled={busy}
            onChange={e=>{const f=e.target.files?.[0];reset();setFile(f);e.target.value="";}}/></label>
          {file && <span className="feed-name">{file.name}</span>}
        </>}
        <button className="btn btn-primary" disabled={busy || (csv && !file) || activeTenant.isSample}
          onClick={()=>void check()}>{busy?"处理中…":"预检增量"}</button>
      </div>
      {activeTenant.isSample ? <p className="rb-line rb-warn">示例库只支持查看。请在独立科研库接入。</p>
        : info.sources.length===1 && <p className="rb-line rb-note">本库未配置院内只读视图，可用同一格式的变更文件接入。</p>}
      <details className="rb-options"><summary>查看接入规则</summary>
        <p>扩展模板还包括来源更新时间、标本、方法、参考区间和医嘱、标本、报告的关联键。时间须带时区。</p>
        <div className="rb-links">{template(info.extended,"扩展模板")}{template(info.typed,"完整检验模板")}</div>
        <p>普通和扩展模板适合带单位的数值检验。完整检验模板多两列，按 result_kind 区分 NUMBER（有单位）、NO_UNIT（原表无单位）、TEXT（短文本写入 result_text）、EMPTY（未提供）和 WITHHELD（已隐藏）。只有数值填写 result_value。缺单位与缺结果可在质量校验中复查。</p>
        <p>每个来源的序号从 1 连续递增。新增和更正用 UPSERT，撤回用 DELETE。更正和迟到记录都要追加新序号。</p>
        <p>先提交 HIS 就诊，再提交对应 LIS 检验。就诊号须与就诊主键一致。撤回就诊前先撤回关联检验。不同来源独立计数。</p>
      </details>
      {result && <div className="rb-line rb-box" role="status">
        <strong>{labels[result.status]} · #{result.start} → #{result.end}</strong>
        <span className={result.error?"rb-warn":""}>{counts(result)}</span>
        {result.more && <span>还有后续记录，请完成本批后继续预检。</span>}
        {result.token && result.start!==result.end && <>
          {(result.added+result.updated+result.deleted)>0 && <span className="rb-warn">提交后将转回草稿，原导出授权失效。</span>}
          <button className="btn btn-primary" disabled={busy} onClick={()=>void check(result.token)}>确认接入</button>
        </>}
        {result.token && result.start===result.end && <span>已是最新进度</span>}
        {result.batchId && <Link to={"/search"+query}>查看当前数据</Link>}
      </div>}
      {result?.batchId&&<BatchPreview key={result.batchId} tid={activeTenant.tenantId} batchId={result.batchId} name={result.source}/>}
      <div className="rb-line rb-stats"><strong>最近 30 次执行与阻断记录</strong></div>
      {!info.history.length ? <p className="rb-line rb-note">暂无执行记录</p> :
      <div className="table-wrap"><table className="data-table rb-table">
        <thead><tr><th>执行时间</th><th>来源 / 经办人</th><th>进度</th><th>变更明细</th><th>结果</th></tr></thead>
        <tbody>{info.history.map((r,i)=><tr key={i}>
          <td data-field="执行时间">{r.time}</td><td data-field="来源">{r.source} · {r.operator}</td>
          <td data-field="进度">#{r.start} → #{r.end}</td><td data-field="变更明细">{counts(r)}</td>
          <td data-field="结果">{r.batchId ?
            <Link reloadDocument to={"/ingestion"+query+"&batchId="+r.batchId}>{labels[r.status]} · 批次</Link> : labels[r.status]}</td>
        </tr>)}</tbody>
      </table></div>}
    </>}
  </section>;
}
