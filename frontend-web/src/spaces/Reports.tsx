import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { errorMessage } from "../pilot/api";
import { count } from "../types/batches";
import { ImagePreview, type Exam } from "./ImageBrowser";
import { ImageReport, type Reading } from "./ImageReport";
import { overview } from "./model";
import { withStage } from "./StagePicker";
import { stageBody, useStage } from "./StageScope";
import { reportLabels, type Domain } from "./reportLink";
import "../styles/reports.css";

type Lab={
  item:string; localCode?:string; localItemName?:string; displayName?:string; loincCode?:string; loincStdName?:string;
  valueAsConcept?:string; displayValue?:string; valueAsNumber?:number; withheld?:boolean; unitStd?:string; abnormalFlag?:string; flagSource?:"range"|"source";
  measureTimeShifted?:string; clock?:string; specimen?:string; method?:string;
  rangeLow?:number; rangeHigh?:number; reference?:string; source?:string; line?:number; revision?:string; edition?:string;
};
type Summary={
  id:string; person:string; episode:string; independent:boolean; date:string; batch:string; title:string; kind:string;
  count:number; abnormal?:number; clock?:string; pixels:boolean; status:string;
};
type Sheet=Summary & Reading & {
  labs?:Lab[]; exam?:Exam; initialSeries?:string; patientGender?:string; patientAgeBand?:string; deptName?:string; issuedClock?:string; offsetDays?:number;
};
type Loose={code?:string;name?:string;displayName?:string;value?:number|null;unit?:string;withheld?:boolean;batch:string;source:string;line:number;reason:string};
type Page={total:number;page:number;size:number;columns?:string[];textAllowed?:boolean};
type Results=Page & {rows:Summary[];counts:Record<string,number>;records:number;selected?:Sheet};
type Selection={domain:Domain;episodeId?:string;personId?:string;item?:string;filter?:string;query?:string;id?:string;page?:number};
const labels:Record<string,string>={report:"报告单",specimen:"按标本汇总",single:"单项结果",findings:"检查所见",index:"仅检查记录",
  document:"独立文书",abnormal:"含异常标记",linked:"报告与原片",text:"有正文"};
const flags:Record<string,string>={HIGH:"↑ 偏高",H:"↑ 偏高",LOW:"↓ 偏低",L:"↓ 偏低",NORMAL:"正常",ABNORMAL:"异常",CRITICAL_PANIC:"危急值"};
const patient=(s:Summary)=>s.independent?"独立资料 · 未串入病程":s.person||"患者代号未授权";
const date=(s:Summary)=>[s.date,s.clock].filter(Boolean).join(" ")||"未提供可见日期";
const sample=(r:Lab)=>[r.specimen,r.method].filter(Boolean).join(" · ");
const reference=(r:Lab)=>r.reference||(r.rangeLow!=null&&r.rangeHigh!=null?r.rangeLow+" – "+r.rangeHigh:
  r.rangeLow!=null?"下限 "+r.rangeLow:r.rangeHigh!=null?"上限 "+r.rangeHigh:"—");

function Measurements({labs,item,journey}:{labs:Lab[];item?:string;journey:(id:string)=>ReactNode}){
  const full=labs.some(r=>"rangeLow" in r||"rangeHigh" in r||r.reference);
  const flag=labs.some(r=>r.abnormalFlag);
  const standard=labs.some(r=>r.loincCode);
  const line=useRef<HTMLTableRowElement>(null);
  useEffect(()=>{line.current?.scrollIntoView({block:"nearest"});},[item]);
  return <>
    <div className="rp-scroll"><table className="rp-table">
      <thead><tr><th>检验项目</th><th>结果</th><th>单位</th>{full&&<th>参考范围</th>}{flag&&<th>标记</th>}{standard&&<th>LOINC</th>}<th>追溯</th></tr></thead>
      <tbody>{labs.map(r=>{
        const abnormal=r.abnormalFlag&&flags[r.abnormalFlag]&&r.abnormalFlag!=="NORMAL";
        return <tr key={r.item} data-focus={r.item===item} ref={r.item===item?line:null}>
          <td data-name="检验项目"><strong>{r.displayName||r.localItemName||r.localCode||r.loincCode||"未授权名称"}</strong>
            <small>{[(r.displayName||r.localItemName)&&r.localCode,sample(r)].filter(Boolean).join(" · ")}</small></td>
          <td data-name="结果" className={abnormal?"rp-flag":""}><b>{r.withheld?"已隐藏":r.displayValue||r.valueAsConcept||(r.valueAsNumber??"—")}</b></td>
          <td data-name="单位">{r.unitStd||"—"}</td>
          {full&&<td data-name="参考范围">{reference(r)}</td>}
          {flag&&<td data-name="标记" className={abnormal?"rp-flag":""}>{flags[r.abnormalFlag||""]||"—"}</td>}
          {standard&&<td data-name="LOINC">{r.loincCode==="LOINC-UNMAPPED"?"未映射":r.loincCode||"—"}</td>}
          <td data-name="追溯"><details><summary>依据</summary>
            <small>{[r.measureTimeShifted,r.clock].filter(Boolean).join(" ")}</small>
            <small>{r.source?"文件 "+r.source+" · 第 "+count(r.line!)+" 行":"原件行号未核实"}</small>
            {r.displayName&&r.localItemName&&<small>来源名称 {r.localItemName}</small>}
            {r.loincStdName&&r.loincStdName!==r.localItemName&&<small>{r.loincStdName}</small>}
            {r.flagSource&&<small>{r.flagSource==="source"?"标记来自原表":"标记由上下限比较得到"}</small>}
            {r.revision&&<small>映射修订 {r.revision} · {r.edition}</small>}{journey(r.item)}
          </details></td>
        </tr>;
      })}</tbody>
    </table></div>
    <p className="rp-foot">显示本单全部可见项目。日期已平移，空项表示来源未提供或当前范围不可见。{flag&&"展开依据可核对标记来源。"}</p>
  </>;
}

function Imaging({s,item,onSeries}:{s:Sheet;item?:string;onSeries:(id:string)=>void}){
  const exam=s.exam;
  if(!exam||!s.pixels)return <>
    <ImageReport data={s}/>
    <p className="rp-foot">{exam?"当前范围没有可查看的原片。":"该文书没有可核实的原片关联。"}</p>
  </>;
  return <>
    <div className="sp-between rp-film"><b>本次检查 · {exam.series.length} 个序列 · {count(exam.series.reduce((n,v)=>n+v.frames,0))} 帧</b>
      <small>原片仅供授权核对，像素可能含文字。</small></div>
    <ImagePreview exam={exam} initial={item} report={s} onSeries={onSeries} compact/>
  </>;
}

function Report({s,item,tenantId,history}:{s:Sheet;item?:string;tenantId:string;history?:()=>void}){
  const scope=useStage();
  const {state,search}=useLocation();
  const navigate=useNavigate();
  const series=s.exam?.series.find(v=>v.seriesKey===state?.scan)?.seriesKey||s.initialSeries||item;
  const pick=(scan:string)=>navigate({search},{replace:true,state:{...state,scan}});
  const journey=(measurement?:string)=>(s.person&&s.episode?<Link to={withStage(overview(tenantId,"browse"),scope)}
    state={{tenantId,patient:true,episode:s.episode,fromReport:true,
      measurement:measurement||s.labs?.find(r=>r.item===item)?.item||s.labs?.[0]?.item,
      reportItem:!s.labs?series||s.exam?.series[0]?.seriesKey||s.sections?.[0]?.doc:undefined}}>{measurement?"追溯病程":"患者 360° →"}</Link>:null);
  return <article className="rp-sheet" aria-label="脱敏报告详情">
    <div className="sp-between"><span className="rp-kind">{s.labs?"LIS":"PACS"} · {!s.labs&&s.kind==="report"?"影像报告":labels[s.kind]}</span>
      <small>{scope?.stage==="intake"?"接入记录 · 未判定":<span className={s.status==="PASS"?"":"rp-flag"}>{s.status==="PASS"?"质控通过":"质控阻断"}</span>}　{journey()}</small></div>
    <h2>{s.labs?(s.kind==="report"?s.title:
      s.kind==="specimen"?"同一标本检验结果":"检验单项结果"):s.title}</h2>
    <div className="rp-facts"><b>{patient(s)}</b>
      {history&&<button className="btn-link" onClick={history}>这位患者的历次报告</button>}
      <span>{s.date&&"平移后 "}{date(s)}</span>
      {s.episode&&<span>事件 {s.episode}</span>}
      {[s.patientGender,s.patientAgeBand,s.deptName].map((v,i)=>v&&v!=="未提供"&&<span key={i}>{v}</span>)}
      {s.issuedClock&&<span>同日出具 {s.issuedClock}</span>}{!!s.offsetDays&&<span>{s.offsetDays} 天后出具</span>}
    </div>
    {s.labs?<>
      <div className="sp-between rp-meta"><b>检验项目 {count(s.labs.length)} 项</b>{!!s.abnormal&&<span className="rp-flag">{s.abnormal} 项标记异常</span>}</div>
      {s.kind!=="report"&&<p className="rp-foot">{s.kind==="specimen"?"按来源标本号汇总，未提供签发报告号。":"缺少可核实的报告或标本分组依据，单独展示本项目。"}</p>}
      <Measurements labs={s.labs} item={item} journey={journey}/>
    </>:<Imaging s={s} item={series} onSeries={pick}/>}
    <footer className="rp-origin"><span>脱敏编号 {s.id}</span><span>接入批次 {s.batch}</span></footer>
  </article>;
}

function Unlinked({rows}:{rows:Loose[]}){
  return <div className="rp-scroll"><table className="rp-table">
    <thead><tr><th>检验项目</th><th>结果</th><th>单位</th><th>未关联原因</th><th>接入批次与原件</th></tr></thead>
    <tbody>{rows.map(r=><tr key={r.source+":"+r.line}>
      <td data-name="检验项目" title={r.displayName?r.name:undefined}><strong>{r.displayName||r.name||r.code||"—"}</strong>
        <small>{(r.displayName||r.name)&&r.code}</small></td>
      <td data-name="结果">{r.withheld?"文本已隐藏":r.value??"—"}</td><td data-name="单位">{r.unit||"—"}</td>
      <td data-name="未关联原因">{r.reason==="missing"?"缺少住院号":"未找到住院记录"}</td>
      <td data-name="来源">{r.source} · 第 {count(r.line)} 行<small>{r.batch}</small></td>
    </tr>)}</tbody>
  </table></div>;
}

type Input={domain:Domain;tenantId:string;version:number;batchId:string;revision:string};
export function Reports({domain,tenantId,version,batchId,revision}:Input){
  const loc=useLocation();
  const navigate=useNavigate();
  const active=loc.state?.tenantId===tenantId&&loc.state.report?.domain===domain;
  const selection:Selection=active?loc.state.report:{domain};
  const {query="",filter="",episodeId,personId,item}=selection;
  const loose=domain==="unlinked";
  const labs=domain==="labs";
  const body=JSON.stringify({...stageBody(useStage()),...selection,version,size:loose?25:12,...(batchId?{batchId}:{})});
  const key=JSON.stringify([tenantId,revision,body]);
  const [retry,again]=useState(0);
  const [result,load]=useState<{key:string;error?:string;data?:Results|(Page&{rows:Loose[]})}>();
  const data=result?.key===key?result.data:undefined;
  const error=result?.key===key?result.error:"";
  const detail=useRef<HTMLDivElement>(null);
  const entries=useRef<HTMLDivElement>(null);
  const moveToSheet=useRef(!!item);
  const fromDetail=active&&loc.state.fromDetail;
  useEffect(()=>{
    const request=new AbortController();
    const ready=api.getTenantId()===tenantId;
    if(ready)api.data<Results>("records/reports",JSON.parse(body),request.signal)
      .then(data=>{if(!request.signal.aborted)load({key,data});})
      .catch(e=>{if(!request.signal.aborted)load({key,error:errorMessage(e)});});
    else load({key,error:"当前项目已切换，请重新打开报告。"});
    return ()=>request.abort();
  },[key,body,tenantId,retry]);
  useEffect(()=>{
    const list=entries.current;
    const chosen=list?.querySelector<HTMLButtonElement>('[aria-pressed="true"]');
    if(list&&chosen)list.scrollTop=Math.max(0,chosen.offsetTop-(list.clientHeight-chosen.offsetHeight)/2);
    if(data&&moveToSheet.current){
      detail.current?.scrollIntoView({block:"start"});
      moveToSheet.current=false;
    }
  },[data]);
  function choose(next:Selection){
    navigate({search:loc.search},{replace:true,state:{tenantId,report:next,fromDetail}});
  }
  const criteria=loose?{domain,query}:{domain,query,filter,episodeId,personId};
  const res=data&&"counts" in data?data:undefined;
  const selected=res?.selected;
  const options=labs?["report","specimen","single","abnormal"]:["linked","report","findings","text","index","document"];
  const columns=data?.columns;
  const missing=columns&&labs?[
    !columns.includes("localItemName")&&"原表项目名称",
    !columns.includes("valueAsNumber")&&"数值结果",
    !columns.includes("valueAsConcept")&&"定性结果",
    (!columns.includes("valueAsNumber")||!columns.includes("valueAsConcept"))&&"数值比较式",
    !columns.includes("rangeLow")&&!columns.includes("rangeHigh")&&"参考范围",
    !columns.includes("abnormalFlag")&&"异常标记"
  ].filter(Boolean):[];
  const clear=()=>choose({domain});
  return <section className="sp-box rp-root" aria-label={reportLabels[domain]}>
    <div className="sp-between rp-tools">
      <div><h2>{reportLabels[domain]}{fromDetail&&<button className="btn-link" onClick={()=>navigate(-1)}>← 返回明细</button>}</h2>
        <small>{res?count(res.total)+(labs?" 组 · "+count(res.records)+" 个检验结果":" 条 · "+count(res.records)+" 个序列"):
          data?count(data.total)+" 条待核对":"按当前授权范围浏览"}</small></div>
      <form key={query} onSubmit={e=>{
        e.preventDefault();
        choose({...criteria,query:String(new FormData(e.currentTarget).get("term")||"").trim()});
      }}>
        <input type="search" name="term" aria-label="检索报告" maxLength={160} defaultValue={query} placeholder={loose?"项目编码、名称、单位或数值":labs?"检验名称、编码、患者或日期":"检查部位、模态、患者或报告内容"}/>
        <button className="btn btn-primary btn-sm">检索</button>
        <button type="reset" className="btn btn-sm" onClick={clear}>重置</button>
      </form>
    </div>
    {!!missing.length&&<p className="rp-hint">{!columns?.includes("localItemName")&&selected?.labs?.some(r=>r.displayName)&&"中文名来自已核实的公开编码字典。"}本项目未授权{missing.join("、")}。</p>}
    {labs&&query&&!!res?.total&&<p className="rp-foot">按整单检索，结果数包含匹配单内的全部可见检验。</p>}
    {episodeId&&<p className="rp-hint">已限定本次就诊　{episodeId}　<button className="btn-link" onClick={clear}>取消就诊限定</button></p>}
    {personId&&<p className="rp-hint">已限定患者　{personId}　{batchId&&"仅本批次　"}<button className="btn-link" onClick={clear}>取消患者限定</button></p>}
    {loose&&<p className="rp-hint">仅核对 MIMIC-IV 未关联的来源行。患者身份和原日期不展示，这些记录不进入检验单、患者病程或科研取数。</p>}
    {res&&<div className="rp-filters" role="group" aria-label="报告范围">
      {["",...options].map(k=>(!k||k===filter||!!res.counts[k])&&<button type="button" key={k} aria-pressed={k===filter}
        onClick={()=>choose({...criteria,filter:k})}>{k==="report"&&!labs?"分段报告":labels[k]||"全部"} {count(res.counts[k||"all"]||0)}</button>)}
    </div>}
    {error?<p role="alert">{error}　<button className="btn-link" onClick={()=>{load(undefined);again(n=>n+1);}}>重试</button>
      {"　"}<button className="btn-link" onClick={clear}>返回报告列表</button></p>:
      !data?<p role="status" className="rp-wait">正在核对原件与可见范围…</p>:!data.total?<p className="rp-wait">当前范围没有匹配记录。请检查筛选条件和接入批次。</p>:
      res?<div className="rp-grid">
        <div className="rp-list">
          <Pager {...res} go={page=>choose({...criteria,page})}/>
          <div className="rp-entries" ref={entries}>{res.rows.map(r=><button key={r.id} type="button" aria-pressed={r.id===res.selected?.id}
            onClick={()=>{
              if(window.matchMedia("(max-width:980px)").matches){
                if(r.id===res.selected?.id)detail.current?.scrollIntoView({block:"start"});
                else moveToSheet.current=true;
              }
              if(r.id!==res.selected?.id)choose({...criteria,id:r.id});
            }}>
            <span>{date(r)}<i>{labs?count(r.count)+" 项":r.pixels?res.textAllowed===false?"正文未授权":r.kind==="index"?"仅原片":"图文对照":labels[r.kind]}</i></span>
            <strong title={r.title}>{r.title}</strong><small>{patient(r)}{labs&&!!r.abnormal&&<em> · 异常 {r.abnormal}</em>}</small>
          </button>)}</div>
        </div>
        <div ref={detail} className="rp-detail">{selected&&<Report key={selected.id} s={{...selected,textAllowed:data.textAllowed}} item={item} tenantId={tenantId}
          history={selected.person&&!personId?()=>choose({domain,personId:selected.person,id:selected.id}):undefined}/>}</div>
      </div>:<>
        <Pager {...data} go={page=>choose({domain,query,page})}/>
        <Unlinked rows={data.rows as Loose[]}/>
      </>}
  </section>;
}

export function VisitLabs({tenantId,episode,version,item,locate}:{
  tenantId:string;episode:string;version:number;item?:string;locate:(id:string)=>void;
}){
  const [query,filter]=useState("");
  const [page,move]=useState(0);
  const [retry,again]=useState(0);
  const body=JSON.stringify({...stageBody(useStage()),domain:"labs",episodeId:episode,version,query,size:1,...(page?{page}:{item})});
  const [result,set]=useState<{key:string;data?:Results;error?:string}>();
  const key=tenantId+body+retry;
  const current=result?.key===key?result:undefined;
  useEffect(()=>{
    const req=new AbortController();
    if(api.getTenantId()!==tenantId){set({key,error:"数据范围已变化，请返回重新选择。"});return;}
    api.data<Results>("records/reports",JSON.parse(body),req.signal).then(data=>{
      if(req.signal.aborted)return;
      if(data.selected&&data.selected.episode!==episode)throw new Error("检验单与当前就诊不一致，请刷新。");
      set({key,data});
    }).catch(e=>{if(!req.signal.aborted)set({key,error:errorMessage(e)});});
    return ()=>req.abort();
  },[tenantId,episode,key,body]);
  const d=current?.data;
  const s=d?.selected;
  return <section className="jr-sheets" aria-label="本次就诊检验单">
    <div className="sp-between"><h2>本次就诊检验 · LIS</h2>
      <form className="sp-row" key={query} onSubmit={e=>{
        e.preventDefault();filter(String(new FormData(e.currentTarget).get("q")||"").trim());move(1);
      }}>
        <input name="q" type="search" defaultValue={query} maxLength={128} aria-label="查本次就诊检验" placeholder="检验项目、编码或日期"/>
        <button className="btn btn-sm">查本次</button>
        {query&&<button type="button" className="btn-link" onClick={()=>{filter("");move(0);}}>重置</button>}
      </form>
    </div>
    {current?.error?<p role="alert">{current.error} <button className="btn btn-sm" onClick={()=>again(x=>x+1)}>重试</button></p>:
    !d?<p role="status">正在核对本次就诊的报告和标本…</p>:
    !s?.labs?<p>{query?"没有符合条件的报告单。":"当前范围没有可按就诊关联的检验单。"}</p>:<>
      <div className="sp-between jr-pager">
        <div><b>{date(s)}</b>　{labels[s.kind]} · {s.count} 项</div>
        <div className="sp-row">
          <button className="btn btn-sm" disabled={d.page<=1} onClick={()=>move(d.page-1)}>上一单</button>
          <span>第 {d.page} / {count(d.total)} 组</span>
          <button className="btn btn-sm" disabled={d.page>=d.total} onClick={()=>move(d.page+1)}>下一单</button>
        </div>
      </div>
      <small>{s.kind==="report"?s.title:s.kind==="specimen"?"来源只提供标本号，按标本汇总。":"无可靠报告号或标本号，单独显示。"}　本次匹配 {count(d.records)} 个结果</small>
      <Measurements labs={s.labs} item={item} journey={id=><button className="btn-link" onClick={()=>locate(id)}>核对历次结果</button>}/>
      <div className="jr-origin"><span>脱敏编号 {s.id}</span><span>接入批次 {s.batch}</span></div>
    </>}
  </section>;
}
