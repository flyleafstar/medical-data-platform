import { ImagePreview, type Exam } from "./ImageBrowser";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import { NoteCheck, checkNames } from "./NoteCheck";
import "../styles/journey.css";

type Visit={
  episodeId:string; anchorEventDate:string; patientGender:string; patientAgeBand:string; primaryIcd10Name:string;
  primaryIcd10Code:string; primaryProcName:string; deptName:string; crossModalQcStatus:string;
  exam?:string; labs:number; notes:number; images:number; slides:number;
};
type Trend={id:string;code:string;name:string;unit:string;specimen:string;method:string;loinc:string;count:number};
type Point=[string,number,string,string];
type Course={
  person:string; trend:string; timeline:Visit[]; choices:Trend[]; points:Point[];
  details:{
    exams?:Exam[];
    labs:{id:string;name:string;code:string;date:string;result:number|string|null;unit:string;flag:string}[];
    notes:{id:string;kind:string;text:string;status:string|null}[];
    images:{id:string;modality:string;site:string;date:string;frames:number;pixels:boolean}[];
    slides:{id:string;page:number;pages:number}[];
  };
};
export type Focus={tenantId:string;episode:string;doc?:string;patient?:boolean;measurement?:string;series?:string;trend?:string};

function TrendChart({data,current,choose,visit}:{data:Course;current?:string;choose:(id:string)=>void;visit:(id:string,index:number)=>void}){
  const {points,choices,trend}=data;
  const match=current?points.findIndex(p=>p[3]===current):-1;
  const [hover,at]=useState(match<0?points.length-1:match);
  const selected=choices.find(v=>v.id===trend)||choices[0];
  if(!selected)return <p className="journey-empty">当前没有同一项目、单位和检测条件下的重复定量结果。</p>;
  const values=points.map(p=>p[1]);
  const min=Math.min(...values), max=Math.max(...values);
  const path=points.map((p,i)=>[12+576*i/(points.length-1),max===min?65:115-100*(p[1]-min)/(max-min)]);
  const [date,value,episode]=points[hover];
  return <div className="jr-chart">
    <div className="sp-between"><h2>检验趋势</h2>
      <select value={selected.id} aria-label="选择趋势指标" onChange={e=>choose(e.target.value)}>
        {choices.map(g=><option key={g.id} value={g.id}>{[g.name,g.unit,g.code,g.specimen,g.method,g.loinc!=="LOINC-UNMAPPED"&&g.loinc].filter(Boolean).join(" · ")}（{count(g.count)} 次）</option>)}
      </select></div>
    {current&&match<0&&<small>所选检验没有可比的重复结果。下方展示另一个可比项目。</small>}
    <div className="sp-between"><span><b>{value}</b> {selected.unit}　{date}</span>
      <button className="btn-link" onClick={()=>visit(episode,hover)}>定位这次就诊 →</button></div>
    <div className="jr-plot">
      <div className="jr-axis"><span>{max}</span>{max!==min&&<span>{min}</span>}</div>
      <svg viewBox="0 0 600 130" preserveAspectRatio="none" aria-hidden="true">
        {[15,65,115].map(n=><path key={n} d={"M12 "+n+"H588"} stroke="#dfe7ef" strokeDasharray="4 4"/>)}
        <polyline points={path.map(pt=>pt.join(",")).join(" ")} fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round"/>
        {path.length<60&&path.map(([x,y],i)=><circle cx={x} cy={y} r="3" key={i} fill="white" stroke="currentColor" strokeWidth="2"/>)}
        <path d={"M"+path[hover][0]+" 0v130"} stroke="currentColor" strokeDasharray="4 4"/>
        <circle cx={path[hover][0]} cy={path[hover][1]} r="5" fill="currentColor" stroke="white" strokeWidth="2"/>
      </svg>
      <input type="range" min={0} max={path.length-1} value={hover} aria-label="逐次查看检验结果"
        aria-valuetext={date+" "+value+" "+selected.unit} onChange={e=>at(+e.target.value)}/>
    </div>
    <div className="sp-between"><small>{points[0][0]}</small><small>按测量次序 · 第 {hover+1} / {points.length} 次</small><small>{points[points.length-1][0]}</small></div>
  </div>;
}

export function Journey({focus,version,back}:{focus:Focus;version:number;back:()=>void}){
  const {tenantId,doc,patient,measurement,episode}=focus;
  const navigate=useNavigate();
  const {search}=useLocation();
  const timeline=useRef<HTMLDivElement>(null);
  const [trend,choose]=useState(focus.trend||"");
  const [located,point]=useState(measurement);
  const [scan,show]=useState(focus.series||"");
  const [note,check]=useState(doc);
  const [states,save]=useState<Record<string,string>>({});
  const [result,load]=useState<{id:string;course:Course}>();
  const id=JSON.stringify([episode,version,trend,located]);
  const data=result?.id===id?result.course:undefined;
  const [error,warn]=useState("");
  useEffect(()=>{
    let active=true;
    if(!patient)return;
    warn("");
    const request=new AbortController();
    api.data<Course>("records/journey",{episodeId:episode,trend,measurementId:located,version},request.signal)
      .then(course=>{if(active)load({id,course});})
      .catch(e=>{if(active){load(undefined);warn(errorMessage(e));}});
    return ()=>{active=false;request.abort();};
  },[episode,trend,version,patient,located,id]);
  useEffect(()=>{
    const box=timeline.current;
    const active=box?.querySelector<HTMLButtonElement>('[aria-pressed="true"]');
    if(box&&active)box.scrollTop=active.offsetTop-(box.clientHeight-active.offsetHeight)/2;
  },[data,episode]);
  function visit(id:string,index?:number){
    navigate({search},{replace:true,state:{tenantId,patient,episode:id,trend:data?.trend,
      measurement:index===undefined?undefined:data?.points[index][3]}});
  }
  function detail(tab:string,item?:string){
    const view=tab==="lis"?"labs":tab==="emr"?"notes":tab==="pacs"?"series":tab==="sources"?
      (data?.details.slides.some(s=>!item||s.id===item)?"slides":"series"):"events";
    return {to:"/search?"+new URLSearchParams({tenantId,view}),state:{tenantId,episode,tab,item}};
  }
  const e=data?.timeline.find(v=>v.episodeId===episode);
  const title=<div className="sp-between jr-title">
    <div><h2>{patient?"患者 360° · 全病程":"文书核验"}</h2>
      {data&&<p>{data.person}　{[e?.patientGender,e?.patientAgeBand].filter(v=>v&&v!=="未提供").join(" · ")}　当前库内共 {data.timeline.length} 次就诊 · 日期已平移</p>}</div>
    <button className="btn" onClick={back}>← 返回列表</button>
  </div>;
  if(!patient&&doc)return <>{title}<section className="sp-box"><NoteCheck docId={doc} episodeId={episode}/></section></>;
  if(!data||!e)return <>{title}{error?<div role="alert">{error}</div>:<p role="status">正在核对患者及历次资料…</p>}</>;
  const {notes,images,slides,labs,exams=[]}=data.details;
  const current=exams.find(v=>v.id===scan||v.image?.slideId===scan||v.series.some(s=>s.seriesKey===scan));
  const activeDoc=notes.find(n=>n.id===note);
  return <>{title}
    <div className="jr-grid">
      <section className="sp-box jr-visits"><h2>就诊时间轴</h2>
        <div ref={timeline}>{data.timeline.map(v=><button key={v.episodeId} aria-pressed={v===e} onClick={()=>visit(v.episodeId)}>
          <strong>{v.anchorEventDate}</strong>
          <span>{v.exam||v.primaryIcd10Name||v.deptName||"就诊记录"}</span>
          <small>{[v.labs&&"检验 "+v.labs,v.notes&&"文书 "+v.notes,v.images&&"影像 "+v.images,v.slides&&"图像 "+v.slides].filter(Boolean).join(" · ")||"就诊记录"}</small>
        </button>)}</div>
      </section>
      <div className="sp-stack">
        <section className="sp-box jr-event">
          <div className="sp-between"><h2>{e.anchorEventDate}　{e.deptName&&e.deptName!=="未提供"?e.deptName:e.exam||"就诊记录"}</h2>
            <Link {...detail("overview")}>本次就诊明细 →</Link></div>
          <p>{e.primaryIcd10Code} {e.primaryIcd10Name||"未提供诊断"}{e.primaryProcName?" · "+e.primaryProcName:""}</p>
          <div className="sp-row">
            <span className={e.crossModalQcStatus==="PASS"?"jr-ok":"sp-warn"}>{e.crossModalQcStatus==="PASS"?"质控通过":"质控阻断"}</span>
            {!!e.labs&&<Link {...detail("lis")}>检验 {count(e.labs)} 条 →</Link>}
            {!!e.notes&&<Link {...detail("emr")}>文书 {e.notes} 份 →</Link>}
            {!!e.images&&<span>影像 {e.images} 个序列</span>}
            {!!e.slides&&<span>图像 {e.slides} 页</span>}
          </div>
        </section>
        {(!!images.length||!!slides.length)&&<section className="sp-box jr-media"><h2>影像与图像</h2>
          {exams.length?<>{exams.map(v=><button className="jr-scan" key={v.id} aria-expanded={v===current}
            onClick={()=>show(v===current?"":v.id)}>
            <strong>{v.image?"图像 · 第 "+v.image.pageNumber+" / "+v.image.pageCount+" 页":
              Array.from(new Set(v.series.map(s=>s.modality))).join(" / ")+" · "+v.series.length+" 个序列"}</strong>
            <span>{v.date}</span><span>{v===current?"收起":v.image?"查看图像":v.series.some(s=>s.available)?"打开阅片":"查看索引"}</span>
          </button>)}
          {current&&<ImagePreview exam={current} key={current.id} initial={focus.series}/>}</>:<>
          {images.map(r=><Link key={r.id} {...detail(r.pixels?"sources":"pacs",r.id)}><strong>{r.modality} · {r.site}</strong>
            <span>{r.date}　{count(r.frames)} 帧</span><span>{r.pixels?"打开阅片":"查看索引"} →</span></Link>)}
          {slides.map(r=><Link key={r.id} {...detail("sources",r.id)}>第 {r.page} / {r.pages} 页　查看图像 →</Link>)}</>}
        </section>}
        {!!notes.length&&<section className="sp-box jr-notes">
          <h2>文书与原文证据</h2>
          {notes.map(n=><div key={n.id} className="jr-note">
            <div className="sp-between"><Link {...detail("emr",n.id)}>{"EMR_NOTE"===n.kind?"临床文书":n.kind} · 查看全文 →</Link>
              {n.status&&<button className="btn btn-sm" aria-pressed={activeDoc===n} onClick={()=>check(activeDoc===n?undefined:n.id)}>
                {activeDoc===n?"收起核验":"证据核验 · "+checkNames[states[n.id]||n.status]}</button>}</div>
            {activeDoc===n&&n.status?<NoteCheck key={n.id} episodeId={episode} docId={n.id}
              onSave={s=>save(old=>({...old,[n.id]:s}))}/>:<p>{n.text}</p>}
          </div>)}
        </section>}
        {data.timeline.some(t=>t.labs>0)&&<section className="sp-box">
          <TrendChart key={data.trend} data={data} current={located} choose={id=>{point(undefined);choose(id);}} visit={visit}/>
          {!!labs.length&&<div className="jr-labs">
            <div className="sp-between"><h2>本次就诊检验</h2><Link {...detail("lis")}>全部 {count(e.labs)} 条 →</Link></div>
            {labs.map(r=><Link key={r.id} className={r.id===located?"jr-selected":""} {...detail("lis",r.id)}>
              <span>{r.name} <small>{r.code}</small></span>
              <span>{r.date}</span>
              <b>{r.result??"—"} {r.unit}</b>
            </Link>)}
          </div>}
        </section>}
      </div>
    </div>
  </>;
}
