import { useEffect, useState } from "react";
import { governanceClient as api, saveBlob } from "../api/governanceClient";
import { WorkDrawer } from "../components/WorkDrawer";
import { useRuleDomains } from "../governance/RuleCatalog";
import { domains } from "../governance/model";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import type { Stats } from "./QualityAdvisor";

type Row={code:string;name:string;domain:string;before?:Stats;after:Stats;comparable:boolean;reduction:number|null};
type History={id:number;version:number;date:string;author:string;automatic:boolean};
type Report={edition:string;priorEdition:string;version:number;proof:string;events:number;unlinked:number;baselineId:number|null;
  activityRestricted?:boolean;copiesRestricted?:boolean;
  history:History[];rows:Row[];activity:Record<string,number>;priorTotals?:Record<string,number>;totals:Record<string,number>};
const measures:Record<string,string>={passed:"未阻断事件",blocked:"阻断事件",unlinked:"待关联记录",copies:"已核准影像副本"};
const hasData=(r:Row)=>r.after.inputs||r.before?.inputs||r.before?.records;
const compare=(r:Row)=>!r.before?"基线未记录":!r.comparable?"范围或规则版本已变化":!r.reduction?"无变化":
  (r.reduction>0?"减少 ":"增加 ")+count(Math.abs(r.reduction))+" 条";
const ratio=(s:Stats)=>s.records?((s.records-s.hits)*100/s.records).toFixed(1)+"%":"—";
const title=(b:History)=>(b.automatic?"建立治理批次 ":"手动保存 ")+"#"+b.id+" · v"+b.version+" · "+b.date.slice(0,16).replace("T"," ")+" · "+b.author;
const origin="来源回放 · 同一批记录，不叠加项目映射";
const summary=(s:Stats)=>`命中 ${count(s.hits)} / ${count(s.records)} 条，${count(s.events)} 次事件，${count(s.people)} 人`+
  (s.inputs==null?"":` · 输入 ${count(s.inputs)}，不适用 ${count(s.inapplicable)}，证据不足 ${count(s.insufficient)}`);
const names={runs:"比对批次",queued:"尚未完成",skipped:"预检保留",compared:"已返回结果",agreed:"与候选一致",suggested:"别名候选",
  held:"模型保留",pending:"待复核",approved:"累计通过",rejected:"已退回",applied:"当前应用",rows:"当前涉及记录"};

function download(r:Report){
  const columns=(prefix:string)=>["输入","未命中","条件不适用","证据不足"].map(label=>prefix+label);
  const coverage=(s?:Stats)=>[s?.inputs??"",s?.missed??"",s?.inapplicable??"",s?.insufficient??""];
  const line=(s?:Stats)=>s?[s.records,s.hits,s.events,s.people]:["","","",""];
  const rows=[["项目版本","对照","检查编号","检查名称","对照条数","对照命中","对照事件","对照人数","当前条数","当前命中","当前事件","当前人数","净减少条数","比较结论",
      "对照规则版本","当前规则版本",...columns("对照"),...columns("当前")],
    ...r.rows.map(i=>["v"+r.version,r.baselineId?"基线 #"+r.baselineId:origin,i.code,i.name,...line(i.before),...line(i.after),
      i.reduction??"",compare(i),r.priorEdition,r.edition,...coverage(i.before),...coverage(i.after)]),
    ...(r.activityRestricted?[]:[[],["本项目批量比对累计指标","数量"],...Object.entries(names).map(([k,v])=>[v,r.activity[k]])])];
  const csv=rows.map(row=>row.map(v=>'"'+String(v).replace(/"/g,'""')+'"').join(",")).join("\r\n");
  saveBlob(new Blob(["\uFEFF",csv],{type:"text/csv;charset=utf-8"}),"治理效果-v"+r.version+".csv");
}

export function QualityEffects({close,editor}:{close:()=>void;editor:boolean}){
  const [data,set]=useState<Report>();
  const [busy,wait]=useState(true);
  const [error,warn]=useState("");
  const [note,tell]=useState("");
  async function load(id:number|"latest"="latest",proof?:string){
    wait(true);warn("");tell("");
    try{
      if(proof){
        const saved=await api.data<{id:number;existing?:boolean}>("qc/baseline",{proof});
        id=saved.id;
        tell((saved.existing?"结果未变，沿用基线 #":"已保存当前基线 #")+saved.id);
      }
      set(await api.data<Report>("qc/effects",id?{baselineId:id}:{}));
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  useEffect(()=>{void load();},[]);
  const a=data?.activity;
  const labs=data?.rows.find(i=>i.code==="STD-LAB");
  const {byDomain,domainFilter}=useRuleDomains(data?.rows||[],"治理效果数据类型");
  const rows=byDomain.filter(hasData);
  return <WorkDrawer title="治理效果" close={close} busy={busy}>
    {error&&<p role="alert">{error}</p>}
    {busy&&<p role="status">正在按相同口径复算…</p>}
    {data&&a&&<div className="sp-stack effect">
      <div><b>项目 v{data.version} · {count(data.events)} 次事件</b>
        <p>阻断按全项目执行，逐项统计仅展示已授权的资料类型。分母为可判定记录。另有 {count(data.unlinked)} 条待关联。各项命中可重叠。</p></div>
      <label>选择对照<select value={data.baselineId||0} disabled={busy} onChange={e=>void load(Number(e.target.value))}>
        <option value={0}>{origin}</option>
        {data.history.map(b=><option key={b.id} value={b.id}>{title(b)}</option>)}</select></label>
      <div className="sp-row">
        {editor&&<button className="btn" disabled={busy||!data.rows.some(hasData)} onClick={()=>void load(data.baselineId||0,data.proof)}>保存当前基线</button>}
        <button className="btn" disabled={busy} onClick={()=>void load(data.baselineId||0)}>刷新</button>
        <button className="btn-link" disabled={busy} onClick={()=>download(data)}>下载汇总 CSV</button>
      </div>
      {note&&<p className="sp-ok" role="status">{note}</p>}
      <small>{data.baselineId?"关联记录、事件或患者归属改变时，受影响的检查只展示两侧数字。":"未使用历史基线。回放只移除本项目审核生效的映射，保留来源声明、关联与其他治理结果。"}</small>
      {data.priorTotals&&<div className="sp-stack">
        <h3>项目汇总 · 基线与当前</h3>
        <p>以下为两个时点的总量，范围变化会影响数量。各项检查的可比性见下方逐项对照。</p>
        {Object.entries(measures).filter(([key])=>key!=="copies"||!data.copiesRestricted).map(([key,name])=><div key={key} className="sp-between">
          <span>{name}</span><strong>{count(data.priorTotals![key])} → {count(data.totals[key])}</strong>
        </div>)}
      </div>}
      {labs&&!!labs.after.records&&<div className="qa-impact">
        <b>检验编码格式覆盖率</b>
        <h2>{labs.comparable&&labs.before&&ratio(labs.before)+" → "}{ratio(labs.after)}</h2>
        <small>当前 {count(labs.after.records-labs.after.hits)} / {count(labs.after.records)} 条编码格式通过。医学含义仍须核实。</small>
      </div>}
      {!data.activityRestricted&&<div className="sp-stack">
        <h3>批量比对与复核</h3>
        {a.runs?<><div className="effect-metrics">
          {["compared","agreed","suggested","held","approved","rows"].map(k=><div key={k}>
            <small>{names[k as keyof typeof names]}</small><strong>{count(a[k])}</strong></div>)}
        </div><small>累计 {a.runs} 批，预检保留 {a.skipped} 项，尚未完成 {a.queued} 项。已提交中有 {a.pending} 项待复核，{a.rejected} 项已退回。
          重复比对按次数计，当前仅 {a.applied} 项应用于关联检验。候选一致率不能代表医学准确率。</small></>:
          <p>本项目暂无批量比对。已生效的人工映射仍计入上方覆盖率。</p>}
      </div>}
      <div><h3>逐项对照 · {data.priorEdition} → {data.edition}</h3>
        {data.priorEdition!==data.edition&&<p>历史基线沿用当时分母，仅展示两侧数量，不计算净变化。</p>}
        {data.rows.length>0&&<div className="sp-between">{domainFilter}<small>{rows.length} 项有资料</small></div>}
        {rows.map(r=><div className="effect-row" key={r.code}>
          <div className="sp-between"><strong>{r.name}</strong>
            <span className={r.reduction===null||r.reduction<0?"sp-warn":r.reduction?"sp-ok":""}>{compare(r)}</span></div>
          <small>{domains[r.domain]&&domains[r.domain]+" · "}{r.code}</small>
          <small>对照　{r.before?summary(r.before):"无此检查"}</small><small>当前　{summary(r.after)}</small>
        </div>)}
        {byDomain.length>rows.length&&<small>{rows.length?"另有 ":""}{byDomain.length-rows.length} 项没有对应资料。</small>}
      </div>
    </div>}
  </WorkDrawer>;
}
