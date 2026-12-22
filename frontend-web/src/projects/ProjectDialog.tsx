import { useEffect, useRef, useState, type FormEvent } from "react";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import { type FormSpec, titles } from "./model";
import { ScopeFields, type ScopeInput } from "./ScopeFields";
import { useCenter } from "./shared";

const labels={
  create:"新建项目",edit:"编辑项目",bind:"关联数据范围",freeze:"冻结交付版本",
  assign:"调整分工",submit:"提交复核",return:"退回修改",approve:"复核通过",
  archive:"归档项目",restore:"恢复项目",pause:"暂停项目",resume:"继续项目",
};
const advice:Partial<Record<FormSpec["type"],string>>={
  submit:"提交后由另一位审核员核对。材料变化将要求重新提交。",
  approve:"请核对本次范围、任务明细和提交说明。后续发布与导出仍需独立审核。",
  return:"说明需要修改的地方，执行人可以重新开始任务。",
  assign:"重新分工会保留已有治理记录和处理进度。新执行人需要核对材料后提交。",
  pause:"暂停项目内的派工、提交、复核与冻结。已有发布和导出授权保持原状。",
  archive:"项目将移入归档列表。已有任务、材料和版本保留，已发布数据及授权不会被撤回。",
  restore:"项目恢复为进行中，历史任务与版本继续保留。",
  resume:"继续使用现有任务、批次与复核记录。",
};
export function ProjectDialog({spec,close}:{spec:FormSpec;close:()=>void}){
  const {save,people,busy,board,user,unit}=useCenter();
  const panel=useRef<HTMLDialogElement>(null);
  const action=spec.type;
  const p="project" in spec?spec.project:undefined;
  const job="task" in spec?spec.task:undefined;
  const replacing=action==="bind"&&!!p?.governanceId;
  const title=replacing?"调整项目范围":labels[action];
  const [error,setError]=useState("");
  const [scope,setScope]=useState<ScopeInput>();
  const attach=action==="create"||action==="bind";
  useEffect(()=>{
    const node=panel.current!;
    node.showModal();
    return ()=>node.close();
  },[]);
  function options(pool=false){
    return <>{pool&&<option value="">放入待领取队列</option>}
      {people.map(u=><option key={u.id} value={u.id}>{u.name}{u.id===user?"（我）":""}</option>)}</>;
  }
  async function send(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    if(busy||(attach&&!scope))return;
    const values=Object.fromEntries(new FormData(e.currentTarget).entries()) as Record<string,string>;
    setError("");
    const payload:Record<string,unknown>={...values,...(p?{projectId:p.id,token:p.token}:{}),...scope};
    let path:string=action;
    if(attach){
      Object.assign(payload,{version:board.version,replace:values.replace==="on"});
    }else if(action==="freeze"){
      payload.confirm=values.confirm==="on";
    }else if(job){
      path="task";
      Object.assign(payload,{taskId:job.id,action});
    }else{
      path="change";
      payload.action=action;
    }
    try{
      await save(path,payload,title+"已记录",values.ownerId||values.assigneeId);
    }catch(e){
      setError(errorMessage(e));
      panel.current?.querySelector("footer")?.scrollIntoView({block:"nearest"});
    }
  }
  const due=job?.due||p?.due||"";
  return <dialog className="pc-dialog" ref={panel} aria-labelledby="pc-action-title"
    onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <form onSubmit={e=>void send(e)}>
      <header><h2 id="pc-action-title">{title}</h2>
        <button className="btn btn-sm" type="button" aria-label="关闭对话框" disabled={busy} onClick={close}>关闭</button></header>
      <div className="pc-dialog-body">
        {p&&action!=="edit"&&<p className="pc-help">{p.title}{job&&" · "+titles[job.kind]+" · "+job.title}</p>}
        {(action==="edit"||action==="create")&&<>
          <label className="pc-field">项目名称<input name="title" required maxLength={80} defaultValue={p?.title}
            placeholder="例如 肺癌全病程随访队列"/></label>
          <label className="pc-field">项目目标<textarea name="goal" required rows={2} maxLength={500}
            placeholder="说明研究对象、所需材料和交付标准，请勿填写个人身份信息" defaultValue={p?.goal}/></label>
          <div className="pc-two">
            <label className="pc-field">项目负责人<select name="ownerId" defaultValue={p?.ownerId||user} required>
              {p&&!people.some(u=>u.id===p.ownerId)&&<option value={p.ownerId} disabled>{p.owner}（请重新选择）</option>}
              {options()}</select>
            </label>
            <label className="pc-field">项目截止日期（可选）<input type="date" name="due" defaultValue={due}/></label>
          </div>
          {p&&<p className="pc-help">修改负责人后，已分派的任务仍由原执行人负责。可在任务中心单独调整。</p>}
        </>}
        {attach&&<ScopeFields source={spec.type==="create"?spec.source:undefined} project={p} onReady={setScope}/>}
        {replacing&&<label className="pc-confirm"><input type="checkbox" required name="replace"/>
          将关闭原有任务并保留历史。新范围需要重新核验和复核。</label>}
        {action==="assign"&&<div className="pc-two">
          <label className="pc-field">执行人<select name="assigneeId"
            defaultValue={people.some(u=>u.id===job?.assigneeId)?job?.assigneeId:""}>{options(true)}</select></label>
          <label className="pc-field">任务截止日期<input type="date" name="due" max={p?.due||undefined} defaultValue={due}/></label>
        </div>}
        {spec.type==="freeze"&&<>
          <div className="pc-preview"><strong>入组 {count(spec.project.target)} {unit}</strong>
          <p>固定成员和分组。治理范围或质控结果如有变化，需要重新复核并冻结可导出的新版本。</p></div>
          <div className="pc-two">
            <label className="pc-field">科研集名称<input name="name" defaultValue={spec.project.title} required maxLength={80}/></label>
            <label className="pc-field">版本号<input name="versionTag" required maxLength={32} defaultValue={"v"+(spec.project.versions.length+1)+".0"}/></label>
          </div>
          <label className="pc-confirm"><input type="checkbox" name="confirm" required/>
            我已核对影响。冻结后整个科研库转为草稿，当前有效和待审批的导出授权全部撤销。历史文件下载记录保留。</label>
        </>}
        {job&&<div className="pc-preview">
          <strong>质控通过 {count(job.done)} / {count(job.total)}</strong>
          {job.instructions&&<p>{job.instructions}</p>}
        </div>}
        {advice[action]&&<p>{advice[action]}</p>}
        {(replacing||advice[action])&&<label className="pc-field">
          {action==="submit"?"提交说明（可选）":action==="approve"?"复核意见":"操作原因"}
          <textarea name="comment" rows={3} required={action!=="submit"} minLength={replacing?2:1} maxLength={job?500:300}/>
        </label>}
      </div>
      {error&&<div className="pc-warn" role="alert">{error}</div>}
      <footer><button className="btn" disabled={busy} type="button" onClick={close}>取消</button>
        <button className="btn btn-primary" disabled={busy||(attach&&!scope)} type="submit">{busy?"正在保存…":"确认"+title}</button>
      </footer>
    </form>
  </dialog>;
}
