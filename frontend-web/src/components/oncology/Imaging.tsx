import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { governanceClient } from "../../api/governanceClient";
import { errorMessage } from "../../pilot/api";
import type { ImagingSeries } from "../../types/oncology";
import { phaseName, type PatientProps } from "./ClinicalEvents";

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

function Viewport({pane, initial, ...props}: PatientProps & {pane:string;initial:ImagingSeries}) {
  const [key, setKey] = useState(initial.seriesKey);
  const all = props.patient.series;
  const s = all.find(i => i.seriesKey === key) ?? initial;
  const options = [...new Set(all.map(v => v.phase))];
  const same = all.filter(v => v.phase === s.phase);
  return <div className="onc-comparison">
    <div className="onc-row">
      <select aria-label={pane+"检查阶段"} value={s.phase} disabled={props.busy} onChange={e => {
        const next = all.find(i => i.phase === e.target.value && i.modality === s.modality && i.sequence === s.sequence)
          || all.find(i => i.phase === e.target.value);
        if (next) {setKey(next.seriesKey);}
      }}>
        {options.map(k => <option key={k} value={k}>{k} · {phaseName[k]}</option>)}
      </select>
      <select aria-label={pane+"影像序列"} value={s.seriesKey} disabled={props.busy} onChange={e => setKey(e.target.value)}>
        {same.map((i,j) =>
          <option key={i.seriesKey} value={i.seriesKey}>
            {j+1} · {i.modality} {i.sequence} · {i.frames} 帧</option>)}
      </select>
    </div>
    <Slice busy={props.busy} series={s} pane={pane}/>
  </div>;
}

export function Imaging(props: PatientProps & {allowPixels: boolean; seriesKey?:string}) {
  const {patient:p, allowPixels} = props;
  const first = p.series.find(i=>i.seriesKey===props.seriesKey) ?? p.series.find(i => i.modality==="MR" && i.available) ?? p.series[0];
  const later = [...p.series].filter(i => i.phase!==first?.phase && i.modality==="MR" && i.available && i.phase!=="NA")
    .sort((a,b) => b.phase.localeCompare(a.phase) || b.frames-a.frames)[0];
  const [compare, setCompare] = useState(Boolean(later));
  return <div className="onc-imaging">
    <div className="onc-row">
      <h3>多期 MRI <span>{p.series.length} 个序列</span></h3>
      {allowPixels && later && <button className="btn btn-sm" aria-pressed={compare} disabled={props.busy}
        onClick={()=>setCompare(!compare)}>{compare ? "单幅查看" : "两期对照"}</button>}
    </div>
    <div className="onc-phases">
      {["T1","T2","T3","T4"].map(k => {
        const mm = p.events.diameter.find(r => r[0] === k)?.[1];
        const count = p.series.filter(s => s.phase===k).length;
        return <div key={k}><span>{k} · {phaseName[k]}</span>
          <strong>{mm == null ? "未测量" : mm + " mm"}</strong><small>{count ? count+" 个序列" : "无匹配原片"}</small></div>;
      })}
    </div>
    {allowPixels && first ? <>
      <div className={compare && later ? "onc-pair" : "onc-solo"}>
        <Viewport {...props} initial={first} pane="主图"/>
        {compare && later && <Viewport {...props} initial={later} pane="对照图"/>}
      </div>
      <p className="onc-caption">长径来自研究表。左右可独立选期与翻帧，未做空间配准。SEG 为原研究分割掩膜。
        仅供本机研究预览。</p>
    </> : <p className="onc-caption">当前权限可查看阶段和测量结果，发布内容不含原片像素。</p>}
  </div>;
}
