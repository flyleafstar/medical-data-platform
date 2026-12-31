import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { Pager } from "../components/RecordBrowser";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import { count, type Paged } from "../types/batches";
import { stageBody, useStage } from "./StageScope";
import type { Space } from "./model";

type Props={governanceId?:string;batchId?:string;personId?:string;sourceName?:(batchId:string)=>string|undefined;refresh?:number};
type Result={ref:string;personId:string;batchId:string;table?:number;line:number;label:string;decisionId:number;
  reviewed:string;name?:string;code?:string;value?:number;concept?:string;unit?:string;date?:string};
type Page=Paged<Result>&{patients:number};

export function canSeePatientLabs(space?:Space){
  const scope=space?.scope,labs=scope?.fields.labs;
  return !!(space?.available&&["OWNER","GOVERN","REVIEW"].includes(space.duty)
    &&labs?.includes("personId")&&labs.some(f=>["localCode","localItemName","unitStd","valueAsNumber","valueAsConcept"].includes(f))
    &&!scope?.department&&!scope?.start&&!scope?.end);
}

export function PatientLabs(props:Props){
  const {board,activeTenant,refreshTrigger}=usePlatform();
  if(!canSeePatientLabs(board?.space))return null;
  return <PatientLabList refresh={refreshTrigger} sourceName={id=>board?.assets.find(a=>a.id===id)?.name}
    key={[activeTenant.tenantId,board?.version,props.governanceId,props.batchId,props.personId].join("|")} {...props}/>;
}

export function PatientLabList(props:Props){
  return <List key={[api.getTenantId(),props.governanceId,props.batchId,props.personId].join("|")} {...props}/>;
}

function List({governanceId,batchId,personId,sourceName,refresh}:Props){
  const [focus,select]=useState(personId),[text,write]=useState(""),[query,search]=useState("");
  const [page,go]=useState(1),[data,show]=useState<Page>(),[error,warn]=useState("");
  const scope=useStage();
  const [attempt,retry]=useState(0);
  useEffect(()=>{
    const ctrl=new AbortController();
    show(undefined);warn("");
    api.data<Page>("intake/inspect",{...stageBody(scope),view:"patientLabs",governanceId,batchId:batchId||undefined,personId:focus,query,page,size:10},ctrl.signal)
      .then(p=>{if(!ctrl.signal.aborted)show(p);})
      .catch(e=>{if(!ctrl.signal.aborted)warn(errorMessage(e));});
    return ()=>ctrl.abort();
  },[scope,governanceId,batchId,focus,query,page,refresh,attempt]);
  function reset(id?:string){select(id);write("");search("");go(1);}
  if(personId&&data&&!data.total&&!query)return null;
  return <section className="sp-box sp-stack" aria-label="仅关联患者的检验" style={{overflowWrap:"anywhere"}}>
    <div className="sp-between">
      <h2>仅关联患者的检验</h2>
      {data&&<span>{count(data.patients)} 人 · {count(data.total)} 条结果</span>}
    </div>
    <p>已独立复核，未确认就诊。此处结果不计入住院检验、入组或取数。补充就诊或更改患者归属后，系统会重新核对依据。</p>
    {focus&&<div className="sp-strip"><strong>{focus}</strong>
      {!personId&&<button className="btn-link" onClick={()=>reset()}>查看全部患者</button>}</div>}
    <form className="sp-row" onSubmit={e=>{e.preventDefault();search(text.trim());go(1);}}>
      <input className="sp-grow" type="search" maxLength={100} aria-label="检索患者级检验" value={text}
        placeholder={focus?"项目、结果或追溯号":"患者代号、项目、结果或追溯号"} onChange={e=>write(e.target.value)}/>
      <button className="btn btn-sm">检索</button>
      {query&&<button type="button" className="btn-link" onClick={()=>reset(focus)}>清除筛选</button>}
    </form>
    {error?<div role="alert">{error} <button type="button" className="btn-link" onClick={()=>retry(n=>n+1)}>重试</button></div>:!data?<p role="status">正在核对归属与复核记录…</p>:
      !data.total?<p role="status">当前范围内没有符合条件的患者级检验。</p>:<>
        {data.rows.map(r=><div className="sp-divider" key={r.ref}>
          <div className="sp-between">
            <strong>{r.name||"检验项目"} {r.code}　{r.value??r.concept??"结果未展示"} {r.unit}</strong>
            {!focus&&<button className="btn-link" onClick={()=>reset(r.personId)}>{r.personId} · 患者明细 →</button>}
          </div>
          <p>{r.date&&"平移日期 "+r.date+"　"}{r.label}</p>
          <details><summary>记录追溯 · 复核单 #{r.decisionId}</summary>
            <p>接入批次　{sourceName?.(r.batchId)||"批次"} · {r.batchId}</p>
            <p>原表位置　{r.table!=null&&"第 "+r.table+" 张表 · "}第 {r.line} 行　追溯号 {r.ref}</p>
            <p>复核通过　{r.reviewed} · 仅关联患者 {r.personId}</p>
          </details>
        </div>)}
        <Pager {...data} go={go}/>
      </>}
  </section>;
}
