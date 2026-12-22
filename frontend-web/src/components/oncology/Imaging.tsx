import { useEffect, useState } from "react";
import { governanceClient } from "../../api/governanceClient";
import { errorMessage } from "../../pilot/api";
import type { ImagingSeries } from "../../types/oncology";
import { phaseName, type PatientProps } from "./ClinicalEvents";

function Slice({series, pane, ...props}: PatientProps & {series: ImagingSeries; pane: string}) {
  const {busy} = props;
  const [frame, setFrame] = useState(Math.floor(series.frames/2)+1);
  const [image, setImage] = useState<{url: string; frame:number}>();
  const [error, setError] = useState("");
  const loaded = image?.frame === frame;
  const [height,width] = series.frameSizes?.[String(frame)] ?? [series.rows,series.cols];
  const rgb = series.rgbFrames?.includes(frame);
  useEffect(() => {
    let active = true;
    let url = "";
    setError("");
    setImage(undefined);
    if (!series.available) return;
    const timer = window.setTimeout(() => {
      void governanceClient.oncologyFrame(series.seriesKey, frame).then(blob => {
        if (active) {
          url = URL.createObjectURL(blob);
          setImage({url, frame});
        }
      }).catch(e => { if (active) setError(errorMessage(e)); });
    }, 55);
    return () => { active = false; window.clearTimeout(timer); if (url) URL.revokeObjectURL(url); };
  }, [frame, series.available, series.seriesKey]);
  function change(value: number) {
    setFrame(Math.max(1, Math.min(value, series.frames)));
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
        onChange={e => change(Number(e.target.value))}/>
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
    <Slice {...props} series={s} pane={pane} key={s.seriesKey}/>
  </div>;
}

export function Imaging(props: PatientProps & {allowPixels: boolean}) {
  const {patient:p, allowPixels} = props;
  const first = p.series.find(i => i.modality==="MR" && i.available) ?? p.series[0];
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
