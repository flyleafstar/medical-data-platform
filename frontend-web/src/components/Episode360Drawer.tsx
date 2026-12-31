import React, { lazy, Suspense, useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { governanceClient } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { usePlatform } from "../context/PlatformContext";
import { IconClose } from "./Icons";
import { StatusDot } from "./StatusDot";
import { Pager } from "./RecordBrowser";
import { Alignment, sourceLabel } from "./Alignment";
import { canInspect, imageTitle, LabFlag, labValue, noteTitle, RecordId, reference, sourceName } from "./RecordEvidence";
import { hasStage, scopedReport, scopeLabel, type InspectedEpisode } from "./searchStage";
import { stageBody } from "../spaces/StageScope";
import { withStage } from "../spaces/StagePicker";
import { overview } from "../spaces/model";
import { LinkedReport } from "../spaces/ImageReport";
import { EpisodeCourse, LabServiceFilter, filterLabs } from "./EpisodeCourse";
import { relativeTime, serviceText } from "../types/course";

const SourceViewer=lazy(()=>import("./source/SourceViewer"));

type DrawerTab = "sources" | "overview" | "lis" | "emr" | "pacs" | "lineage";
const codes:Record<string,string>={
  INPATIENT:"住院", OUTPATIENT:"门诊", EMERGENCY:"急诊", UNKNOWN:"未明确",
  LEFT:"左侧", RIGHT:"右侧", BILATERAL:"双侧", UNPAIRED:"未区分左右",
  NON_CONTRAST:"平扫", ARTERIAL:"动脉期", VENOUS:"静脉期", DELAYED:"延迟期",
};
const codeName=(code?:string)=>code && sourceName(codes[code],code);

export const Episode360Drawer: React.FC = () => {
  const { canEdit: editor, activeTenant, board, session, release, drawerEpisode: selected, closeEpisodeDrawer, openEpisodeDrawer, notify, bumpRefresh } =
    usePlatform();
  const location=useLocation();
  const drawerEpisode:InspectedEpisode|null=selected;
  const stage=drawerEpisode?.focus?.searchStage;
  const scope=stage?.scope;
  const stale=stage ? stage.route!==location.key||stage.tenant!==activeTenant.tenantId||stage.tenant!==governanceClient.getTenantId()
    : location.pathname==="/search"&&hasStage(new URLSearchParams(location.search));
  const intake=scope?.stage==="intake";
  // Inspection from a project is read-only. Edit in the assigned tool instead.
  const sourceDataset=drawerEpisode?.snapshotId || drawerEpisode?.focus?.sourceDataset;
  const datasetId=drawerEpisode?.sourceDatasetId || sourceDataset;
  const canEdit = editor && !scope && !board && !drawerEpisode?.focus && !datasetId;
  const target = drawerEpisode?.focus?.id;
  const [activeTab, setActiveTab] = useState<DrawerTab>(drawerEpisode?.focus?.tab ?? "overview");
  const [sourceId, selectSource] = useState(activeTab==="sources" && target!==drawerEpisode?.episodeId ? target : undefined);
  const [seriesId, selectSeries] = useState(target!==drawerEpisode?.episodeId && (activeTab==="pacs"||
    activeTab==="sources"&&drawerEpisode?.pacsSeriesList.some(s=>s.imageOccurrenceId===target)) ? target : undefined);
  const [term, setTerm] = useState("");
  const [service, setService] = useState("");
  const [page, setPage] = useState(1);
  const first = <T,>(rows: T[], key:keyof T, id=target) => id && id!==drawerEpisode?.episodeId
    ? [...rows.filter(r=>r[key]===id), ...rows.filter(r=>r[key]!==id)] : rows;
  const [archiving, setArchiving] = useState(false);

  const [labError, warn] = useState("");
  useEffect(() => {
    if (stale || activeTab !== "lis" || !drawerEpisode?.labsDeferred || datasetId) return;
    const request = new AbortController();
    warn("");
    governanceClient.data<typeof drawerEpisode>("records/episode", {
      episodeId: drawerEpisode.episodeId, version: stage?.version??release.version, evidence:true,...stageBody(scope),
    }, request.signal).then(ep => {
      if(request.signal.aborted||stage&&stage.tenant!==governanceClient.getTenantId())return;
      if(stage&&(ep.episodeId!==drawerEpisode.episodeId||!ep.lisDetails||ep.labsDeferred))throw new Error("未能核对本次就诊的阶段检验明细。");
      openEpisodeDrawer({...drawerEpisode, course: ep.course, lisDetails: ep.lisDetails, labsDeferred: false});
    }).catch(e => { if (!request.signal.aborted) warn(errorMessage(e)); });
    return () => request.abort();
  }, [activeTab, drawerEpisode, openEpisodeDrawer, release.version, datasetId,stage,scope,stale]);

  if (!drawerEpisode||stale) return null;

  const ep = drawerEpisode;
  const standalone = ep.independent || ep.visitTypeStd==="独立资料" || ep.alignmentMethod==="STANDALONE";
  const tenantId = activeTenant.tenantId;
  const staff=canInspect(session.user.role,activeTenant.projectDuty);
  const canReport = !datasetId && staff;
  const series = seriesId ? ep.pacsSeriesList.find(s=>s.imageOccurrenceId===seriesId) : ep.pacsSeriesList[0];
  const noteId=ep.emrNotes?.some(n=>n.noteChunkId===sourceId) ? sourceId : target;
  const query=term.trim().toLowerCase();
  const grants=board?.space ? board.space.scope?.variables||[] : ep.course?.grants;
  const canSeeService=!grants||grants.includes("service");
  const showService=canSeeService&&!!(ep.course?.segments||ep.course?.counts||ep.lisDetails?.some(l=>l.serviceStatus||l.sampleSeconds!=null));
  const filterService=(key:string)=>{setService(key);setPage(1);};
  const scopedLabs = activeTab!=="lis" ? [] : filterLabs(ep.lisDetails??[],ep.course,showService?service:"");
  const labs = first(scopedLabs,"measurementId").filter(r=>!query ||
    [r.measurementId,r.localCode,r.displayName,r.localItemName,r.loincStdName,r.loincCode,r.unitStd,
      r.specimen,r.method,r.measureTimeShifted,labValue(r)].join(" ").toLowerCase().includes(query));
  const current = Math.min(page,Math.max(1,Math.ceil(labs.length/20)));
  const canPreview=staff && !scope && (!!ep.sourceImages?.length ||
    ep.pacsSeriesList.some(s=>s.hasPixels) || ep.emrNotes?.some(n=>!!n.pdfPages));
  const sourceVisible = (id:string)=>ep.pacsSeriesList.some(s=>s.imageOccurrenceId===id&&s.hasPixels)
    || ep.emrNotes?.some(n=>n.noteChunkId===id&&n.pdfPages) || ep.sourceImages?.some(s=>s.slideId===id);
  const pickSource=(id:string)=>{
    selectSource(id);
    if(ep.pacsSeriesList.some(s=>s.imageOccurrenceId===id)) selectSeries(id);
  };
  const showSource = (id?:string)=>{selectSource(id);setActiveTab("sources");};
  const currentTab=activeTab==="sources"&&!canPreview?"overview":activeTab;
  const original=currentTab==="pacs"&&series ? series.imageOccurrenceId : sourceId || (target&&sourceVisible(target)?target:undefined);
  const pendingPixels = ep.pacsSeriesList.some(series => !series.pixelDeidVerified);
  const canArchive = canEdit && !ep.archiveNo && ep.crossModalQcStatus === "PASS" && !pendingPixels;

  const handleUnlinkModality = async (modality: "LIS" | "PACS", recordId: string) => {
    if(!canEdit)return;
    try {
      await governanceClient.data("fusion/links",{episodeId:ep.episodeId,modality,recordId,action:"UNLINK",basis:"未能核实就诊"});
      bumpRefresh();
      notify("已申请解绑，请另一位审核人在数据融合中复核。批准后生效。", "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "解绑失败", "danger");
    }
  };

  const handleQuickArchive = async () => {
    if(!canArchive)return;
    setArchiving(true);
    try {
      const res = await governanceClient.commitArchive({ episodeId: ep.episodeId });
      notify(`归档成功：已签发归档号 ${res.data.archiveNo}`, "success");
      const refreshed = governanceClient
        .getEpisodesSnapshot()
        .find((item) => item.episodeId === ep.episodeId);
      if (refreshed) openEpisodeDrawer(refreshed);
      bumpRefresh();
    } catch (err) {
      notify(err instanceof Error ? err.message : "归档提交失败", "danger");
    } finally {
      setArchiving(false);
    }
  };

  return (
    <div
      className="overlay-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="360度多模态临床事件档案"
      onClick={(e) => {
        if (e.target === e.currentTarget) closeEpisodeDrawer();
      }}
    >
      <div className="drawer-panel ep-evidence">
        <div className="drawer-header">
          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span className="mono" style={{ fontSize: 14, fontWeight: 600 }}>
                {ep.episodeId}
              </span>
              <span className="neutral-chip">{ep.episodeCategory}</span>
              {datasetId&&<span className="neutral-chip">{sourceDataset?"冻结快照":"历史名单 · 当前明细"}</span>}
              {scope&&<span className="text-secondary">{scopeLabel(scope)} · 只读</span>}
              {scope&&!standalone&&!ep.identityPending&&<Link to={withStage(overview(tenantId,"browse"),scope)}
                state={{tenantId,episode:ep.episodeId,patient:true}} onClick={closeEpisodeDrawer}>患者 360°</Link>}
              {intake?null:ep.crossModalQcStatus === "PASS" ? (
                <StatusDot tone="success" label="跨模态质控通过" />
              ) : (
                <StatusDot tone="danger" label="跨模态冲突拦截" />
              )}
            </div>
            <div className="text-secondary" style={{ fontSize: 12, marginTop: 4 }}>
              {standalone?"独立资料 · 未关联患者或就诊":<>{ep.identityPending?"身份待核对":"主索引 "+ep.personId} · 主诊断{" "}
              <span className="mono">{ep.primaryIcd10Code}</span> {ep.diagnosisLabel||ep.primaryIcd10Name}
              {ep.deptName && " · "+sourceName(ep.deptLabel,ep.deptName)}</>}
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
            {canArchive && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={archiving}
                onClick={handleQuickArchive}
              >
                {archiving ? "归档中..." : "提交黄金归档"}
              </button>
            )}
            <button
              type="button"
              className="btn btn-sm"
              onClick={closeEpisodeDrawer}
              aria-label="关闭抽屉"
            >
              <IconClose size={14} />
              关闭
            </button>
          </div>
        </div>

        <div
          style={{
            display: "flex",
            gap: 4,
            flexWrap: "wrap",
            padding: "0 16px",
            borderBottom: "1px solid var(--border-default)",
            background: "#ffffff",
            flexShrink: 0,
          }}
        >
          {(
            [
              ["overview", "事件概览"],
              ...(canPreview?[["sources", "原件核对"]]:[]),
              ["lis", `LIS检验 (${ep.lisDetails?.length ?? ep.lisMetricCount})`],
              ["emr", `文书 (${ep.emrNotes?.length ?? 0})`],
              ["pacs", `PACS影像 (${ep.pacsSeriesList.length})`],
              ["lineage", `血缘与存证 (${ep.lineageTrace?.length ?? 0})`],
            ] as Array<[DrawerTab, string]>
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`tab-btn${currentTab === key ? " active" : ""}`}
              aria-pressed={currentTab===key}
              onClick={() => key==="sources" ? showSource(original) : setActiveTab(key)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="drawer-body" key={currentTab}>
          {activeTab==="sources"&&!canPreview&&<p role="alert">当前范围没有可核对的原件。</p>}
          {target&&target!==ep.episodeId&&currentTab===ep.focus?.tab&&(
            currentTab==="lis"&&!ep.labsDeferred&&!ep.lisDetails?.some(r=>r.measurementId===target)||
            currentTab==="emr"&&!ep.emrNotes?.some(n=>n.noteChunkId===target))&&
            <p role="alert">所选记录当前不可见。下方仅列出本事件其他可见记录。</p>}
          {!intake&&ep.conflictDetail && (
            <div className="inline-banner danger">
              <span>跨模态质控拦截原因：{ep.conflictDetail}</span>
            </div>
          )}

          {currentTab === "overview" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="panel" style={{ marginBottom: 0 }}>
                <div className="panel-header">
                  <h4 className="panel-title">{standalone?"独立资料及来源":"HIS 就诊、诊断与手术"}</h4>
                  <div className="rb-links">
                    {!!ep.lisMetricCount&&<button className="btn-link" onClick={()=>{filterService("");setTerm("");setActiveTab("lis");}}>查看检验结果</button>}
                    {!!ep.emrNotes?.length&&<button className="btn-link" onClick={()=>setActiveTab("emr")}>查看文书</button>}
                    {!!ep.pacsSeriesList.length&&<button className="btn-link" onClick={()=>setActiveTab("pacs")}>查看影像检查</button>}
                  </div>
                </div>
                <div className="panel-body">
                  <div className="kv-grid">
                    {datasetId&&<div className="kv-item">
                      <div className="kv-key">{sourceDataset?"冻结快照编号":"未冻结明细 · 名单编号"}</div>
                      <div className="kv-val mono">{datasetId}</div>
                    </div>}
                    {!standalone&&<><div className="kv-item">
                      <div className="kv-key">伪匿名主索引 (EMPI)</div>
                      <div className="kv-val mono">{ep.personId}</div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">就诊主标识 (Visit ID)</div>
                      <div className="kv-val mono">{ep.visitOccurrenceId}</div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">就诊类型 / 科室</div>
                      <div className="kv-val">{[codeName(ep.visitTypeStd),sourceName(ep.deptLabel,ep.deptName)].filter(Boolean).join(" · ")||"未提供"}</div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">脱敏人口学特征</div>
                      <div className="kv-val">
                        {ep.patientGender ?? "--"} · 年龄段 {ep.patientAgeBand ?? "--"}
                      </div>
                    </div></>}
                    <div className="kv-item">
                      <div className="kv-key">锚点事件日期（保距偏移）</div>
                      <div className="kv-val mono">{ep.anchorEventDate}</div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">多模态对齐算法与置信度</div>
                      <div className="kv-val">
                        <Alignment episode={ep} />
                      </div>
                    </div>
                    {ep.batchId && <div className="kv-item">
                      <div className="kv-key">来源批次</div>
                      <div className="kv-val mono">{ep.lineageTrace?.find(n=>n.stage==="STAGED")?.detail||ep.batchId}</div>
                    </div>}
                    {!standalone&&<>{(ep.localDiagName || ep.localDiagCode) && <div className="kv-item">
                      <div className="kv-key">原诊断</div><div className="kv-val">{ep.localDiagCode} {ep.localDiagName}</div>
                    </div>}
                    <div className="kv-item">
                      <div className="kv-key">诊断 {ep.diagnosisRevision ? "· 映射 #"+ep.diagnosisRevision+" · "+ep.diagnosisVersion : ""}</div>
                      <div className="kv-val">{ep.primaryIcd10Code || "无标准码"} {sourceName(ep.diagnosisLabel,ep.primaryIcd10Name)}</div>
                    </div>
                    {(ep.localProcCode || ep.localProcName) && <div className="kv-item">
                      <div className="kv-key">原手术 / 操作</div><div className="kv-val">{ep.localProcCode} {ep.localProcName}</div>
                    </div>}
                    <div className="kv-item">
                      <div className="kv-key">主手术 / 操作 {ep.procedureRevision && "· 映射 #"+ep.procedureRevision+" · "+ep.procedureVersion}</div>
                      <div className="kv-val">
                        {ep.primaryProcIcd9 ? (
                          <>
                            <span className="mono">{ep.primaryProcIcd9}</span> {ep.primaryProcName}
                          </>
                        ) : (
                          ep.primaryProcName || "未提供手术或操作"
                        )}
                      </div>
                    </div></>}
                    <div className="kv-item">
                      <div className="kv-key">关联数据类型</div>
                      <div className="kv-val">
                        <div className="neutral-chip-list">
                          {ep.modalitiesBitmap.map((m) => (
                            <span key={m} className="neutral-chip">
                              {m}
                            </span>
                          ))}
                        </div>
                      </div>
                    </div>
                    {!scope&&<div className="kv-item">
                      <div className="kv-key">黄金归档状态</div>
                      <div className="kv-val">
                        {ep.archiveNo ? (
                          <StatusDot tone="success" label={`已归档 (${ep.archiveNo})`} />
                        ) : ep.crossModalQcStatus === "CONFLICT_BLOCKED" ? (
                          <StatusDot tone="danger" label="冲突阻断，禁止归档" />
                        ) : pendingPixels ? (
                          <StatusDot tone="warning" label="影像像素待核验，暂不能归档" />
                        ) : (
                          <StatusDot tone="info" label="已融合，待提交归档" />
                        )}
                      </div>
                    </div>}
                  </div>
                </div>
              </div>

              {!standalone&&ep.course&&<EpisodeCourse course={ep.course} grants={grants}
                showLabs={ep.lisDetails?.length?key=>{filterService(key);setTerm("");setActiveTab("lis");}:undefined}/>}
            </div>
          )}

          {currentTab === "sources" && canPreview && <Suspense fallback={<p role="status">读取原件…</p>}>
            {sourceDataset&&<p className="rb-note">正在核对该版本对应的当前来源原片，原片不随快照导出。</p>}
            {sourceId&&!sourceVisible(sourceId)?<p role="alert">所选原件当前不可见，请返回明细重新选择。
              <button type="button" className="btn-link" onClick={()=>showSource()}>查看其他原件</button></p>:
              <SourceViewer episode={ep} sourceId={sourceId} onSelect={pickSource}/>}
          </Suspense>}
          {currentTab === "lis" && ep.labsDeferred && (datasetId?<p role="alert">所选版本未返回检验明细，请重新打开该版本。</p>:labError ?
            <p role="alert">{labError}</p> : <p role="status">正在读取本次就诊的检验明细…</p>)}
          {currentTab === "lis" && !ep.labsDeferred && (
            <div className="panel" style={{ marginBottom: 0 }}>
              <div className="panel-header">
                <h4 className="panel-title">检验明细 · {labs.length} 条</h4>
                <input type="search" aria-label="筛选本次检验" placeholder="项目、编号、结果或日期" value={term} onChange={e=>{setTerm(e.target.value);setPage(1);}}/>
                <Pager page={current} go={setPage} size={20} total={labs.length}/>
              </div>
              {showService&&<LabServiceFilter labs={ep.lisDetails||[]} course={ep.course} value={service} visible={scopedLabs.length} change={filterService}/>}
              {sourceDataset&&<p className="ep-note">按快照逐项展示。未冻结报告分组，不将同次就诊的检验合并成一张报告单。</p>}
              <div className="panel-body-flush">
                <div className="table-wrap">
                  <table className="data-table ep-labs">
                    <thead>
                      <tr>
                        <th>项目 / 原码</th>
                        <th>结果 / 单位</th>
                        <th>标记 / 参考区间</th>
                        <th>{showService?"采样与科室":"时间（已平移）"}</th>
                        <th>核对</th>
                      </tr>
                    </thead>
                    <tbody>
                      {labs.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="empty-state">
                            没有符合条件的检验记录
                          </td>
                        </tr>
                      ) : (
                        labs.slice((current-1)*20,current*20).map((row) => (
                          <tr key={row.measurementId} className={row.measurementId===target?"rb-hit":""}>
                            <td data-field="项目">
                              {row.measurementId===target&&<small>当前记录</small>}
                              <strong>{row.displayName||row.localItemName}</strong> {row.localCode}
                              {row.displayName&&<small>{row.localItemName}</small>}
                              <small>LOINC {row.loincCode==="LOINC-UNMAPPED"?"未映射":row.loincCode||"未提供"}</small>
                              <details open={row.measurementId===target}>
                                <summary>记录来源</summary>
                                <RecordId id={row.measurementId} batch={row.batchId}/>
                                <small>{[row.specimen,row.method,row.alignmentSource&&sourceLabel(row.alignmentSource)].filter(Boolean).join(" · ")}</small>
                                {row.loincStdName!==row.localItemName&&<small>{row.loincStdName}</small>}
                                {row.mappingRevision&&<small>映射 #{row.mappingRevision} · {row.standardEdition||row.standardVersion}</small>}
                              </details>
                            </td>
                            <td data-field="结果"><b>{labValue(row)}</b> {row.unitStd}</td>
                            <td data-field="标记">
                              <LabFlag flag={row.abnormalFlag}/>
                              <small>参考 {reference(row)||"未提供"}</small>
                            </td>
                            <td data-field={showService?"采样":"平移时间"} className="mono text-secondary">
                              {showService?<><small className="ep-service">{serviceText(row)}</small>
                                <small>采样 · {relativeTime(row.sampleSeconds)}</small>
                                {row.measureTimeShifted&&<small>平移时间 · {row.measureTimeShifted}</small>}</>:row.measureTimeShifted||"未提供"}
                            </td>
                            <td data-field="核对">
                              {canReport&&row.reportAvailable?<Link {...scopedReport(scope,tenantId,"labs",{item:row.measurementId})}
                                onClick={closeEpisodeDrawer}>看整单</Link>:<small>单项明细</small>}
                              {canEdit && <button type="button" className="btn-link btn-link-danger" onClick={() => void handleUnlinkModality("LIS", row.measurementId)}>
                                申请解绑
                              </button>}
                            </td>
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {currentTab === "emr" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {(ep.emrNotes ?? []).length === 0 ? (
                <div className="panel">
                  <div className="empty-state">暂无文书记录</div>
                </div>
              ) : (
                first(ep.emrNotes ?? [],"noteChunkId",noteId).map((note) => (
                  <div key={note.noteChunkId} className={note.noteChunkId===noteId?"panel rb-hit":"panel"} style={{ marginBottom: 0 }}>
                    <div className="panel-header">
                      <div>
                        <span className="panel-title">{noteTitle(note)}</span>
                        <span className="panel-subtitle mono">{note.sectionStdCode}{note.docDateShifted && " · 平移日期 "+note.docDateShifted}</span>
                        <RecordId id={note.noteChunkId} batch={note.batchId}/>
                      </div>
                      {canReport&&note.reportAvailable&&<Link {...scopedReport(scope,tenantId,"images",{item:note.noteChunkId})}
                        onClick={closeEpisodeDrawer}>影像报告</Link>}
                      {canPreview&&!!note.pdfPages&&<button className="btn-link" onClick={()=>showSource(note.noteChunkId)}>查看文书原件</button>}
                      <span className="neutral-chip">已去标识正文</span>
                    </div>
                    <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                      <div>
                        <div className="kv-key">脱敏病历正文</div>
                        <div
                          style={{
                            marginTop: 4,
                            padding: "10px 12px",
                            background: "var(--bg-subtle)",
                            border: "1px solid var(--border-light)",
                            borderRadius: 4,
                            lineHeight: 1.65, whiteSpace:"pre-wrap",
                          }}
                        >
                          {note.deidCleanText||"无可见正文"}
                        </div>
                      </div>
                    </div>
                  </div>
                ))
              )}
            </div>
          )}

          {currentTab === "pacs" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {!!ep.pacsSeriesList.length&&<strong>共 {ep.pacsSeriesList.length} 个序列 · 合计 {ep.pacsSeriesList.reduce((n,s)=>n+s.instanceSliceCount,0).toLocaleString("zh-CN")} 帧</strong>}
              {sourceDataset&&<small>版本快照保留序列信息，不含原片和配套报告。</small>}
              {!ep.pacsSeriesList.length?<p className="empty-state">暂无可见影像序列</p>:
                (ep.pacsSeriesList.length>1||!series)&&<select className="ep-series" aria-label="选择影像序列"
                  value={series?.imageOccurrenceId||""} onChange={e=>pickSource(e.target.value)}>
                  {!series&&<option value="" disabled>所选序列当前不可见，请重新选择</option>}
                  {ep.pacsSeriesList.map((s,i)=><option key={s.imageOccurrenceId} value={s.imageOccurrenceId}>
                    {i+1} / {ep.pacsSeriesList.length}　{[s.studyDateShifted,imageTitle(s),s.rawSeriesDesc||s.stdProtocolName,s.instanceSliceCount+" 帧",s.imageOccurrenceId].filter(Boolean).join(" · ")}
                  </option>)}
                </select>}
              {series&&(
                <div key={series.imageOccurrenceId} className="panel" style={{ marginBottom: 0 }}>
                  <div className={series.imageOccurrenceId===seriesId?"panel-header rb-hit":"panel-header"}>
                    <div>
                      <span className="panel-title">序列 {ep.pacsSeriesList.indexOf(series)+1} · {imageTitle(series)} · {series.instanceSliceCount} 帧</span>
                      {series.studyDateShifted&&<span className="panel-subtitle">平移日期 {series.studyDateShifted}</span>}
                      <RecordId id={series.imageOccurrenceId} batch={series.batchId}/>
                      <small>{series.stdProtocolName} {series.stdProtocolCode} {series.mappingRevision && "· 复核 #"+series.mappingRevision+" · "+(series.standardEdition||series.standardVersion)}</small>
                    </div>
                    <div className="rb-links">
                      {canReport&&series.imageSheetAvailable&&<Link {...scopedReport(scope,tenantId,"images",{item:series.imageOccurrenceId})}
                        onClick={closeEpisodeDrawer}>{series.reportAvailable?"影像与报告":"查看检查"}</Link>}
                      {canPreview&&series.hasPixels?<button className="btn-link" onClick={()=>showSource(series.imageOccurrenceId)}>
                        {sourceDataset?"核对来源原片":"查看原片"}</button>:
                        sourceDataset||scope?<small>当前版本仅提供索引</small>:
                        series.hasPixels===false&&<small>仅索引</small>}
                      {canEdit && <button type="button" className="btn-link btn-link-danger" onClick={() => void handleUnlinkModality("PACS", series.imageOccurrenceId)}>
                        申请解绑序列
                      </button>}
                    </div>
                  </div>
                  <div className="panel-body">
                    {canReport&&!scope&&series.reportAvailable&&<LinkedReport key={series.imageOccurrenceId} series={series.imageOccurrenceId}
                      scope={{tenantId,version:release.version}}/>}
                    <div className="kv-grid">
                      <div className="kv-item">
                        <div className="kv-key">解剖部位 (RadLex) / 侧别标记</div>
                        <div className="kv-val">
                          {[sourceName(series.bodyPartLabel,series.bodyPartStdName),series.radlexBodyPartCode,
                            codeName(series.lateralityStd)].filter(Boolean).join(" · ")||"未提供"}
                        </div>
                      </div>
                      <div className="kv-item">
                        {series.alignmentSource&&<div className="kv-key">关联依据　{sourceLabel(series.alignmentSource)}</div>}
                        {series.rawSeriesDesc&&<><div className="kv-key">技师原始序列描述</div>
                          <div className="kv-val mono">{series.rawSeriesDesc}</div></>}
                      </div>
                      <div className="kv-item">
                        <div className="kv-key">层厚 / 帧数 / 库内期相标记</div>
                        <div className="kv-val mono">
                          {series.sliceThicknessMm != null ? `${series.sliceThicknessMm} mm` : "未提供"} ·{" "}
                          {series.instanceSliceCount} 帧 · {codeName(series.contrastPhase)||"未提供"}
                        </div>
                      </div>
                      <div className="kv-item">
                        <div className="kv-key">像素脱敏与层连续性核验</div>
                        <div className="kv-val" style={{ display: "flex", gap: 12 }}>
                          <StatusDot
                            tone={series.pixelDeidVerified ? "success" : "danger"}
                            label={series.pixelDeidVerified ? "像素脱敏通过" : "待擦除"}
                          />
                          <StatusDot
                            tone={series.sliceContinuityPass ? "success" : "warning"}
                            label={series.sliceContinuityPass ? "序列连续" : "存在断层"}
                          />
                        </div>
                      </div>
                      {(series.studyInstanceUid||series.dicomwebWadoUri)&&<div className="kv-item" style={{ gridColumn: "1 / -1" }}>
                        <div className="kv-key">合规重映射 StudyInstanceUID / DICOMweb WADO-RS URI</div>
                        <div className="code-block" style={{ marginTop: 4 }}>
                          UID: {series.studyInstanceUid}
                          {"\n"}URI: {series.dicomwebWadoUri}
                        </div>
                      </div>}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {currentTab === "lineage" && (
            <div className="panel" style={{ marginBottom: 0 }}>
              <div className="panel-header">
                <h4 className="panel-title">全生命周期字段级血缘与国密 SM3 节点存证</h4>
              </div>
              <div className="panel-body">
                {(ep.lineageTrace ?? []).length === 0 ? (
                  <div className="empty-state">暂无血缘追踪节点</div>
                ) : (
                  <div className="timeline">
                    {(ep.lineageTrace ?? []).map((node, idx) => (
                      <div key={`${node.stage}-${idx}`} className="timeline-item">
                        <div
                          style={{
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "space-between",
                            gap: 8,
                          }}
                        >
                          <span style={{ fontWeight: 600 }}>{node.stage}</span>
                          <span className="mono text-muted">{node.timestamp}</span>
                        </div>
                        <div className="text-secondary" style={{ marginTop: 2 }}>
                          {node.detail}
                        </div>
                        <div className="text-muted" style={{ fontSize: 11, marginTop: 2 }}>
                          执行主体：{node.operator} · SM3 节点摘要：
                          <span className="mono">{node.sm3Digest}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
