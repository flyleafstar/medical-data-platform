import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import type { ResearchDatasetRecord as Dataset } from "../types/cdm";
import { WorkDrawer } from "./WorkDrawer";

type Diff = {added:number; removed:number; shared:number; changed:number; splitChanged:number; examples:string[]; basisChanged:boolean};
type Evidence = {
  batches:string[]; rules:string[]; policies:string[]; sourceHash?:string; criteria:string;
  mappings:{id:number;system:string;version:string;editionId?:string;stdCode:string;sha256?:string}[];
};

export function SnapshotTools({dataset:d}:{dataset:Dataset}){
  const {canEdit,session,activeTenant,release,reload} = usePlatform();
  const navigate = useNavigate();
  const [saving,setSaving] = useState(false);
  const [target,setTarget] = useState("");
  const [facts,setFacts] = useState<Evidence>();
  const [diff,setDiff] = useState<Diff>();
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const meta = d.stats.snapshot;
  const staff = session.user.role!=="VIEWER";
  const peers = api.getDatasetsSnapshot().filter(r=>r.datasetId!==d.datasetId && r.stats.snapshot);
  const datasetId = d.datasetId;
  async function run(action:()=>Promise<void>){
    setBusy(true); setError("");
    try {await action();} catch(e){setError(errorMessage(e));} finally {setBusy(false);}
  }
  async function save(versionTag:string){
    const next = await api.data<Dataset>("snapshots/freeze",{datasetId,version:release.version,versionTag});
    await reload();
    setSaving(false);
    navigate((activeTenant.oncologyStudy?"/oncology?":"/datasets?")+new URLSearchParams({
      tenantId:activeTenant.tenantId,datasetId:next.datasetId,
    }));
  }
  const message = error && <p role="alert" className="rb-warn">{error}</p>;
  return <section className="panel rb snapshot-tools">
    <div className="rb-line">
      {meta ? <>
        <strong>内容快照 · 科研库第 {meta.version} 版</strong>
        <span>{meta.createdAt}</span>
        <details className="rb-help"><summary>SHA-256 · {meta.sha256.slice(0,12)}…</summary>
          <p>成员、分组与内容摘要<br/>{meta.sha256}</p>
          <p>保存{meta.kind==="study"?"专题病程、标签和影像索引":"发布范围内的事件、检验、文书和影像信息"}。原件及影像像素未复制。访问仍需符合当前授权与质控要求。</p>
        </details>
      </> : <><strong>历史版本 · 仅固定成员与分组</strong><span>明细来自当前科研库第 {release.version} 版，当时的内容未保存。</span></>}
      {meta && staff && <button className="btn-link" disabled={busy} onClick={()=>void run(async()=>{
        setFacts(await api.data<Evidence>("snapshots/evidence",{datasetId}));
      })}>查看冻结依据</button>}
      {canEdit && !d.archived && (d.projectId ? <span>项目版本请在项目内重新冻结</span> :
        <button className="btn btn-sm" onClick={()=>{setError("");setSaving(true);}}>另存当前快照</button>)}
      {staff && meta && !!peers.length && <>
        <select aria-label="选择对照快照" disabled={busy} value={target} onChange={e=>{setTarget(e.target.value);setDiff(undefined);setError("");}}>
          <option value="">选择对照快照</option>
          {peers.map(p=><option key={p.datasetId} value={p.datasetId}>{p.name} · {p.versionTag}</option>)}
        </select>
        <button className="btn btn-sm" disabled={!target||busy} onClick={()=>void run(async()=>{
          setDiff(await api.data<Diff>("snapshots/compare",{datasetId,targetId:target}));
        })}>比较快照</button>
      </>}
      {!saving && message}
    </div>
    {diff && <p className="rb-note" role="status">本版 → 对照版（按{meta?.kind==="study"?"患者":"事件"}统计）
      共同 {diff.shared} · 新增 {diff.added} · 移除 {diff.removed} · 内容变化 {diff.changed} · 分组变化 {diff.splitChanged}
      {" · "}{diff.basisChanged?"冻结依据有变化":"冻结依据相同"}
      {!!diff.examples.length && <small>变化样例（最多 10 条）　{diff.examples.join("、")}</small>}</p>}
    {meta && facts && <WorkDrawer title="冻结依据" close={()=>setFacts(undefined)}>
      <strong>{d.name} · {d.versionTag}</strong>
      <p>科研库第 {meta.version} 版 · 截至 {meta.createdAt}</p>
      <div className="rb-history">来源批次 · {facts.batches.length}
        {facts.batches.map(id=><p key={id}>{id}</p>)}
        {facts.sourceHash && <p>来源摘要　{facts.sourceHash}</p>}
      </div>
      {meta.kind==="clinical" && <>
        <div className="rb-history">启用质控规则 · {facts.rules.length}<p>{facts.rules.join("、")}</p>
          融合策略 · {facts.policies.length}<p>{facts.policies.join("、")}</p></div>
        <div className="rb-history">已使用的复核映射 · {facts.mappings.length}
          {facts.mappings.map(m=><p key={m.id}>#{m.id} · {m.stdCode} · {m.editionId || m.system+" "+m.version+"（人工）"}
            {m.sha256 && <small>　词库指纹 {m.sha256.slice(0,16)}…</small>}</p>)}
        </div>
      </>}
      <p>筛选条件摘要　{facts.criteria}</p><p>冻结依据摘要　{meta.basisHash}</p>
    </WorkDrawer>}
    {saving && <WorkDrawer title="另存当前快照" busy={busy} close={()=>{setError("");setSaving(false);}}>
      <strong>{d.name} · {d.versionTag}</strong>
      <p>沿用原成员和分组，保存科研库第 {release.version} 版的当前内容。原版本保留。原件与影像像素不进入快照。</p>
      <form className="rb-form" onSubmit={e=>{
        e.preventDefault();
        const tag = String(new FormData(e.currentTarget).get("tag"));
        void run(()=>save(tag));
      }}>
        <label>新版本号<input name="tag" required maxLength={32} placeholder="例如 v2.0"/></label>
        <p className="rb-warn">确认后科研库回到草稿，原导出授权失效，需重新发布。</p>
        <button className="btn btn-primary" disabled={busy}>{busy?"正在保存…":"确认保存快照"}</button>
      </form>
      {message}
    </WorkDrawer>}
  </section>;
}
