import { useEffect, useId, useRef, useState } from "react";
import { cache, Enums, RenderingEngine, type Types } from "@cornerstonejs/core";
import { metaData } from "@cornerstonejs/metadata";
import { ToolGroupManager } from "@cornerstonejs/tools";
import { governanceClient as api } from "../../api/governanceClient";
import { usePlatform } from "../../context/PlatformContext";
import { errorMessage } from "../../pilot/api";
import type { PacsSeriesViewerMetadata } from "../../types/cdm";
import { ensureCornerstoneInitialized, syncRadiologyToolGroup, wadouri, type LeftMouseNavMode } from "./cornerstoneInit";
import type { readLocalStack } from "./localDicom";
import { OrthogonalViews } from "./OrthogonalViews";

type Source = {series: string; local?: never} | {local: Awaited<ReturnType<typeof readLocalStack>>; series?: never};
type Stack = { meta: PacsSeriesViewerMetadata; images: string[] };
type Windowing = { center: number; width: number };

function clearLocalImages(ids: string[]) {
  const files = new Set<string>();
  for (const key of ids) {
    const base = key.split("?")[0];
    files.add(base);
    const clear = () => {
      if (cache.getImageLoadObject(key)) cache.removeImageLoadObject(key);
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

export default function DicomReader({series,local}: Source) {
  const {release} = usePlatform();
  const id = "stack" + useId().replace(/:/g,"");
  const element = useRef<HTMLDivElement>(null);
  const viewport = useRef<Types.IStackViewport>();
  const original = useRef<Windowing>();
  const [status, setStatus] = useState("正在读取序列…");
  const [frame, move] = useState(1);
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
    function onImage() {
      if (viewport.current) move(viewport.current.getCurrentImageIdIndex()+1);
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
      let meta: PacsSeriesViewerMetadata;
      if (local) {
        meta = local.meta;
        for (const {file,frames} of local.parts) {
          const base = wadouri.fileManager.add(file);
          for (let i = 1; i <= frames; ++i) images.push(frames===1 ? base : base+"?frame="+i);
        }
      } else {
        meta = (await api.getPacsSeriesViewerMetadata(series)).data;
        if (disposed) return;
        if (!release.isSample && meta.sourceMode!=="HOSPITAL_UPLOADED_DICOM") throw new Error("当前序列缺少原始数据");
        for (let i=1; i<=meta.sliceCount; ++i) images.push("wadouri:"+location.origin+api.getSeriesDicomUrl(series,i));
      }
      engine = new RenderingEngine(id);
      engine.enableElement({viewportId:id,type:Enums.ViewportType.STACK,element:el});
      const vp = engine.getViewport(id) as Types.IStackViewport;
      viewport.current = vp;
      el.addEventListener(Enums.Events.STACK_NEW_IMAGE,onImage);
      await vp.setStack(images,0);
      if (disposed) return;
      if (meta.samplesPerPixel !== 3) {
        el.addEventListener(Enums.Events.VOI_MODIFIED, readWindow);
        original.current = readWindow();
      }
      vp.render();
      setStack({meta,images});
      setStatus("");
      observer = new ResizeObserver(()=>{if(!disposed)engine?.resize(true,true);});
      observer.observe(el);
    }
    void open().catch(e=>{if(!disposed)setStatus(errorMessage(e));});
    return () => {
      disposed = true;
      observer?.disconnect();
      el.removeEventListener(Enums.Events.STACK_NEW_IMAGE,onImage);
      el.removeEventListener(Enums.Events.VOI_MODIFIED,readWindow);
      viewport.current = undefined;
      if (ToolGroupManager.getToolGroup(id)) ToolGroupManager.destroyToolGroup(id);
      engine?.destroy();
      if (local) clearLocalImages(images);
    };
  },[series,local,release.isSample,id]);

  useEffect(() => {
    if (stack && viewport.current) syncRadiologyToolGroup(id,[id],id,mode);
  },[mode,stack,id]);

  const count = stack?.images.length || 0;
  const meta = stack?.meta;
  const mosaic = /\bMOSAIC\b/i.test(meta?.imageType || "");
  const geometry = !local && !mosaic && count>=4 ? meta?.volumeGeometry : null;
  function go(n:number) {
    if (n<1 || n>count) return;
    const vp=viewport.current;
    void vp?.setImageIdIndex(n-1).then(()=>{
      if(viewport.current===vp){vp.render();setStatus("");}
    }).catch(e=>{if(viewport.current===vp)setStatus(errorMessage(e));});
  }
  function changeWindow({center,width}: Windowing) {
    if (!Number.isFinite(center) || !Number.isFinite(width) || width < 1) return;
    viewport.current?.setProperties({voiRange:{lower:center-width/2,upper:center+width/2}});
    viewport.current?.render();
  }

  return <>
    {meta && <p>{local?"本地预览 · ":""}{meta.modality} · {meta.cols} × {meta.rows} px · {count} 帧
      {mosaic && " · 拼接图，按整帧查看"}
    </p>}
    <div className="src-row">
      <select value={mode} aria-label="影像浏览方式" onChange={e=>select(e.target.value as LeftMouseNavMode)}>
        <option value="WL">窗宽窗位</option><option value="PAN">平移</option><option value="ZOOM">缩放</option>
      </select>
      <button type="button" className="btn btn-sm" disabled={!count} onClick={()=>{
        const v=viewport.current;
        v?.resetCamera(); v?.resetProperties();
        if (original.current) changeWindow(original.current);
        v?.render();
      }}>重置视图</button>
      {geometry && <button type="button" className="btn btn-sm" aria-expanded={mpr} onClick={()=>setMpr(!mpr)}>
        {mpr?"关闭 3D MPR":"3D 正交 MPR"}</button>}
      <span>滚轮翻帧</span>
    </div>
    {windowing && <div className="src-row src-windows">
      <label>窗位<input aria-label="窗位" type="range" min={Math.min(-2048,windowing.center)}
        max={Math.max(32768,windowing.center)} value={windowing.center}
        onChange={e=>changeWindow({...windowing,center:Number(e.target.value)})}/>{windowing.center}</label>
      <label>窗宽<input aria-label="窗宽" type="range" min={1} max={Math.max(65536,windowing.width)}
        value={windowing.width} onChange={e=>changeWindow({...windowing,width:Number(e.target.value)})}/>{windowing.width}</label>
    </div>}
    {status&&<p role="status">{status}</p>}
    <div className="src-frame" ref={element} aria-label="DICOM 原片" onContextMenu={e=>e.preventDefault()}/>
    {!!count && <div className="src-row">
      <button type="button" className="btn btn-sm" disabled={frame===1} onClick={()=>go(frame-1)}>上一帧</button>
      <input aria-label="影像帧号" type="range" min={1} max={count} value={frame} onChange={e=>go(Number(e.target.value))}/>
      <span>{frame} / {count}</span>
      <button type="button" className="btn btn-sm" disabled={frame===count} onClick={()=>go(frame+1)}>下一帧</button>
    </div>}
    {mpr && stack && geometry && <OrthogonalViews images={stack.images} geometry={geometry}/>}
  </>;
}
