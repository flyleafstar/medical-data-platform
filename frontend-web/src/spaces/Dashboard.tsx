import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { display, phaseName } from "../components/oncology/ClinicalEvents";
import { Pager } from "../components/RecordBrowser";
import { ApiError, errorMessage } from "../pilot/api";
import { link } from "../projects/model";
import { releaseNames } from "../projects/model";
import { count } from "../types/batches";
import { Contents } from "./DataTable";
import { QualityEffects } from "./QualityEffects";
import { duties, overview, path, population, stages, type Entry, type Version, type Menu, type Step } from "./model";
import { ImageMode, ImagePanel, type Gallery } from "./ImageBrowser";
import { Journey, type Focus } from "./Journey";
import { Steps } from "./Steps";
import "../styles/dashboard.css";

type DataRow={cells:(string|number|null)[];episode?:string;item?:string;tab?:string;person?:string;ref?:string;series?:string;cohort?:string;journey?:boolean;check?:boolean};
type Report={
  assist?:boolean;latest?:{batchId:string;name:string};workflow?:Partial<Entry>;revision:string;version:number;status:string;limited:boolean;versions:Version[];view:string;
  counts:Record<string,number>;sourceRows:number;sourceOnly:number;groups:{id:string;label:string;count:number}[];
  cohort?:string;cohorts?:Record<string,string>;population?:Record<string,number>;study?:string;
  table:{gallery?:Gallery;columns:string[];rows:DataRow[];total:number;page:number;size:number};
};
type Options={activeItem?:string;layout?:string;modality?:string;query?:string;view?:string;cohort?:string;batchId?:string;page?:number;size:number};
const labels:Record<string,string>={
  visits1:"就诊 1 次",visits2:"就诊 2 次",visits3:"就诊 3 次",visits4:"就诊 4 次",visits5:"就诊至少 5 次",
  repeat:"多次就诊患者",combined:"多类资料就诊",pending:"文书待核验",verified:"文书已处理",patients:"患者人数",visits:"就诊次数",events:"全部事件",assets:"独立资料",labs:"关联检验",tested:"含检验的事件",
  series:"影像序列",notes:"脱敏文书",slides:"切片与图像页",pass:"质控通过",blocked:"质控阻断",held:"待复核记录",
  excluded:"已排除留档",orphans:"待关联资料",mapped:"编码格式通过",unmapped:"编码待完善",changed:"已应用映射",
  before:"来源编码格式通过",sources:"原表接入记录",copies:"已核准脱敏副本",course:"病程事件",diagnosis:"有诊断",
  assessed:"有评估",drug:"有用药",surgery:"有手术或取样",radiation:"有放疗",path:"诊断、用药及评估",
  strict:"单癌种且多次评估",phases:"四期原片齐全",measured:"四期长径与结局",matched:"原片、长径及结局齐全",
  mr:"MR 序列",seg:"SEG 序列",
};
const pct=(n:number,d:number)=>d?((n||0)*100/d).toFixed(1)+"%":"—";
function Ring({to,n,total}:{to:string;n:number;total:number}){
  return <Link to={to} className="dash-ring">
    <svg aria-hidden="true" viewBox="0 0 100 100" fill="none" strokeWidth={9}>
      <circle cx={50} cy={50} r={45} stroke="#e8eef5"/>
      <circle cx={50} cy={50} r={45} stroke="#138d83" transform="rotate(-90 50 50)"
        pathLength={100} strokeDasharray={100*(n||0)/total+" 100"}/>
    </svg>
    <strong>{pct(n,total)}</strong>
  </Link>;
}

const label=(d:Report,k:string)=>labels[k]||d.groups?.find(g=>g.id===k)?.label||"明细";
const url=(tid:string,view:string,cohort="",batchId="")=>overview(tid,"browse")+"&"+new URLSearchParams({view,
  ...(cohort?{cohort}:{}),...(batchId?{batchId}:{})});
const search=(tid:string,d:Report)=>d.study?"/oncology?tenantId="+tid+(d.cohort==="ALL"?"":"&cohort="+d.cohort):
  "/search?tenantId="+tid+"&view="+(["series","copies"].includes(d.view)?"series":d.table.rows[0]?.tab==="lis"?"labs":
    ["notes","slides"].includes(d.view)?d.view:"events");

export function useData<T extends {revision:string}=Report>(tid:string,options:Options){
  const scope=JSON.stringify([tid,options.cohort,options.batchId]);
  const [loaded,set]=useState<{scope:string;key:string;value:T}>();
  const [error,warn]=useState("");
  const [time,stamp]=useState("");
  const [retry,update]=useState(0);
  const key=JSON.stringify(options);
  useLayoutEffect(()=>{
    let active=true,busy=false,since="";
    const request=new AbortController();
    warn("");
    async function refresh(){
      if(!active||busy||document.hidden)return;
      busy=true;
      try {
        if(api.getTenantId()!==tid)throw new Error("数据范围已变更，请刷新页面后重新选择。");
        const result=await api.data<T|{unchanged:true}>("dashboard",{...JSON.parse(key),since},request.signal);
        if(!active)return;
        warn("");
        if(!("unchanged" in result)){since=result.revision;set({scope,key,value:result});}
        stamp(new Date().toLocaleTimeString("zh-CN",{hour12:false}));
      }catch(e){
        if(!active)return;
        since="";set(undefined);
        active=e instanceof ApiError&&(e.status===0||e.status>=500);
        warn(active?"连接暂时中断，正在自动重试。":errorMessage(e));
      }finally{busy=false;}
    }
    void refresh();
    const timer=window.setInterval(refresh,5000);
    window.addEventListener("focus",refresh);
    document.addEventListener("visibilitychange",refresh);
    return ()=>{
      active=false;request.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange",refresh);
      window.removeEventListener("focus",refresh);
    };
  },[tid,key,scope,retry]);
  const refresh=()=>update(n=>n+1);
  const pending=error?<div role="alert">{error} <button type="button" className="btn btn-sm" onClick={refresh}>重试</button></div>:
    <p role="status">正在核对数据范围和记录…</p>;
  const previous=loaded?.scope===scope?loaded:undefined;
  return {data:previous?.key===key?previous.value:undefined,previous:previous?.value,time,pending,refresh};
}

function Rows({d,tid,batchId="",inline=true}:{d:Report;tid:string;batchId?:string;inline?:boolean}){
  const preview=(id:string)=><Link to={url(tid,d.view,d.cohort,batchId)} state={{tenantId:tid,scan:id}}>查看图像 →</Link>;
  const navigate=useNavigate();
  const {search:currentSearch}=useLocation();
  const current=new URLSearchParams(currentSearch).get("tab")==="browse";
  const open=(r:DataRow,doc?:string)=>navigate(current?{search:currentSearch}:overview(tid,"browse"),
    {state:{tenantId:tid,episode:r.episode,patient:r.journey,doc,measurement:r.tab==="lis"?r.item:undefined}});
  const {columns,rows}=d.table;
  if(!rows.length)return <p className="dash-blank">当前范围没有这类记录。</p>;
  const links=rows.some(r=>r.ref||r.episode||r.person);
  return <div className="dash-scroll"><table className="dash-table">
    <thead><tr>{columns.map(c=><th scope="col" key={c}>{c}</th>)}{links&&<th scope="col">操作</th>}</tr></thead>
    <tbody>{rows.map((r,i)=><tr key={i}>
      {r.cells.map((v,j)=><td key={j} data-label={columns[j]}>{v==null||v===""?"—":d.study?phaseName[String(v)]||display(v):v}</td>)}
      {links&&<td>{inline&&r.series?preview(r.series):r.ref?<Link to={"/oncology?"+new URLSearchParams({tenantId:tid,cohort:r.cohort||d.cohort!,ref:r.ref,...(r.series?{series:r.series}:r.item?{event:r.item}:{})})}>{r.series?"查看序列":"患者 360°"} →</Link>:
        <div className="dash-actions">
          {r.journey&&<button className="btn-link" onClick={()=>open(r)}>患者 360°</button>}
          {r.check&&<button className="btn-link" onClick={()=>open(r,r.item)}>核验证据</button>}
          {inline&&r.tab==="sources"&&r.item&&["series","slides"].includes(d.view)?preview(r.item):<Link to={search(tid,d)} state={{tenantId:tid,episode:r.person?undefined:r.episode,item:r.item,tab:r.tab,person:r.person}}>
          {r.person?"查看事件":r.tab==="pacs"?"查看索引":r.tab==="sources"?"查看图像":"查看明细"} →</Link>}</div>}</td>}
    </tr>)}</tbody>
  </table></div>;
}

export function BatchPreview({tid,batchId,name}:{tid:string;batchId:string;name:string}){
  const box=useRef<HTMLElement>(null);
  useEffect(()=>{box.current?.scrollIntoView({block:"nearest"});},[batchId]);
  const [view,select]=useState("");
  const {data:d,pending}=useData(tid,{batchId,view,size:5});
  const keys=d?.study?["patients","course","series"]:["visits","labs","notes","series","slides","assets","held","excluded","orphans","sources"];
  return <section className="dash-preview" ref={box} aria-label="批次数据预览">
    <div className="sp-between"><h2>批次预览 · {name}</h2><Link to={overview(tid)}>返回数据总览 →</Link></div>
    {!d?pending:<>
      <div className="dash-tabs">{keys.filter(k=>d.counts[k]).map(k=>
        <button type="button" aria-pressed={k===d.view} key={k} onClick={()=>select(k)}>{labels[k]} {count(d.counts[k])}</button>)}</div>
      {!!d.counts.held&&<p className="sp-warn">待复核记录独立保留，尚未计入关联数据。</p>}
      <Rows d={d} tid={tid} batchId={batchId}/>
      {!!d.table.total&&<Link to={url(tid,d.view,d.cohort,batchId)}>查看本批全部{label(d,d.view)} · {count(d.table.total)} →</Link>}
    </>}
  </section>;
}

function Versions({d,w}:{d:Report;w:Entry}){
  const tid=w.tenantId;
  return <section className="sp-box dash-versions">
    <div className="sp-between"><h2>科研数据集</h2><Link to={path(tid,"versions")}>全部版本 →</Link></div>
    {d.versions.slice(0,4).map(v=><Link key={v.datasetId} to={path(tid,"versions",{datasetId:v.datasetId})}>
      <span>{v.name} · {v.versionTag}<small>{population(v)}</small></span>
      <span>{releaseNames[v.status]||"已暂停"}</span><b>{count(v.records)} 行 →</b>
    </Link>)}
    {!d.versions.length&&<p>暂无可见版本。{["OWNER","RESEARCH"].includes(w.projectDuty)&&
      <Link to={path(tid,"extract")}>前往科研取数 →</Link>}</p>}
  </section>;
}

type Panel={d:Report;w:Entry;go:(key:string)=>string};
const symbols:Record<string,string>={
  patients:"M15 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM3 21v-2c0-6 16-6 16 0v2m0-16c3 1 3 5 0 6m2 4 1 2v3",
  labs:"M8 3h8m-6 0v6L4 19q-.6 2 2 2h12q2.6 0 2-2L14 9V3M8 13h8m-6 4h.1m3.9 1h.1",
  series:"M4 3h16q1 0 1 1v16q0 1-1 1H4q-1 0-1-1V4q0-1 1-1Zm-1 14 6-6 5 5 3-3 4 4M17 8a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z",
  visits:"M9 5H5v16h14V5h-4M9 3h6v4H9ZM8 14h2l2-4 2 7 1-3h2",
  course:"M3 6h18M3 12h18M3 18h18M8 3v6m8 0v6m-6 0v6",
  tested:"M3 12h4l3-7 4 14 3-7h4",
  repeat:"M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l4 2",
};
const mainViews=["patients","visits","labs","notes","series","slides","course","assets"];
const bands=["visits1","visits2","visits3","visits4","visits5"];
function Measures({d,w,go}:Panel){
  const [compare,open]=useState(false);
  const c=d.counts;
  const study=d.study==="msk",imaging=d.study==="ispy";
  const keys=study?["patients","course","strict","path"]:imaging?["patients","course","series","matched"]:
    ["patients","visits","labs","series","notes","slides","assets","tested","repeat","held","orphans","excluded"].filter(k=>c[k]).slice(0,4);
  const articles=study?["diagnosis","assessed","surgery","drug","radiation"]:imaging?["phases","measured","matched"]:
    ["visits","labs","series","notes","slides","assets","held","orphans","excluded"].filter(k=>c[k]);
  const bars=d.groups.length?d.groups:articles.map(id=>({id,label:labels[id],count:c[id]}));
  const scale=d.study?c.patients:Math.max(...bars.map(b=>b.count));
  const name=study?"病程资料覆盖":imaging?"影像与结局覆盖":c.labs?"高频检验项目":"资料构成";
  const canCompare=w.projectId&&["OWNER","GOVERN","REVIEW"].includes(w.projectDuty);
  const histogram=bands.map(id=>c[id]||0), eligible=histogram.reduce((a,b)=>a+b,0);
  const quality=["pending","held","orphans","blocked","unmapped","verified","changed","copies","pass","excluded","combined","tested"];
  const info:Record<string,string>={
    patients:d.study?"当前病种范围内去重":c.repeat?count(c.repeat)+" 人多次就诊":"按主索引去重",
    visits:"每人平均 "+(c.visits/c.patients).toFixed(2)+" 次",
    repeat:"占患者 "+pct(c.repeat,c.patients),course:"每人平均 "+(c.course/c.patients).toFixed(1)+" 条",
    labs:"覆盖 "+count(c.tested)+" 次事件",tested:"占全部事件 "+pct(c.tested,c.events),
    series:imaging?"含 MR 与 SEG 序列":"按影像序列计数", slides:"多页文件分开计数",
    notes:c.pending?count(c.pending)+" 份待核验":"按文书计数",assets:"未计入就诊",
  };
  return <>
    {compare&&<QualityEffects editor={w.projectDuty!=="REVIEW"} close={()=>open(false)}/>}
    <div className="dash-numbers">{keys.map(k=><Link key={k} to={go(k)}>
      <span>{labels[k]}<i aria-hidden="true">↗</i></span>
      <div><strong>{count(c[k])}</strong><svg viewBox="0 0 24 24" aria-hidden="true">
        <path d={symbols[k]||symbols[k==="slides"?"series":"visits"]}/></svg></div>
      <small>{info[k]||(d.study?("占患者 "+pct(c[k],c.patients)):"点击核对明细")}</small>
    </Link>)}</div>
    <div className={"dash-grid"+(eligible?" has-patients":"")}>
      {!!eligible&&<section className="sp-box dash-pop">
        <div className="sp-between"><h2>患者就诊分布</h2><Link to={go("patients")}>患者列表 →</Link></div>
        <div className="dash-hist">
          {bands.map((k,i)=><Link key={k} to={go(k)} aria-label={labels[k]+" "+histogram[i]+" 人"}>
            <b>{count(histogram[i])}</b><i style={{height:"calc(var(--hist-height,120px) * "+histogram[i]/Math.max(...histogram)+")"}}/>
            <span>{i===4?"≥5":i+1} 次</span>
          </Link>)}
        </div>
        <Link to={go("repeat")} className="dash-summary">多次就诊 <b>{count(c.repeat||0)} 人</b> · {pct(c.repeat,eligible)} →</Link>
        {eligible!==c.patients&&<small>仅统计主索引已明确的就诊</small>}
      </section>}
      <section className="sp-box">
        <div className="sp-between"><h2>{name}</h2><small>{d.study?"占当前患者比例":c.labs?"按关联条数排序":"各类分别计数"}</small></div>
        <div className="dash-bars">{bars.map(b=><Link key={b.id} to={go(b.id)} title={b.label}>
          <span>{b.label}</span><b>{count(b.count)}{d.study&&<small>{pct(b.count,c.patients)}</small>}</b>
          <i><span style={{width:pct(b.count,scale)}}/></i>
        </Link>)}</div>
        {!!d.sourceRows&&<Link className="dash-source" to={go("sources")}>MIMIC-IV 检验原表 {count(d.sourceRows)} 行
          {!!d.sourceOnly&&<> · {count(d.sourceOnly)} 行仅保留在原文件</>} · 核对接入记录 →</Link>}
      </section>
      <section className="sp-box">
        <div className="sp-between"><h2>{d.study?study?"全库病种分布":"影像构成":c.labs?("before" in c?"治理前后对比":"检验编码覆盖"):"治理进度"}</h2>
          {study&&<Link to={url(w.tenantId,"patients","ALL")}>去重 {count(d.population?.ALL)} 人 →</Link>}
          {canCompare&&!d.study&&<button className="btn-link" onClick={()=>open(true)}>治理效果 →</button>}</div>
        {!!c.labs&&<><div className="dash-compare">
          <Ring to={go("mapped")} n={c.mapped} total={c.labs}/>
          <div>
            <b>LOINC 编码格式通过</b>
            {"before" in c&&<Link to={go("before")}>治理前 · {pct(c.before,c.labs)}　{count(c.before)} 条</Link>}
            <Link to={go("mapped")}>当前 · {pct(c.mapped,c.labs)}　{count(c.mapped||0)} 条</Link>
          </div>
        </div><small>同一批关联检验对比，医学含义需另行核实。</small></>}
        {!d.study&&!c.labs&&!!c.events&&<div className="dash-compare">
          <Ring to={go("pass")} n={c.pass} total={c.events}/>
          <div><b>事件质控通过率</b>
            <Link to={go("pass")}>{count(c.pass||0)} / {count(c.events)} 次事件</Link>
            {c.notes?<Link to={go("notes")}>核对文书证据 →</Link>:<Link to={go("events")}>查看事件 →</Link>}
          </div>
        </div>}
        {!d.study&&<div className="dash-checks">
          {quality.filter(k=>c[k]&&!keys.includes(k)&&(c.labs||k!=="pass")).map(k=><Link key={k} to={go(k)}>
            <span>{labels[k]}</span><b className={quality.indexOf(k)<5?"attention":""}>{count(c[k])} →</b></Link>)}
        </div>}
        {study&&d.population&&<><div className="dash-cohorts">
          {Object.entries(d.population).filter(([id])=>id!=="ALL").sort((a,b)=>b[1]-a[1]).map(([id,n])=>
            <Link key={id} to={url(w.tenantId,"patients",id)}>{d.cohorts?.[id]}<b>{count(n)} 人 →</b></Link>)}
        </div><p>同一患者可有多个病种。全库人数按患者去重。</p></>}
        {imaging&&<><div className="dash-bars">{["mr","seg"].map(k=><Link key={k} to={go(k)}>
          <span>{labels[k]}</span><b>{count(c[k])}<small>{pct(c[k],c.series)}</small></b>
          <i><span style={{width:pct(c[k],c.series)}}/></i>
        </Link>)}</div><p>MR 为磁共振序列，SEG 为分割序列，按序列分别计数。</p></>}
        {!!c.assets&&<p>独立资料按资料事件计数，不计入就诊和患者人数。</p>}
      </section>
    </div>
  </>;
}

function menuLink(w:Entry,view:string,menu:Menu){
  const mapping=["unmapped","changed"].includes(view);
  const title=mapping?"标准映射":view==="blocked"?"质量检查":"异常复核";
  const routes=new Map(menu);
  const to=mapping?(w.projectId?link("governance",w.tenantId,w.projectId):routes.get(title)):routes.get(stages.govern);
  return to&&<Link to={to}>前往{title} →</Link>;
}

function BrowseTabs({d,go,view}:{d:Report;go:Panel["go"];view:string}){
  const navigate=useNavigate();
  const extra=Object.keys(labels).filter(k=>!mainViews.includes(k)&&(d.counts[k]||k===view));
  return <div className="dash-tabs">
        {mainViews.filter(k=>d.counts[k]||k===view).map(k=>
          <Link key={k} aria-current={view===k?"page":undefined} to={go(k)}>{labels[k]} {count(d.counts[k]||0)}</Link>)}
        {!!extra.length&&<select aria-label="更多数据范围" value={extra.includes(view)?view:""}
          onChange={e=>navigate(go(e.target.value))}>
          <option value="" disabled>更多数据范围</option>
          {extra.map(k=><option key={k} value={k}>{labels[k]} · {count(d.counts[k]||0)}</option>)}
        </select>}
      </div>;
}

function Records({d,w,go,browse,batchId,filter,query,menu,imaging,initial,remember,loading}:{loading?:string;initial?:string;remember:(id?:string)=>void;imaging:boolean;menu:Menu;browse:boolean;batchId:string;filter:(q:string)=>void;query:string}&Panel){
  const tid=w.tenantId;
  const [params,change]=useSearchParams();
  const {total,size,page,gallery}=d.table;
  const busy=loading!==undefined;
  const view=loading==="browse"&&d.counts.patients?"patients":loading||d.view;
  const slides=view==="slides";
  const kind=slides?"slides":params.get("kind")||"";
  function displayMode(preview:boolean,k=kind,n=1){
    if(preview)params.delete("mode");else params.set("mode","table");
    if(k&&!slides)params.set("kind",k);else params.delete("kind");
    if(n>1)params.set("page",String(n));else params.delete("page");
    change(params);
  }
  const title=label(d,view);
  return <section className="sp-box dash-records" aria-busy={busy}>
    <div className="sp-between"><h2>{browse?title:"数据预览 · "+title} {!busy&&<small>{count(total)} {[...bands,"patients","repeat","matched","phases","measured","path","strict","diagnosis","assessed","drug","surgery","radiation"].includes(d.view)?"人":"条"}</small>}</h2>
      {browse?<Link to={overview(tid)+(d.cohort?"&cohort="+d.cohort:"")}>返回总览 →</Link>:
        <Link to={go(d.view)}>查看全部明细 →</Link>}</div>
    {!browse&&<div className="dash-preview-switch">
      {mainViews.filter(k=>d.counts[k]).map(k=>
        <Link key={k} aria-current={d.view===k?"page":undefined} to={overview(tid)+"&view="+k+(d.cohort?"&cohort="+d.cohort:"")}>{labels[k]}</Link>)}
      {d.latest&&<Link className="dash-recent" to={url(tid,"","",d.latest.batchId)} title={d.latest.name}>最近接入 · {d.latest.name} →</Link>}
    </div>}
    {browse&&<>
      <BrowseTabs d={d} go={go} view={view}/>
      {view!=="course"&&<form className="sp-between dash-filter" key={view+query} onSubmit={e=>{
        e.preventDefault();filter(String(new FormData(e.currentTarget).get("q")||"").trim());
      }}>
        {imaging&&<ImageMode slides={slides} preview={params.get("mode")!=="table"} change={v=>displayMode(v)}/>}
        <input type="search" name="q" defaultValue={query} aria-label="筛选当前明细" maxLength={128}
          placeholder="输入患者代号或表格中的关键词"/>
        <button className="btn btn-sm" type="submit">筛选明细</button>
        {query&&<button type="button" className="btn btn-sm" onClick={()=>filter("")}>清除筛选</button>}
        {view==="patients"&&<small>点击「患者 360°」按时间查看{d.study?"病程事件":"就诊资料"}</small>}
      </form>}
      {batchId&&<p>仅查看所选接入批次。<Link to={overview(tid,"browse")}>清除批次筛选</Link></p>}
      {["held","excluded","blocked","unmapped","changed"].includes(view)&&menuLink(w,view,menu)}
      {view==="orphans"&&<Link to={w.projectId?path(tid,"fusion"):"/fusion?tenantId="+tid}>前往数据融合 →</Link>}
    </>}
    {busy?<div className="dash-loading" role="status">正在加载明细…</div>:gallery?<ImagePanel data={gallery} initial={initial} kind={kind} change={(k,n)=>displayMode(true,k,n)}
      action={batchId?undefined:(e,series)=>e.journey?<Link to={{search:params.toString()}} onClick={()=>remember(series||e.image?.slideId)} state={{tenantId:tid,episode:e.episode,patient:true,series:series||e.image?.slideId}}>患者 360° →</Link>:
        !e.episode&&series?<Link to={"/oncology?"+new URLSearchParams({tenantId:tid,cohort:d.cohort!,ref:e.person,series})}>患者 360° · 多期对照 →</Link>:null}/>:
      <Rows d={d} tid={tid} batchId={batchId} inline={imaging||(!browse&&!w.isSample)}/>}
    {browse&&!busy&&!gallery&&<Pager page={page} size={size} total={total} go={p=>{params.set("page",String(p));change(params);}}/>}
    {!d.study&&<small>日期已平移。当前只展示已授权的记录，独立资料按文件事件统计。</small>}
  </section>;
}

export function Dashboard({entry:w,browse,menu,next,staff}:{entry:Entry;staff:boolean;browse:boolean;menu:Menu;next:(w:Entry)=>[Step,string]}){
  const navigate=useNavigate();
  const loc=useLocation();
  const target=loc.state as (Focus & {scan?:string})|null;
  const [position,save]=useState<{key:string;id?:string}>();
  const [filter,setFilter]=useState({key:"",query:""});
  const [params,change]=useSearchParams();
  const tid=w.tenantId;
  const batchId=browse?params.get("batchId")||"":"";
  const cohort=params.get("cohort")||"";
  const view=params.get("view")||(browse&&!batchId?"browse":"");
  const filterKey=[batchId,cohort,view,browse].join("/");
  const query=filterKey===filter.key?filter.query:"";
  const page=browse?Number(params.get("page")||1):1;
  useLayoutEffect(()=>{api.reset(tid);return ()=>api.reset();},[tid]);
  const imaging=browse&&staff&&!w.isSample&&w.oncologyStudy!=="msk"&&["series","mr","seg","slides"].includes(view)&&
    (!w.projectId||["OWNER","GOVERN","REVIEW"].includes(w.projectDuty));
  const preview=imaging&&params.get("mode")!=="table";
  const activeItem=target?.tenantId===tid?target.scan:undefined;
  const {data,previous,pending,refresh,time}=useData(tid,{cohort,view,batchId,page,query,size:browse?20:5,
    ...(preview?{layout:"preview",activeItem,modality:view==="slides"?"slides":params.get("kind")||""}:{})});
  // Keep navigation in place between pages of the same scope. Rows always use the current request.
  const d=data??(browse&&!previous?.limited?previous:undefined);
  if(!d)return pending;
  const go=(key:string)=>url(tid,key,d.cohort,batchId);
  const ingest=w.projectId?path(tid,"intake"):"/ingestion?tenantId="+tid;
  const access=w.projectId?duties[w.projectDuty]:w.isSample?"示例库":"历史科研库";
  const raw=!d.limited;
  const latest=d.versions.find(v=>v.status==="PUBLISHED");
  const present=raw&&Object.values(d.counts).some(Boolean);
  const [step,hint]=next({...w,...d.workflow});
  const study=!browse&&(d.workflow?.stayScreen??w.stayScreen);
  if(raw&&target?.tenantId===tid&&target.episode&&browse&&!d.study)
    return data?<Journey key={loc.key} focus={target} version={d.version} back={()=>navigate(-1)}/>:pending;
  return <>
    <div className="sp-between dash-meta">
      <div><b>{access}</b>{!w.projectId&&<span>{releaseNames[d.status]||"待审核"}</span>}
        {d.cohorts&&<select aria-label="统计病种" value={d.cohort} onChange={e=>{
          params.set("tenantId",tid);params.set("cohort",e.target.value);params.delete("page");change(params);
        }}>{Object.entries(d.cohorts).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>}
        {w.projectId&&w.projectDuty!=="READ"&&<Link to={path(tid,"manage")}>项目范围 →</Link>}
        {study&&<Link className="dash-next" to={path(tid,"extract",{mode:"stay"})}>按住院筛选 →</Link>}
        {study&&<Link className="dash-next" to={path(tid,"extract",{mode:"variables"})}>科研变量表 →</Link>}
        {w.projectId&&raw&&!browse&&step!=="versions"&&(!study||step!=="extract")&&<Link className="dash-next" to={path(tid,step)}>{hint} →</Link>}
        {latest&&w.projectDuty!=="GOVERN"&&<Link to={path(tid,"versions",{datasetId:latest.datasetId})}>
          已发布 {latest.versionTag} · {count(latest.records)} 行 →</Link>}
      </div>
      <div><small title="前台每 5 秒检查一次数据变化">已核对 {time} · 自动更新</small>
        <button className="btn btn-sm" onClick={refresh}>刷新</button>
        {present&&!d.study&&!!d.counts.pending&&<Link className="btn btn-sm" to={go("pending")}>{d.assist?"AI 辅助核验":"核验文书"} · {count(d.counts.pending)} 份</Link>}
        {present&&<Link className="btn btn-primary" to={search(tid,d)}>{d.study?"全病程专题":"数据检索"} →</Link>}
      </div>
    </div>
    {d.study==="msk"&&<p className="film-hint">本库收录影像评估结果，未接入对应的 CT 或 MRI 原片。</p>}
    {!browse&&raw&&!d.study&&<Steps menu={menu} current={w.projectId?stages[step]:""}/>}
    {raw&&!present&&<section className="sp-box sp-stack"><h2>当前范围暂无数据</h2>
      <p>可以在上方切换项目或科研库。新接入的数据会在这里显示。</p>
      {(!w.projectId||["OWNER","GOVERN"].includes(w.projectDuty))&&<Link to={ingest}>前往数据接入 →</Link>}</section>}
    {present&&!browse&&<Measures d={d} w={w} go={go}/>}
    {present&&<Records d={d} loading={data?undefined:view} w={w} imaging={imaging} go={go} menu={menu} browse={browse} batchId={batchId} query={query}
      initial={position?.key===loc.key?position.id:activeItem} remember={id=>save({key:loc.key,id})}
      filter={value=>{setFilter({key:filterKey,query:value});params.delete("page");change(params,{replace:true});}}/>}
    {w.projectId&&w.projectDuty!=="GOVERN"&&(!browse||d.limited)&&<>
      {d.limited&&latest&&<section key={latest.datasetId} className="sp-box sp-stack">
        <div><h2>{latest.name} · {latest.versionTag}</h2><p>已发布 · {population(latest)} · 仅展示版本内选取的字段</p></div>
        <Contents id={latest.datasetId}/>
      </section>}
      <Versions d={d} w={w}/>
    </>}
  </>;
}
