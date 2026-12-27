import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";

type Picks=Record<string,string>;
type Check={
  source:string; revision:number; status:string; lines:Picks; evidence:Picks; categories:string[]; stances:string[];
  history:{revision:number;engine:string;status:string;author:string;created:string;evidence:Picks|null}[];
  model:boolean; modelLines:number; warning:string; reason:string; reviewOcr:boolean;
};
export const checkNames:Record<string,string>={OPEN:"待核验", DRAFT:"待确认", VERIFIED:"已核验", DISMISSED:"已排除", OUTDATED:"需重核"};
const engine=(id:string)=>id==="RULES"?"规则初筛":id==="MANUAL"?"人工":"本机 "+id;

export function NoteCheck({episodeId,docId,onSave}:{episodeId:string;docId:string;onSave?:(status:string)=>void}){
  const [d,load]=useState<Check>();
  const [picks,pick]=useState<Picks>({});
  const [busy,wait]=useState("");
  const [error,warn]=useState("");
  const [retry,refresh]=useState(0);
  const [ask,confirm]=useState("");
  function show(result:Check){load(result);pick(result.evidence);warn("");}
  useEffect(()=>{
    let live=true;
    api.data<Check>("records/check",{episodeId,docId}).then(v=>{if(live)show(v);})
      .catch(e=>{if(live)warn(errorMessage(e));});
    return ()=>{live=false;};
  },[episodeId,docId,retry]);
  async function run(action:string){
    if(!d||busy)return;
    wait(action);confirm("");warn("");
    try {
      const next=await api.data<Check>("records/check",{episodeId,docId,action,revision:d.revision,source:d.source,
        ...(action==="verify"?{evidence:picks}:{})});
      show(next);onSave?.(next.status);
    }catch(e){warn(errorMessage(e));}finally{wait("");}
  }
  const problem=error&&<div role="alert">{error} <button className="btn btn-sm" onClick={()=>refresh(n=>n+1)}>重新载入</button></div>;
  const changed=!!d&&JSON.stringify(picks)!==JSON.stringify(d.evidence);
  useEffect(()=>{
    if(!changed)return;
    const warn=(e:BeforeUnloadEvent)=>e.preventDefault();
    window.addEventListener("beforeunload",warn);
    return ()=>window.removeEventListener("beforeunload",warn);
  },[changed]);
  if(!d)return problem||<p role="status">正在读取脱敏原文…</p>;
  const locked=["VERIFIED","DISMISSED"].includes(d.status);
  const readOnly=locked||!!d.reason||!!busy;
  const ids=Object.keys(picks);
  const actions:Record<string,string>={verify:"确认核验并锁定",dismiss:"确认无可用证据",reopen:"解锁并保留历史"};
  const count=Object.keys(d.lines).length;
  function update(id:string,tag?:string){
    const next={...picks};
    if(tag)next[id]=tag;else delete next[id];
    pick(next);confirm("");
  }
  return <div className="ev-check">
    <div className="sp-between">
      <h2>文书证据核验 <small role="status">{checkNames[d.status]}{d.revision>0?" · 第 "+d.revision+" 版":""}</small></h2>
      {locked?<button className="btn btn-sm" disabled={!!busy} onClick={()=>confirm("reopen")}>重新核验</button>:
        <div className="sp-row">
          <button className="btn" disabled={readOnly||changed} onClick={()=>run("rules")}>规则初筛</button>
          {d.model&&d.modelLines>0&&<button className="btn btn-primary" disabled={readOnly||changed}
            onClick={()=>run("suggest")}>{busy==="suggest"?"正在提取…":"AI 提取证据"}</button>}
        </div>}
    </div>
    {problem}
    {d.warning&&<p role="status" className="sp-warn">{d.warning}</p>}
    {d.reason?<p className="sp-warn">{d.reason}　{d.reviewOcr&&
      <Link to={"/quality?"+new URLSearchParams({tenantId:api.getTenantId(),view:"issues",rule:"EMR-OCR-REVIEW"})}
        state={{tenantId:api.getTenantId(),scan:docId,episodeId}}>核对扫描原页 →</Link>}</p>:<p>{locked?"下方保留核验依据，修订需重新核验。":
      d.model&&d.modelLines?"本机模型只读取脱敏原文"+(count>d.modelLines?"前 "+d.modelLines+" 句，其余请人工核对。":"，请逐句核实。"):
      "本机模型未配置或首句过长，可使用规则或手动选择。"} 核验只保存证据与分类，不改动原文、诊断或已发布版本。</p>}
    {d.status==="OUTDATED"&&<p className="sp-warn">来源或归属已变化，旧版证据已失效。</p>}
    <div className="ev-grid">
      <div><h3>脱敏原文 · {count} 句</h3>
        <div className="ev-lines">{Object.entries(d.lines).map(([id,text])=>
          <button key={id} type="button" id={"sentence-"+id} aria-pressed={!!picks[id]}
            disabled={readOnly||!picks[id]&&ids.length>=8} onClick={()=>update(id,picks[id]?undefined:"其他/原文描述")}>
            <span>{id}</span><span>{text}</span>
          </button>)}</div>
      </div>
      <div><h3>证据清单 · {ids.length} / 8</h3>
        {!ids.length&&!d.reason&&<p>{locked?"经人工核验，无可用证据。":"点击原文选取证据句，或使用上方辅助提取。"}</p>}
        {ids.map(id=>{
          const [category,stance]=picks[id].split("/");
          return <div className="ev-item" key={id}>
            <button className="btn-link" onClick={()=>document.getElementById("sentence-"+id)?.scrollIntoView({block:"nearest"})}>
              定位第 {id} 句</button>
            <p>{d.lines[id]}</p>
            {locked?<strong>{category} · {stance}</strong>:<div className="sp-row">
              <select aria-label={"第 "+id+" 句分类"} value={category} disabled={readOnly} onChange={e=>update(id,e.target.value+"/"+stance)}>
                {d.categories.map(v=><option key={v}>{v}</option>)}</select>
              <select aria-label={"第 "+id+" 句语义"} value={stance} disabled={readOnly} onChange={e=>update(id,category+"/"+e.target.value)}>
                {d.stances.map(v=><option key={v}>{v}</option>)}</select>
              <button disabled={readOnly} className="btn-link" onClick={()=>update(id)}>移除</button>
            </div>}
          </div>;
        })}
        {changed&&<p role="status">修订尚未保存。<button className="btn-link" onClick={()=>{pick(d.evidence);confirm("");}}>撤销修订</button></p>}
        {!locked&&!d.reason&&!ask&&<div className="sp-row ev-actions">
          <button className="btn btn-primary" disabled={readOnly||!ids.length} onClick={()=>confirm("verify")}>核验并锁定</button>
          <button className="btn" disabled={readOnly} onClick={()=>confirm("dismiss")}>无可用证据</button>
        </div>}
        {ask&&<div className="sp-row ev-actions">
          <button className="btn btn-primary" disabled={!!busy} onClick={()=>run(ask)}>{actions[ask]}</button>
          <button className="btn" onClick={()=>confirm("")}>取消</button>
        </div>}
      </div>
    </div>
    {!!d.history.length&&<details className="ev-log">
      <summary>核验历史 · {d.history.length} 次　最近由 {d.history[0].author} 操作 · {engine(d.history[0].engine)}</summary>
      {d.history.map(h=><p key={h.revision}>第 {h.revision} 版 · {h.created} · {h.author} · {engine(h.engine)} · {checkNames[h.status]}　
        {h.evidence?Object.entries(h.evidence).map(([id,tag])=>"第 "+id+" 句 "+tag).join("，"):"来源已变化"}</p>)}
    </details>}
  </div>;
}
