import { useState } from "react";
import { governanceClient as api } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { errorMessage } from "../pilot/api";
import type { Term } from "../pages/GovernancePage";
import type { Learned } from "./MappingLab";
import { Pager } from "./RecordBrowser";
import { WorkDrawer } from "./WorkDrawer";

type Props={items:Learned[];terms:Map<string,Term>;close:()=>void;inspect:(t:Term)=>void;trial:(rows:Term[])=>void};

export function Learning({items,terms,close,inspect,trial}:Props){
  const {canEdit,notify,reload}=usePlatform();
  const [query,search]=useState("");
  const [page,go]=useState(1);
  const [editing,edit]=useState("");
  const [reason,write]=useState("");
  const [busy,wait]=useState(false);
  const [error,warn]=useState("");
  const rows=items.filter(i=>{
    const t=terms.get(i.source)!;
    return [t.rawName,t.localCode,t.unit,t.active?.stdCode,i.feed,...i.ready.concat(i.applied).map(k=>terms.get(k)?.localCode)]
      .join(" ").toLowerCase().includes(query.trim().toLowerCase());
  });
  async function change(i:Learned){
    wait(true);warn("");
    try{
      await api.data("standards/learning",{key:i.key,proof:i.proof,paused:!i.paused,reason});
      close();notify(i.paused?"已恢复换码核对":"已暂停此项换码建议","success");await reload();
    }catch(e){warn(errorMessage(e));}finally{wait(false);}
  }
  return <WorkDrawer title="院内术语学习" close={close} busy={busy}>
    <div><strong>{items.length} 组已审术语 · {items.reduce((n,i)=>n+i.ready.length,0)} 项换码待核对</strong>
      <p>仅本项目同一增量接口。名称、标本、方法和单位一致时，为新原码提供建议。换码复用结果不再作为学习来源。</p>
    </div>
    {!items.length?<div className="rb-box">
      <strong>还没有可学习的院内检验项</strong>
      <p>接入含标本和单位的 LIS 增量批次，核对词典编码并交由另一人复核。公开样本专用映射、来源自带编码和手填结果只作查阅。</p>
    </div>:<>
      <label className="rb-form">检索院内术语<input value={query} placeholder="名称、原码、标准码或接口"
        onChange={e=>{search(e.target.value);go(1);edit("");}}/></label>
      <Pager page={page} go={go} size={5} total={rows.length}/>
      {!rows.length&&<p>没有匹配项。</p>}
      {rows.slice((page-1)*5,page*5).map(i=>{
        const t=terms.get(i.source)!;
        const next=i.ready.map(k=>terms.get(k)).filter((row):row is Term=>!!row&&!row.mixed&&!t.mixed);
        return <div className="rb-box sp-stack" key={i.key}>
          <div className="sp-between"><strong>{t.rawName} · {t.active?.stdCode}</strong>
            <span className={i.conflict||i.paused?"sp-warn":"sp-ok"}>{i.conflict?"依据冲突":i.paused?"已暂停":"已学习"}</span></div>
          <p>{i.feed} · {t.sourceSpecimen||"标本未提供"} · {t.unit||"单位未提供"} · {t.sourceMethod||"原表方法为空"}</p>
          <p>原码 {t.localCode} · {i.approvals.length} 次独立核对 · 已复用 {i.applied.length} 项</p>
          <button className="btn-link" onClick={()=>inspect(t)}>原审批 #{t.active?.id} · {t.active?.reviewer}　查看依据</button>
          {!!i.applied.length&&<details><summary>查看换码审批</summary>
            {i.applied.map(k=>{
              const row=terms.get(k)!;
              return <button key={k} className="btn-link" onClick={()=>inspect(row)}>
                {row.localCode} · 审批 #{row.active?.id} · {row.active?.reviewer}</button>;
            })}</details>}
          {next.length>0&&<><p>新原码 {next.slice(0,8).map(r=>r.localCode).join("、")}{next.length>8?"…":""}</p>
            {canEdit&&<button className="btn btn-primary" onClick={()=>trial(next.slice(0,1000))}>
              试跑 {Math.min(1000,next.length)} 项换码建议</button>}</>}
          {i.reason&&<p>上次调整 · {i.reason}</p>}
          {canEdit&&<div className="rb-form">
            <button className="btn-link" disabled={busy} onClick={()=>{edit(editing===i.key?"":i.key);write("");warn("");}}>
              {editing===i.key?"取消调整":i.paused?"恢复换码建议":"暂停换码建议"}</button>
            {editing===i.key&&<>
              <small>只影响该组换码建议。未完成的换码审批须重新核对，已生效的映射保留。</small>
              <label>调整原因<input value={reason} onChange={e=>write(e.target.value)} maxLength={160}/></label>
              <button className="btn" disabled={busy||reason.trim().length<4} onClick={()=>change(i)}>确认{i.paused?"恢复":"暂停"}</button>
              {error&&<p role="alert">{error}</p>}
            </>}
          </div>}
        </div>;
      })}
    </>}
  </WorkDrawer>;
}
