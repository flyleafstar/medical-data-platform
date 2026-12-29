import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { governanceClient } from "../../api/governanceClient";
import { errorMessage } from "../../pilot/api";
import type { ImagingSeries, Patient } from "../../types/oncology";
import { display, termName, phaseName, type PatientProps } from "./ClinicalEvents";

const DicomReader = lazy(()=>import("../source/DicomReader"));
type SliceProps = {series:ImagingSeries;pane:string;busy?:boolean};

export function Slice(props:SliceProps) {
  const {series} = props;
  const [reader, setReader] = useState(false);
  const last = useRef({key:"", frame:1});
  const start = last.current.key === series.seriesKey ? last.current.frame : Math.floor(series.frames/2)+1;
  const remember = (frame:number) => {last.current = {key:series.seriesKey, frame};};
  return <>
    {series.available > 0 && <div className="src-mode">
      <span>{reader?"Cornerstone3D · 单帧衍生影像":"快速预览"}</span>
      <button type="button" className="btn btn-sm" disabled={props.busy} aria-pressed={reader}
        onClick={()=>setReader(!reader)}>{reader?"返回快速预览":"专业阅片"}</button>
    </div>}
    {reader && series.available > 0 ? <Suspense fallback={<p role="status">正在加载专业阅片组件…</p>}>
      <DicomReader study={series} key={series.seriesKey} start={start} onFrame={remember}/>
    </Suspense> : <Preview {...props} key={series.seriesKey} start={start} onFrame={remember}/>}
  </>;
}

function Preview({series,pane,busy,start,onFrame}:SliceProps & {start:number;onFrame:(n:number)=>void}) {
  const [frame, setFrame] = useState(start);
  const delay = useRef(0);
  const [image, setImage] = useState<{url: string; frame:number}>();
  const [error, setError] = useState("");
  const loaded = image?.frame === frame;
  const [height,width] = series.frameSizes?.[String(frame)] ?? [series.rows,series.cols];
  const rgb = series.rgbFrames?.includes(frame);
  useEffect(() => {
    const request = new AbortController();
    let url = "";
    setError("");
    setImage(undefined);
    if (!series.available) return;
    const timer = window.setTimeout(() => {
      void governanceClient.oncologyFrame(series.seriesKey, frame, request.signal).then(blob => {
        if (!request.signal.aborted) {
          url = URL.createObjectURL(blob);
          setImage({url, frame});
        }
      }).catch(e => { if (!request.signal.aborted) setError(errorMessage(e)); });
    }, delay.current);
    return () => { request.abort(); window.clearTimeout(timer); if (url) URL.revokeObjectURL(url); };
  }, [frame, series.available, series.seriesKey]);
  function change(value: number, wait = 0) {
    delay.current = wait;
    const next = Math.max(1, Math.min(value, series.frames));
    setFrame(next);
    onFrame(next);
  }
  return <>
    <div className="onc-viewport">
      {!series.available || error ? <span role="alert">{error || "该序列的原片未就绪"}</span>
        : !loaded ? <span role="status">读取第 {frame} 帧…</span>
        : <div className="onc-image" style={{aspectRatio:width+"/"+height, width:Math.min(100,100*width/height)+"%"}}>
          <img src={image.url} alt={pane + " " + series.phase + " " + series.sequence + " 第 " + frame + " 帧"} draggable={false}/>
        </div>}
    </div>
    {series.available > 0 && <div className="onc-range">
      <button type="button" className="btn btn-sm" disabled={frame===1 || busy} onClick={()=>change(frame-1)} aria-label={pane+"上一帧"}>‹</button>
      <input type="range" aria-label={pane+"帧号"} min={1} max={series.frames} value={frame} disabled={busy}
        onChange={e => change(Number(e.target.value), 55)}/>
      <span>{frame} / {series.frames}</span>
      <button type="button" className="btn btn-sm" disabled={frame===series.frames || busy} onClick={()=>change(frame+1)} aria-label={pane+"下一帧"}>›</button>
    </div>}
    <div className="onc-row onc-frame-details">
      <span>{width} × {height} px{rgb ? " · RGB" : ""}</span>
    </div>
    {rgb && <p className="onc-warning">彩色二次采集图，仅供本机复核。像素中可能包含文字。</p>}
  </>;
}

const measures:Record<string,string>={T1:"MRI LD Baseline",T2:"MRI LD 1-3dAC",T3:"MRI LD InterReg",T4:"MRI LD PreSurg"};
export type Stage={values:number[];exams:number};
const length=(v:Stage)=>v.values.length?v.values.join("、")+" mm":"无长径记录";
function stage(p:Patient,phase:string):Stage{
  return {exams:p.events.mr.filter(v=>v[0]===phase).length,
    values:p.events.diameter.filter(v=>v[0]===phase&&v[1]!=null).map(v=>Number(v[1]))};
}

export function StageEvidence({series:s,reading}:{series:ImagingSeries;reading?:Stage}){
  return <aside className="ev-stage" aria-label="影像与测量依据">
    <b>{s.phase} · {phaseName[s.phase]||"阶段待核"}</b>
    <strong>病灶长径　{reading?length(reading):"阶段未核实"}</strong>
    <span>{display(s.modality,"MODALITY")} · {display(s.sequence,"SEQUENCE")}</span>
    {reading&&reading.exams>1&&<span>本阶段有多次检查，不能将测量值指定到某次检查。</span>}
    <details className="ev-source">
      <summary>查看检查与测量依据</summary>
      <p>检查号 {s.exam}</p><p>序列号 {s.seriesKey} · {s.instances} 个实例</p>
      {reading&&<p>来源 I-SPY 1 临床研究表 · {measures[s.phase]}</p>}
      <p>长径按同一受试者、同一阶段对照，未提供放射科报告全文。</p>
    </details>
  </aside>;
}

function Viewport({pane,series:s,select,...props}:PatientProps & {pane:string;series:ImagingSeries;select:(v:string)=>void}){
  const all=props.patient.series;
  const same=all.filter(v=>v.phase===s.phase);
  return <div className="onc-comparison">
    <div className="onc-row">
      <select aria-label={pane+"检查阶段"} value={s.phase} disabled={props.busy} onChange={e=>{
        const matches=all.filter(i=>i.phase===e.target.value);
        const next=matches.find(i=>i.modality===s.modality&&i.sequence===s.sequence)||matches[0];
        if(next)select(next.seriesKey);
      }}>
        {[...new Set(all.map(v=>v.phase))].map(k=><option key={k} value={k}>{k} · {phaseName[k]}</option>)}
      </select>
      <select aria-label={pane+"影像序列"} value={s.seriesKey} disabled={props.busy} onChange={e=>select(e.target.value)}>
        {same.map((i,j)=><option key={i.seriesKey} value={i.seriesKey}>
          {j+1} · {i.modality} {termName(i.sequence,"SEQUENCE")} · {i.frames} 帧</option>)}
      </select>
    </div>
    <Slice busy={props.busy} series={s} pane={pane}/>
    <StageEvidence series={s} reading={measures[s.phase]?stage(props.patient,s.phase):undefined}/>
  </div>;
}

export function Imaging(props: PatientProps & {allowPixels: boolean; seriesKey?:string; focus?:string|null}) {
  const {patient:p,allowPixels,seriesKey,focus}=props;
  const [group,index]=focus?.split(".")||[];
  const event=p.events[group]?.[Number(index)];
  const scans=event?p.series.filter(i=>i.phase===event[0]&&
    (group==="mr"?i.exam===event[1]:group==="diameter")):p.series;
  const requested=seriesKey?scans.find(i=>i.seriesKey===seriesKey):scans.find(i=>i.modality==="MR"&&i.available)??scans[0];
  const [unmatched,hold]=useState(!requested&&!!(event||seriesKey));
  const first=requested??p.series.find(i=>i.modality==="MR"&&i.available)??p.series[0];
  const later = [...p.series].filter(i => i.phase!==first?.phase && i.modality==="MR" && i.available && i.phase!=="NA")
    .sort((a,b) => b.phase.localeCompare(a.phase) || b.frames-a.frames)[0];
  const [compare, setCompare] = useState(Boolean(later)&&!unmatched);
  const [selected,main]=useState(first);
  const [other,second]=useState(later);
  function choose(key:string,right=false){
    const next=p.series.find(s=>s.seriesKey===key);
    if(!next)return;
    hold(false);
    if(right){
      if(next.phase===selected.phase)main(other);
      second(next);
    }else{
      if(next.phase===other?.phase)second(selected);
      main(next);
    }
  }
  return <div className="onc-imaging">
    <div className="onc-row">
      <h3>多期 MRI <span>{p.series.length} 个序列</span></h3>
      {allowPixels && later && !unmatched && <button className="btn btn-sm" aria-pressed={compare} disabled={props.busy}
        onClick={()=>setCompare(!compare)}>{compare ? "单幅查看" : "两期对照"}</button>}
    </div>
    <div className="onc-phases">
      {Object.keys(measures).map(k=>{
        const data=stage(p,k);
        const scans=p.series.filter(s=>s.phase===k);
        const pick=scans.find(s=>s.modality==="MR"&&s.available)||scans[0];
        return <div key={k}><button type="button" disabled={!allowPixels||!pick||props.busy}
          aria-pressed={allowPixels&&!unmatched&&selected?.phase===k} onClick={()=>choose(pick.seriesKey)}>
          <span>{k} · {phaseName[k]}</span><strong>{length(data)}</strong>
          <small>{scans.length?data.exams+" 次检查 · "+scans.length+" 个序列":"无匹配原片"}</small>
        </button></div>;
      })}
    </div>
    {allowPixels&&unmatched?<p className="onc-warning" role="status">
      {event?String(event[0])+" · 所选记录没有可核对的关联原片。":"当前范围未找到所选序列。"}
      未自动切换到其他阶段。请从上方选择有原片的阶段。</p>:allowPixels && first ? <>
      <div className={compare && other ? "onc-pair" : "onc-solo"}>
        <Viewport {...props} series={selected} select={choose} pane="主图"/>
        {compare && other && <Viewport {...props} series={other} select={id=>choose(id,true)} pane="对照图"/>}
      </div>
      <p className="onc-caption">长径来自研究表。可独立翻帧。选中另一侧的阶段时左右互换，未做空间配准。SEG 为原研究分割掩膜。
        仅供本机研究预览。</p>
    </> : <p className="onc-caption">{allowPixels?"当前患者没有可用的影像序列。":"当前权限可查看阶段和测量结果，发布内容不含原片像素。"}</p>}
    <details className="ev-source ev-outcomes" open={unmatched||undefined}>
      <summary>各期长径、术后病理与随访依据</summary>
      <p>I-SPY 1 临床研究表 · 按受试者和试验阶段核对，术后及随访结局按患者单列。</p>
      <dl>{Object.entries(measures).map(([phase,field])=><div key={phase}>
        <dt>{phase} · {phaseName[phase]} <small>{field}</small></dt><dd>{length(stage(p,phase))}</dd></div>)}
        <div><dt>术后病理</dt><dd>病理完全缓解（PCR） {display(p.profile.pcr,"PCR")}　残余肿瘤负荷（RCBClass） {display(p.profile.rcb,"RCB_CLASS")}</dd></div>
        <div><dt>随访结局</dt><dd>无复发生存时间（RFS） {p.profile.rfsDays==null?"未提供":p.profile.rfsDays+" 天"}　事件（rfs_ind） {display(p.profile.rfsEvent,"RFS_EVENT")}</dd></div>
      </dl>
    </details>
  </div>;
}
