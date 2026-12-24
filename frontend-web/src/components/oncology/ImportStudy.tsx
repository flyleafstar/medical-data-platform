import { useEffect, useState } from "react";
import { governanceClient } from "../../api/governanceClient";
import { usePlatform } from "../../context/PlatformContext";
import { errorMessage } from "../../pilot/api";
import type { Study } from "../../types/oncology";

type Preparation = {study:Study;files:number;total:number;ready:boolean;index?:boolean;
  expected?:number;downloaded?:number;checked?:number};
const fmt=(n=0)=>n.toLocaleString("zh-CN");

export function ImportStudy() {
  const { activeTenant, reportError } = usePlatform();
  const [study, setStudy] = useState<Study>("msk");
  const [open,setOpen] = useState(false);
  const [refresh,setRefresh] = useState(0);
  const [check,setCheck] = useState<Preparation>();
  const [error,setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [elapsed,setElapsed] = useState(0);
  useEffect(()=>{
    if(!open||busy)return;
    let live=true;
    setCheck(undefined);setError("");
    void governanceClient.oncology<Preparation>("preparation/"+study).then(r=>{if(live)setCheck(r);})
      .catch(e=>{if(live)setError(errorMessage(e));});
    return ()=>{live=false;};
  },[open,busy,study,refresh,activeTenant.tenantId]);
  useEffect(()=>{
    if(!busy)return;
    const start=Date.now();
    const timer=window.setInterval(()=>setElapsed(Math.floor((Date.now()-start)/1000)),1000);
    return ()=>window.clearInterval(timer);
  },[busy]);
  const current=check?.study===study?check:undefined;
  async function run() {
    if(!current?.ready||busy)return;
    setElapsed(0);
    setBusy(true);
    try {
      await governanceClient.oncology("import", {study});
      window.location.replace("/research/"+(activeTenant.projectId?"flow?step=intake&":"oncology?")+"tenantId=" + encodeURIComponent(activeTenant.tenantId));
    } catch (err) {
      setBusy(false);
      reportError(err);
    }
  }
  return <details className="panel" style={{marginBottom:16}} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary style={{cursor: "pointer", padding: 16, fontWeight: 600}}>接入公开全病程数据</summary>
    <div className="panel-body">
      <p className="page-desc">将已在本机准备的公开研究导入当前空库。校验原件、重编患者编号并建立专病队列。导入后此库将只接收同一研究的数据。</p>
      <div className="page-actions" style={{marginTop:12,flexWrap:"wrap"}}>
        <select className="field-control" style={{maxWidth:"100%"}} aria-label="公开研究" value={study} onChange={e => setStudy(e.target.value as Study)} disabled={busy}>
          <option value="msk">MSK-CHORD · 五癌种，默认肺癌专题</option>
          <option value="ispy">I-SPY 1 · 乳腺癌多期 MRI 与结局</option>
        </select>
        <button type="button" className="btn" onClick={()=>setRefresh(x=>x+1)} disabled={busy}>刷新准备状态</button>
        <button type="button" className="btn btn-primary" onClick={() => void run()} disabled={busy||!current?.ready}>
          {busy ? "正在导入 · "+elapsed+" 秒" : "校验并导入当前空库"}
        </button>
      </div>
      <div role="status" style={{marginBlock:14,padding:"12px 16px",background:"var(--bg-page, #f3f7f8)",lineHeight:1.8}}>
        {busy?"正在核对原件摘要、关联病程并建立索引。大批次需要几分钟，请保持页面打开。":
          error?<span className="research-error">{error}</span>:!current?"正在检查本机资料…":<>
          <strong>{current.ready?"文件已备齐，导入时将复核内容":"本机资料尚未备齐"}</strong>
          <div>来源文件 {current.files} / {current.total} 份</div>
          {study==="ispy"&&(current.index?<div>已下载 {fmt(current.downloaded)} / {fmt(current.expected)} 个序列
            <br/>已有像素校验记录 {fmt(current.checked)} / {fmt(current.expected)} 个序列</div>:
            <div>需要与 TCIA 清单匹配的 IDC 索引</div>)}
          {!current.ready&&<div>请先在项目目录运行 <code>{study==="msk"?"make oncology-data":"make oncology-images"}</code>，完成后刷新准备状态。</div>}
        </>}
      </div>
      <p className="page-desc">{study === "msk" ? "CC BY-NC-ND 4.0 · 非商业研究验证，请勿对外分发加工结果。"
        : "CC BY 3.0 · 需预先准备 9,032 个影像序列，请保留来源署名。"}</p>
    </div>
  </details>;
}
