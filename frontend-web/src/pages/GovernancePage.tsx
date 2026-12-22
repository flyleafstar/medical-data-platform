import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { governanceClient as api, saveBlob } from "../api/governanceClient";
import { Terminology, Evidence, type DictionaryValue } from "../components/Terminology";
import { WorkDrawer } from "../components/WorkDrawer";
import { Pager } from "../components/RecordBrowser";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";

const domains = {CONDITION:"诊断", PROCEDURE:"手术", MEASUREMENT_LIS:"检验", PACS_PROTOCOL:"影像协议"};
const states = {PENDING:"待复核", APPROVED:"已通过", REJECTED:"已退回"};
type Mapping = Partial<DictionaryValue> & {stdCode:string; stdName:string; version:string; basis:string};
type Change = Partial<Mapping> & {
  id:number; action:"MAP"|"CLEAR"; status:keyof typeof states; submitted:string; author:string;
  reviewer?:string; reviewed?:string; reason?:string;
};
type Term = {
  key:string; revision:number; domain:keyof typeof domains; batchId:string; localCode:string; rawName:string;
  unit:string; system:string; count:number; native?:Pick<Mapping,"stdCode"|"stdName">;
  sourceSpecimen?:string; sourceMethod?:string; prior?:Partial<Mapping> & {id:number};
  assessment?:{rank:number; category:string; reason:string; reference:string; refName:string; refStatus:string};
  candidate?:Mapping & {notes?:string}; active?:Change; pending?:Change; warning?:string; canReview?:boolean; history:Change[];
};
type Entry = Partial<Mapping> & {key:string; revision:number; action?:"MAP"|"CLEAR"};
type Catalog = {items:Term[]; reference:string};
type Preview = {entries:Entry[]; rows:number; review?:boolean};
const number = (n:number) => n.toLocaleString("zh-CN");
const total = (items:Term[]) => items.reduce((n,t)=>n+t.count,0);
const latest = (t:Term) => t.history[t.history.length-1];
const targets:Record<string,(t:Term)=>boolean> = {
  "全部":()=>true, "未映射":t=>!t.active && !t.native, "参考候选":t=>!!t.candidate && !t.active && !t.pending,
  "跨批候选":t=>!!t.prior, "已核词库":t=>!!t.active?.editionId,
  "待复核":t=>!!t.pending, "已生效":t=>!!t.active, "已退回":t=>latest(t)?.status==="REJECTED",
  "来源声明":t=>!!t.native && !t.active, "需核对":t=>!!t.warning,
};
const checked = (t:Term) => !!(t.assessment && t.candidate?.editionId);
const ready = (t:Term) => checked(t) && !t.history.length;
const missing = (t:Term) => !!t.assessment && !t.candidate && !t.active && !t.pending;
const labTargets:typeof targets = {
  "全部":targets.全部, "已核对":checked, "待补证":missing, "可提交":ready,
  "待审批":targets.待复核, "已生效":targets.已生效, "已退回":targets.已退回,
};
function description(change?:Change | Partial<Mapping>) {
  if (!change) return "未映射";
  if ("action" in change && change.action==="CLEAR") return "撤回人工映射，恢复来源值";
  return [change.stdCode, change.stdName, change.version].filter(Boolean).join(" · ");
}
function source(term:Term) {
  return [term.localCode, term.rawName, term.unit, term.sourceSpecimen, term.sourceMethod].filter(Boolean).join(" · ");
}
function link(tenantId:string, t:Term) {
  const view = t.domain==="MEASUREMENT_LIS" ? "labs" : t.domain==="PACS_PROTOCOL" ? "series" : "events";
  return "/search?"+new URLSearchParams({tenantId,view,term:t.key});
}

export function GovernancePage() {
  const {activeTenant, canEdit, reload, notify, reportError, refreshTrigger} = usePlatform();
  const tenantId = activeTenant.tenantId;
  const [params, setParams] = useSearchParams();
  const term = params.get("term");
  const focus = params.get("scope")==="loinc" && !term;
  const filters = focus ? labTargets : targets;
  const [catalog, setCatalog] = useState<Catalog>();
  const [error, setError] = useState("");
  const [browse,setBrowse] = useState(false);
  const [domain, setDomain] = useState("");
  const [batch, setBatch] = useState("");
  const [status, setStatus] = useState("全部");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<Term>();
  const [preview, setPreview] = useState<Preview>();
  const [busy, setBusy] = useState(false);
  useEffect(()=>{
    let live = true;
    setError("");
    void api.data<Catalog>("standards/catalog").then(v=>{if(live)setCatalog(v);})
      .catch(e=>{if(live)setError(errorMessage(e));});
    return ()=>{live=false;};
  },[refreshTrigger]);

  const all = catalog?.items ?? [];
  const reviewed = all.filter(t=>t.assessment);
  const words = query.trim().toLowerCase().split(/\s+/);
  const scope = (focus?reviewed:all).filter(t=>(!term || term===t.key) && (!domain || t.domain===domain) && (!batch || batch===t.batchId) &&
    words.every(w=>[source(t),t.system,description(t.active||t.native),description(t.candidate),description(t.pending),t.batchId,t.assessment?.reference,t.assessment?.reason]
      .join(" ").toLowerCase().includes(w)));
  const currentStatus = filters[status] ? status : "全部";
  const rows = scope.filter(filters[currentStatus]);
  const batchMap = rows.filter(ready);
  const batchReview = rows.filter(t=>t.canReview && checked(t) && t.pending?.editionId===t.candidate?.editionId);
  const size = 15;
  const current = Math.min(page,Math.max(1,Math.ceil(rows.length/size)));
  const available = focus ? batchMap : rows.filter(t=>!t.pending);
  const keys = new Map(all.map(t=>[t.key,t]));
  const lab = scope.some(t=>t.domain==="MEASUREMENT_LIS");

  function tab(key:string) {
    const next = new URLSearchParams(params);
    if(key==="loinc") {
      next.delete("term");
      next.set("scope",key);
      setQuery(""); setBatch("");
    } else next.delete("scope");
    setParams(next,{replace:true});
    setDomain(key==="loinc"?"":key);
    setStatus("全部"); setPage(1);
  }
  function close() {setSelected(undefined);setPreview(undefined);}
  async function run(action:()=>Promise<void>) {
    setBusy(true);
    try {await action();} catch(e) {reportError(e);} finally {setBusy(false);}
  }
  async function report() {
    const keys = rows.slice(0,50).map(t=>t.key);
    const {text} = await api.data<{text:string}>("standards/report",{keys});
    saveBlob(new Blob(["\uFEFF",text],{type:"text/csv;charset=utf-8"}),"高频词条核对清单.csv");
  }
  async function template() {
    const {text} = await api.data<{text:string}>("standards/template",{keys:available.map(t=>t.key),prepared:focus});
    saveBlob(new Blob(["\uFEFF",text],{type:"text/csv;charset=utf-8"}),focus?"高频检验可导入映射.csv":"标准映射模板.csv");
  }
  async function inspect(payload:{entries:Entry[]}|{csv:string}) {
    const result = await api.data<Preview>("standards/preview",payload);
    setPreview({rows:result.rows,entries:result.entries ?? ("entries" in payload ? payload.entries : [])});
  }
  async function commit(decision?:"APPROVED"|"REJECTED", reason?:string) {
    const result = decision
      ? await api.data<Preview>("standards/review",{entries:selected?[{key:selected.key,revision:selected.revision}]:preview?.entries,decision,reason})
      : await api.data<Preview>("standards/submit",{entries:preview?.entries});
    close();
    notify((decision==="APPROVED"?"复核通过，科研库已转回草稿":decision?"已退回":"已提交，等待其他账号复核")+" · 涉及 "+number(result.rows)+" 条源记录","success");
    await reload();
  }
  function reviewForm() {
    return <form className="rb-form" onSubmit={e=>{
      e.preventDefault();
      const choice = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value");
      const reason = String(new FormData(e.currentTarget).get("reason"));
      if(choice==="REJECTED" || choice==="APPROVED") void run(()=>commit(choice,reason));
    }}>
      <label>复核意见<textarea required minLength={2} maxLength={500} name="reason"/></label>
      <p className="rb-warn">通过后科研库回到草稿，旧导出授权失效，须由其他审核人重新发布。</p>
      <div className="rb-line"><button className="btn" value="REJECTED" disabled={busy}>退回</button>
        <button className="btn btn-primary" value="APPROVED" disabled={busy}>通过并生效</button></div>
    </form>;
  }

  return <>
    <div className="page-header">
      <div><h1 className="page-title">数据标准映射</h1>
        <p className="page-desc">按接入批次、原编码、原名称和单位分别核对。通过复核后作用于当前数据，保留原值、单位和既有快照。</p></div>
      <div className="page-actions">
        <button className="btn" onClick={()=>setBrowse(true)}>医学术语库</button>
        {canEdit && <Link className="btn" to={"/quality?"+new URLSearchParams({tenantId})}>质量校验</Link>}
        <button className="btn" disabled={busy} onClick={()=>void run(reload)}>刷新</button>
      </div>
    </div>
    {browse && <WorkDrawer title="医学术语库" close={()=>setBrowse(false)}><Terminology/></WorkDrawer>}
    {error ? <p role="alert">{error}</p> : !catalog ? <p role="status">正在汇总源词条…</p> :
    <section className="panel rb">
      {term && <div className="rb-line rb-note">已定位质控命中的首个源词条
        <button className="btn-link" onClick={()=>setParams({tenantId})}>查看全库</button></div>}
      <div className="rb-line rb-tabs">
        {["",...Object.keys(domains)].map(key=><button key={key} aria-pressed={!focus && domain===key}
          onClick={()=>tab(key)}>{domains[key as keyof typeof domains] || "全部类型"}</button>)}
        {reviewed.length>0 && <button aria-pressed={focus} onClick={()=>tab("loinc")}>MIMIC 高频核对 · {reviewed.length}</button>}
        {focus && !reviewed.length && <span className="rb-warn">没有与核对范围一致的原件和批次。</span>}
      </div>
      <div className="rb-line rb-search">
        <input type="search" aria-label="检索标准映射" placeholder="原编码、名称、单位或标准码" value={query}
          onChange={e=>{setQuery(e.target.value);setPage(1);}}/>
        <select aria-label="接入批次" value={batch} onChange={e=>{setBatch(e.target.value);setPage(1);}}>
          <option value="">全部接入批次</option>
          {[...new Set(all.map(t=>t.batchId))].map(b=><option key={b}>{b}</option>)}
        </select>
        <select aria-label="映射状态" value={currentStatus} onChange={e=>{setStatus(e.target.value);setPage(1);}}>
          {Object.keys(filters).map(k=><option key={k} value={k}>{k}（{scope.filter(filters[k]).length}）</option>)}
        </select>
      </div>
      <div className="rb-metrics">
        {(focus?Object.keys(labTargets).slice(0,6):["全部","未映射","参考候选","待复核","已生效","需核对"]).map(k=>{
          const items = scope.filter(filters[k]);
          return <button key={k} aria-pressed={currentStatus===k} onClick={()=>{setStatus(k);setPage(1);}}>
            <span>{k==="全部"?"源词条":k==="待补证"?"待复核 · 缺依据":k}</span><b>{number(items.length)}</b><small>{number(total(items))} 条源记录</small>
          </button>;
        })}
      </div>
      {focus ? <details className="rb-note"><summary>仅适用于 MIMIC-IV Demo 2.2 · LOINC 2.83 选编 · 已核对项须经另一人审批才生效</summary>
        <p>逐项比对项目编号、原名、类别、单位和来源文件。原始标本标记为 Blood，细分依据来自
          <a href="https://github.com/MIT-LCP/mimic-code/blob/ce13daa43868abe47202168072c609c1c93960e7/mimic-iv/mapping/d_labitems_to_loinc.csv" target="_blank" rel="noreferrer"> MIT-LCP 对照表</a>。
          仅补充编码，示例单位不参与换算。已提交、已退回、已撤回和已生效项目不加入批量提交。</p>
        <p>This material contains content from LOINC (http://loinc.org). LOINC is copyright © Regenstrief Institute, Inc. and the Logical Observation Identifiers Names and Codes (LOINC) Committee and is available at no cost under the license at http://loinc.org/license. LOINC® is a registered United States trademark of Regenstrief Institute, Inc. <a href="https://loinc.org/license/" target="_blank" rel="noreferrer">使用许可</a></p>
      </details> : <p className="rb-note">按当前类型、批次和关键词统计。候选、待复核与需核对可与未映射重叠。
        {lab && <>　检验参考表 {catalog.reference}。高频核对仅适用于已验证的公开样本。</>}</p>}
      <div className="rb-line rb-stats">
        <strong>{currentStatus} · {number(rows.length)} 项</strong>
        {focus && canEdit && batchMap.length>0 && <button className="btn btn-sm btn-primary" disabled={busy}
          onClick={()=>void run(()=>inspect({entries:batchMap.map(t=>({key:t.key,revision:t.revision,...t.candidate}))}))}>
          预览映射 {batchMap.length} 项</button>}
        {focus && batchReview.length>0 && <button className="btn btn-sm btn-primary" disabled={busy}
          onClick={()=>setPreview({review:true,rows:total(batchReview),entries:batchReview.map(t=>({key:t.key,revision:t.revision,...t.pending}))})}>
          复核映射 {batchReview.length} 项</button>}
        <button className="btn btn-sm" disabled={busy || !rows.length}
          onClick={()=>void run(report)}>下载高频核对清单（前 50 项）</button>
        {canEdit && <>
          <button className="btn btn-sm" disabled={busy || !available.length || available.length>1000}
            onClick={()=>void run(template)}>{focus?"下载可导入映射":"下载映射模板"}</button>
          <label className="btn btn-sm rb-file">导入 CSV
            <input type="file" accept=".csv" disabled={busy} onChange={e=>{
              const f=e.target.files?.[0]; e.target.value="";
              if (f) void run(async()=>{
                if (f.size>2_000_000) throw new Error("请使用 2 MB 以内的 UTF-8 模板");
                await inspect({csv:await f.text()});
              });
            }}/>
          </label>
          <details className="rb-help"><summary>填表说明</summary>
            {focus ? <p>可导入映射只含当前筛选中已核对、未提交过的词条，限本库本批次使用。请保留编码、版本与单位，用文本格式打开。核对清单用于查阅，不能直接导入。</p> : <p>模板含当前筛选下未在复核的词条，最多 1,000 项。只填最后四列，空行跳过。要核对词库，标准版本填写完整标识（如 ICD-10-CM@FY2027），显示名称留空可按词典补全。其他版本按人工填写处理。编码列用文本格式，保存为 UTF-8 CSV。</p>}</details>
        </>}
        <Pager page={current} size={size} total={rows.length} go={setPage}/>
      </div>
      {!rows.length ? <p className="empty-state">{all.length?"暂无匹配的源词条。":"当前科研库暂无可映射的诊断、手术、检验或影像协议。"}</p> :
      <div className="table-wrap"><table className={"data-table rb-table"+(focus?" rb-loinc":"")}>
        <thead><tr><th>原名称 / 编码 · 单位</th><th>{focus?"拟用 LOINC":"来源"}</th><th>源记录</th><th>当前编码</th><th>{focus?"核对依据":"待办与候选"}</th><th>操作</th></tr></thead>
        <tbody>{rows.slice((current-1)*size,current*size).map(t=><tr key={t.key}>
          <td data-field="原词条">{focus && <small>#{t.assessment?.rank} · {t.assessment?.category}</small>}<strong>{t.rawName || "未提供名称"}</strong><small>{t.localCode} {t.unit} {t.sourceSpecimen} {t.sourceMethod}</small></td>
          {focus ? <td data-field="拟用编码">{t.candidate ?
            <><strong className="mono">{t.candidate.stdCode}</strong><small>{t.candidate.stdName}</small></> :
            <span className="rb-warn">待复核 · 缺依据</span>}</td> :
            <td data-field="来源">{domains[t.domain]} · {t.system}<small>{t.batchId}</small></td>}
          <td data-field="源记录"><Link to={link(tenantId,t)}>{number(t.count)} 条</Link></td>
          <td data-field="当前编码">{t.active?.stdCode || t.native?.stdCode || "未映射"}
            <small>{t.active?focus?"已生效":"已生效 · "+(t.active.editionId||"人工填写")+" · "+t.active.stdName:t.native?"来源声明":""}</small></td>
          <td data-field={focus?"核对依据":"待办"}>{t.pending ? "待复核 · "+(t.pending.stdCode||"撤回") :
            latest(t)?.status==="REJECTED"?"已退回":focus?null:missing(t)?"待复核 · 缺依据":
            checked(t) && !t.active?"已核对 · "+t.candidate?.stdCode:t.prior?"跨批候选 "+t.prior.stdCode:!t.active && t.candidate?"候选 "+t.candidate.stdCode:"—"}
            {focus && <small>{t.assessment?.reason}</small>}
            {t.warning && <small className="rb-warn">{t.warning}</small>}</td>
          <td data-field="操作"><button className="btn-link" onClick={()=>setSelected(t)}>
            {t.canReview?"复核":t.pending || !canEdit?"详情":t.active?"修订":missing(t)?"核对依据":"映射"}</button></td>
        </tr>)}</tbody>
      </table></div>}
    </section>}
    {(selected || preview) && <WorkDrawer title={preview?(preview.review?"复核映射":"核对并提交"):selected?.system+" 映射"} close={close} busy={busy}>
      {selected && <>
        <strong>{source(selected)}</strong>
        <p><Link to={link(tenantId,selected)}>查看 {number(selected.count)} 条源记录</Link><small className="rb-batch">{selected.batchId}</small></p>
        <p>当前值　{description(selected.active || selected.native)}</p>
        {selected.active && <Evidence value={selected.active}/>}
        {selected.assessment && !preview && <Assessment t={selected}/>}
        {selected.warning && <p className="rb-warn">{selected.warning}</p>}
      </>}
      {preview ? <>
        <p>{preview.review?"待审批":"预检通过"} · {preview.entries.length} 项 · 涉及 {number(preview.rows)} 条源记录。{preview.review?"请逐项核对，单项可在详情中单独复核。":"提交后由另一人复核。"}</p>
        <div className="rb-preview">{preview.entries.map(e=>{
          const t = keys.get(e.key);
          return <p key={e.key}>{t ? source(t)+" · "+number(t.count)+" 条" : "源词条已变化，请刷新"} → <strong>{description(e)}</strong>
            <small>{preview.review && t?.pending && t.pending.author+" · "}{e.editionId || (e.action!=="CLEAR"?"人工填写 · 未核词库":"")}　{e.basis}</small></p>;
        })}</div>
        {preview.review ? reviewForm() : <div className="rb-line"><button className="btn btn-primary" disabled={busy} onClick={()=>void run(()=>commit())}>提交复核</button>
          <button className="btn" disabled={busy} onClick={()=>setPreview(undefined)}>取消</button></div>}
      </> : null}
      {selected && <div hidden={!!preview}>
        {selected.prior && <div className="rb-box">
          其他批次曾核对 · {description(selected.prior)}<p>#{selected.prior.id} · {selected.prior.editionId}。请从词库重新核对本批适用性。</p>
        </div>}
        {selected.candidate && !selected.assessment && <div className="rb-box">
          <strong>参考候选 · {description(selected.candidate)}</strong>
          <p>{selected.candidate.basis}</p><p>{selected.candidate.notes}</p>
          <p>参考表可能过期。请核对标本、方法、单位和当前编码状态。显示名称可自行修订。</p>
        </div>}
        {selected.pending ? <>
          <p>待复核　<strong>{description(selected.pending)}</strong></p>
          <Evidence value={selected.pending}/>
          <p>提交人　{selected.pending.author} · {selected.pending.basis}</p>
          {selected.canReview ? reviewForm() : <p>等待其他有审核权限的账号复核。</p>}
        </> : canEdit && <Editor term={selected} busy={busy} preview={entry=>void run(()=>inspect({entries:[entry]}))}/>}
        <h3>修订记录</h3>
        {!selected.history.length && <p>暂无人工修订。</p>}
        {selected.history.slice().reverse().map(h=><div key={h.id} className="rb-history">
          <strong>#{h.id} · {states[h.status]}　{description(h)}</strong>
          <Evidence value={h}/>
          <p>{h.author} · {new Date(h.submitted).toLocaleString()} · {h.basis}</p>
          {h.reviewed && <p>{h.reviewer} · {new Date(h.reviewed).toLocaleString()} · {h.reason}</p>}
        </div>)}
      </div>}
    </WorkDrawer>}
  </>;
}

function Assessment({t}:{t:Term}) {
  const a=t.assessment!;
  const c=t.candidate;
  return <div className="rb-box">
    <strong>#{a.rank} · Blood / {a.category} · {c?"已核对":"待复核 · 缺依据"}</strong>
    <p>{a.reason}</p>
    {a.reference && a.reference!==c?.stdCode && <p>旧对照　<a href={"https://loinc.org/"+a.reference} target="_blank" rel="noreferrer">
      {a.reference} · {a.refName}</a>（{a.refStatus}）</p>}
    {c && <><p>核对结果　<a href={"https://loinc.org/"+c.stdCode} target="_blank" rel="noreferrer">{description(c)}</a></p>
      <small>标本系统 {c.specimen} · {c.method||"不限方法"} · 示例单位 {c.standardUnit}，保留原单位 {t.unit}</small></>}
  </div>;
}

function Editor({term:t,busy,preview}:{term:Term;busy:boolean;preview:(e:Entry)=>void}) {
  const [clear, setClear] = useState(false);
  const [choosing,setChoosing] = useState(false);
  const initial = !t.active && checked(t) ? t.candidate as DictionaryValue : undefined;
  const [picked,setPicked] = useState<DictionaryValue|undefined>(initial);
  const [manual,setManual] = useState(!t.assessment);
  const defaults = t.assessment ? undefined : t.active || t.candidate;
  const basis = !t.active && (initial ? picked===initial : !picked) ? t.candidate?.basis : "";
  if(choosing) return <>
    <button className="btn-link" onClick={()=>setChoosing(false)}>返回填写</button>
    <Terminology domain={t.domain} initial={t.prior?.stdCode||defaults?.stdCode||t.localCode}
      pick={value=>{setPicked(value);setChoosing(false);}}/>
  </>;
  return <form className="rb-form" onSubmit={e=>{
    e.preventDefault();
    const data = Object.fromEntries(new FormData(e.currentTarget));
    preview({...data,...(!clear && picked),key:t.key,revision:t.revision,action:clear?"CLEAR":"MAP",basis:String(data.basis)});
  }}>
    {t.active && <label><input type="checkbox" checked={clear} onChange={e=>setClear(e.target.checked)}/> 申请撤回，恢复来源值</label>}
    {!clear && <>
      <div className="rb-links">
        <button type="button" className="btn" onClick={()=>setChoosing(true)}>从词库选码</button>
        {initial && picked!==initial && <button type="button" className="btn-link" onClick={()=>setPicked(initial)}>恢复核对结果</button>}
        {picked || !manual ? <button type="button" className="btn-link" onClick={()=>{setPicked(undefined); setManual(true);}}>改为人工填写</button>
          : <span>人工填写 · 未核词库</span>}
      </div>
      {picked ? <div className="rb-box"><strong>{description(picked)}</strong><Evidence value={picked}/></div> : !manual ?
        <p className="rb-warn">请先补齐核对依据，再选码或填写经核实的编码。</p> : <>
      <label>标准编码 · {t.system}<input required maxLength={64} name="stdCode" defaultValue={defaults?.stdCode}/></label>
      <label>显示名称<input required maxLength={160} name="stdName" defaultValue={defaults?.stdName || t.rawName}/></label>
      <label>标准版本<input required maxLength={48} name="version" defaultValue={defaults?.version}/></label></>}
    </>}
    <label>{clear?"撤回原因":"映射依据"}<textarea name="basis" required minLength={2} maxLength={300}
      key={picked?.editionId ?? String(manual)} defaultValue={basis} placeholder="记录字典来源或核对依据，请勿填写患者信息"/></label>
    <button className="btn btn-primary" disabled={busy||(!clear&&!manual&&!picked)}>预览影响</button>
  </form>;
}
