import { useEffect, useState } from "react";
import { governanceClient as api, saveBlob } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { errorMessage } from "../pilot/api";
import { count, type Paged } from "../types/batches";
import { useFlow } from "./Flow";
import { IntakeFiles } from "./IntakeFiles";
import { toggle } from "./Scope";
import "../styles/collection.css";

const label:Record<string,string>={HIS:"就诊号",LIS:"检验来源记录号",PACS:"影像序列 UID",FILE:"原件 SHA-256",
  MIMIC_HIS:"MIMIC-IV 住院号",MIMIC_LIS:"MIMIC-IV 检验号"};
const status:Record<string,string>={MATCHED:"键已对齐",DIFFERENCES:"有差异",UNVERIFIED:"未核实"};
const states:Record<string,string>={issues:"全部差异",missing:"缺收",extra:"多收",unknown:"键待核",repeat:"重复",
  lost:"原件缺失",original:"仅留原件",held:"隔离留存",patient:"仅关联患者",excluded:"已排除",matched:"已登记",all:"全部记录"};
type Summary={restricted?:boolean;id:number;previous?:number;through:string;created:string;kind:string;status:string;
  counts:Record<string,number>;sources:string[];latest:boolean};
type Receipt=Summary&Paged<[string,number|null,number|null,number|null,string]>&{proof?:string};
type History=Paged<Summary>&{canEdit:boolean;canBackfill?:boolean;restricted?:boolean;kinds:string[]};

export function Collection(){
  const {board,tid,run}=useFlow();
  const batches=board.assets.filter(a=>a.step==="ingest"&&!a.inactive);
  const [history,list]=useState<History>(),[page,go]=useState(1),[version,set]=useState(0);
  const [error,warn]=useState(""),[prior,base]=useState<Summary>(),[saved,select]=useState<Summary>();
  const [kind,choose]=useState("LIS"),[through,date]=useState(""),[file,pick]=useState<File>();
  const [sources,check]=useState<string[]>([]),[data,show]=useState<Receipt>(),[filter,view]=useState("issues");
  const [backfill,fill]=useState(false);
  useEffect(()=>{
    const c=new AbortController();
    list(undefined);
    api.data<History>("intake/manifest",{action:"history",page,size:6},c.signal).then(h=>{
      if(!c.signal.aborted){list(h);warn("");choose(k=>h.kinds.includes(k)?k:h.kinds[0]);}
    }).catch(e=>{if(!c.signal.aborted)warn(errorMessage(e));});
    return ()=>c.abort();
  },[page,version,tid,board]);
  function open(h?:Summary){
    base(h);select(undefined);show(undefined);fill(false);view("issues");
    choose(h?.kind||(history?.kinds.includes("LIS")?"LIS":history?.kinds[0]||"FILE"));date(h?.through||"");pick(undefined);check(h?.sources||[]);
  }
  async function verify(action:"preview"|"detail"|"save",n=1,mode="issues",item=saved){
    await run(async()=>{
      if(action!=="detail"&&file&&file.size>16*1024*1024)throw Error("请选择 16 MiB 以内的清单");
      const body={action,kind,through,sources,page:n,filter:mode,size:10,id:action==="detail"?item?.id:prior?.id,
        manifest:action!=="detail"&&!prior&&file?new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer()):undefined};
      if(api.getTenantId()!==tid)throw Error("当前项目已变化，请重新核对");
      if(action==="save"){
        const r=await api.data<{id:number}>("intake/manifest",{...body,proof:data?.proof});
        go(1);set(v=>v+1);
        const d=await api.data<Receipt>("intake/manifest",{action:"detail",id:r.id});
        open();select(d);show(d);
      }else{
        const d=await api.data<Receipt>("intake/manifest",body);
        if(action==="detail"){open();select(d);}
        view(mode);show(d);
      }
    });
  }
  const canBackfill=history?.canEdit&&history.canBackfill!==false&&!history.restricted;
  const name=(id:string)=>board.assets.find(a=>a.id===id)?.name||id;
  const repeat=(n:number,mode=filter)=>verify(saved?"detail":"preview",n,mode);
  return <div className="sp-stack col-check">
    <div className="sp-between">
      <div><h2>来源完整性对账</h2><p>按独立应交清单核对指定批次。没有清单时完整性未核实。收齐记录仍需质控和归属复核。</p></div>
      {history?.canEdit&&(saved||prior)&&<button className="btn btn-sm" onClick={()=>open()}>新建对账</button>}
    </div>
    {error&&<div role="alert">{error}</div>}
    {history?.canEdit&&!saved&&<>
      <div className="sp-row">
        <label>对账依据<select value={kind} disabled={!!prior} onChange={e=>{choose(e.target.value);show(undefined);pick(undefined);}}>
          {Object.entries(label).filter(([k])=>history.kinds.includes(k)).map(([k,v])=><option key={k} value={k}>{v}</option>)}
        </select></label>
        <label>清单覆盖至<input type="date" value={through} disabled={!!prior}
          onChange={e=>{date(e.target.value);show(undefined);}}/></label>
        {!prior&&<><label className="col-file">应交清单 · CSV
          <input key={kind} type="file" accept=".csv" onChange={e=>{pick(e.target.files?.[0]);show(undefined);}}/></label>
          <button className="btn-link" onClick={()=>saveBlob(new Blob(["\uFEFFrecord_key\n"],{type:"text/csv;charset=utf-8"}),"来源应交清单.csv")}>下载模板</button></>}
      </div>
      {!prior?<small>每行一个{label[kind]}，保留前导零，不要上传姓名或结果。
        {kind==="LIS"&&"原表有来源系统列时，表头改为 source_system,record_key。"}
        {kind==="FILE"&&"按原始文件逐件计算，压缩包按解包后的文件计算，适用于影像、切片与文书。"}
        覆盖日期由来源提供，不按此日期裁剪批次。</small>:
        <div className="sp-strip">复核 #{prior.id} · 原清单和批次已锁定。勾选补采批次，重新核对差额。</div>}
      <div className="col-sources">
        {!batches.length&&<p>请先在文件接入中上传原表。</p>}
        {batches.map(b=><label className="sp-check" key={b.id}><input type="checkbox" checked={sources.includes(b.id)}
          disabled={prior?.sources.includes(b.id)} onChange={()=>{check(toggle(sources,b.id));show(undefined);}}/>
          {name(b.id)} · {b.id.slice(-6)}</label>)}
      </div>
      {prior&&canBackfill&&<><button className="btn-link" onClick={()=>fill(!backfill)}>{backfill?"收起补采入口":"补采缺失记录"}</button>
        {backfill&&<div className="sp-box sp-stack">
          <p>仅提交来源补发的数据。沿用原接入门槛、去重、隔离与更正流程，成功后自动勾选补采批次。</p>
          <IntakeFiles onImport={id=>{check(ids=>Array.from(new Set([...ids,id])));show(undefined);}}/>
        </div>}</>}
      <div className="sp-row">
        <button className="btn btn-primary" disabled={!through||(!file&&!prior)||!sources.length}
          onClick={()=>verify("preview")}>核对 {sources.length} 个批次</button>
        {data?.proof&&<button className="btn" onClick={()=>verify("save")}>保存本次对账</button>}
      </div>
    </>}
    {history&&data&&<div className="sp-stack sp-divider">
      <div className="sp-between"><h2>{saved?"已留存 #"+saved.id:"对账预览"} · {label[data.kind]} · {status[data.status]}</h2>
        {saved?.latest&&canBackfill&&!data.restricted&&<button className="btn btn-sm" onClick={()=>open(saved)}>补采与复核</button>}</div>
      <small>清单覆盖至 {data.through} · {data.sources.map(name).join(" / ")}</small>
      <div className="col-numbers">
        {Object.entries({expected:"应收",received:"实收",found:"清单内已收",missing:"缺收",extra:"多收",unknown:"键待核",repeat:"重复"}).map(([k,v])=>
          <div key={k}><span>{v}</span><b>{count(data.counts[k]||0)}</b></div>)}
      </div>
      {data.restricted&&<p>数量为整批统计。仅列出当前授权内可核实归属的明细，补采需完整范围授权。</p>}
      <div className="sp-row">{Object.entries(states).map(([k,v])=>
        (k==="issues"||k==="all"||!!data.counts[k])&&<button className={"btn btn-sm"+(filter===k?" btn-primary":"")} key={k}
          onClick={()=>repeat(1,k)}>{v} {data.counts[k]!=null?count(data.counts[k]):""}</button>)}</div>
      {data.total?<><div className="table-wrap"><table className="data-table"><thead><tr><th>核对结果</th><th>应交清单行</th>
        <th>接入批次</th><th>原表行或文件序号</th><th>项目内核对码</th></tr></thead><tbody>
        {data.rows.map(([state,line,batch,at,ref],i)=><tr key={i}><td>{states[state]}</td><td>{line??"—"}</td>
          <td>{batch==null?"—":name(data.sources[batch])}</td><td>{at??"—"}</td><td>{ref||"—"}</td></tr>)}
      </tbody></table></div><Pager {...data} go={n=>repeat(n)}/></>:<p>{data.restricted?"当前筛选下无可显示的明细。":"当前范围无差异。"}</p>}
      <small>缺收项按应交清单行号核实。仅收原件、隔离、排除及仅关联患者的记录均计入实收，不计入已关联就诊。</small>
    </div>}
    {history&&<div className="sp-stack sp-divider"><h2>对账历史 · {history.total}</h2>
      {!history.total&&<p>尚未留存对账，采集完整性未核实。</p>}
      {history.rows.map(r=><div className="sp-between" key={r.id}>
        <div><b>#{r.id} · {label[r.kind]} · {status[r.status]}</b>　{r.through}　命中清单 {count(r.counts.found)} / {count(r.counts.expected)}
          <p>{r.created}{r.previous?" · 复核 #"+r.previous:""} · 缺收 {count(r.counts.missing||0)} · 多收 {count(r.counts.extra||0)}</p></div>
        <div className="sp-row"><button className="btn-link" onClick={()=>verify("detail",1,"issues",r)}>查看对账</button>
          {canBackfill&&r.latest&&r.id!==saved?.id&&r.id!==prior?.id&&<button className="btn-link" onClick={()=>open(r)}>补采与复核</button>}</div>
      </div>)}
      <Pager {...history} go={go}/>
    </div>}
  </div>;
}
