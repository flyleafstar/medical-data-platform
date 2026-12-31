import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { usePlatform } from "../../context/PlatformContext";
import OpenSeadragon from "openseadragon";
import { governanceClient as api } from "../../api/governanceClient";
import type { MultimodalEpisode, SourceImage } from "../../types/cdm";
import "./source.css";

const DicomReader=lazy(()=>import("./DicomReader"));

export function SlideReader({image}:{image:SourceImage}){
  const mount=useRef<HTMLDivElement>(null);
  const viewer=useRef<OpenSeadragon.Viewer>();
  const [status,set]=useState("正在读取图像…");
  useEffect(()=>{
    const url=api.getPathologySlideImageUrl(image.slideId);
    const v=OpenSeadragon({
      element:mount.current!,showNavigationControl:false,animationTime:.2,maxZoomPixelRatio:6,
      tileSources:image.tiled?{
        width:image.widthPx,height:image.heightPx,tileSize:512,tileOverlap:0,minLevel:0,
        maxLevel:Math.ceil(Math.log2(Math.max(image.widthPx,image.heightPx))),
        getTileUrl:(level:number,x:number,y:number)=>url.replace("/image?","/tiles/"+level+"/"+x+"/"+y+"?"),
      }:{type:"image",url},
    });
    viewer.current=v;
    v.addOnceHandler("tile-loaded",()=>set(""));
    v.addHandler("open-failed",()=>set("图像读取失败，请核对原件。"));
    v.addHandler("tile-load-failed",()=>set("部分图块读取失败，请核对原件。"));
    return ()=>{viewer.current=undefined;v.destroy();};
  },[image]);
  return <>
    <div className="src-row">
      <span>{image.widthPx} × {image.heightPx} px</span>
      <button className="btn btn-sm" onClick={()=>viewer.current?.viewport.zoomBy(1.5)}>放大</button>
      <button className="btn btn-sm" onClick={()=>viewer.current?.viewport.zoomBy(1/1.5)}>缩小</button>
      <button className="btn btn-sm" onClick={()=>viewer.current?.viewport.goHome()}>适应窗口</button>
    </div>
    {status&&<p role="status">{status}</p>}
    <div ref={mount} className="src-frame" aria-label="图像原件"/>
  </>;
}

export function Paper({id,pages}:{id:string;pages:number}){
  const [page,move]=useState(1);
  const [failed,error]=useState(false);
  return <>
    <div className="src-row">
      <button className="btn btn-sm" disabled={page===1} onClick={()=>move(page-1)}>上一页</button>
      第 {page} / {pages} 页
      <button className="btn btn-sm" disabled={page>=pages} onClick={()=>move(page+1)}>下一页</button>
    </div>
    {failed&&<p role="alert">原件读取失败</p>}
    <div className="src-paper"><img key={page} src={api.getDocumentPageUrl(id,page)} alt={"文书原页 "+page}
      onError={()=>error(true)} onLoad={()=>error(false)}/></div>
  </>;
}

export default function SourceViewer({episode,sourceId,onSelect}:{episode:MultimodalEpisode;sourceId?:string;onSelect?:(id:string)=>void}){
  const {release}=usePlatform();
  const scans=episode.pacsSeriesList.filter(s=>s.hasPixels);
  const items=[
    ...scans.map((s,i)=>({
      id:s.imageOccurrenceId, title:"影像序列 "+(i+1)+" · "+s.modalityCode+" · "+s.instanceSliceCount+" 帧",
      view:<DicomReader series={s.imageOccurrenceId} sample={release.isSample}/>,
    })),
    ...(episode.sourceImages||[]).map((s,i)=>({
      id:s.slideId, title:(s.tiled?"分层切片":"图像")+" "+(i+1)+(s.pageCount>1?" · 第 "+s.pageNumber+" / "+s.pageCount+" 页":""),
      view:<SlideReader image={s}/>,
    })),
    ...(episode.emrNotes||[]).filter(n=>n.pdfPages).map((n,i)=>({
      id:n.noteChunkId, title:"PDF 文书 "+(i+1)+" · "+n.pdfPages+" 页",
      view:<Paper id={n.noteChunkId} pages={n.pdfPages!}/>,
    })),
  ];
  const [local,pick]=useState(sourceId);
  const selected=Math.max(0,items.findIndex(i=>i.id===(onSelect?sourceId:local)));
  function setSelected(i:number){pick(items[i].id);onSelect?.(items[i].id);}
  const item=items[selected]||items[0];
  if(!item)return <p>没有可核对的原件。</p>;
  return <div className="src-preview">
    <label>原件核对　<select value={selected} onChange={e=>setSelected(Number(e.target.value))}>
      {items.map((s,i)=><option key={i} value={i}>{s.title}</option>)}
    </select></label>
    {scans.length>1&&selected<scans.length&&<div className="src-row">
      <button className="btn btn-sm" disabled={!selected} onClick={()=>setSelected(selected-1)}>上一序列</button>
      <span>第 {selected+1} / {scans.length} 个原片序列</span>
      <button className="btn btn-sm" disabled={selected===scans.length-1} onClick={()=>setSelected(selected+1)}>下一序列</button>
    </div>}
    <p>仅供院内核对。原页或像素可能含身份信息，受控导出不包含原件。</p>
    <Suspense key={selected} fallback={<p role="status">正在加载阅片组件…</p>}>{item.view}</Suspense>
  </div>;
}
