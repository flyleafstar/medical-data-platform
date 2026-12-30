import { Link } from "react-router-dom";

const states = {UNVERIFIED:"未核实", DIFFERENCES:"待处理", MATCHED:"清单一致"};
const kinds = {issues:"全部差异", missing:"缺漏", extra:"多出", changed:"变更", withdrawn:"来源撤回", pending:"待补序号", matched:"已匹配"};
const domains = {HIS:"HIS 就诊", LIS:"LIS 检验", EVENT:"EVENT 病程事件"};
type Domain = keyof typeof domains;
type Kind = keyof typeof kinds;
type Totals = Record<"expected"|"received"|"missing"|"extra"|"changed"|"withdrawn"|"matched"|"localWithdrawn",number|null>;

export type Coverage = {
  source:string; time:string; watermark:number; sourceEnd?:string; manifestEnd?:string;
  status:keyof typeof states; pending?:number; reason?:string; alert?:string; counts:Partial<Record<Domain,Totals>>;
  page:number; size:number; total:number; issues:number|null; kind:Kind; domain:Domain|"all";
  rows:{domain:Domain; ref:string; kind:Kind; sourceOp?:string; sourceSeq?:string; localSeq?:string;
    action?:"RESTORE"|"PULL"|"VERIFY"; batchId?:string}[];
};

type Props = {
  report:Coverage; query:string; busy:boolean; needFile:boolean;
  load:(kind:string,domain:string,page?:number)=>void;
  preview:(seq?:string)=>void;
};

export function FeedCoverage({report:r,query,busy,needFile,load,preview}:Props){
  const verified = r.status!=="UNVERIFIED";
  const available=(Object.keys(domains) as Domain[]).filter(d=>r.counts[d]);
  return <>
    <div className="rb-line" role="status">
      <strong className={r.status==="MATCHED"?"":"rb-warn"}>{states[r.status]}{verified && " · "+r.issues+" 条差异"}</strong>
      <span>本地断点 #{r.watermark}</span>
      {r.sourceEnd && <span>来源进度 #{r.sourceEnd}</span>}
      {r.manifestEnd && <span>清单进度 #{r.manifestEnd}</span>}
      <small>{r.time}</small>
    </div>
    {!!r.pending && <p className="rb-line rb-warn">清单中有 {r.pending} 条尚无变更序号。请在来源追加连续序号后重试。</p>}
    {r.reason && <p className="rb-line rb-note">{r.reason}</p>}
    {r.alert && <p className="rb-line rb-warn" role="alert">{r.alert}</p>}
    <div className="table-wrap"><table aria-label="来源覆盖" className="data-table rb-table">
      <thead><tr><th>业务域</th><th>应收</th><th>实收</th><th>缺漏</th><th>多出</th><th>变更</th><th>来源撤回</th><th>本地撤回</th></tr></thead>
      <tbody>{available.map(d=>{
        const c=r.counts[d]!;
        return <tr key={d}>
          <td data-field="业务域">{domains[d]}</td>
          <td data-field="应收">{c.expected??"—"}</td><td data-field="实收">{c.received}</td>
          {(["missing","extra","changed","withdrawn"] as const).map(k=>
            <td key={k} data-field={kinds[k]}>{c[k]?<button type="button" className="btn-link"
              aria-label={domains[d]+kinds[k]+" "+c[k]} disabled={busy} onClick={()=>load(k,d)}>{c[k]}</button>:c[k]??"—"}</td>)}
          <td data-field="本地撤回">{c.localWithdrawn}</td>
        </tr>;
      })}</tbody>
    </table></div>
    {verified && <>
      <div className="rb-line rb-search">
        <select value={r.domain} aria-label="对账业务域" disabled={busy} onChange={e=>load(r.kind,e.target.value)}>
          <option value="all">全部业务域</option>{available.map(d=><option key={d} value={d}>{domains[d]}</option>)}
        </select>
        <select value={r.kind} aria-label="对账明细" disabled={busy} onChange={e=>load(e.target.value,r.domain)}>
          {Object.entries(kinds).map(([key,label])=><option key={key} value={key}>{label}</option>)}
        </select>
        <span>{r.total} 条</span>
        {r.total>r.size && <>
          <button className="btn btn-sm" disabled={busy||r.page===1} onClick={()=>load(r.kind,r.domain,r.page-1)}>上一页</button>
          <span>{r.page} / {Math.ceil(r.total/r.size)}</span>
          <button className="btn btn-sm" disabled={busy||r.page*r.size>=r.total} onClick={()=>load(r.kind,r.domain,r.page+1)}>下一页</button>
        </>}
      </div>
      {r.rows.length>0 && <div className="table-wrap"><table aria-label="来源对账明细" className="data-table rb-table">
        <thead><tr><th>业务域</th><th>键摘要</th><th>清单序号</th><th>本地序号</th><th>核对结果</th><th>处理</th></tr></thead>
        <tbody>{r.rows.map(row=><tr key={row.ref}>
          <td data-field="业务域">{domains[row.domain]}</td><td data-field="键摘要" className="mono">{row.ref}</td>
          <td data-field="清单序号">{row.sourceSeq?"#"+row.sourceSeq:"—"}{row.sourceOp==="DELETE" && " · 撤回"}</td>
          <td data-field="本地序号">{row.localSeq?"#"+row.localSeq:"—"}</td>
          <td data-field="核对结果">{kinds[row.kind]}{row.batchId && <> · <Link reloadDocument
            to={"/ingestion"+query+"&batchId="+row.batchId}>原批次</Link></>}</td>
          <td data-field="处理">{row.action==="VERIFY"?"请核对来源":!row.action?"—":
            <button className="btn-link" disabled={busy||needFile} onClick={()=>preview(row.action==="RESTORE"?row.sourceSeq:undefined)}>
              {row.action==="RESTORE"?"预检原行补采":"从断点预检"}</button>}</td>
        </tr>)}</tbody>
      </table></div>}
      {needFile && r.rows.some(row=>row.action==="RESTORE"||row.action==="PULL") &&
        <p className="rb-line rb-warn">请先在上方选择对应的变更文件。原行补采须包含该行当时的内容。</p>}
      <p className="rb-line rb-note">按业务域和主键核对最新状态及序号。未同步的来源撤回若仍在库，也计入多出。请在源端补齐缺号，更正或撤回须追加新序号。</p>
    </>}
  </>;
}
