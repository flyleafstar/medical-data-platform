import { useState, type FormEvent } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { count } from "../types/batches";
import { useFlow } from "./Flow";
import { Contents, DataTable } from "./DataTable";
import { Fields } from "./Scope";
import { describe, domains, population, rows, type Cohort, type Preview, type Selection } from "./model";

function CriteriaForm({select}:{select:(id:string)=>void}){
  const {s,p,run}=useFlow();
  const schema=s.scope!.fields;
  const [domain,set]=useState(Object.keys(schema)[0]);
  const [stats,show]=useState<Cohort>();
  const allowed=schema[domain];
  async function find(e:FormEvent<HTMLFormElement>){
    e.preventDefault();
    const form=e.currentTarget;
    const values=new FormData(form);
    const criteria:Record<string,unknown>={domain};
    for(const [key,v] of values){
      if(key!=="name"&&String(v).trim())criteria[key]=["minimum","maximum"].includes(key)?Number(v):v;
    }
    const save=(e.nativeEvent as SubmitEvent).submitter?.getAttribute("value")==="save";
    const body={projectId:p.id,token:p.token,criteria,name:values.get("name")};
    await run(async()=>{
      const data=await api.projects<Cohort>(save?"cohort":"preview-cohort",body);
      show(data);
      if(save){select(data.id);form.reset();show(undefined);}
    },save?"入组名单已保存，尚未提取任何明细":undefined);
  }
  return <form className="sp-box sp-stack" onSubmit={find} onChange={e=>{
    if((e.target as HTMLInputElement).name!=="name")show(undefined);
  }}>
    <h2>1　筛选患者或独立资料，保存入组名单</h2>
    <div className="sp-grid">
      <label>按记录类型筛选<select value={domain} onChange={e=>set(e.target.value)}>
        {Object.keys(schema).map(d=><option key={d} value={d}>{domains[d]}</option>)}
      </select></label>
      <label className="sp-wide">检索已批准的字段<input name="query" placeholder="关键词，可留空" maxLength={120}/></label>
    </div>
    {domain==="labs"&&<div className="sp-grid sp-labs">
      {allowed.includes("localCode")&&<label>项目编码<input name="code" placeholder="如 50931"/></label>}
      {allowed.includes("unitStd")&&<label>单位<input name="unit" placeholder="如 mg/dL"/></label>}
      {["localCode","unitStd","valueAsNumber"].every(f=>allowed.includes(f))&&<>
        <label>数值下限（含）<input type="number" step="any" name="minimum"/></label>
        <label>数值上限（含）<input type="number" step="any" name="maximum"/></label>
      </>}
    </div>}
    <div className="sp-row">
      {domain!=="study"&&<>
        <label>筛选起始日<input type="date" name="start"/></label>
        <label>筛选截止日<input type="date" name="end"/></label>
      </>}
      <button className="btn" value="preview" formNoValidate>预览入组</button>
    </div>
    {stats&&<div className="sp-strip"><strong>{population(stats)} · {count(stats.hits)} 条命中记录</strong>
      <span>{describe(stats.criteria)}</span></div>}
    <div className="sp-row sp-divider">
      <label className="sp-grow">名单名称<input name="name" placeholder="填入名称后保存，仅固定入组范围" required maxLength={80}/></label>
      <button className="btn btn-primary" value="save">保存入组名单</button>
    </div>
  </form>;
}

function SelectionForm({list}:{list:Cohort}){
  const {s,p,run}=useFlow();
  const schema=s.scope!.fields;
  const c=list.criteria;
  const [detail,show]=useState(false);
  const [spec,set]=useState<Selection>({domain:c.domain,rows:"",fields:[],period:"",start:"",end:""});
  const [preview,view]=useState<Preview>();
  const modes=["all"];
  if(spec.domain===c.domain){
    if(c.domain==="labs"&&c.code&&c.unit)modes.unshift("item");
    modes.unshift("hit");
  }
  function change(patch:Partial<Selection>){
    view(undefined);
    set({...spec,...patch});
  }
  const body={cohortId:list.id,projectId:p.id,token:p.token,selection:spec};
  const complete=spec.fields.length&&spec.rows&&spec.period&&(spec.period==="event"||spec.start&&spec.end);
  function check(){
    void run(async()=>view(await api.projects<Preview>("preview-extract",body)));
  }
  return <div className="sp-stack">
    <div className="sp-strip">
      <span>{describe(c)}　{population(list)} · {count(list.hits)} 条命中</span>
      {schema[c.domain].some(f=>f==="personId"||f==="episodeId")&&
        <button className="btn btn-sm" onClick={()=>show(!detail)}>{detail?"收起名单":"查看名单"}</button>}
    </div>
    {detail&&<Contents id={list.id} participants={p}/>}
    <div className="sp-grid">
      <label>取数类型<select value={spec.domain} onChange={e=>change({domain:e.target.value,fields:[],rows:""})}>
        {Object.keys(schema).map(d=><option key={d} value={d}>{domains[d]}</option>)}
      </select></label>
      <label>记录范围<select value={spec.rows} onChange={e=>change({rows:e.target.value})}>
        <option value="">请选择记录范围</option>{modes.map(k=><option key={k} value={k}>{rows[k]}</option>)}
      </select></label>
      <label>时间范围<select value={spec.period} onChange={e=>change({period:e.target.value,start:"",end:""})}>
        <option value="">请选择时间范围</option><option value="event">入组事件全程</option>
        {spec.domain!=="study"&&<option value="window">限定事件内的日期</option>}
      </select></label>
    </div>
    {spec.period==="window"&&<div className="sp-row">
      <label>取数起始日<input type="date" value={spec.start} onChange={e=>change({start:e.target.value})}/></label>
      <label>取数截止日<input type="date" value={spec.end} onChange={e=>change({end:e.target.value})}/></label>
    </div>}
    <strong>交付字段 · 已选 {spec.fields.length} 个</strong>
    {spec.fields.includes("pixelCopyId")&&<p className="sp-warn">所选序列须全部完成像素复核。双审通过后，ZIP 包含研究用 PNG，表格仅列副本编号。</p>}
    <Fields allowed={schema[spec.domain]} value={spec.fields} onChange={fields=>change({fields})}/>
    <div className="sp-row">
      <button className="btn btn-primary" disabled={!complete} onClick={check}>预览取数</button>
      <span>仅在批准范围内取数。影像和病理仅含所选索引。</span>
    </div>
    {preview&&<form className="sp-stack sp-divider" onSubmit={e=>{
      e.preventDefault();
      const form=Object.fromEntries(new FormData(e.currentTarget));
      void run(()=>api.projects("freeze",{...body,...form,preview:preview.proof,confirm:true}),"已冻结新版本，等待独立发布","versions");
    }}>
      <h2>3　核对并冻结版本</h2>
      <p>共 {population(preview)} · <strong>{count(preview.total)} 行</strong>，下方展示前 {preview.rows.length} 行。</p>
      <DataTable data={preview}/>
      <div className="sp-row">
        <label className="sp-grow">数据集名称<input required name="name" defaultValue={list.name} maxLength={80}/></label>
        <label>版本号<input required name="versionTag" maxLength={32} placeholder="如 v1.0"/></label>
        <button className="btn btn-primary">确认并冻结版本</button>
      </div>
    </form>}
  </div>;
}

export function Extract(){
  const {p,s}=useFlow();
  const [key,select]=useState("");
  const list=s.cohorts.find(c=>c.id===key)||s.cohorts.find(c=>c.valid);
  if(!p.ready)return <section className="sp-box">治理和融合统一复核通过后，才能保存名单并取数。</section>;
  return <>
    <CriteriaForm select={select}/>
    <section className="sp-box sp-stack">
      <div className="sp-between"><h2>2　选择记录、字段与时间</h2>
        <label>入组名单<select value={list?.id||""} onChange={e=>select(e.target.value)}>
          {!list&&<option value="">请先保存入组名单</option>}
          {s.cohorts.map(c=><option key={c.id} value={c.id} disabled={!c.valid}>{c.name}{c.valid?"":" · 需重新入组"}</option>)}
        </select></label>
      </div>
      {list?.valid&&<SelectionForm list={list} key={list.id+p.token}/>}
    </section>
  </>;
}
