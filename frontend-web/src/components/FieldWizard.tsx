import { useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import type { ColumnMappingItem, MappingTemplate, ModalityDomain } from "../types/cdm";
import { WorkDrawer } from "./WorkDrawer";

type Column = ColumnMappingItem & {eligible?:boolean; suggestion?:string; reason?:string; ticket?:number; originalAdvice?:number};
export type Preview = {domain:ModalityDomain; columns:Column[]; model?:string; adviceId?:number; retry?:boolean};
const domains = {HIS:"就诊", LIS:"检验", EMR:"文书", PACS:"影像"};

export async function fields(headers:string[], samples:string[], project:boolean, domain?:string):Promise<Preview>{
  const local = (c:Column,i:number)=>({...c,sampleValue:samples[i]||"",autoMatched:!!c.targetField});
  if(project){
    const v=await api.data<Preview>("ingestion/fields",{headers,domain});
    return {...v,columns:v.columns.map(local)};
  }
  const {data}=await api.previewCsvHeaders(headers,domain);
  return {domain:data.detectedDomain as ModalityDomain,columns:data.mappings.map(local)};
}

export function FieldWizard({initial,file,template,close,saved}:{
  initial:Preview;file:string;template?:MappingTemplate;close:()=>void;saved:(t:MappingTemplate)=>void;
}){
  const {activeTenant,canEdit}=usePlatform();
  const project=!!activeTenant.projectId;
  const [{columns,domain,model},update]=useState(initial);
  const [name,title]=useState(template?.templateName||(project?"项目":file.replace(/\.[^.]+$/,"")+" ")+"字段映射");
  const [vendor,label]=useState(template?.vendorTag||"");
  const [busy,wait]=useState("");
  const [error,warn]=useState("");
  const [sample,toggle]=useState(false);
  const targets=api.targetFields(domain);
  const headers=columns.map(c=>c.sourceColumn);
  const chosen=columns.map(c=>c.targetField).filter(Boolean);
  const conflict=new Set(chosen).size!==chosen.length;
  const ask=columns.flatMap((c,i)=>c.eligible&&!c.targetField?[i]:[]).slice(0,6);
  const pending=columns.filter(c=>c.suggestion&&!c.targetField).length;
  function assign(index:number,targetField:string,accept=false){
    warn("");
    update({domain,model,columns:columns.map((c,i)=>index===i?{...c,targetField,autoMatched:false,
      adviceId:accept?c.ticket:undefined}:c)});
  }
  async function run(action:string,next?:string){
    wait(action);warn("");
    try{
      if(next){
        update(await fields(headers,columns.map(c=>c.sampleValue),project,next));
      }else if(action==="AI"){
        const v=await api.data<Preview>("ingestion/fields",{headers,domain,ask});
        update({domain,model:v.model,columns:columns.map((c,i)=>ask.includes(i)?
          {...c,...v.columns[i],ticket:v.adviceId,sampleValue:c.sampleValue}:c)});
        if(v.retry)warn(v.columns[ask[0]].reason||"可重试或手工核对");
      }else{
        const res=await api.saveMappingTemplate({templateName:name.trim(),sourceDomain:domain,
          vendorTag:vendor.trim()||"本地",mappings:columns.map(({sourceColumn,targetField,adviceId})=>
            ({sourceColumn,targetField,adviceId,sampleValue:"",autoMatched:false}))});
        saved(res.data);
      }
    }catch(e){warn(errorMessage(e));}finally{wait("");}
  }
  return <WorkDrawer title="字段映射向导" close={close} busy={!!busy}>
    <div><strong>{file||template?.templateName}</strong>
      <p>已映射 {chosen.length} / {columns.length} 列 · {pending} 列有建议 · 未选的列将跳过</p></div>
    <fieldset className="mp-controls rb-form" disabled={!!busy}>
      <label>业务域<select aria-label="映射数据域" value={domain} onChange={e=>run("切换",e.target.value)}>
        {Object.entries(domains).map(([k,v])=><option key={k} value={k}>{k} · {v}</option>)}
      </select></label>
      <small>切换业务域会重新匹配。至少选择日期和一列业务字段，文书需含正文。</small>
      {project&&<div className="sp-strip">
        {model&&canEdit&&<button className="btn" disabled={!ask.length} onClick={()=>run("AI")}>
          {busy==="AI"?"本机核对中…":ask.length?"AI 核对 "+ask.length+" 列":"无待比对业务列"}</button>}
        <small>{model?model+" · 仅比对表头业务词":"使用内置别名和本项目已用模板"}。建议需逐列采用。</small>
      </div>}
      {file&&<button className="btn-link" onClick={()=>toggle(!sample)}>{sample?"隐藏样例":"查看首行样例（仅本机显示）"}</button>}
      {columns.map((c,i)=>{
        const taken=c.suggestion&&chosen.includes(c.suggestion);
        return <div className="fw-column" key={c.sourceColumn}>
          <div><strong>{c.sourceColumn}</strong>
            {sample&&<small>{c.sampleValue.slice(0,64)||"空"}{c.sampleValue.length>64?"…":""}</small>}
            {c.originalAdvice&&<small>原模板 AI 核对 #{c.originalAdvice}</small>}
            <small>{c.targetField?c.adviceId?"已采用 AI 建议":c.autoMatched?"自动匹配":"已手工确认":
              !model&&c.eligible?"待手工核对":c.reason||"未映射"}</small></div>
          <div>
            <select aria-label={"映射列 "+c.sourceColumn} value={c.targetField} onChange={e=>assign(i,e.target.value)}>
              <option value="">跳过此列</option>
              {Object.entries(targets).map(([k,v])=><option key={k} value={k} disabled={k!==c.targetField&&chosen.includes(k)}>{v} · {k}</option>)}
            </select>
            {c.suggestion&&!c.targetField&&<button className="btn-link" disabled={!!taken}
              aria-label={"采用 "+c.sourceColumn+" 为 "+c.suggestion} onClick={()=>assign(i,c.suggestion!,true)}>
              {taken?"已占用":"采用"} · {targets[c.suggestion]} ({c.suggestion})</button>}
          </div>
        </div>;
      })}
      <label>模板名称<input aria-label="字段模板名称" value={name} maxLength={100} onChange={e=>title(e.target.value)}/></label>
      <label>厂商标签（选填）<input value={vendor} maxLength={64} onChange={e=>label(e.target.value)}/></label>
      {conflict&&<p role="alert">目标字段重复，请只保留一列。</p>}
      {project&&<small>仅本项目使用。模板按列名匹配，允许列顺序变化。保存后仍需提交导入。</small>}
      {canEdit&&<button className="btn btn-primary" disabled={conflict||chosen.length<2||!name.trim()}
        onClick={()=>run("保存")}>{busy==="保存"?"正在保存…":template?"另存为新模板":"保存映射模板"}</button>}
    </fieldset>
    {error&&<p role="alert">{error}</p>}
  </WorkDrawer>;
}
