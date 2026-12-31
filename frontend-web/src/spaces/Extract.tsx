import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Members, StayCohort } from "./StayCohort";
import { governanceClient as api } from "../api/governanceClient";
import { count } from "../types/batches";
import { useFlow } from "./Flow";
import { deskUrl } from "../governance/model";
import { DataTable, LabCheck } from "./DataTable";
import { VariableBuilder } from "./VariableBuilder";
import { Fields } from "./Scope";
import { canScreen, describe, domains, eventPeriod, path, population, rows, type Cohort, type Preview, type Selection } from "./model";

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
  const {tid,s,p,run}=useFlow();
  const schema=s.scope!.fields;
  const c=list.criteria;
  const [params]=useSearchParams();
  const [detail,show]=useState(params.get("cohortId")===list.id);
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
    {canScreen(s.scope)&&<div className="sp-between"><strong>要将检验和结局整理为每次住院一行？</strong>
      <Link to={path(tid,"extract",{mode:"variables",cohortId:list.id})}>用这份名单构建研究表 →</Link></div>}
    {detail&&<Members list={list}/>}
    {c.encounter&&list.screening&&<div className="st-preset">
      <strong>同一份名单，按什么范围取数？</strong>
      <p>点选后可调整字段。后两项按住院号关联，可能包含入院前、出院后及指定时段外的检验。</p>
      <div className="st-choices">
        {(["hit","item","all"] as const).map((key,i)=><button key={key} aria-pressed={spec.domain==="labs"&&spec.rows===key&&spec.period==="event"}
          onClick={()=>change({domain:"labs",rows:key,period:"event",start:"",end:"",
            fields:["personId","episodeId","measureTimeShifted","localCode","valueAsNumber","unitStd","loincCode"].filter(f=>schema.labs.includes(f))})}>
          {[c.encounter!.pick==="any"?"仅命中检验":"仅判定取值 · 每次住院一行","同项同单位检验","同次住院关联的全部检验"][i]}
          <b>{count(list.screening!.rows[key])} 行</b>
        </button>)}
      </div>
    </div>}
    <div className="sp-grid">
      <label>取数类型<select value={spec.domain} onChange={e=>change({domain:e.target.value,fields:[],rows:""})}>
        {Object.keys(schema).map(d=><option key={d} value={d}>{domains[d]}</option>)}
      </select></label>
      <label>记录范围<select value={spec.rows} onChange={e=>change({rows:e.target.value})}>
        <option value="">请选择记录范围</option>{modes.map(k=><option key={k} value={k}>{k==="hit"&&c.encounter?"仅入组判定命中的检验":rows[k]}</option>)}
      </select></label>
      <label>时间范围<select value={spec.period} onChange={e=>change({period:e.target.value,start:"",end:""})}>
        <option value="">请选择时间范围</option><option value="event">{eventPeriod(c,spec.rows)}</option>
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
      <LabCheck review={preview.delivery}/>
      {!!preview.delivery?.blocked?.length&&schema.labs.includes("unitStd")&&!spec.fields.includes("unitStd")&&
        <button type="button" className="btn" onClick={()=>change({fields:[...spec.fields,"unitStd"]})}>补选单位并返回取数清单</button>}
      <DataTable data={preview}/>
      <div className="sp-row">
        <label className="sp-grow">数据集名称<input required name="name" defaultValue={list.name} maxLength={80}/></label>
        <label>版本号<input required name="versionTag" maxLength={32} placeholder="如 v1.0"/></label>
        <button className="btn btn-primary" disabled={!!preview.delivery?.blocked?.length}>确认并冻结版本</button>
      </div>
    </form>}
  </div>;
}

export function Extract(){
  const {p,s,tid}=useFlow();
  const [params,navigate]=useSearchParams();
  const [key,select]=useState(params.get("cohortId")||"");
  const enabled=canScreen(s.scope);
  const study=enabled&&(params.get("mode")==="stay"||!params.has("mode")&&Object.keys(s.scope!.fields).length===1);
  const variables=enabled&&params.get("mode")==="variables";
  const id=variables?params.get("cohortId"):key;
  const list=id?s.cohorts.find(c=>c.id===id):study?undefined:s.cohorts.find(c=>c.valid&&(variables||!c.criteria.encounter));
  const version=s.versions.find(v=>v.datasetId===params.get("version"));
  function switchTo(mode:string){
    const next=new URLSearchParams(params);
    next.delete("cohortId");next.delete("version");next.set("mode",mode);
    if(mode==="variables"&&list?.valid)next.set("cohortId",list.id);
    select("");navigate(next,{replace:true});
  }
  const account=s.duty==="OWNER"&&p.governanceId&&!s.scope?.fields.study&&<Link to={deskUrl(tid,p.governanceId,"balance")}>本批治理对账 →</Link>;
  if(!p.ready)return <section className="sp-box">治理和融合统一复核通过后，才能保存名单并取数。{account}</section>;
  return <>
    {account}
    {enabled&&<div className="st-modes" role="group" aria-label="科研筛选方式">
      <button aria-pressed={study} onClick={()=>switchTo("stay")}>按住院筛选</button>
      <button aria-pressed={!study&&!variables} onClick={()=>switchTo("general")}>通用筛选</button>
      <button aria-pressed={variables} onClick={()=>switchTo("variables")}>科研变量表</button>
    </div>}
    {!variables&&(study?<StayCohort key={s.id+p.token} select={select}/>:<CriteriaForm select={select}/>)}
    <section className="sp-box sp-stack">
      <div className="sp-between"><h2>{variables?"研究表 · 每次住院一行":"2　选择记录、字段与时间"}</h2>
        <label>入组名单<select value={list?.id||""} onChange={e=>{
          if(!variables)return select(e.target.value);
          const next=new URLSearchParams(params);
          next.set("cohortId",e.target.value);navigate(next,{replace:true});
        }}>
          {!list&&<option value="">保存新名单或选择已有名单</option>}
          {s.cohorts.map(c=><option key={c.id} value={c.id} disabled={!c.valid}>{c.name}{c.valid?"":" · 需重新入组"}</option>)}
        </select></label>
      </div>
      {id&&(!list||!list.valid)&&<p className="sp-warn">未找到当前项目内仍有效的名单。请重新核对后入组。</p>}
      {variables&&!list?.valid&&<div className="sp-strip">先按住院筛选并保存一份入组名单。
        <button className="btn btn-sm" onClick={()=>switchTo("stay")}>去筛选住院</button></div>}
      {variables&&list?.valid&&<p>{describe(list.criteria)} · {population(list)}。缺失值保留为空，不剔除住院。</p>}
      {!variables&&list?.valid&&<SelectionForm list={list} key={list.id+p.token}/>}
    </section>
    {variables&&list?.valid&&<VariableBuilder list={list} key={list.id+p.token+(version?.datasetId||"")} version={version}/>}
  </>;
}
