import { useEffect, useRef, useState } from "react";
import { usePlatform } from "../context/PlatformContext";
import { count, revision, steps, type Batch, type Catalog, type Step } from "../types/batches";

export type FormAction = "edit"|"archive"|"restore"|"govern"|"dataset";
export type BatchFormSpec = {action:FormAction;item?:Batch};
type Props = BatchFormSpec & {catalog:Catalog; busy:boolean; close:()=>void;
  save:(op:string,body:object)=>Promise<void>;error:string};

export function BatchForm({catalog,action,item,busy,close,save,error}:Props){
  const {session,activeTenant,release}=usePlatform();
  const dlg=useRef<HTMLDialogElement>(null);
  useEffect(()=>{const dialog=dlg.current;dialog?.showModal();return()=>dialog?.close();},[]);
  const isStudy=Boolean(activeTenant.oncologyStudy);
  const transition=action==="archive"||action==="restore";
  const create=action!=="edit"&&!transition;
  const editing=action==="edit";
  const permitted:Step[]=action==="govern"?["ingest"]:["govern"];
  const choices=catalog.items.filter(row=>permitted.includes(row.step)&&!row.inactive&&!row.stale&&
    (action!=="dataset"||!row.projectJobs?.length)&&
    row.origin!=="PENDING_MAPPING");
  const [upstream,setUpstream]=useState<string[]>(item&&create?[item.id]:[]);
  const [query,setQuery]=useState("");
  const selected=choices.filter(i=>upstream.includes(i.id));
  const first=selected[0];
  const [cohort,setCohort]=useState(catalog.defaultCohort);
  const [name,setName]=useState(editing?item?.name||"":"");
  const [owner,setOwner]=useState(editing?item?.owner||"":session.user.displayName);
  const [note,setNote]=useState(editing?item?.note||"":"");
  const [tag,setTag]=useState("v1.0");
  const invalidRange=action==="dataset"&&!first?.counts.eligible;
  const label=editing?"编辑管理信息":action==="archive"?"确认归档":action==="restore"?"确认恢复":
    "新建"+steps[action];
  function submit(){
    if (busy) return;
    if (!create && item) {
      void save("change",{...revision(item),action,...(editing?{name,owner,note}:{})});
      return;
    }
    if (!selected.length||invalidRange) return;
    void save("create",{step:action,name,owner,note,parents:selected.map(revision),version:catalog.version,
      ...(action==="govern"?{cohort}:
      {versionTag:tag})});
  }
  const description=action==="archive"?(item?.step==="dataset"?
    "归档后暂停新的导出申请。已申请的审批、现有授权和历史文件继续保留。如需中止，请在发布与导出中撤销。":
    "本项移入归档，依赖它的后续工作将暂停。保留原始资料、处理记录、已冻结数据集和现有发布。恢复后可继续处理。"):
    "本项移回活动目录。若来源仍在归档中，请先恢复来源。";
  return <dialog className="batch-dialog" ref={dlg} aria-label={label} onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <form onSubmit={e=>{e.preventDefault();submit();}}>
      <header><h2>{label}</h2><button type="button" aria-label="关闭表单" disabled={busy} onClick={close}>×</button></header>
      <div className="batch-fields">
        {transition?<><strong>{item?.name}</strong><p>{description}</p></>:<>
          {create && (action==="govern"?<>
            <div className="batch-line"><strong>选择接入批次 · 已选 {selected.length}</strong>
              <input aria-label="查找接入批次" type="search" placeholder="搜索批次名称或编号" value={query}
                onChange={e=>setQuery(e.target.value)}/></div>
            <div className="batch-sources">{choices.filter(i=>(i.name+i.id).toLowerCase().includes(query.trim().toLowerCase())).map(i=>
              <label key={i.id}><input type="checkbox" checked={upstream.includes(i.id)} onChange={e=>setUpstream(e.target.checked?
                [...upstream,i.id]:upstream.filter(id=>id!==i.id))}/>
                <span>{i.name}<small>{i.id} · {count(i.counts.records)} 条</small></span></label>)}
              {!choices.length&&<p>请先接入可解析的数据。</p>}</div>
            {isStudy&&<label>研究队列<select value={cohort} onChange={e=>setCohort(e.target.value)}>
              {Object.entries(catalog.cohorts).map(([k,v])=><option value={k} key={k}>{v}</option>)}</select></label>}
            <p>按来源合并并去重，记录当前脱敏、质控与融合结果。阻断项和未融合资料保留在待处理列表。</p>
          </>:<label>上游批次
            <select required value={upstream[0]||""} onChange={e=>{setUpstream([e.target.value]);}}>
              <option value="">请选择批次</option>{choices.map(i=><option key={i.id} value={i.id}>
                治理 · {i.name} · {i.id.slice(-6)}
              </option>)}
            </select></label>)}
          {action==="dataset"&&first&&<>
            <p aria-live="polite">可纳入 {count(first.counts.eligible)} {isStudy?"位患者":"个完整融合事件"}。仅纳入质控通过的成员。
              导出使用已发布的受控字段。冻结后成员与分组保持不变。</p>
            {release.status==="PUBLISHED"&&<p className="batch-warning">保存会撤回当前发布并使原导出授权失效，需重新审核。</p>}
          </>}
          <label>{editing?"显示名称":action==="dataset"?"数据集名称":"批次名称"}
            <input required maxLength={action==="dataset"?80:120} placeholder="输入便于识别的名称" value={name} onChange={e=>setName(e.target.value)}/></label>
          {editing&&<p>显示名称只用于批次管理，原始清单和冻结版本名称保持不变。</p>}
          {action==="dataset"&&<label>版本号<input required maxLength={32} value={tag} onChange={e=>setTag(e.target.value)}/></label>}
          <label>负责人<input maxLength={60} value={owner}
            placeholder="填写工作称呼，不变更账号权限" onChange={e=>setOwner(e.target.value)}/></label>
          <label>备注<textarea rows={2} maxLength={500} placeholder="记录分工或范围，请勿填写患者身份信息" value={note}
            onChange={e=>setNote(e.target.value)}/></label>
        </>}
        {error&&<p className="research-error" role="alert">{error}</p>}
      </div>
      <footer><button type="button" className="btn" disabled={busy} onClick={close}>取消</button>
        <button className="btn btn-primary" type="submit" disabled={busy||(!transition&&!name.trim())||
          (create&&(!selected.length||invalidRange))}>
          {busy?"保存中…":transition?label:editing?"保存更改":action==="govern"?"创建并核验":"冻结数据集"}
        </button>
      </footer>
    </form>
  </dialog>;
}
