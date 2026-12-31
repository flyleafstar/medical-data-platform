import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { WorkDrawer } from "../components/WorkDrawer";
import { errorMessage } from "../pilot/api";
import { count, type Paged } from "../types/batches";
import { useFlow } from "./Flow";
import { Contents } from "./DataTable";
import { describe, picks, windows, type Cohort, type Criteria, type Encounter } from "./model";
import "../styles/cohort.css";

const groups={included:"符合",excluded:"不符合",unknown:"证据不足"};
type Group=keyof typeof groups;
const reasons:Record<string,string>={
  meets:"取值符合条件",noneMet:"有效值均不符合",otherMet:"所取值不符合，另有符合值",
  noLabs:"无检验记录",noItem:"未见该项目",unit:"单位不符",condition:"检测条件不符",noValue:"无有效数值",noTime:"时间依据不足",
  outside:"仅在住院期外有值",window:"住院期间有值，时段内无值",tie:"取值并列，无法唯一选定",
};
const evidence:Record<string,string>={
  chosen:"用于判断",unused:"其余有效值",below:"不符合条件",unit:"单位不符",condition:"检测条件不符",noValue:"无有效数值",
  noTime:"时间依据不足",outside:"住院期外",window:"指定时段外",tie:"并列待核",
};
export type Item={code:string;unit:string;name:string;displayName?:string;loinc:string;count:number;profile?:string;specimen?:string;method?:string};
export type StayOptions={items:Item[];stays:number;missingVisitType?:number};
type PickMethod=Encounter["pick"];
type Side="current"|"other"|"both"|"neither";
type Observation={compared?:boolean;clock?:string;seconds:number|null;value:number|null;unit:string;loinc?:string;date:string;why:string;meets?:boolean};
type Decision={group:Group;reason:string;hits:number;chosen:Observation|null};
type Stay=Decision&{episodeId:string;personId:string;records:number;valid:number;alternative?:Decision&{pick:PickMethod}};
type Counts={events:number;patients:number};
const stages:Record<string,string>={value:"同项同单位有数值",precision:"时间可判定",stay:"住院期间有值",window:"指定时段内有值",unique:"能唯一取值",threshold:"满足数值条件"};
type Stats=Counts&{steps:(Counts&{step:string;removed:number})[];reasons:Record<string,number>;groups:Record<Group,Counts>;records:number;valid:number};
type Filter={compare?:PickMethod;side?:Side;group?:Group;reason?:string;search?:string;removed?:string};
type Trial=Counts&{comparison?:Record<Side,number>&{pick:PickMethod};criteria:Criteria;hits:number;screening:Stats;preview:string;page:Paged<Stay>};
type Detail=Paged<Observation>&{stay:Stay};
const initial:Encounter={window:"hours",pick:"first",fromHour:0,toHour:24};

function relative(n:number|null){
  if(n==null)return "时间未核定";
  const s=Math.abs(n);
  const pad=(i:number)=>String(i).padStart(2,"0");
  return (n<0?"−":"+")+Math.floor(s/3600)+":"+pad(Math.floor(s/60)%60)+":"+pad(s%60);
}

export const standardLabel=(code?:string)=>code==="LOINC-UNMAPPED"?"LOINC 未映射":code?"LOINC "+code:"";

export function label(i:Item){
  const name=i.name||({"2345-7":"葡萄糖","2160-0":"肌酐"} as Record<string,string>)[i.loinc];
  return [i.displayName||name,i.code,i.unit,i.specimen,i.method,i.profile&&"条件 "+i.profile.slice(0,6)].filter(Boolean).join(" · ");
}

export function StayNotice({options}:{options:StayOptions}){
  const {missingVisitType:n,stays,items}=options;
  const notice=n?<div className="sp-strip" role="status"><div>
    <strong className="sp-warn">就诊类型未明确 · 当前授权及复核范围内有 {count(n)} 次就诊无法按住院取数。</strong>
    <p>可先用「通用筛选」查询。请联系接入人员核对 HIS 就诊类型。确认住院后，院内增量接入可用「住院时点模板」补录入出院及 LIS 采样时刻，再提交复核。</p>
  </div></div>:null;
  if(items.length)return notice;
  return <section className="sp-box sp-stack">
    {notice}
    {(!n||!!stays)&&<p>当前复核和授权范围内没有可筛选的住院数值检验。可改用通用筛选。</p>}
  </section>;
}

function explanation(r:Decision,pick:PickMethod){
  if(r.reason==="otherMet"&&pick==="first")return "首次未达标，后续有符合值";
  if(r.reason==="meets"&&pick==="any")return count(r.hits)+" 条符合条件";
  return reasons[r.reason];
}

function selected(r:Decision){
  return r.chosen?r.chosen.value+" "+r.chosen.unit:r.hits?count(r.hits)+" 条符合":"—";
}

function StayDetail({criteria,detail,go,close,same}:{criteria:Criteria;detail:Detail;go:(page:number)=>void;close:()=>void;same?:()=>void}){
  const r=detail.stay;
  const alt=r.alternative;
  const {pick,window}=criteria.encounter!;
  const timed=window!=="linked"||pick==="first"||pick==="last";
  return <WorkDrawer title="住院入组依据" close={close}>
    <div className="st-evidence sp-stack">
      <div><p>{r.personId}　·　{r.episodeId}</p>
        <h3 className={"st-"+r.group}>{groups[r.group]}　{selected(r)}</h3>
        <strong>{explanation(r,pick)}</strong>
        <p>{describe(criteria)}</p></div>
      {alt&&<div className="st-alt">
        <strong>对照 · {picks[alt.pick]}　{groups[alt.group]}　{selected(alt)}</strong>
        <p>{alt.chosen?.seconds!=null&&"入院 "+relative(alt.chosen.seconds)+" · "}{explanation(alt,alt.pick)}</p>
      </div>}
      <div className="st-info">
        <b>{r.records} 条同项记录　{r.valid} 条有效　{r.hits} 条命中</b>
        {timed?<p>以入院为 0，按检验记录时间（时:分:秒）排列。负值表示入院前。没有精确时间的记录单独标明。</p>:
          <p>仅按住院关联判断，列出平移后的研究日期。日期不代表同日的先后顺序。</p>}
      </div>
      {!detail.total&&<p>在批准的范围内未找到本次住院的同项检验。</p>}
      <div>{detail.rows.map((x,i)=><div className={"st-observation "+x.why} key={i}>
        <div><strong>{timed?relative(x.seconds):x.date}</strong>
          <small>{timed&&x.date+" · "}研究日期</small></div>
        <div><b>{x.value??"—"} {x.unit}</b><small>{standardLabel(x.loinc)}</small></div>
        <div>{x.why==="chosen"&&alt?"当前采用":evidence[x.why]}{x.compared&&<b className="st-compared">对照采用</b>}{x.meets!=null&&<small>{x.meets?"符合数值条件":"不符合数值条件"}</small>}</div>
      </div>)}</div>
      <Pager {...detail} go={go}/>
      {timed&&<p>{detail.rows.some(r=>r.clock==="labevents")&&"MIMIC-IV 按原表 admittime、dischtime 和 charttime 核对。"}
        {detail.rows.some(r=>r.clock==="LIS")&&"按已核对的 HIS 入出院时间与 LIS 检验时间计算。"}
        {detail.rows.some(r=>r.clock==="增量")&&"按增量回执核对入出院和采样时刻。"}
        仅有日期或无法对回原件的检验不推算时间。</p>}
      {same&&<button className="btn" onClick={same}>查看这位患者的全部候选住院</button>}
    </div>
  </WorkDrawer>;
}

export function Members({list}:{list:Cohort}){
  const {p,run}=useFlow();
  const [detail,inspect]=useState<Detail>();
  function open(episodeId:string,page=1){
    void run(async()=>inspect(await api.projects<Detail>("participants",{
      cohortId:list.id,projectId:p.id,token:p.token,episodeId,page,size:12,
    })));
  }
  return <>
    <Contents id={list.id} participants={p} evidence={list.criteria.encounter?open:undefined}/>
    {detail&&<StayDetail criteria={list.criteria} detail={detail} go={page=>open(detail.stay.episodeId,page)} close={()=>inspect(undefined)}/>}
  </>;
}

function Decisions({result,filter,query,inspect}:{result:Trial;filter:Filter;query:(f:Filter,page?:number)=>void;inspect:(r:Stay)=>void}){
  const {screening:s,page:p,comparison:c}=result;
  const pick=result.criteria.encounter!.pick;
  const why=(reason:string)=>reason==="otherMet"&&pick==="first"?"首次不符合，后续符合":reasons[reason];
  const diff=s.reasons.otherMet;
  return <section aria-label="住院筛选结果" className="sp-stack st-results">
    <div className="sp-between"><h2>入组结果</h2>
      <span>同项 {count(s.records)} 条　有效 {count(s.valid)} 条　命中 <b>{count(result.hits)}</b> 条</span></div>
    <div className="st-counts">
      {([undefined,"included","excluded","unknown"] as const).map(k=>{
        const value=k?s.groups[k]:s;
        return <button key={k||"all"} aria-pressed={!filter.side&&!filter.removed&&filter.group===k} className={"st-"+(k||"all")} onClick={()=>query({group:k,compare:c?.pick})}>
          <span>{k?groups[k]:"全部候选"}</span><strong>{count(value.events)} <small>次住院</small></strong>
          <small>{count(value.patients)} 位患者</small>
        </button>;
      })}
    </div>
    <div className="st-hint">
      <details><summary>逐步查看入组过程　{[s.events,...s.steps.map(r=>r.events)].map(count).join(" → ")} 次住院</summary>
        <div className="st-steps">
          <div><b>全部候选</b><span>{count(s.events)} 次 · {count(s.patients)} 人</span></div>
          {s.steps.map(r=><div key={r.step}><b>{stages[r.step]}</b>
            <span>剩 {count(r.events)} 次 · {count(r.patients)} 人</span>
            {r.removed>0&&<button className="btn-link" onClick={()=>query({removed:r.step})}>查看减少的 {count(r.removed)} 次 ›</button>}
          </div>)}
        </div>
      </details>
      {!!diff&&<button className="btn-link" onClick={()=>query({group:"excluded",reason:"otherMet"})}>
        {count(diff)} 次住院{why("otherMet")}　查看差异 ›</button>}
      <p>同一患者的多次住院分别判断，各组患者可能重叠。下方筛选只用于核对，不改变入组名单。</p>
    </div>
    <div className="st-compare">
      <div className="sp-row"><label>对比取值　<select aria-label="对照方法" value={c?.pick||""}
        onChange={e=>query(e.target.value?{compare:e.target.value as PickMethod}:{})}>
        <option value="">不对比</option>
        {Object.entries(picks).filter(([k])=>k!==pick).map(([k,v])=><option key={k} value={k}>{v}</option>)}
      </select></label>
      {c&&<strong>{picks[pick]} {count(result.events)} 次，对照 {picks[c.pick]} {count(c.both+c.other)} 次，入组不同 {count(c.current+c.other)} 次</strong>}</div>
      {c&&<>
        <div className="st-sides">{(["current","both","other","neither"] as const).map((side,i)=>
          <button key={side} aria-pressed={filter.side===side} className="btn btn-sm" onClick={()=>query({compare:c.pick,side:filter.side===side?undefined:side})}>
            {["仅当前入组","两者都入组","仅对照入组","都未入组"][i]}　{count(c[side])} 次
          </button>)}</div>
        <p>只改变取值顺序，按同一次住院比对。未入组含证据不足。保存名单仍采用当前的「{picks[pick]}」。</p>
      </>}
    </div>
    <div className="st-filters">
      {filter.removed?<strong>{stages[filter.removed]} · 本步未纳入</strong>:<select aria-label="按判定原因筛选" value={filter.reason||""} onChange={e=>query({...filter,reason:e.target.value})}>
        <option value="">全部判定原因</option>
        {Object.entries(s.reasons).filter(([k])=>!filter.group||(k==="meets"?"included":k==="otherMet"||k==="noneMet"?"excluded":"unknown")===filter.group)
          .map(([k,n])=><option value={k} key={k}>{why(k)} · {count(n)} 次</option>)}
      </select>}
      <form key={JSON.stringify(filter)} onSubmit={e=>{
        e.preventDefault();query({...filter,search:String(new FormData(e.currentTarget).get("search")).trim()});
      }}>
        <input name="search" type="search" aria-label="查找候选住院" maxLength={80} defaultValue={filter.search||""} placeholder="患者或事件代号"/>
        <button className="btn btn-sm">查找</button>
      </form>
      {(filter.removed||filter.reason||filter.group||filter.search||filter.side)&&<button className="btn-link" onClick={()=>query({compare:c?.pick})}>清除筛选</button>}
      <span>{count(p.total)} 次住院</span>
    </div>
    <div>
      <div className="st-record st-columns"><span>事件 / 患者代号</span><span>判定</span><span>{pick==="any"?"符合记录":picks[pick]}</span><span>判定依据</span><span>明细</span></div>
      {p.rows.map(r=><button key={r.episodeId} className="st-record" onClick={()=>inspect(r)}>
        <span>{r.episodeId}<small>{r.personId}</small></span>
        <span className={"st-"+r.group}>{groups[r.group]}</span>
        <span>{selected(r)}{r.chosen&&<small>{r.chosen.seconds==null?r.chosen.date:"入院 "+relative(r.chosen.seconds)}</small>}</span>
        <span>{explanation(r,pick)}{r.alternative?<small>对照 · {groups[r.alternative.group]}　{selected(r.alternative)}</small>:<small>同项 {r.records} 条 · 有效 {r.valid} 条</small>}</span>
        <span>看依据 ›</span>
      </button>)}
      {!p.total&&<p className="st-empty">这一范围没有住院记录。请调整条件或清除筛选。</p>}
    </div>
    <Pager {...p} go={page=>query(filter,page)}/>
  </section>;
}

export function StayCohort({select}:{select:(id:string)=>void}){
  const {p,s,run}=useFlow();
  const [catalog,load]=useState<StayOptions>();
  const [error,warn]=useState("");
  const [retry,refresh]=useState(0);
  const [code,choose]=useState("");
  const [search,find]=useState("");
  const [from,min]=useState("");
  const [to,max]=useState("");
  const [spec,configure]=useState(initial);
  const [dates,limit]=useState({start:"",end:""});
  const [result,show]=useState<Trial>();
  const [filter,narrow]=useState<Filter>({});
  const [detail,inspect]=useState<Detail>();
  const [saved,remember]=useState("");
  const base={projectId:p.id,token:p.token};
  useEffect(()=>{
    let active=true;
    warn("");
    api.projects<StayOptions>("preview-cohort",{projectId:p.id,token:p.token,view:"items"})
      .then(v=>{if(active)load(v);}).catch(e=>{if(active)warn(errorMessage(e));});
    return ()=>{active=false;};
  },[p.id,p.token,retry]);
  const options=catalog?.items||[];
  const id=(i:Item)=>i.profile||JSON.stringify([i.code,i.unit]);
  const item=options.find(i=>id(i)===code);
  const sample=options.find(i=>!i.profile&&i.code==="50931"&&i.unit==="mg/dL"&&i.loinc==="2345-7");
  const lists=s.cohorts.filter(c=>c.valid&&c.criteria.encounter);
  const criteria:Criteria={domain:"labs",...dates,code:item?.code,unit:item?.unit,profile:item?.profile,encounter:spec,
    ...from!==""&&{minimum:Number(from)},...to!==""&&{maximum:Number(to)}};
  function reset(){show(undefined);narrow({});remember("");}
  function query(next:Filter,page=1,rule=criteria){
    void run(async()=>{
      const data=await api.projects<Trial>("preview-cohort",{...base,criteria:rule,...next,page,size:8,preview:result?.preview});
      show(data);narrow(next);
    });
  }
  function apply(c:Criteria){
    if(!c.encounter)return;
    const next={domain:"labs",start:c.start,end:c.end,code:c.code,unit:c.unit,profile:c.profile,minimum:c.minimum,maximum:c.maximum,encounter:c.encounter};
    limit({start:c.start,end:c.end});
    reset();find("");choose(c.profile||JSON.stringify([c.code,c.unit]));configure(c.encounter);
    min(String(c.minimum??""));max(String(c.maximum??""));
    void run(async()=>show(await api.projects<Trial>("preview-cohort",{...base,criteria:next,size:8})));
  }
  function open(r:Stay,page=1){
    void run(async()=>{
      const d=await api.projects<{page:Detail}>("preview-cohort",{...base,criteria,preview:result?.preview,episodeId:r.episodeId,...filter,page,size:12});
      inspect(d.page);
    });
  }
  if(!catalog)return <section className="sp-box">{error?<div role="alert">{error} <button className="btn" onClick={()=>refresh(retry+1)}>重试</button></div>:
    <span role="status">正在读取获批检验项目…</span>}</section>;
  const notice=<StayNotice options={catalog}/>;
  if(!catalog.stays||!options.length)return notice;
  const valid=item&&(from!==""||to!=="")&&(from===""||to===""||Number(from)<=Number(to));
  const hours=spec.window==="hours";
  const dateOnly=spec.window==="linked"&&spec.pick==="any";
  return <section className="sp-box sp-stack st" aria-label="按住院筛选">
    <div className="sp-between"><div><h2>1　按住院筛选研究队列</h2>
      <p>当前可评估 {count(catalog.stays)} 次住院 · {count(options.length)} 组检验条件。不同单位、标本、方法和来源分开取值。</p></div>
      <div className="sp-row">
        {lists.length>0&&<select aria-label="复用已保存的住院条件" value="" onChange={e=>{
          const choice=lists.find(c=>c.id===e.target.value);if(choice)apply(choice.criteria);
        }}><option value="">复用名单条件</option>{lists.map(c=><option key={c.id} value={c.id}>{c.name}</option>)}</select>}
        {sample&&<button className="btn btn-sm" onClick={()=>apply({domain:"labs",start:"",end:"",code:sample.code,unit:sample.unit,minimum:120,encounter:initial})}>试算葡萄糖示例</button>}
      </div>
    </div>
    {notice}
    <form className="sp-stack" onChange={reset} onSubmit={e=>{e.preventDefault();if(valid)query({});}}>
      <div className="st-form">
        <label>检验项目<input type="search" placeholder="编码、名称或 LOINC" value={search} maxLength={80} onChange={e=>{find(e.target.value);choose("");}}/></label>
        <label>来源编码与单位<select required value={code} onChange={e=>choose(e.target.value)}>
          <option value="">请选择项目</option>
          {options.filter(i=>(label(i)+" "+i.name+" "+i.loinc).toLowerCase().includes(search.trim().toLowerCase()))
            .map(i=><option key={id(i)} value={id(i)}>{label(i)} · {count(i.count)} 条</option>)}
        </select></label>
        <label>下限（含）<input type="number" step="any" value={from} onChange={e=>min(e.target.value)} placeholder="≥"/></label>
        <label>上限（含）<input type="number" step="any" value={to} onChange={e=>max(e.target.value)} placeholder="≤"/></label>
      </div>
      <div className="st-form">
        <label>取值方式<select value={spec.pick} onChange={e=>configure({...spec,pick:e.target.value as Encounter["pick"]})}>
          {Object.entries(picks).map(([k,v])=><option key={k} value={k}>{v}</option>)}
        </select></label>
        <label>检验时间窗<select value={spec.window} onChange={e=>{
          const window=e.target.value as Encounter["window"];
          configure(window==="hours"?{...initial,pick:spec.pick}:{window,pick:spec.pick});
        }}>{Object.entries(windows).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
        {hours&&<>
          <label>起始小时（含）<input required type="number" min="0" max="8759" value={spec.fromHour??""}
            onChange={e=>configure({...spec,fromHour:e.target.value===""?undefined:Number(e.target.value)})}/></label>
          <label>结束小时（不含）<input required type="number" min={(spec.fromHour??0)+1} max="8760" value={spec.toHour??""}
            onChange={e=>configure({...spec,toHour:e.target.value===""?undefined:Number(e.target.value)})}/></label>
        </>}
      </div>
      <div className="sp-between st-definition"><div>
        {(dates.start||dates.end)&&<button type="button" className="btn-link" onClick={()=>{limit({start:"",end:""});reset();}}>清除名单中的检验日期限制</button>}
        <strong>{valid?describe(criteria):"选择检验项目，至少填写一个数值界限"}</strong>
        <p>{spec.window==="linked"?"仅按住院关联，可能包含入院前、出院后记录。":"仅含实际住院期间。"}
          {spec.pick==="any"?"任一有效值符合即入组，保留所有命中记录。":"先选"+picks[spec.pick]+"，再判断数值。并列无法唯一选定时列为证据不足。"}
          {!dateOnly&&"不以日期推算小时。"}</p>
        {from!==""&&to!==""&&Number(from)>Number(to)&&<p role="alert">下限不能超过上限。</p>}
        {sample&&item===sample&&from==="120"&&<p>示例阈值仅用于软件验证，无诊断含义。</p>}
      </div><button className="btn btn-primary" disabled={!valid}>预览住院队列</button></div>
    </form>
    {result&&<>
      <Decisions result={result} filter={filter} query={query} inspect={open}/>
      {saved?<div className="sp-strip">名单已保存。请在第 2 步确认需要交付的记录和字段。</div>:
      <form key={result.preview} className="sp-row sp-divider" onSubmit={e=>{
        e.preventDefault();
        const name=new FormData(e.currentTarget).get("name");
        void run(async()=>{
          const list=await api.projects<Cohort>("cohort",{...base,criteria,name,preview:result.preview});
          select(list.id);remember(list.id);
        },"已保存符合条件的住院名单，尚未提取明细");
      }}>
        <label className="sp-grow">住院名单名称<input name="name" required maxLength={80} placeholder="给这次筛选命名"/></label>
        <button disabled={!result.events} className="btn btn-primary">保存全部符合的 {count(result.events)} 次住院</button>
      </form>}
    </>}
    {detail&&result&&<StayDetail criteria={result.criteria} detail={detail} go={page=>open(detail.stay,page)} close={()=>inspect(undefined)}
      same={()=>{inspect(undefined);query({search:detail.stay.personId});}}/>}
  </section>;
}
