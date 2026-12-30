import { useState, type MouseEvent } from "react";
import { Link } from "react-router-dom";
import { usePlatform } from "../context/PlatformContext";
import { path } from "../spaces/model";
import { domains, status, type Rule, type Summary } from "./model";

const categories:Record<string,string[]>={
  完整性:["LAB-VALUE","LAB-UNIT","EMR-TEXT","NO_DIAGNOSIS","NO_ASSESSMENT","NO_CLINICAL","IMAGE_PENDING","MISSING_LD","MISSING_PCR","MISSING_RFS"],
  编码规范:["STD-DIAG","STD-LAB","STD-PACS","PACS-TYPE","LAB-UCUM","LOINC-UNIT-008","DICOM_CHARSET"],
  一致性:["CROSS-LATERALITY-001","DQD-GENDER-014","IDENTITY-SPLIT","LD_WITHOUT_PHASE","VARIABLE_SIZES","REPEATED_PHASE"],
  合理性:["WS445-TIME-001","DQD-PLAUS-029","LAB-RANGE"],
  人工核验:["EMR-OCR-REVIEW","INDETERMINATE","MULTIPLE_PRIMARIES","UNCONFIRMED_PHASE","RGB_CAPTURE","UNCONFIRMED_SEX"]
};
const category=new Map(Object.entries(categories).flatMap(([label,codes])=>codes.map(c=>[c,label] as const)));
export const categoryOf=(r:Pick<Rule,"code"|"category">)=>r.category||category.get(r.code.split("@")[0])||"其他";
export const stateOf=(r:Rule)=>r.kind==="正式"?"已启用":r.kind==="试跑"?r.configured?"已停用":"仅试跑":r.kind;
export const pendingOf=(r:Rule)=>r.pending?(r.kind==="正式"?"停用待复核":"启用待复核"):"";
const states=["全部","已启用","仅试跑","已停用","强制","专题","待复核"];

export function useRuleDomains<T extends {domain:string}>(items:T[],label:string){
  const [domain,select]=useState("");
  const counts=new Map<string,number>();
  for(const {domain:d} of items)if(d)counts.set(d,(counts.get(d)||0)+1);
  const types=[...new Set(["HIS","LIS","PACS","EMR","PATH","STUDY",...counts.keys()])].filter(d=>counts.has(d));
  const active=counts.has(domain)?domain:"";
  const byDomain=active?items.filter(r=>r.domain===active):items;
  const domainFilter=<select aria-label={label} value={active} onChange={e=>select(e.target.value)}>
    <option value="">全部数据类型 · {items.length}</option>
    {types.map(d=><option key={d} value={d}>{domains[d]&&domains[d]+" "}{d} · {counts.get(d)}</option>)}
  </select>;
  return {byDomain,domainFilter,domain:active,select};
}

export function useRuleList(rules:Rule[],compact=false){
  const {byDomain,domainFilter,domain,select}=useRuleDomains(rules,compact?"已有规则数据类型":"质控数据类型");
  const [group,set]=useState("全部");
  const [cat,pick]=useState("");
  const [q,search]=useState("");
  const matches=(r:Rule,g:string)=>g==="全部"||stateOf(r)===g||g==="待复核"&&r.pending;
  const groups=states.filter(g=>g==="全部"||rules.some(r=>matches(r,g))).map(g=>({g,n:byDomain.filter(r=>matches(r,g)).length}));
  const active=groups.some(v=>v.g===group)?group:"全部";
  const types=[...Object.keys(categories),"其他"].filter(t=>rules.some(r=>categoryOf(r)===t));
  const rows=byDomain.filter(r=>matches(r,active)&&(!cat||categoryOf(r)===cat)&&
    [r.name,r.domain,domains[r.domain],r.code,r.kind,r.condition,categoryOf(r),stateOf(r),pendingOf(r),status[r.severity],r.builtin?"内置":"",r.general?"通用规则":""]
      .join(" ").toLowerCase().includes(q.trim().toLowerCase()));
  const state=compact?<select aria-label="已有规则状态" value={active} onChange={e=>set(e.target.value)}>
    {groups.map(({g,n})=><option key={g} value={g}>{g==="全部"?"全部状态":g} {n}</option>)}</select>:
    <div className="gd-chips">{groups.map(({g,n})=>
      <button key={g} aria-pressed={active===g} onClick={()=>set(g)}>{g} {n}</button>)}</div>;
  const filters=<>
    {domainFilter}
    <select aria-label={compact?"已有规则分类":"质控规则分类"} value={cat} onChange={e=>pick(e.target.value)}>
      <option value="">全部分类</option>
      {types.map(t=><option key={t} value={t}>{t}</option>)}
    </select>
    {compact&&state}
    <input type="search" value={q} aria-label={compact?"搜索已有规则":"检索质控规则"} placeholder="搜索名称、编码或资料类型" maxLength={80}
      onChange={e=>search(e.target.value)}/>
  </>;
  const result=(domain||cat||q||active!=="全部")&&<span role="status">筛选结果 {rows.length} 项　<button type="button"
    className="btn-link" onClick={()=>{select("");pick("");set("全部");search("");}}>清除筛选</button></span>;
  return {rows,state,filters,result};
}

export function RuleAction({s,r,leave}:{s:Summary;r:Rule;leave?:(e:MouseEvent<HTMLAnchorElement>)=>void}){
  const {activeTenant:w,canEdit}=usePlatform();
  if(!w.projectId||s.runId||s.inactive||s.study||!["正式","试跑"].includes(r.kind))return null;
  if(!canEdit&&!(r.pending&&w.projectDuty==="REVIEW"))return null;
  const action=r.pending?"查看申请":r.kind==="正式"?"申请停用":"申请启用";
  const scope:Record<string,string>={rule:r.code};
  if(s.step!=="project")scope.batchId=s.batch;
  return <Link className="qd-action" to={path(w.tenantId,"govern",scope)} onClick={leave}
    title="先核对全项目试跑结果，独立复核后生效" aria-label={action+" "+r.code}>{action}</Link>;
}
