import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { History } from "../projects/shared";
import { useFlow } from "./Flow";
import { duties, path, type Duty, type Staff } from "./model";
import { ScopeEditor, ScopeSummary, empty } from "./Scope";

const grants:Record<string,Duty[]>={ADMIN:["GOVERN","REVIEW","RESEARCH"],OPERATOR:["GOVERN","RESEARCH"],REVIEWER:["REVIEW"],VIEWER:["READ"]};

function Members(){
  const {s,post,run}=useFlow();
  const [staff,set]=useState<Staff[]>([]);
  const [uid,select]=useState("");
  const [remove,check]=useState("");
  const owner=s.duty==="OWNER";
  useEffect(()=>{
    if(owner)void run(async()=>set(await api.projects<Staff[]>("directory")));
  },[owner]);
  const options=staff.filter(u=>!s.members.some(m=>m.id===u.id));
  const user=options.find(u=>u.id===uid);
  return <section className="sp-box">
    <div className="sp-between"><h2>项目成员 · {s.members.length}</h2>
      <span>范围审批需 1 名审核人，文件导出需 2 名独立审核人</span></div>
    {s.members.map(m=><div className="sp-between sp-line" key={m.id}>
      <span><strong>{m.name}</strong>　{duties[m.duty]}</span>
      {owner&&m.duty!=="OWNER"&&(remove!==m.id?<button className="btn btn-sm" onClick={()=>check(m.id)}>移除</button>:
        <div className="sp-row"><span>将撤销此人的有效导出申请</span><button className="btn btn-sm" onClick={()=>check("")}>取消</button>
          <button className="btn btn-sm" onClick={()=>post("member",{userId:m.id,duty:"REMOVE"},"已移除成员")}>确认移除</button></div>)}
    </div>)}
    {owner&&<form className="sp-row sp-divider" onSubmit={e=>{
      e.preventDefault();
      const duty=new FormData(e.currentTarget).get("duty");
      if(user)void post("member",{userId:user.id,duty},"已加入项目",undefined,user.id);
    }}>
      <label>选择账号<select required value={user?.id||""} onChange={e=>select(e.target.value)}>
        <option value="">请选择成员</option>
        {options.map(u=><option key={u.id} value={u.id}>{u.name}</option>)}
      </select></label>
      <label>项目岗位<select key={user?.id} name="duty" required disabled={!user}>
        {user&&(grants[user.role]||[]).map(k=><option key={k} value={k}>{duties[k]}</option>)}
      </select></label>
      <button className="btn" disabled={!user}>添加成员</button>
    </form>}
    {owner&&!options.length&&<p>没有其他可选账号。可在院内工作台管理账号。</p>}
  </section>;
}

export function Manage(){
  const {p,s,tid,post}=useFlow();
  const [scope,set]=useState(s.scope||empty);
  const [comment,note]=useState("");
  const owner=s.duty==="OWNER", review=s.duty==="REVIEW";
  const canReview=review&&s.authorization==="PENDING"&&s.state==="ACTIVE";
  const returned=owner&&s.authorization==="RETURNED";
  return <>
    <section className="sp-box sp-stack">
      <div className="sp-between"><h2>申请范围</h2><span>{p.due?"截至 "+p.due:"未设项目截止日"}</span></div>
      <p>{p.goal}</p>
      {returned?<ScopeEditor schema={s.schema} value={scope} onChange={set}/>:s.scope&&<ScopeSummary scope={s.scope}/>}
      {returned&&<>
        <p>退回意见　{p.history.find(h=>h.action==="AUTHORIZE")?.comment||"请查看项目记录"}</p>
        <button className="btn btn-primary" disabled={!Object.keys(scope.fields).length}
          onClick={()=>post("resubmit",{scope},"已重新提交范围")}>修改并重新提交</button></>}
      {canReview&&<div className="sp-row sp-divider">
        <label className="sp-grow">审核意见<input value={comment} onChange={e=>note(e.target.value)} maxLength={500}/></label>
        <button className="btn" disabled={!comment.trim()} onClick={()=>post("authorize",{decision:"RETURNED",comment},"已退回")}>退回申请</button>
        <button className="btn btn-primary" disabled={!comment.trim()} onClick={()=>post("authorize",{decision:"APPROVED",comment},"项目范围已批准")}>批准范围</button>
      </div>}
      {s.available&&<div className="sp-row sp-divider">
        {(owner||s.duty==="GOVERN")&&<Link className="btn" to={path(tid,"intake")}>接入批次</Link>}
        {p.governanceId&&<Link className="btn" to={path(tid,p.ready?"fusion":"govern")}>查看治理批次</Link>}
        {(owner||s.duty==="RESEARCH")&&p.ready&&<Link className="btn btn-primary" to={path(tid,"extract")}>开始科研取数</Link>}
        {s.duty!=="GOVERN"&&<Link className="btn" to={path(tid,"versions")}>科研数据集 · {s.versions.length} 版</Link>}
      </div>}
      {owner&&s.authorization==="PENDING"&&<p>请在下方添加审核人，完成范围审批后再接入数据。</p>}
    </section>
    {(owner||review)&&<Members/>}
    {p.history&&<details className="sp-box"><summary>项目记录</summary><History project={p}/></details>}
    {owner&&<details className="sp-box"><summary>暂停与归档</summary>
      <p>暂停或归档会停止访问并撤销未用完的导出授权。恢复后需重新申请导出。</p>
      <div className="sp-row">
        <label className="sp-grow">操作理由<input value={comment} maxLength={300} onChange={e=>note(e.target.value)}/></label>
        {(s.state==="ACTIVE"?[["pause","暂停"],["archive","归档"]]:s.state==="PAUSED"?[["resume","继续项目"],["archive","归档"]]:[["restore","恢复项目"]])
          .map(([action,label])=><button key={action} className="btn" disabled={!comment.trim()}
            onClick={()=>post("change",{action,comment},"项目状态已更新")}>{label}</button>)}
      </div>
    </details>}
  </>;
}
