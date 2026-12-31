import { useEffect, useRef, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import type { Term } from "../pages/GovernancePage";
import type { RunSummary } from "./MappingLab";
import { Evidence, type DictionaryValue } from "./Terminology";
import { Pager } from "./RecordBrowser";
import { WorkDrawer } from "./WorkDrawer";

const labels={WAIT:"等候比对",SKIP:"未调用模型",HOLD:"有分歧或缺依据",AGREE:"与词典一致",SUGGEST:"别名候选"};
const reviews={PENDING:"待复核",APPROVED:"已通过",REJECTED:"已退回"};
type Source=Pick<Term,"batchId"|"localCode"|"rawName"|"unit">;
type Item={term:Source;reference?:Term["candidate"];key:string;count:number;status:keyof typeof labels;message?:string;code?:string;called:boolean;
  readonly:boolean;review?:keyof typeof reviews;suggestion?:DictionaryValue;comparisonId?:number};
type Run=Omit<RunSummary,"total">&{items:Item[];mine:boolean;stale:boolean;paused?:string};
type Preview={rows:number;terms:number;entries:(DictionaryValue&{key:string;basis?:string})[]};
const count=(n:number)=>n.toLocaleString("zh-CN");
const total=(rows:{count:number}[])=>count(rows.reduce((n,t)=>n+t.count,0));
const name=(t?:Source)=>t?[t.localCode,t.rawName,t.unit].filter(Boolean).join(" · "):"历史词条";
const ready=(i:Item)=>!i.readonly&&(i.status==="AGREE"||i.status==="SUGGEST");
const stamp=(s:string)=>new Date(s).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"});
const filters={"全部":()=>true,"有候选":ready,"待核实":(i:Item)=>i.status==="HOLD"||i.status==="SKIP",
  "模型保留":(i:Item)=>i.status==="HOLD","预检跳过":(i:Item)=>i.status==="SKIP",
  "生效项":(i:Item)=>i.readonly,"已送审":(i:Item)=>!!i.review};
const keys=Object.keys(filters) as (keyof typeof filters)[];

export function MappingRun({terms,rows,history,local,close,submitted}:{
  terms:Map<string,Term>;rows:Term[];history:RunSummary[];local:boolean;close:(updated:boolean)=>void;submitted:(n:number)=>void;
}){
  const [run,show]=useState<Run>();
  const [recent,remember]=useState<RunSummary[]>([]);
  const [group,pick]=useState(0);
  const [aliases,allow]=useState(false);
  const [busy,wait]=useState("");
  const [err,warn]=useState("");
  const [filter,tab]=useState<keyof typeof filters>("全部");
  const [page,go]=useState(1);
  const [choices,choose]=useState<Record<string,string>>({});
  const [preview,inspect]=useState<Preview>();
  const pause=useRef(false),changed=useRef(false),alive=useRef(true);
  useEffect(()=>{alive.current=true;return ()=>{alive.current=false;pause.current=true;};},[]);
  const groupRows=rows.slice(group*50,group*50+50);
  const items=run?.items||[], size=6;
  const visible=items.filter(filters[filter]);
  const write=local&&run?.mine&&!run.stale&&!run.submitted;
  const sent=items.filter(i=>i.review);
  const agreed=items.filter(i=>ready(i)&&!terms.get(i.key)?.mixed&&i.status==="AGREE");
  const chosen=items.filter(i=>i.key in choices);
  const missing=chosen.some(i=>i.status==="SUGGEST"&&choices[i.key].trim().length<8);
  const summaries=new Map([...history,...recent].map(h=>[h.id,h]));
  if(run){
    const {id,created,author,model,submitted,waiting}=run;
    summaries.set(id,{id,created,author,model,submitted,waiting,total:items.length});
  }
  const ranges=Array.from(summaries.values()).sort((a,b)=>b.id-a.id);
  const available=local&&rows.length>0;

  async function act(action:"view"|"start"|"preview"|"submit",id=0){
    wait(action);warn("");pause.current=false;
    try {
      if(action==="view"){
        if(run)remember(ranges);
        choose({});inspect(undefined);tab("全部");go(1);allow(false);
        show(id?await api.data<Run>("standards/batch/view",{id}):undefined);
      } else if(action==="start"){
        changed.current=true;
        let value=run||await api.data<Run>("standards/batch",{keys:groupRows.map(t=>t.key),aliases});
        show(value);
        while(alive.current&&!pause.current&&value.waiting){
          const {key}=value.items.find(i=>i.status==="WAIT")!;
          value=await api.data<Run>("standards/batch/next",{id:value.id,key});
          show(value);
          if(value.paused)break;
        }
      } else if(run){
        if(chosen.some(i=>terms.get(i.key)?.mixed))throw new Error("检测条件混合，请拆分后再映射。");
        const batch={id:run.id,selected:chosen.map(i=>i.suggestion?{key:i.key,basis:choices[i.key].trim()}:{key:i.key})};
        if(action==="preview")inspect(await api.data<Preview>("standards/preview",{batch}));
        else {
          const result=await api.data<{rows:number}>("standards/submit",{batch});
          if(alive.current)submitted(result.rows);
        }
      }
    }catch(e){warn(errorMessage(e));}finally{wait("");}
  }

  return <WorkDrawer title="检验映射批量比对" close={()=>close(changed.current)} busy={!!busy}>
    {err&&<p role="alert" className="rb-warn">{err}</p>}
    {preview?<><div className="rb-box"><strong>送审前核对 · {preview.terms} 项 · {count(preview.rows)} 条源记录</strong>
      <p>本批只能提交一次。其他项保留比对记录，后续可另开一批。独立复核通过后才会生效。</p>
      <div className="rb-links"><button className="btn" disabled={!!busy} onClick={()=>inspect(undefined)}>返回选择</button>
        <button className="btn btn-primary" disabled={!!busy} onClick={()=>void act("submit")}>确认提交独立复核</button></div></div>
      {preview.entries.map(e=><div key={e.key} className="rb-history"><strong>{name(terms.get(e.key))}</strong>
        <p>LOINC {e.stdCode} · {e.stdName}</p><Evidence value={e}/>{e.basis&&<small>{e.basis}</small>}</div>)}</>:
    <>{!!ranges.length&&<label className="mp-runs">本项目比对记录
      <select className="mp-select" disabled={!!busy} value={run?.id||0} onChange={e=>void act("view",+e.target.value)}>
        <option value={0}>{available?"新建 · 使用当前筛选":"请选择记录"}</option>
        {ranges.map(h=><option key={h.id} value={h.id}>#{h.id} · {stamp(h.created)} · {h.author} · {h.submitted?"已送审":h.waiting?"剩 "+h.waiting+" 项":h.total+" 项完成"}</option>)}
      </select></label>}
    {!run&&available&&<div className="rb-form">
      <strong>当前筛选 · {count(rows.length)} 个检验词条</strong>
      {rows.length>50&&<label>每次最多 50 项<select onChange={e=>{pick(+e.target.value);allow(false);}} value={group} disabled={!!busy}>
        {Array.from({length:Math.ceil(rows.length/50)},(_,i)=><option value={i} key={i}>第 {i*50+1} – {Math.min(i*50+50,rows.length)} 项</option>)}
      </select></label>}
      <details><summary>本批 {groupRows.length} 项，涉及 {total(groupRows)} 条源记录</summary>
        {groupRows.map(t=><p key={t.key}>{name(t)} · {count(t.count)} 条 <small>{t.batchId}</small></p>)}</details>
      <p>先校验标本、单位和方法，再让本机模型对照候选。缺少依据的项会跳过，已生效项只比对。不会自动送审。</p>
      {groupRows.some(t=>t.alternatives)&&<label><input type="checkbox" disabled={!!busy} checked={aliases} onChange={e=>allow(e.target.checked)}/>
        允许本机核对院内别名，每个别名须单独填写依据</label>}
      <button className="btn btn-primary" disabled={!!busy} onClick={()=>void act("start")}>{busy==="start"?"正在检查范围…":"开始比对"}</button>
    </div>}
    {run&&<>
      <div className="rb-box mp-progress">
        <strong role="status">已处理 {items.length-run.waiting} / {items.length} 项 · 调用模型 {items.filter(i=>i.called).length} 项</strong>
        <progress value={items.length-run.waiting} max={items.length} aria-label="本批进度"/>
        <p>#{run.id} · {run.model} · {run.author} · {total(items)} 条源记录</p>
        <p>词典一致 {items.filter(i=>i.status==="AGREE").length} 项 · 别名候选 {items.filter(i=>i.status==="SUGGEST").length} 项 · 模型保留 {items.filter(filters.模型保留).length} 项 · 预检跳过 {items.filter(filters.预检跳过).length} 项</p>
        {run.stale&&!run.submitted&&<p className="rb-warn">项目数据版本已变化，本批仅供追溯。</p>}
        {run.submitted&&<p>{stamp(run.submitted)} 送审 {sent.length} 项
          {Object.entries(reviews).map(([status,label])=>{
            const n=sent.filter(i=>i.review===status).length;
            return n?<span key={status}> · {label} {n} 项</span>:null;
          })}</p>}
        {run.paused&&!busy&&<p role="alert" className="rb-warn">{run.paused}</p>}
        {write&&run.waiting>0&&(busy==="start"||busy==="pause"?
          <button className="btn" disabled={busy==="pause"} onClick={()=>{pause.current=true;wait("pause");}}>{busy==="pause"?"当前项完成后暂停":"暂停比对"}</button>:
          <div className="rb-links"><button className="btn btn-primary" disabled={!!busy} onClick={()=>void act("start")}>继续比对</button><small>已保存进度，可稍后继续</small></div>)}
        {write&&!run.waiting&&items.some(ready)&&<>
          <div className="rb-links">{!!agreed.length&&<button className="btn btn-sm" disabled={!!busy} onClick={()=>choose({...choices,...Object.fromEntries(agreed.map(i=>[i.key,""]))})}>勾选词典一致项 ({agreed.length})</button>}
            {!!chosen.length&&<button className="btn-link" disabled={!!busy} onClick={()=>choose({})}>清空选择</button>}</div>
          <p>已选 {chosen.length} 项 · {total(chosen)} 条源记录{missing&&" · 请补齐别名依据"}</p>
          <button className="btn btn-primary" disabled={!!busy||!chosen.length||missing} onClick={()=>void act("preview")}>预览送审范围</button>
        </>}
      </div>
      <div className="rb-links">
        <select className="mp-select" aria-label="比对结果" value={filter} onChange={e=>{tab(e.target.value as keyof typeof filters);go(1);}}>
          {keys.map(k=><option value={k} key={k}>{k} ({items.filter(filters[k]).length})</option>)}
        </select>
        <Pager total={visible.length} size={size} page={page} go={go}/>
      </div>
      {visible.slice((page-1)*size,page*size).map(i=>{
        const term=i.term, val=i.suggestion||i.reference;
        const checked=i.key in choices;
        return <div key={i.key} className="rb-history">
          <label>{write&&!run.waiting&&ready(i)&&!terms.get(i.key)?.mixed&&<input type="checkbox" disabled={!!busy} checked={checked}
            onChange={()=>{const next={...choices};if(checked)delete next[i.key];else next[i.key]="";choose(next);}}/>}
            <strong>{name(term)} · {count(i.count)} 条</strong></label>
          <p>{labels[i.status]}{i.readonly&&" · 仅比对"}{i.review&&" · "+reviews[i.review]}{i.code&&" · LOINC "+i.code+" "+(val?.stdCode===i.code?val.stdName:"")}</p>
          {i.message&&!i.review&&<small>{i.readonly&&i.status==="AGREE"?"与已生效的映射一致，未新增变更。":
            run.submitted&&ready(i)?"本次未勾选，已保留比对记录。":i.message}</small>}
          {val&&i.code===val.stdCode&&<details><summary>查看词库依据</summary><Evidence value={val}/></details>}
          <small className="rb-batch">{term.batchId}{i.comparisonId&&" · 比对记录 #"+i.comparisonId}</small>
          {checked&&i.suggestion&&<div className="rb-form"><label>别名独立依据（8 至 300 字）<textarea disabled={!!busy} maxLength={300}
            value={choices[i.key]} onChange={e=>choose({...choices,[i.key]:e.target.value})}/></label></div>}
        </div>;
      })}
    </>}
    </>}
  </WorkDrawer>;
}
