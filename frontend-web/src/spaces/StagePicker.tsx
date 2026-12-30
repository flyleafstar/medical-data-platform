import { Link, useSearchParams } from "react-router-dom";
import { overview } from "./model";

const names={intake:"接入",govern:"治理后",fusion:"融合后"};
type Stage=keyof typeof names;
type Batch={id:string;name:string};
export type DataScope={
  stage:Stage;stageBatch:string;stageVersion:string;available:boolean;message:string;
  batches:Batch[];versions:(Batch&{created:string})[];sources:Batch[];
  selectedVersionLabel:string;defaultStage:Stage;digest:string;live?:boolean;
};
export type StageSelection=Partial<Pick<DataScope,"stage"|"stageBatch"|"stageVersion">>;
const stages=Object.keys(names) as Stage[];
const fields=["stage","stageBatch","stageVersion"] as const;
const validStage=(value:string):value is Stage=>stages.includes(value as Stage);

export function stageParams(source?:StageSelection|URLSearchParams):StageSelection{
  const stage=source instanceof URLSearchParams?source.get("stage"):source?.stage;
  const stageBatch=source instanceof URLSearchParams?source.get("stageBatch"):source?.stageBatch;
  const stageVersion=source instanceof URLSearchParams?source.get("stageVersion"):source?.stageVersion;
  if(!stage||!validStage(stage))return {};
  return {stage,...(stageBatch?{stageBatch}:{}),...(stageVersion?{stageVersion}:{})};
}

export function withStage(to:string,source?:StageSelection){
  if(!source?.stage)return to;
  const [route,query]=to.split("?");
  const params=new URLSearchParams(query);
  for(const k of fields)params.delete(k);
  for(const [k,v] of Object.entries(stageParams(source)))params.set(k,v);
  return route+"?"+params;
}

export function invalidStage(params:URLSearchParams,allowed:boolean){
  if(!fields.some(k=>params.has(k)))return false;
  return !allowed||params.has("batchId")||!validStage(params.get("stage")||"")||
    fields.some(k=>params.getAll(k).length>1||/\s|[\u0000-\u001f]/.test(params.get(k)||""));
}

export function matchesStage(s:DataScope,request:StageSelection){
  return validStage(s.stage)&&validStage(s.defaultStage)&&s.stage===(request.stage||s.defaultStage)&&
    (!request.stageBatch||request.stageBatch===s.stageBatch)&&((request.stageVersion||"")===s.stageVersion||!request.stageVersion&&!!request.stageBatch&&
      s.live===false&&s.versions?.[0]?.id===s.stageVersion)&&
    Array.isArray(s.batches)&&Array.isArray(s.versions)&&Array.isArray(s.sources)&&
    (s.available===false||s.available===true&&/^[a-f0-9]{32,64}$/.test(s.digest));
}

const descriptions={
  intake:"查看来源接纳的脱敏记录、原始编码与异常。",
  govern:"查看已完成治理的批次，区分有效记录与质控阻断。",
  fusion:"按患者和就诊查看统一复核通过的记录及对应来源。",
};

export function StagePicker({scope:s,tid,browse}:{scope:DataScope;tid:string;browse:boolean}){
  const [params,change]=useSearchParams();
  const current=overview(tid,browse?"browse":"overview");
  const select=(next:StageSelection)=>change({tenantId:tid,tab:browse?"browse":"overview",...stageParams(next)});
  const intake=s.stage==="intake",auto=!params.has("stage");
  const batch=s.batches.find(b=>b.id===s.stageBatch);
  const snapshot=s.versions.find(v=>v.id===s.stageVersion);
  return <section className="sp-box dash-stage" aria-label="数据阶段">
    <div className="stage-controls">
      <div>
        <div className="stage-label">数据阶段 {auto&&<small>自动选择</small>}</div>
        <div role="group" aria-label="切换数据阶段" className="stage-switch">
          {stages.map(stage=><button type="button" key={stage} aria-pressed={stage===s.stage}
            onClick={()=>stage!==s.stage&&select({stage,stageBatch:!intake&&stage!=="intake"?s.stageBatch:""})}>{names[stage]}</button>)}
        </div>
      </div>
      <label>{intake?"接入批次":"治理批次"}
        <select value={s.stageBatch} onChange={e=>select({stage:s.stage,stageBatch:e.target.value})}
          disabled={!s.batches.length&&!s.stageBatch}>
          <option value="">{!s.batches.length&&!s.available?"暂无可用批次":intake?"全部可用来源":"当前治理批次"}</option>
          {s.stageBatch&&!batch&&<option disabled value={s.stageBatch}>所选批次不可用</option>}
          {s.batches.map(b=><option key={b.id} value={b.id}>{b.name||b.id}</option>)}
        </select>
      </label>
      <label>阶段版本
        <select value={s.stageVersion} onChange={e=>select({stage:s.stage,stageBatch:s.stageBatch,stageVersion:e.target.value})}
          disabled={!s.versions.length&&!s.stageVersion}>
          <option value="" disabled={s.live===false}>{s.live===false?"当前不可用":s.versions.length?"当前数据":intake?"当前接入记录":"当前数据 · 暂无快照"}</option>
          {s.stageVersion&&!snapshot&&<option disabled value={s.stageVersion}>{s.selectedVersionLabel||"所选快照不可用"}</option>}
          {s.versions.map(v=><option key={v.id} value={v.id}>{v.name?.split(" · ")[0]||v.id}{v.created&&" · "+v.created.slice(0,16).replace("T"," ")}</option>)}
        </select>
      </label>
      <Link to={withStage(overview(tid,browse?"overview":"browse"),s)}>{browse?"返回总览":"浏览明细"} →</Link>
    </div>
    <div className="stage-note">
      <span>{s.stageVersion?"阶段快照 · "+(s.selectedVersionLabel||snapshot?.name||"所选版本"):descriptions[s.stage]}</span>
      {s.sources.length>0&&<details><summary>来源 {s.sources.length} 批</summary>
        {s.sources.map(b=><div key={b.id}>{b.name||b.id}</div>)}</details>}
      {!auto&&<Link to={current}>恢复自动选择（{names[s.defaultStage]}）</Link>}
    </div>
    {s.available?s.message&&<p>{s.message}</p>:<p role="status" className="sp-warn">
      {s.message|| (s.stageVersion?"未留存该阶段快照，无法回看当时内容。":s.stageBatch?"所选批次在该阶段暂无可见结果。":"该阶段暂无可见结果。")}
    </p>}
  </section>;
}
