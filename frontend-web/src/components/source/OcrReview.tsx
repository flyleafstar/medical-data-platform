import { useEffect, useRef, useState } from "react";
import { governanceClient as api } from "../../api/governanceClient";
import { usePlatform } from "../../context/PlatformContext";
import { errorMessage } from "../../pilot/api";
import type { EmrStructuredNote } from "../../types/cdm";
import "./source.css";

export function OcrReview({episodeId, note, close}:{episodeId:string;note:EmrStructuredNote;close:()=>void}) {
  const {bumpRefresh, notify} = usePlatform();
  const ref = useRef<HTMLDialogElement>(null);
  const docId=note.noteChunkId, pages=note.pdfPages||0;
  const [page,go] = useState(1);
  const [text,update] = useState(note.deidCleanText||"");
  const [viewed,setViewed] = useState<number[]>([]);
  const [confirmed,confirm] = useState(false);
  const [busy,save] = useState(false);
  const [error,setError] = useState("");
  useEffect(()=>{
    const dialog=ref.current!;
    dialog.showModal();
    return ()=>dialog.close();
  },[]);
  const complete=!!pages&&viewed.length===pages;
  async function submit(){
    if(busy||!complete||!confirmed)return;
    save(true);setError("");
    try{
      await api.verifyOcr({docId,episodeId,text,confirmed,revision:note.ocrRevision||0});
      notify("原页核对完成，已重新计算质控结果","success");
      bumpRefresh();
      close();
    }catch(e){setError(errorMessage(e));}
    finally{save(false);}
  }
  return <dialog className="src-dialog" ref={ref} aria-labelledby="src-title"
    onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <header><h2 id="src-title">扫描件质量核对</h2><button className="btn" onClick={close} disabled={busy}>关闭</button></header>
    <p>对照原页检查识别内容。保留脱敏占位符和已平移日期，请勿补录身份信息。原件不会被覆盖。</p>
    {pages?<div className="src-review">
      <div>
        <div className="src-row">
          <button className="btn btn-sm" onClick={()=>go(page-1)} disabled={page<=1}>上一页</button>
          第 {page} / {pages} 页
          <button className="btn btn-sm" onClick={()=>go(page+1)} disabled={page>=pages}>下一页</button>
        </div>
        <div className="src-paper"><img key={page} src={api.getDocumentPageUrl(docId,page)} alt={"扫描原页 "+page}
          onLoad={()=>setViewed(v=>v.includes(page)?v:[...v,page])}
          onError={()=>setError("原页读取失败，请核对原件或重新打开。")}/></div>
      </div>
      <label>去标识后的识别文字<textarea value={text} disabled={busy} onChange={e=>{update(e.target.value);confirm(false);}}/></label>
    </div>:<p role="alert">未找到对应文书，请关闭后刷新。</p>}
    {error&&<p role="alert" className="src-error">{error}</p>}
    <footer><label><input type="checkbox" checked={confirmed} disabled={!complete||busy}
      onChange={e=>confirm(e.target.checked)}/> 已逐页核对文字与脱敏结果（{viewed.length}/{pages}）</label>
      <button className="btn btn-primary" disabled={busy||!confirmed||!complete||!text.trim()} onClick={()=>void submit()}>
        {busy?"正在保存…":"确认核对并重新质控"}</button>
    </footer>
  </dialog>;
}
