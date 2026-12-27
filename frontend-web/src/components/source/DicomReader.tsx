import { useEffect, useId, useRef, useState } from "react";
import { cache, Enums, eventTarget, RenderingEngine, type Types } from "@cornerstonejs/core";
import { metaData } from "@cornerstonejs/metadata";
import { ToolGroupManager } from "@cornerstonejs/tools";
import { governanceClient as api } from "../../api/governanceClient";
import { errorMessage } from "../../pilot/api";
import type { PacsSeriesViewerMetadata } from "../../types/cdm";
import { ensureCornerstoneInitialized, syncRadiologyToolGroup, wadouri, type LeftMouseNavMode } from "./cornerstoneInit";
import type { ImagingSeries } from "../../types/oncology";
import type { LocalStack } from "./localDicom";
import { OrthogonalViews } from "./OrthogonalViews";

type Source = {series:string;local?:never;study?:never} | {local:LocalStack;series?:never;study?:never}
  | {study:ImagingSeries;series?:never;local?:never};
type Meta = Pick<PacsSeriesViewerMetadata, "modality"|"rows"|"cols"|"volumeGeometry"|"samplesPerPixel">
  & {imageType?:string};
type Stack = {meta:Meta;images:string[]};
type Windowing = { center: number; width: number };

function clearImages(ids: string[]) {
  const files = new Set<string>();
  for (const key of ids) {
    const local = key.startsWith("dicomfile:");
    const base = local ? key.split("?")[0] : key;
    if (local) files.add(base);
    const clear = () => {
      if (cache.getImageLoadObject(key)) cache.removeImageLoadObject(key,{force:true});
      metaData.clearQuery(Enums.MetadataModules.COMPRESSED_FRAME_DATA, key);
      metaData.clearQuery(Enums.MetadataModules.NATURALIZED, key);
      metaData.clearQuery(Enums.MetadataModules.NATURALIZED, base);
    };
    const load = cache.getImageLoadObject(key);
    if (load) void load.promise.then(clear, clear);
    else clear();
  }
  for (const base of files) wadouri.fileManager.remove(Number(base.slice("dicomfile:".length)));
}

export default function DicomReader({series,local,study,sample=false,start=1,onFrame}:
  Source & {sample?:boolean;start?:number;onFrame?:(n:number)=>void}) {
  const [attempt, retry] = useState(0);
  const id = "stack" + useId().replace(/:/g,"") + "-" + attempt;
  const scrub = useRef<number>();
  const initialInvert = useRef(false);
  const [target, seek] = useState<number>();
  const [failure, fail] = useState(0);
  const panel = useRef<HTMLDialogElement>(null);
  const first = useRef(start);
  const element = useRef<HTMLDivElement>(null);
  const viewport = useRef<Types.IStackViewport>();
  const original = useRef<Windowing>();
  const [status, setStatus] = useState("正在读取序列…");
  const [frame, move] = useState(start);
  const [expanded, expand] = useState(false);
  const [inverted, invert] = useState(false);
  const [rotation, rotate] = useState(0);
  const [playing, play] = useState(false);
  const [speed, rate] = useState(6);
  const [stack, setStack] = useState<Stack>();
  const [windowing, setWindowing] = useState<Windowing>();
  const [mode, select] = useState<LeftMouseNavMode>("WL");
  const [mpr, setMpr] = useState(false);

  useEffect(() => {
    const el = element.current!;
    let engine: RenderingEngine | undefined;
    let disposed = false;
    let observer: ResizeObserver | undefined;
    const images: string[] = [];
    function loadError(event:Event) {
      const detail = (event as CustomEvent).detail;
      const index = viewport.current?.getCurrentImageIdIndex();
      if (index===undefined || images[index]!==detail?.imageId) return;
      play(false);
      fail(index+1);
    }
    function onImage() {
      const vp = viewport.current;
      if (!vp) return;
      const n = vp.getCurrentImageIdIndex()+1;
      move(n);
      fail(0);
      onFrame?.(n);
      setStatus("");
    }
    function readWindow() {
      const range = viewport.current?.getProperties().voiRange;
      if (!range || !Number.isFinite(range.upper-range.lower) || range.upper <= range.lower) return;
      const display = {center: Math.round((range.upper + range.lower)/2), width: Math.max(1,Math.round(range.upper-range.lower))};
      setWindowing(display);
      return display;
    }
    async function open() {
      await ensureCornerstoneInitialized();
      if (disposed) return;
      let meta: Meta;
      if (local) {
        meta = local.meta;
        for (const {file,frames} of local.parts) {
          const base = wadouri.fileManager.add(file);
          for (let i = 1; i <= frames; ++i) images.push(frames===1 ? base : base+"?frame="+i);
        }
      } else {
        const remote = (url:string) => images.push("wadouri:"+location.origin+url+"&reader="+id);
        if (study) {
          meta = study;
          for (let i=1; i<=study.frames; ++i) remote(api.studyDicomUrl(study.seriesKey,i));
        } else {
          const data = (await api.getPacsSeriesViewerMetadata(series)).data;
          if (disposed) return;
          if (!sample && data.sourceMode!=="HOSPITAL_UPLOADED_DICOM") throw new Error("当前序列缺少原始数据");
          meta = data;
          for (let i=1; i<=data.sliceCount; ++i) remote(api.getSeriesDicomUrl(series,i));
        }
      }
      engine = new RenderingEngine(id);
      engine.enableElement({viewportId:id,type:Enums.ViewportType.STACK,element:el});
      const vp = engine.getViewport(id) as Types.IStackViewport;
      viewport.current = vp;
      eventTarget.addEventListener(Enums.Events.IMAGE_LOAD_ERROR,loadError);
      el.addEventListener(Enums.Events.STACK_NEW_IMAGE,onImage);
      await vp.setStack(images,first.current-1);
      if (disposed) return;
      if (!vp.getCornerstoneImage()) { fail(first.current); return; }
      initialInvert.current = Boolean(vp.getProperties().invert);
      if (meta.samplesPerPixel !== 3) {
        el.addEventListener(Enums.Events.VOI_MODIFIED, readWindow);
        original.current = readWindow();
      }
      vp.render();
      setStack({meta,images});
      setStatus("");
      observer = new ResizeObserver(()=>{if(!disposed) engine?.resize(true,false);});
      observer.observe(el);
    }
    void open().catch(e=>{if(!disposed)setStatus(errorMessage(e));});
    return () => {
      disposed = true;
      window.clearTimeout(scrub.current);
      observer?.disconnect();
      eventTarget.removeEventListener(Enums.Events.IMAGE_LOAD_ERROR,loadError);
      el.removeEventListener(Enums.Events.STACK_NEW_IMAGE,onImage);
      el.removeEventListener(Enums.Events.VOI_MODIFIED,readWindow);
      viewport.current = undefined;
      if (ToolGroupManager.getToolGroup(id)) ToolGroupManager.destroyToolGroup(id);
      engine?.destroy();
      clearImages(images);
    };
  },[series,local,study?.seriesKey,sample,id]);

  useEffect(() => {
    if (stack && viewport.current) syncRadiologyToolGroup(id,[id],id,mode);
  },[mode,stack,id]);

  const count = stack?.images.length || 0;
  const meta = stack?.meta;
  const mosaic = /\bMOSAIC\b/i.test(meta?.imageType || "");
  const geometry = !local && !mosaic && count>=4 ? meta?.volumeGeometry : null;
  const rgb = study?.rgbFrames?.includes(frame) || meta?.samplesPerPixel===3;
  const [height,width] = study?.frameSizes?.[String(frame)] ?? [meta?.rows,meta?.cols];
  function go(n:number, automatic=false) {
    window.clearTimeout(scrub.current);
    seek(undefined);
    if (!automatic) play(false);
    if (n<1 || n>count) return;
    const vp=viewport.current;
    if (!vp) return;
    if (!automatic && n!==frame) setStatus("读取第 "+n+" 帧…");
    void vp.setImageIdIndex(n-1).then(()=>{
      if (viewport.current===vp && vp.getCurrentImageIdIndex()===n-1) vp.render();
    }).catch(e=>{
      if(viewport.current===vp && vp.getCurrentImageIdIndex()===n-1){play(false);fail(n);setStatus(errorMessage(e));}
    });
  }
  function drag(n:number) {
    play(false);
    window.clearTimeout(scrub.current);
    seek(n);
    scrub.current=window.setTimeout(()=>go(n),55);
  }
  function reload() {
    first.current=failure;
    setStack(undefined);
    setWindowing(undefined);
    original.current=undefined;
    setMpr(false);
    rotate(0);
    invert(false);
    fail(0);
    setStatus("正在重新加载…");
    retry(n=>n+1);
  }
  function changeWindow({center,width}: Windowing) {
    if (!Number.isFinite(center) || !Number.isFinite(width) || width < 1) return;
    viewport.current?.setProperties({voiRange:{lower:center-width/2,upper:center+width/2}});
    viewport.current?.render();
  }

  useEffect(()=>{
    if (!playing) return;
    const pause=()=>play(false);
    const tick=window.setTimeout(()=>go(frame===count?1:frame+1,true),1000/speed);
    document.addEventListener("visibilitychange",pause);
    return ()=>{window.clearTimeout(tick);document.removeEventListener("visibilitychange",pause);};
  },[frame,playing,speed,count]);

  function enlarge() {
    const dialog=panel.current!;
    dialog.close();
    if (expanded) dialog.show();
    else dialog.showModal();
    expand(!expanded);
    element.current?.focus({preventScroll:true});
  }
  function turn(angle:number) {
    const vp=viewport.current;
    if(!vp) return;
    vp.setViewPresentation({rotation:angle});
    vp.render();
    rotate(angle);
  }
  function negative(value:boolean) {
    const vp=viewport.current;
    if(!vp) return;
    vp.setProperties({invert:initialInvert.current!==value});
    vp.render();
    invert(value);
  }
  function reset() {
    play(false);
    const vp=viewport.current;
    if(!vp)return;
    turn(0);
    vp.resetCamera();
    vp.resetProperties();
    invert(false);
    vp.render();
  }
  const base=original.current;
  return <dialog ref={panel} open className="src-reader" aria-label="DICOM 专业阅片"
    onKeyDownCapture={e=>{
      if (expanded && e.key==="Escape") {e.stopPropagation();e.preventDefault();enlarge();}
    }}
    onCancel={e=>{e.preventDefault();if(expanded) enlarge();}}>
    <div className="src-tools">
      <select value={mode} aria-label="影像浏览方式" onChange={e=>select(e.target.value as LeftMouseNavMode)}>
        <option value="WL">窗宽窗位</option><option value="PAN">平移</option><option value="ZOOM">缩放</option>
      </select>
      <button type="button" disabled={!count} onClick={()=>turn((rotation+90)%360)}>旋转 90°</button>
      <button type="button" disabled={!count||rgb} aria-pressed={inverted} onClick={()=>negative(!inverted)}>反相</button>
      <button type="button" disabled={!count} onClick={reset}>重置视图</button>
      {geometry && <button type="button" aria-expanded={mpr} onClick={()=>setMpr(!mpr)}>
        {mpr?"关闭 3D MPR":"3D 正交 MPR"}</button>}
      <button type="button" onClick={enlarge}>{expanded?"退出全屏":"全屏阅片"}</button>
    </div>
    <div className="src-stage">
      <div className="src-frame" ref={element} tabIndex={0} aria-label={study?"DICOM 衍生帧":"DICOM 原片"}
        onContextMenu={e=>e.preventDefault()} onWheelCapture={()=>play(false)}
        onKeyDown={e=>{
          if (e.key===" " && count>1) play(v=>!v);
          else if (e.key==="ArrowLeft"||e.key==="ArrowUp") go(frame-1);
          else if (e.key==="ArrowRight"||e.key==="ArrowDown") go(frame+1);
          else if (e.key==="Home") go(1);
          else if (e.key==="End") go(count);
          else return;
          e.preventDefault();
          e.stopPropagation();
        }}/>
      {meta && <div className="src-info">
        <span>{local?"本地 · ":""}{meta.modality} · {width} × {height} px{rgb?" · RGB":""}{mosaic?" · 拼接图":""}</span>
        <span>{rotation>0&&rotation+"° · "}{inverted&&"反相 · "}{frame} / {count} 帧</span>
      </div>}
      {failure ? <div role="alert" className="src-reader-status">
        <span>第 {failure} 帧未能读取，请核对权限和来源。 <button type="button" className="btn btn-sm" onClick={reload}>重试</button></span>
      </div> : status && <div role="status" className="src-reader-status">{status}</div>}
    </div>
    {count>1 && <div className="src-tools src-cine">
      <button type="button" onClick={()=>play(!playing)}>{playing?"暂停":"播放"}</button>
      <select aria-label="播放速度" value={speed} onChange={e=>rate(Number(e.target.value))}>
        {[2,6,12].map(n=><option value={n} key={n}>{n} 帧/秒</option>)}
      </select>
      <button type="button" disabled={frame===1} onClick={()=>go(frame-1)}>上一帧</button>
      <input aria-label="影像帧号" type="range" min={1} max={count} value={target??frame} onChange={e=>drag(Number(e.target.value))}/>
      <button type="button" disabled={frame===count} onClick={()=>go(frame+1)}>下一帧</button>
    </div>}
    {base && windowing && !rgb && study?.modality!=="SEG" && <div className="src-windows">
      <label>窗位<input aria-label="窗位" type="range" min={Math.min(base.center-base.width*2,windowing.center)}
        max={Math.max(base.center+base.width*2,windowing.center)} value={windowing.center}
        onChange={e=>changeWindow({...windowing,center:Number(e.target.value)})}/>{windowing.center}</label>
      <label>窗宽<input aria-label="窗宽" type="range" min={1} max={Math.max(base.width*4,windowing.width)}
        value={windowing.width} onChange={e=>changeWindow({...windowing,width:Number(e.target.value)})}/>{windowing.width}</label>
    </div>}
    <div className="src-help"><span>{count>1?"滚轮或方向键翻帧 · 空格播放":count===1?"单帧影像 · 可平移和缩放":""}</span><span>仅供科研核对 · 像素可能含文字</span></div>
    {mpr && stack && geometry && <OrthogonalViews images={stack.images} geometry={geometry}/>}
  </dialog>;
}
