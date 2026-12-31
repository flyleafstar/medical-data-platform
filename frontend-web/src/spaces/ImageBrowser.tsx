import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { useStage } from "./StageScope";
import { ImageReport, LinkedReport, type Reading, type ReportScope } from "./ImageReport";
import { Pager } from "../projects/shared";
import { IconImages } from "../components/Icons";
import { SeriesSwitch } from "../components/source/SeriesSwitch";
import { phaseName } from "../components/oncology/ClinicalEvents";
import { Slice, StageEvidence, type Stage } from "../components/oncology/Imaging";
import type { SourceImage } from "../types/cdm";
import type { ImagingSeries } from "../types/oncology";
import { count } from "../types/batches";
import "../styles/oncology.css";
import "../components/source/source.css";
import "../styles/images.css";
import "../styles/evidence.css";

const DicomReader=lazy(()=>import("../components/source/DicomReader"));
const SlideReader=lazy(()=>import("../components/source/SourceViewer").then(m=>({default:m.SlideReader})));
type Scan=(ImagingSeries | {seriesKey:string;modality:string;sequence:string;frames:number;available:boolean;copy:boolean}) & {modalityLabel?:string};
export type Exam={stage?:Stage;slideBatch?:string;split?:string;id:string;person:string;date:string;episode?:string;journey?:boolean;series:Scan[];image?:SourceImage};
export type Gallery={counts:Record<string,number>;modalities:Record<string,number>;
  table:{rows:Exam[];page:number;size:number;total:number}};
const title=(e:Exam)=>e.image?(e.image.tiled?"分层切片":"图像页"):Array.from(new Set(e.series.map(s=>s.modalityLabel||s.modality))).join(" / ");
const when=(e:Exam)=>phaseName[e.date]?e.date+" · "+phaseName[e.date]:e.date||"日期未提供";

type Action=(exam:Exam,series?:string)=>ReactNode;
const groups:Record<string,string>={TRAIN:"训练集",VAL:"验证集",TEST:"测试集"};

type Preview={exam:Exam;kind?:string;initial?:string;action?:Action;compact?:boolean;report?:Reading|ReportScope;onSeries?:(id:string)=>void};
export function ImagePreview({exam:e,kind="",initial,action,compact=false,report,onSeries}:Preview){
  const snapshot=!!useStage()?.stageVersion;
  const all=e.series;
  const [key,pick]=useState(initial||"");
  const s=all.find(x=>x.seriesKey===key)??all.find(x=>x.modality===kind&&x.available)??all.find(x=>x.modality===kind)
    ??all.find(x=>x.available)??all[0];
  const i=all.indexOf(s);
  const seg=all.filter(v=>v.modality==="SEG").length;
  const viewer=<Suspense fallback={<p role="status">正在加载阅片组件…</p>}>
    {snapshot?<p className="film-index">阶段快照保留检查信息，不包含原片。请切换到当前数据核对图像。</p>:e.image?<SlideReader image={e.image} key={e.id}/>:!s.available?
      <p className="film-index">当前仅有序列信息，没有可核对的原片。</p>:
      "exam" in s?<div className="onc-solo"><Slice series={s} pane="当前序列"/></div>:
      <DicomReader series={s.seriesKey} key={s.seriesKey}/>}
  </Suspense>;
  return <section className="film-view src-preview">
    {!compact&&<div className="sp-between"><div><h2>{title(e)}　{when(e)}</h2><small>{e.person}{e.split&&" · "+groups[e.split]}</small></div>
      {action?.(e,s?.seriesKey)}
    </div>}
    {s&&<>
      {!compact&&<div className="film-caption"><strong>本次检查共 {all.length} 个序列</strong>
        {!!seg&&<span>{all.length-seg} 个影像 · {seg} 个分割</span>}
        {all.every(v=>v.frames!=null)&&<span>{count(all.reduce((n,v)=>n+v.frames,0))} 帧合计</span>}
        <span>{!s.available?"仅有索引":s.modality==="SEG"?"研究分割掩膜":"copy" in s&&s.copy?"已登记原片 · 脱敏副本已核准":"已登记原片"}</span>
      </div>}
      {all.length===1?(!compact&&<p className="film-single">{s.modalityLabel||s.modality} · {s.sequence}</p>):<SeriesSwitch index={i} pick={j=>{pick(all[j].seriesKey);onSeries?.(all[j].seriesKey);}}
        labels={all.map(v=>[v.modalityLabel||v.modality,v.sequence!==v.modality&&v.sequence!==v.modalityLabel?v.sequence:"",v.frames!=null&&count(v.frames)+" 帧",v.available?"":"仅索引"].filter(Boolean).join(" · "))}/>}
    </>}
    {s&&"exam" in s?<div className="film-pair">
      <div>{viewer}</div><StageEvidence series={s} reading={e.stage}/>
    </div>:e.image?<div className="film-pair">
      <div>{viewer}</div>
      <aside className="ev-stage" aria-label="图像来源依据">
        <b>{e.image.tiled?"分层切片":"图像页"} · 第 {e.image.pageNumber} / {e.image.pageCount} 页</b>
        <strong>{e.image.widthPx} × {e.image.heightPx} 像素</strong>
        <span>图像编号 {e.image.slideId}</span>
        {e.episode&&<span>事件编号 {e.episode}</span>}
        {e.slideBatch&&<span>接入批次 {e.slideBatch}</span>}
        <span>当前没有可核实配对的病理报告。图像页与同日文书分开保留。</span>
      </aside>
    </div>:s&&report?<div className="film-pair">
      <div>{viewer}</div>
      {"kind" in report?<ImageReport key={s.seriesKey} data={report} sequence={i+1}/>:
        <LinkedReport key={[report.tenantId,report.version,report.batchId,s.seriesKey].join("/")} scope={report} series={s.seriesKey}/>}
    </div>:viewer}
    {!compact&&<p>{s?.modality==="SEG"?"当前显示研究分割掩膜，可切换到 MR 序列对照。":"原件仅供授权核对，像素可能含文字。"}{e.episode?" 日期已平移。":""}</p>}
  </section>;
}

export function ImageMode({preview,change,slides=false}:{preview:boolean;change:(preview:boolean)=>void;slides?:boolean}){
  return <div className="film-mode" role="group" aria-label="展示方式">
    <button type="button" aria-pressed={preview} onClick={()=>change(true)}><IconImages/>{slides?"图像预览":"检查阅片"}</button>
    <button type="button" aria-pressed={!preview} onClick={()=>change(false)}>{slides?"图像明细":"序列明细"}</button>
  </div>;
}

export function ImagePanel({data,kind,change,action,initial,report}:{data:Gallery;report?:ReportScope;initial?:string;kind:string;change:(kind:string,page:number)=>void;action?:Action}){
  const [selected,choose]=useState("");
  const grid=useRef<HTMLDivElement>(null);
  const list=useRef<HTMLElement>(null);
  useEffect(()=>{
    if(matchMedia("(max-width:970px), (max-height:800px)").matches)
      grid.current?.parentElement?.scrollIntoView({block:"start"});
  },[]);
  const {counts:c,table:t,modalities}=data;
  const start=initial&&t.rows.find(r=>r.image?.slideId===initial||r.series.some(v=>v.seriesKey===initial));
  const exam=t.rows.find(r=>r.id===selected)||start||t.rows[0];
  const slides=kind==="slides";
  const name=slides?"图像页":"检查";
  function open(id:string){
    choose(id);
    if(window.matchMedia("(max-width:970px)").matches)grid.current?.scrollIntoView({block:"start"});
  }
  function go(k:string,n=1){
    choose("");change(k,n);
  }
  return <div className="film-panel">
    <div className="film-bar">
      {!slides&&<div className="film-caption">
        <strong>{kind&&"已筛出 "+count(t.total)+" / "}{count(c.exams)} 次检查</strong>
        {!!c.multi&&<button className="btn-link" aria-pressed={kind==="multi"} onClick={()=>go(kind==="multi"?"":"multi")}>多序列检查 {count(c.multi)} 次</button>}
        {!!c.exams&&!c.multi&&<span>每次检查均为单序列</span>}
        <span>{kind&&"当前范围共 "}{count(c.series)} 个序列</span>
        {!!modalities.SEG&&<span>{count(modalities.MR||0)} 个 MR · {count(modalities.SEG)} 个 SEG 分割</span>}
        {!!(c.series-c.stored)&&<span>{count(c.series-c.stored)} 个仅索引</span>}
      </div>}
      {!slides&&<select aria-label="筛选检查类型" value={kind} onChange={ev=>go(ev.target.value)}>
        <option value="">全部检查</option>
        {(!!c.multi||kind==="multi")&&<option value="multi">多序列检查</option>}
        {Object.keys(modalities).map(m=><option key={m} value={m}>含 {m} 的检查</option>)}
        {kind&&kind!=="multi"&&!modalities[kind]&&<option value={kind}>含 {kind} 的检查</option>}
      </select>}
      {exam&&<button className="btn-link film-jump" onClick={()=>list.current?.scrollIntoView({block:"start"})}>选择{name} ↓</button>}
    </div>
    {!exam?<div className="empty-state">当前范围内没有匹配的{name}。{!slides&&kind&&<button className="btn-link" onClick={()=>go("")}>清除类型筛选</button>}</div>:
    <div ref={grid} className="film-grid">
      <section ref={list} className="film-list">
        <h2>{name}列表 · {count(t.total)}</h2>
        <div className="film-results">{t.rows.map(row=><button type="button" key={row.id} aria-pressed={row===exam} onClick={()=>open(row.id)}>
          <b>{title(row)}</b><span>{when(row)}</span>
          <small>{row.person}{row.split&&" · "+groups[row.split]}</small><span>{row.image?row.image.pageNumber+" / "+row.image.pageCount+" 页":row.series.length+" 个序列"}</span>
        </button>)}</div>
        <Pager page={t.page} size={t.size} total={t.total} onPage={n=>go(kind,n)}/>
      </section>
      <ImagePreview key={exam.id+":"+kind} exam={exam} kind={kind} initial={initial} action={action} report={report}/>
    </div>}
  </div>;
}
