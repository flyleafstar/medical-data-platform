import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { catalogLink } from "../../types/batches";
import { usePlatform } from "../../context/PlatformContext";
import { governanceClient } from "../../api/governanceClient";
import type { Filters, Overview, Source } from "../../types/oncology";
import { number } from "./ClinicalEvents";
import { useDatasetLedger } from "../Ledger";

export function Evidence({source:s}: {source: Source}) {
  const stat = s.stats;
  return <div className="onc-evidence">
    <h3>来源与使用范围</h3>
    <p><a href={s.url} rel="noreferrer" target="_blank">{s.name} 官方数据页 ↗</a>　{s.license}　{s.citation}</p>
    <p>{s.study === "msk" ? "仅供本地非商业研究验证，请勿对外分发加工结果。多种原发肿瘤可能共用患者级事件。" :
      "保留原研究署名。影像像素仅限有权限的操作与审核账号在本机预览，不在发布与导出范围。"} {s.clock}</p>
    <p>{s.study==="msk" ? number(stat.multiplePrimaries) + " 名患者存在多癌种样本，病种人数之和高于去重人数。" :
      "临床和结局表按研究编号与影像关联，缺失阶段不按时间顺序推算。"}</p>
  </div>;
}

export function StudySource({source:s, result, inspect}: {
  source:Source; result:Overview; inspect:(issue:string) => void
}) {
  const a = s.stats, msk = s.study === "msk";
  const stats: [string,number,string][] = msk ? [
    ["全库患者",a.patients,"按患者编号去重"],["肿瘤样本",a.samples,"精确匹配患者与样本"],
    ["病程事件",a.events,a.timelines+" 张时间表"],["基因变异",a.mutations,number(a.structural)+" 条结构变异另计"],
  ] : [
    ["影像患者",a.patients, number(a.outcomes)+" 人有结局"],["MRI 检查",a.exams,number(a.measurements)+" 条长径记录"],
    ["已校验序列",a.loaded,"共 "+number(a.series)+" 个序列"],["本机 DICOM 实例",a.loadedInstances,
      "原始 "+(a.rawBytes / 1e9).toFixed(2)+" GB"],
  ];
  return <>
    <div className="onc-metrics">{stats.map(([label,value,caption]) => <div key={label}>
      <span>{label}</span><strong>{number(value)}</strong><small>{caption}</small>
    </div>)}</div>
    <section className="panel onc-sheet">
      <h2>{s.cohorts[result.cohort]} · 质控与关联</h2>
      <p>下列问题可同时出现在一人身上。缺项单独保留，不用推测值补齐。点击问题查看对应患者。</p>
      <div className="onc-qc">{Object.entries(s.issues).filter(([key])=>result.stats[key]>0).map(([key,label]) =>
        <button key={key} onClick={() => inspect(key)}>{label}<b>{number(result.stats[key])} 人 →</b></button>)}</div>
      <div className="onc-check"><b>去标识</b><span>患者使用本库随机编号，年龄按区间展示。原编号、原文件路径与绝对日期不进入发布结果。临床表原件加密保存。</span></div>
      {!msk && <div className="onc-check"><b>像素与字段</b>
        <span>{number(a.pixelReview)} 个序列没有完整的无烧录文字声明。原片只作本机复核，导出不带像素。
          性别取一致的非空 DICOM 字段，缺失或有冲突时显示未知。</span></div>}
      <div className="onc-check"><b>关联依据</b><span>{msk ? "样本编号关联癌种和基因变异，患者编号关联 18 张时间表。含不确定评估的事件仍可见，不计为明确随访。" :
        "临床表与影像按受试者编号匹配，检查、序列和实例逐层校验。T1 至 T4 以 DICOM 试验阶段为准。"}</span></div>
      <div className="onc-check"><b>来源字段</b><span>{msk ? "明确的进展评估来自原研究 NLP。无法确定的结果单独提示。" :
        "病理完全缓解标签来自试验结局表。原研究 SEG 是独立分割掩膜。"} 研究结果仅供核对来源与队列条件。</span></div>
      <Evidence source={s}/>
    </section>
    <details className="panel onc-sheet">
      <summary>接入清单 · {s.manifest.length} 份文件</summary>
      <p>批次 {s.batch}</p><p className="onc-hash">批次摘要 {s.sourceHash}</p>
      {s.manifest.map(file => <details key={file.relativePath} className="onc-file">
        <summary>{file.relativePath}　{file.rowCount ? number(file.rowCount) + " 行" : file.detail}</summary>
        <p className="onc-hash">{number(file.size)} 字节　SHA-256 {file.sha256}</p>
      </details>)}
    </details>
  </>;
}

export function StudyDatasets({source}: {source:Source}) {
  const {activeTenant, release,session} = usePlatform();
  const [params]=useSearchParams();
  const requested=params.get("datasetId");
  const ds = governanceClient.getDatasetsSnapshot().filter(d=>requested?d.datasetId===requested:!d.archived);
  const ledger = useDatasetLedger(ds);
  const shown = requested ? ds : ledger.rows;
  const query = "?tenantId=" + encodeURIComponent(activeTenant.tenantId);
  return <>
    <div className="onc-row"><p className="onc-caption">同一研究内，患者在各个版本中保持相同分组。新版本固定成员、分组和病程内容，发布与导出还需独立审核。</p>
      {requested && <Link className="btn" to={"/datasets"+query}>查看全部在用版本</Link>}
      <Link className="btn" to={"/oncology"+query}>返回病程筛选</Link></div>
    {!requested && ledger.controls}
    {!shown.length && <p className="panel onc-sheet">{requested ? "指定版本不存在或不可见。" :
      ds.length ? "没有匹配的版本，请修改检索条件。" : "暂无在用版本。请在全病程专题中筛选患者并保存版本。"}</p>}
    {shown.map(d => <article key={d.datasetId} className="panel onc-sheet">
      <div className="onc-row"><h2>{d.name} · {d.versionTag}</h2><strong>{number(d.stats.patientCount)} 人</strong></div>
      <p>训练 {number(d.stats.trainPatients)} 人　验证 {number(d.stats.valPatients)} 人　测试 {number(d.stats.testPatients)} 人　跨组 {d.stats.crossSplitPatientOverlap} 人</p>
      <p>保存时有来源标签 {number(d.stats.sourceLabeledPatients)} 人</p>
      <div className="onc-splits" aria-label="患者分组">
        {[d.stats.trainPatients,d.stats.valPatients,d.stats.testPatients].map((v,i)=>
          <span key={i} style={{width:(100*v/d.stats.patientCount)+"%"}}/>)}
      </div>
      <div className="onc-row">
        <small className="onc-hash">{d.stats.snapshot?"内容快照":"历史版本 · 仅成员"} · 成员指纹 {d.sm3Fingerprint}</small>
        <Link className="btn btn-sm btn-primary" to={"/oncology"+query+"&datasetId="+encodeURIComponent(d.datasetId)}>查看数据</Link>
        {session.user.role!=="VIEWER"&&<Link to={catalogLink(activeTenant.tenantId,"dataset",d.datasetId)}>查看成员与来源</Link>}
        {Object.keys(d.filterCriteria).length>0 && !d.filterCriteria.fromBatch && <Link to={"/oncology"+query+"&cohortId="+encodeURIComponent(d.datasetId)}>复查筛选条件</Link>}
        {d.archived?<span>已归档</span>:<Link className="btn btn-sm" to={"/release"+query+"&datasetId="+encodeURIComponent(d.datasetId)}>
          {release.status==="PUBLISHED" ? "申请导出" : "查看发布状态"}</Link>}
      </div>
    </article>)}
    <Evidence source={source}/>
  </>;
}

export function SaveCohort({source,result,filters,close}: {
  source: Source; result:Overview; filters:Filters; close:()=>void;
}) {
  const {activeTenant,release,reload,reportError,notify} = usePlatform();
  const [name,setName] = useState(source.cohorts[filters.cohort]+" · 纵向队列");
  const [version,setVersion] = useState("v1.0");
  const [busy,setBusy] = useState(false);
  const [saved,setSaved] = useState(false);
  async function save() {
    setBusy(true);
    try {
      await governanceClient.oncology("datasets",{name:name.trim(),versionTag:version.trim(),filters,version:release.version});
      setSaved(true); await reload(); notify("队列已保存，需由其他审核员发布。","success");
    } catch(e) {reportError(e);}
    finally {setBusy(false);}
  }
  return <form className="panel onc-sheet" onSubmit={e=>{e.preventDefault();if(!busy && !saved)void save();}}>
    <div className="onc-row">
      <strong>保存当前筛选的 {number(result.stats.total)} 人</strong>
      {saved ? <Link className="btn btn-primary" to={"/datasets?tenantId="+encodeURIComponent(activeTenant.tenantId)}>查看已存版本</Link> : <>
        <input aria-label="队列名称" required maxLength={80} value={name} onChange={e=>setName(e.target.value)}/>
        <input aria-label="版本号" required maxLength={32} value={version} onChange={e=>setVersion(e.target.value)} size={8}/>
        <button className="btn btn-primary" disabled={busy || !name.trim() || !version.trim()}>确认保存</button>
      </>}
      <button type="button" className="btn" disabled={busy} onClick={close}>关闭</button>
    </div>
    {!saved && <p>按患者分为训练集、验证集和测试集，包含所有结果页。{release.status === "PUBLISHED" && "保存后当前发布将失效，并撤销原有导出权限。"}</p>}
  </form>;
}
