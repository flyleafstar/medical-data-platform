import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { GatePolicy, IntakeGate, gateBlocked, type Gate, type GateMode } from "../components/IntakeGate";
import type { MappingTemplate } from "../types/cdm";
import { count } from "../types/batches";
import { useFlow } from "./Flow";
import { ApiError } from "../pilot/api";
import { ReplayCheck, type Replay } from "./ReplayCheck";
import { CorrectionRequest } from "./LabCorrections";

type Profile="general"|"lis"|"ar"|"ny";
const table=(v:Profile)=>v==="general"||v==="lis";
type Plan={files:File[]; name:string; proof:string; records:number; held:number; gate:Gate; labReplay:Replay|null;
  counts:Record<string,number>; tables:{name:string; rows:number; type:string; mapping:Record<string,string>}[]};
const limit=126*1024*1024;
type Group={files:File[]; size:number};

async function bundles(files:File[],profile:Profile,progress:(s:string)=>void){
  if(table(profile)||files.length===1&&/\.zip$/i.test(files[0].name))return [files];
  const sheets=files.filter(f=>/\.(csv|xlsx)$/i.test(f.name)),images=files.filter(f=>/\.(zip|dcm)$/i.test(f.name));
  if(sheets.length!==1||!images.length||files.length!==images.length+1)
    throw Error("请选择一份临床原表和配套的 DICOM 或 ZIP。");
  const sheet=sheets[0],groups=new Map<string,Group>();
  for(const [i,file] of images.entries()){
    progress("按患者分组 "+(i+1)+" / "+images.length);
    const {group,size}=await api.prepare<{group:string;size:number}>([file],{mode:"group"});
    const part=groups.get(group)||{files:[],size:0};
    part.files.push(file);part.size+=size;groups.set(group,part);
  }
  const batches:Group[]=[];
  for(const part of groups.values()){
    if(sheet.size+part.size>limit)throw Error("同一患者的配套资料超过 126 MiB，请核对影像包。");
    let batch=batches.find(b=>b.size+part.size<=limit);
    if(!batch){batch={files:[sheet],size:sheet.size};batches.push(batch);}
    batch.files.push(...part.files);batch.size+=part.size;
  }
  return batches.map(b=>b.files);
}

export function IntakeFiles({onImport}:{onImport:(id:string,name:string)=>void}){
  const {s,run,board}=useFlow();
  const [files,select]=useState<File[]>([]),[name,title]=useState("");
  const [profile,mode]=useState<Profile>("general"),[header,row]=useState(1);
  const [gateMode,setGateMode]=useState<GateMode>("isolate");
  const [templates,list]=useState<MappingTemplate[]>([]),[template,set]=useState("");
  const [plan,show]=useState<Plan[]>([]),[message,progress]=useState("");
  const [independent,confirm]=useState(false);
  const [conflict,flag]=useState(false);
  const review=plan.some(p=>p.labReplay?.suspected);
  const replay=plan[0]?.labReplay;
  const empty=plan.some(p=>!p.records&&!p.held);
  const blocked=empty||review&&!independent||plan.some(p=>p.labReplay?.suspected&&p.labReplay.restricted)||plan.some(p=>gateBlocked(p.gate,gateMode));
  const [input,reset]=useState(0);
  useEffect(()=>{api.listMappingTemplates().then(r=>list(r.data)).catch(()=>list([]));},[]);
  const options={projectId:s.id,profile,gateMode,headerRow:header,templateId:table(profile)?template||undefined:undefined};
  function clear(){show([]);flag(false);confirm(false);}
  function finish(){clear();select([]);title("");reset(input+1);}
  async function prepare<T>(group:File[],data:object){
    try{return await api.prepare<T>(group,data);}
    catch(e){
      if(e instanceof ApiError&&e.status===409){clear();flag(e.message.includes("更正复核"));}
      throw e;
    }
  }
  const preview=()=>run(async()=>{
    clear();
    const parts=await bundles(files,profile,progress);
    const next:Plan[]=[];
    for(const [i,group] of parts.entries()){
      const suffix=parts.length===1?"":" · "+(i+1)+"/"+parts.length;
      const packageName=name.trim().slice(0,100-suffix.length)+suffix;
      progress("核对原件和关联 "+(i+1)+" / "+parts.length);
      const result=await prepare<Plan>(group,{...options,packageName,mode:"preview"});
      next.push({...result,files:group,name:packageName});
    }
    show(next);
  }).finally(()=>progress(""));
  const commit=()=>!blocked&&run(async()=>{
    for(const [i,b] of plan.entries()){
      progress("正在接入 "+(i+1)+" / "+plan.length);
      const result=await prepare<{batchId:string|null}>(b.files,{...options,mode:"commit",packageName:b.name,
        proof:b.proof,confirmIndependent:review&&independent});
      if(result.batchId)onImport(result.batchId,b.name);
      show(plan.slice(i+1));
    }
    finish();
  },replay?`接入完成，新增检验 ${count(plan[0].counts.labs)} 条，跳过重复 ${count(replay.duplicates)} 条，待复核 ${count(plan[0].held)} 条`:
    "接入完成，待核记录已单独保留").finally(()=>progress(""));
  return <>
    <form className="sp-stack" onChange={clear} onSubmit={e=>{e.preventDefault();void preview();}}>
      <div className="sp-row">
        <label className="sp-grow">接入方式<select value={profile} onChange={e=>mode(e.target.value as Profile)}>
          <option value="general">通用文件 / MIMIC-IV</option>
          <option value="lis">独立检验报告 · 无就诊号</option>
          <option value="ar">TCIA AR · 临床表、检查所见与影像</option>
          <option value="ny">TCIA NY-SBU · 住院汇总表与胸片</option>
        </select></label>
        {table(profile)&&<>
          <label>表头所在行<input type="number" min={1} max={20} value={header} required onChange={e=>row(Number(e.target.value))}/></label>
          {!!templates.length&&<label>已核对的模板<select value={template} onChange={e=>set(e.target.value)}>
            <option value="">识别标准表头</option>
            {templates.map(t=><option key={t.templateId} value={t.templateId}>{t.templateName}</option>)}
          </select></label>}
        </>}
        <GatePolicy mode={gateMode} change={setGateMode}/>
      </div>
      <p>{profile==="lis"?"仅传一张检验表，需有报告号、患者编号、检验日期、项目及结果列。按独立资料保存，不计入就诊和患者病程。":
        profile==="general"?"缺少就诊依据的检验单独复核。散装文书、图像和切片不按文件名关联就诊。DICOM 患者号须与患者键一致。":
        (profile==="ar"?"选择原始 Excel 和同一患者的全部检查。":"选择原始 CSV 和入院同日的胸片。汇总数值待复核。")+
        " 可直接上传含原表和配套影像的 ZIP。分开上传时按患者分批，预览不会保存原件。"}</p>
      {table(profile)&&<small>通用检验表建议提供来源系统（source_system）和逐项唯一的来源记录编号（source_record_id）。同一报告的各个项目需分别编号。</small>}
      <div className="sp-row">
        <label className="sp-grow">本地文件或 ZIP<input key={input} type="file" multiple required onChange={e=>{
          const v=Array.from(e.target.files||[]);select(v);title((v[0]?.name||"").slice(0,100));
        }}/></label>
        <label>批次名称<input value={name} required onChange={e=>title(e.target.value)} maxLength={100}/></label>
        <button className="btn" disabled={!files.length||!name.trim()}>预览接入</button>
      </div>
    </form>
    {message&&<p role="status">{message}</p>}
    {conflict&&<CorrectionRequest files={files} options={{...options,packageName:name.trim()}} done={finish}/>}
    {!!plan.length&&<div className="sp-divider sp-stack">
      {plan.map(b=><div key={b.proof}>
        {plan.length>1&&<strong>{b.name}</strong>}
        <IntakeGate gate={b.gate} mode={gateMode}/>
        <details>
          <summary>查看接入明细{!!b.tables.length&&"与字段映射"}</summary>
          <p>事件 {count(b.counts.visits)}　检验 {count(b.counts.labs)}　文书 {count(b.counts.emrDocs)}　序列 {count(b.counts.pacsSeries)}（{count(b.counts.frames)} 帧）　切片 {count(b.counts.slides)}</p>
          {b.tables.map((t,i)=><p key={i}>第 {i+1} 张表 · {t.name} · {t.type} · 原表 {count(t.rows)} 行{"　"}
            {Object.entries(t.mapping).map(([k,v])=>k+" → "+v).join("、")}</p>)}
        </details>
      </div>)}
      {replay&&<>
        <div className="sp-strip" role="status">
          <strong>预计新增检验 {count(plan[0].counts.labs)} 条 · 跳过重复 {count(replay.duplicates)} 条</strong>
          {empty&&replay.duplicates>0&&<span>已接入，无需再导入，不创建新批次。</span>}
        </div>
        <ReplayCheck key={plan[0].proof} replay={replay} independent={independent} confirm={confirm} batchName={id=>board.assets.find(a=>a.id===id)?.name}/>
      </>}
      {!(empty&&replay?.duplicates)&&<div className="sp-between">
        <span>剩余 {plan.length} 批。各批分别保存，已成功的批次会保留。</span>
        <button className="btn btn-primary" disabled={blocked} onClick={commit}>导入批次</button>
      </div>}
      {empty&&!replay?.duplicates&&<p className="sp-warn">尚未匹配到可接入记录，请核对表头或字段模板。</p>}
    </div>}
  </>;
}
