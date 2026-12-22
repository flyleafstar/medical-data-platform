import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { governanceClient as api } from "../api/governanceClient";
import { BatchDetail } from "../components/BatchDetail";
import { BatchForm, type BatchFormSpec } from "../components/BatchForm";
import { catalogLink, count, stateNames, steps, type Batch, type Catalog, type Picked, type Step } from "../types/batches";

const subtitle:Record<Step,string> = {
  ingest:"查看每次上传的来源和解析结果，选择一批或多批资料开始治理。",
  govern:"核对脱敏、质控和融合状态，按质控结果冻结版本。",
  dataset:"查看成员、分组和版本来源，管理发布、导出和归档。",
};
const allSteps=Object.keys(steps) as Step[];

function amount(item:Batch,study:boolean) {
  const c=item.counts;
  if(item.step==="ingest") return count(c.files)+" 份文件 · "+count(c.records)+" 条";
  if(item.step==="govern") return count(c.passed)+" / "+count(c.cases)+" 通过";
  return count(c.cases)+(study?" 位患者":" 个事件");
}

export default function BatchesPage() {
  const [params] = useSearchParams();
  const navigate=useNavigate();
  const {activeTenant,canEdit,notify,reload}=usePlatform();
  const tid=activeTenant.tenantId;
  const study=Boolean(activeTenant.oncologyStudy);
  const value=params.get("step") as Step;
  const step=allSteps.includes(value)?value:"ingest";
  const id=params.get("id")||"";
  const [data,setData]=useState<Catalog>();
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [form,setForm]=useState<BatchFormSpec>();
  const [formError,setFormError]=useState("");
  const [search,setSearch]=useState("");
  const [archive,setArchive]=useState("active");
  const [grouping,setGrouping]=useState("");
  const [status,setStatus]=useState("");
  const [owner,setOwner]=useState("");
  const [page,setPage]=useState(1);
  const [chosen,setChosen]=useState("");
  const detail=useRef<HTMLDivElement>(null);
  const list=useRef<HTMLDivElement>(null);
  const serial=useRef(0);
  const read=useCallback(async()=>{
    const req=++serial.current;
    setError("");setBusy(true);
    try {
      const next=await api.batches<Catalog>();
      if(req===serial.current)setData(next);
    } catch(e){if(req===serial.current)setError(errorMessage(e));}
    finally {if(req===serial.current)setBusy(false);}
  },[]);
  useEffect(()=>{void read();return()=>{serial.current++;};},[tid,read]);
  function reset() {setSearch("");setGrouping("");setStatus("");setOwner("");setPage(1);setChosen("");}
  const items=data?.items||[];
  const rows=items.filter(x=>x.step===step).sort((a,b)=>Number(a.automatic)-Number(b.automatic));
  const targeted=rows.find(x=>x.id===id);
  useEffect(()=>{
    reset();
    setArchive(targeted?.inactive?"archived":"active");
    if(targeted){
      setChosen(targeted.id);
      const visible=rows.filter(x=>x.inactive===targeted.inactive);
      setPage(Math.floor(visible.findIndex(x=>x.id===targeted.id)/10)+1);
    }
  },[step,id,targeted?.id,targeted?.inactive]);
  const scoped=rows.filter(x=>archive==="all"||x.inactive===(archive==="archived"));
  const filtered=scoped.filter(x=>(!status||x.status===status)&&(!owner||x.owner===owner)
    &&(!grouping||x.automatic===(grouping==="auto"))
    &&[x.name,x.id,x.label,x.owner,x.note,x.version,x.cohortName,...x.sources].join(" ").toLowerCase().includes(search.trim().toLowerCase()));
  const pages=Math.max(1,Math.ceil(filtered.length/10));
  const current=Math.min(page,pages);
  const visible=filtered.slice((current-1)*10,current*10);
  const selected=visible.find(x=>x.id===chosen)||visible[0];
  const compact=()=>window.matchMedia("(max-width: 1090px)").matches;
  function view(row:Batch){
    setChosen(row.id);
    if(compact()) requestAnimationFrame(()=>detail.current?.scrollIntoView({block:"start"}));
  }
  function open(next:BatchFormSpec){setFormError("");setForm(next);}
  async function save(op:string,body:object){
    if(busy) return;
    setBusy(true);setFormError("");
    try {
      const item=await api.batches<Picked>(op,body);
      setForm(undefined);
      notify(op==="create"?"已创建"+steps[item.step]:"已保存管理记录","success");
      if(item.step==="dataset") await reload();
      await read();
      navigate(catalogLink(tid,item.step,item.id));
      setChosen(item.id);
      if(compact()) requestAnimationFrame(()=>detail.current?.scrollIntoView({block:"start"}));
    } catch(e) {
      if(form)setFormError(errorMessage(e));else setError(errorMessage(e));
    } finally {setBusy(false);}
  }
  const owners=Array.from(new Set(scoped.map(x=>x.owner).filter(Boolean)));
  return <div className="batch-home">
    <header className="page-header">
      <div><h1 className="page-title">批次管理</h1><p className="page-desc">{subtitle[step]}</p></div>
      <div className="page-actions">
        <button className="btn" disabled={busy} onClick={()=>void read()}>{busy?"处理中…":"刷新列表"}</button>
        {canEdit && (step==="ingest"?<Link className="btn btn-primary" to={"/ingestion?tenantId="+encodeURIComponent(tid)}>
          {study?"接入与质控":"接入新数据"}</Link>:
          <button className="btn btn-primary" disabled={busy||!data} onClick={()=>open({action:step})}>新建{steps[step]}</button>)}
      </div>
    </header>
    <nav className="batch-steps" aria-label="批次分类">{allSteps.map(k=>
      <Link key={k} aria-current={step===k?"page":undefined} to={catalogLink(tid,k)}>
        {steps[k]}<b>{count(items.filter(i=>i.step===k&&!i.inactive).length)}</b></Link>)}</nav>
    {error&&<p className="research-error" role="alert">{error}</p>}
    {data&&id&&!targeted&&<p className="batch-warning">未找到指定项目，请核对当前科研库和批次编号。</p>}
    <div className="batch-layout">
      <section className="panel batch-list" ref={list} aria-label={steps[step]+"列表"}>
        <div className="batch-filter" data-step={step}>
          <input type="search" aria-label="检索名称或编号" value={search} placeholder="搜索名称、编号或备注"
            onChange={e=>{setSearch(e.target.value);setPage(1);}}/>
          <select aria-label="归档范围" value={archive} onChange={e=>{setArchive(e.target.value);setStatus("");setOwner("");setPage(1);}}>
            <option value="active">活动中 ({rows.filter(x=>!x.inactive).length})</option>
            <option value="archived">归档与暂停 ({rows.filter(x=>x.inactive).length})</option>
            <option value="all">全部记录</option>
          </select>
          {step==="govern"&&<select aria-label="筛选分组方式" value={grouping}
            onChange={e=>{setGrouping(e.target.value);setPage(1);}}>
            <option value="">全部分组</option><option value="custom">手动建批</option><option value="auto">按来源分组</option>
          </select>}
          <select aria-label="筛选状态" value={status} onChange={e=>{setStatus(e.target.value);setPage(1);}}>
            <option value="">全部状态</option>{Array.from(new Set(scoped.map(x=>x.status))).map(k=>
              <option key={k} value={k}>{stateNames[k]}</option>)}</select>
          <select aria-label="筛选负责人" value={owner} onChange={e=>{setOwner(e.target.value);setPage(1);}}>
            <option value="">全部负责人</option>{owners.map(k=><option key={k}>{k}</option>)}</select>
          <button className="btn-link" onClick={()=>{reset();setArchive("active");}}>重置</button>
        </div>
        <div className="batch-columns batch-head">
          <span>{steps[step]} · {filtered.length}</span><span>范围与进度</span><span>状态</span><span>负责人</span>
        </div>
        {visible.map(row=><button key={row.id} type="button" className="batch-columns batch-row"
          aria-pressed={selected?.id===row.id} onClick={()=>view(row)}>
          <span><strong>{row.name}</strong>
            <small>{row.version?row.version+" · ":""}{row.automatic?"按来源 · ":""}{row.id.slice(-8)} · {row.created.slice(0,10)}</small>
          </span>
          <span>{amount(row,study)}
            {step==="govern"&&<small>{count(row.counts.blocked)} 阻断 · {count(row.counts.orphans)} 待融合</small>}
          </span>
          <span><em data-state={row.status}>{stateNames[row.status]}</em></span>
          <span>{row.owner||"未分派"}</span>
        </button>)}
        {!visible.length&&<div className="empty-state">{busy?"正在读取批次…":rows.length?"没有匹配项，请调整筛选条件。":"暂无"+steps[step]+"。"}</div>}
        <div className="work-pager"><span>共 {count(filtered.length)} 项</span>
          <button className="btn btn-sm" disabled={current<=1} onClick={()=>setPage(current-1)}>上一页</button>
          {current} / {pages}
          <button className="btn btn-sm" disabled={current>=pages} onClick={()=>setPage(current+1)}>下一页</button>
        </div>
      </section>
      <div ref={detail} className="batch-inspector">
        {selected&&data?<BatchDetail key={selected.id} catalog={data} row={selected} open={open} save={save}
          busy={busy} back={()=>list.current?.scrollIntoView({block:"start"})}/>:
          <div className="panel empty-state">选择一项查看来源、成员与流转记录</div>}
      </div>
    </div>
    {form&&data&&<BatchForm {...form} catalog={data} busy={busy} close={()=>setForm(undefined)} save={save} error={formError}/>}
  </div>;
}
