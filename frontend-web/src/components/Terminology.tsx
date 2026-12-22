import { useEffect, useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { Pager } from "./RecordBrowser";

type Edition = {id:string; system:string; version:string; issuer:string; source:string; domain:string; sha256:string; count:number; available:boolean; validFrom:string; validUntil:string};
const status:Record<string,string> = {REFERENCE:"仅查阅", RETIRED:"停用", PAIRED:"组合编码 · 仅查阅", SUPPLEMENT:"附加码 · 仅查阅"};
type Item = {code:string; additional:string; note:string; replacedBy:string; name:string; english:string; status:string; specimen:string; method:string; unit:string};
type Result = {items:Item[]; total:number; edition:Edition};
export type DictionaryValue = {
  editionId:string; sha256:string; reviewHash?:string; issuer:string; stdCode:string; stdName:string; version:string;
  standardUnit:string; specimen:string; method:string;
};

export function Evidence({value}: {value:Partial<DictionaryValue>}) {
  if(!value.editionId) return null;
  return <p className="rb-evidence">已核词库 · {value.issuer} · {value.editionId}
    <small>{[value.specimen,value.method,value.standardUnit].filter(Boolean).join(" · ")}</small>
    <small title={value.sha256}>文件指纹 {value.sha256?.slice(0,16)}…</small>
    {value.reviewHash && <small title={value.reviewHash}>核对表指纹 {value.reviewHash.slice(0,16)}…</small>}</p>;
}

export function Terminology({domain, initial="", pick}: {
  domain?:string; initial?:string; pick?:(value:DictionaryValue)=>void;
}) {
  const [list,setList] = useState<Edition[]>();
  const [id,setId] = useState("");
  const [query,setQuery] = useState(initial);
  const [page,setPage] = useState(1);
  const [result,setResult] = useState<Result>();
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  useEffect(()=>{
    let live = true;
    void api.data<Edition[]>("standards/editions").then(items=>{
      if(!live) return;
      const choices = items.filter(e=>!domain || e.available && e.domain===domain);
      setList(choices);
      setId(choices[0]?.id ?? "");
    }).catch(e=>{if(live)setError(errorMessage(e));});
    return ()=>{live=false;};
  },[domain]);

  async function search(next:number){
    setError(""); setResult(undefined); setBusy(true);
    try {
      setResult(await api.data<Result>("standards/search",{editionId:id,query,page:next}));
      setPage(next);
    } catch(e){setError(errorMessage(e));} finally {setBusy(false);}
  }
  const book = list?.find(x=>x.id===id);
  return <section className="rb">
    {error && <p role="alert" className="rb-warn">{error}</p>}
    {!list && !error && <p role="status">读取离线词库…</p>}
    {list?.length===0 && <p>尚未安装{domain?"此类型的":""}授权词表。可由管理员导入核验过的本地版本。</p>}
    {book && <>
      <form className="rb-form" onSubmit={e=>{e.preventDefault();void search(1);}}>
        <label>离线词库<select value={id} disabled={busy}
          onChange={e=>{setId(e.target.value);setResult(undefined);setError("");}}>
          {list?.map(x=><option key={x.id} value={x.id}>{x.system} · {x.version} · {x.issuer}</option>)}
        </select></label>
        {book.source==="院方核验文件" ? <small>院方核验文件</small> : book.system.endsWith("-CN") &&
          <small className="rb-warn">公开历史版本 · 映射前请确认本院采用的版本。组合码和附加码不能单独选用。</small>}
        <details className="rb-help"><summary>{book.count.toLocaleString()} 条 · {book.available?"可复核映射":"仅查阅"} · 来源与指纹</summary>
          {(book.validFrom||book.validUntil) && <p>适用期　{book.validFrom||"未指定"} 至 {book.validUntil||"未指定"}</p>}
          <p>{book.issuer} · {book.id}<small>SHA-256　{book.sha256}</small></p>
          {book.issuer==="WHO" && <small>International Classification of Diseases, Eleventh Revision (ICD-11),
            World Health Organization (WHO) 2019/2021 · <a href="https://icd.who.int/browse11" target="_blank" rel="noreferrer">WHO</a>
            {" · "}<a href="https://icd.who.int/icdapi/docs2/license/" target="_blank" rel="noreferrer">CC BY-ND 3.0 IGO</a></small>}
        </details>
        <div className="rb-links">
          <input type="search" value={query} maxLength={80} required aria-label="检索医学术语" placeholder="编码或名称"
            disabled={busy} onChange={e=>{setQuery(e.target.value);setResult(undefined);}}/>
          <button className="btn btn-primary" disabled={busy || !query.trim()}>{busy?"查询中…":"查词"}</button>
        </div>
      </form>
      {result && <>
        <div className="rb-line">{result.total ? "匹配 "+result.total.toLocaleString()+" 条" : "该版本未找到匹配项"}
          <Pager page={page} size={20} total={result.total} go={n=>void search(n)}/></div>
        {result.items.map(row=><div className="rb-history" key={row.code}>
          <div className="rb-links"><strong>{row.code}</strong>
            {pick && row.status==="ACTIVE" && <button className="btn-link" onClick={()=>pick({
              stdName:row.name, stdCode:row.code, version:book.version, editionId:id, issuer:book.issuer,
              sha256:result.edition.sha256, specimen:row.specimen, method:row.method, standardUnit:row.unit,
            })}>选用此码</button>}
            {row.status!=="ACTIVE" && <small>{status[row.status] ?? row.status}</small>}
          </div>
          {row.additional && <small>附加编码　{row.additional}</small>}
          {row.name}{row.note && <small>{row.note}</small>}{row.replacedBy && <small className="rb-warn">替代码 {row.replacedBy} · 请重新查词核对</small>}
          <small>{row.english}</small>
          <small>{[row.specimen,row.method,row.unit].filter(Boolean).join(" · ")}</small>
        </div>)}
      </>}
    </>}
  </section>;
}
