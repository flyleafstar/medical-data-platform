import { Link } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { domains as fieldNames, path, population } from "../spaces/model";
import { releaseNames } from "../projects/model";
import { reportLink } from "../spaces/reportLink";
import { count } from "../types/batches";
import { IntakeGate } from "../components/IntakeGate";
import { domains, termDomains, type Open, type Selection, type Summary } from "./model";

const allocations={linked:"已关联就诊",standalone:"独立检验",patientOnly:"仅关联患者",orphan:"入库待关联",open:"异常待处理",review:"异常待复核",excluded:"复核排除"};
const states={active:"已生效",pending:"首次待审",ready:"可送审",hold:"待核实"};
type Props={s:Summary;open:Open;change:(tab:"rules"|"mapping",filter?:Selection)=>void};

function Admission({s,open}:Pick<Props,"s"|"open">){
  const rows=[
    ["LAB-VALUE","empty","结果空白"],["LAB-VALUE","withheld","来源遮蔽"],
    ["IDENTITY-SPLIT","identityPending","归属冲突"],["WS445-TIME-001","reversed","住院日期倒置"],
    ["LAB-RANGE","rangeInverted","参考区间倒置"],["LAB-UNIT","missing","必要单位缺失"],
    ["LAB-UNIT","uncertain","单位性质待核"],["LAB-UNIT","dimensionless","无量纲"],
  ].map(([rule,reason,label])=>{
    const r=s.rules.find(v=>v.code===rule);
    if(!r?.inputs)return null;
    const hit=r.reasons?.[reason];
    return <button key={reason} disabled={!hit} onClick={()=>open({rule,reason,group:hit?.group,by:"items"})}>
      {label} {count(hit?.count||0)}{hit?" ›":""}</button>;
  });
  if(!rows.some(Boolean))return null;
  return <section>
    <strong>已接入数据 · {s.runId?"执行时的质控结果":"按当前规则只读评估"}</strong>
    <div className="gd-chips">{rows}</div>
    <small>按本批可核对的记录分项统计，各项可能重叠。无量纲项目无需补单位。此处不追溯隔离历史记录。</small>
  </section>;
}

export function Balance({s,open,change}:Props){
  const {activeTenant:w}=usePlatform();
  const tid=w.tenantId;
  const b=s.balance;
  if(!b)return <p className="gd-pad gd-note">本次历史执行未留存逐批对账数据。请返回当前范围重算，历史记录保持原样。</p>;
  return <div className="gd-pad gd-balance">
    <div className="gd-line"><h3>来源与去向</h3>
      <span>负责人　{b.owner||"未登记"}{b.jobs.map(job=>"　"+job.project+" · "+job.assignee).join("")}</span>
    </div>
    {Object.entries(s.sources).map(([id,src])=>{
      const a=b.labs[id];
      return <section key={id}>
        <div className="gd-line"><strong>{src.name}</strong>
          <small>接入　{src.operator} · {src.created}</small></div>
        {src.gate&&<details className="qd-admission">
          <summary>接入时准入结果 · 通过 {count(src.gate.accepted)} 条 · 隔离 {count(src.gate.held)} 条</summary>
          <IntakeGate gate={src.gate} mode={src.gate.mode} saved/>
        </details>}
        <div className="gd-line"><details><summary>来源清单 · {src.files.length} 个文件</summary>
          {src.files.map((f,i)=><p key={i}>{f.modality}　{f.detail||"未记录文件行数"}</p>)}</details>
          <button className="btn-link" onClick={()=>open({source:id})}>本批治理明细 →</button></div>
        {a&&<>
          <div className="gd-line"><span>检验原表 <b>{count(a.input)}</b> 行</span>
            <strong className={a.difference?"gd-caution":"gd-balanced"}>
              {a.difference?"未平差额 "+count(a.difference)+" 行 · 核对原件与接入清单":"已对平 · 差额 0 行"}</strong></div>
          <div className="gd-allocations">
            {Object.entries(allocations).map(([k,label])=><button key={k} disabled={!a[k]} onClick={()=>open({source:id,group:k})}>
              <span>{label}</span><b>{count(a[k]||0)}</b></button>)}
            {!!a.original&&s.canReadOriginal&&!s.runId?<Link {...reportLink(tid,"unlinked",{},id)}>
              <span>仅留原件 ↗</span><b>{count(a.original)}</b></Link>:
              <span><span>仅留原件</span><b>{count(a.original||0)}</b></span>}
            <span><span>重放跳过</span><b>{count(a.duplicates||0)}</b></span>
          </div>
          <small>仅留原件的记录尚未接入，不计入融合待关联。仅关联患者的结果单独计数，不进入就诊统计。按检验来源行对账，不含字典表。</small>
          {a.missingVisit!=null&&<p>原表缺住院号 {count(a.missingVisit)} 条 · 无对应住院 {count(a.unknownVisit||0)} 条</p>}
          {!!a.corrections&&<p>来源更正 {count(a.corrections)} 单 · 待复核 {count(a.pendingCorrections||0)} 单，冲突文件未入库。</p>}
          {!!(a.unkeyed||a.suspected)&&<p className="gd-caution">缺可靠来源键 {count(a.unkeyed||0)} 行 · 疑似重复 {count(a.suspected||0)} 行。两项可重合，不重复计入差额。</p>}
          {!s.runId&&w.projectId&&!!(a.open||a.review||a.excluded||a.patientOnly||a.corrections)&&
            <Link to={path(tid,w.projectDuty==="REVIEW"?"govern":"intake",{reviewBatch:id})}>按本批核对异常 →</Link>}
        </>}
      </section>;
    })}
    {s.edition==="QC-3"&&<Admission s={s} open={open}/>}
    <div className="gd-line"><h3>质控覆盖</h3><button className="btn-link" onClick={()=>change("rules")}>核对规则与适用范围 →</button></div>
    <div className="gd-line"><span>{count(s.totals.passed)} / {count(s.totals.events)} 次事件未阻断</span>
      <span>其中检验 {count(b.covered.passed||0)} 条 · 涉及阻断事件的检验 {count(b.covered.blocked||0)} 条</span></div>
    {!!(b.covered.withLabs||b.covered.withoutLabs)&&<div className="gd-line">
      <span>仅核对本批就诊与本批检验</span><div className="gd-chips">
        <button onClick={()=>open({group:"withLabs"})}>含检验 {count(b.covered.withLabs||0)} 次就诊 ›</button>
        <button onClick={()=>open({group:"withoutLabs"})}>未见检验 {count(b.covered.withoutLabs||0)} 次就诊 ›</button>
      </div></div>}
    <div className="gd-chips">{Object.entries(s.totals.domains).map(([id,n])=>
      <button key={id} onClick={()=>open({domain:id})}>{domains[id]} {count(n)} 条 ›</button>)}</div>
    <p className="gd-note">事件通过只说明未触发阻断。正式、强制和试跑结果分别统计，同一行可命中多条。</p>
    <h3>标准映射 · 词条与覆盖记录</h3>
    {!s.totals.terms&&<p>当前范围无可核对词条。</p>}
    {Object.entries(b.terms).map(([domain,m])=><section key={domain}>
      <div className="gd-line"><strong>{termDomains[domain]}</strong>
        <button className="btn-link" onClick={()=>change("mapping",{domain})}>全部 {count(m.terms)} 项 · {count(m.records)} 条 →</button></div>
      <div className="gd-allocations">{Object.entries(states).map(([k,label])=>
        <button key={k} disabled={!m[k]} onClick={()=>change("mapping",{domain,group:k==="active"?"mapped":k==="pending"?"waiting":k})}>
          <span>{label} · {count(m[k]||0)} 项</span><b>{count(m[k+"Rows"]||0)} 条</b></button>)}</div>
      {!!m.assessed&&<div className="gd-chips">
        <button onClick={()=>change("mapping",{domain,group:"assessed"})}>MIMIC-IV 高频 {count(m.assessed)} 项 · 已生效 {count(m.assessedActive||0)} 项 ›</button>
        <button onClick={()=>change("mapping",{domain,group:"assessedMissing"})}>高频未生效 {count(m.assessedMissing||0)} 项 ›</button>
      </div>}
      {!!m.changes&&<button className="btn-link" onClick={()=>change("mapping",{domain,group:"pending"})}>
        另有 {count(m.changes)} 个已生效词条待变更复核 →</button>}
    </section>)}
    <small>按本批实际匹配词条的记录计数。已有标准码或编码格式通过，不代表完成了人工映射复核。</small>
    {!!s.deliveries?.length&&<>
      <h3>从本批冻结的版本</h3>
      {s.deliveries.map(v=><section key={v.datasetId} className="gd-line">
        <strong>{v.name} · {v.versionTag} · {releaseNames[v.status]||"已暂停"}</strong>
        <span>{population(v)} · {fieldNames[v.domain]} {count(v.records)} 行 · {count(v.columns)} 列</span>
        {w.projectDuty!=="GOVERN"&&<Link to={path(tid,"versions",{datasetId:v.datasetId})}>查看版本 →</Link>}
      </section>)}
    </>}
  </div>;
}
