import React, { lazy, Suspense, useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { errorMessage } from "../pilot/api";
import { usePlatform } from "../context/PlatformContext";
import { IconClose } from "./Icons";
import { StatusDot } from "./StatusDot";
import { Pager } from "./RecordBrowser";
import { Alignment, sourceLabel } from "./Alignment";

const SourceViewer=lazy(()=>import("./source/SourceViewer"));

type DrawerTab = "sources" | "overview" | "lis" | "emr" | "pacs" | "lineage";

export const Episode360Drawer: React.FC = () => {
  const { canEdit: editor, board, session, release, drawerEpisode, closeEpisodeDrawer, openEpisodeDrawer, notify, bumpRefresh } =
    usePlatform();
  // Inspection from a project is read-only. Edit in the assigned tool instead.
  const canEdit = editor && !board && !drawerEpisode?.focus;
  const target = drawerEpisode?.focus?.id;
  const [activeTab, setActiveTab] = useState<DrawerTab>(drawerEpisode?.focus?.tab ?? "overview");
  const [sourceId, selectSource] = useState(target);
  const [term, setTerm] = useState("");
  const [page, setPage] = useState(1);
  const first = <T,>(rows: T[], key:keyof T) => target
    ? [...rows.filter(r=>r[key]===target), ...rows.filter(r=>r[key]!==target)] : rows;
  const [archiving, setArchiving] = useState(false);

  const [labError, warn] = useState("");
  useEffect(() => {
    if (activeTab !== "lis" || !drawerEpisode?.labsDeferred) return;
    const request = new AbortController();
    warn("");
    governanceClient.data<typeof drawerEpisode>("records/episode", {
      episodeId: drawerEpisode.episodeId, version: release.version,
    }, request.signal).then(ep => {
      if (!request.signal.aborted) openEpisodeDrawer({...drawerEpisode, lisDetails: ep.lisDetails, labsDeferred: false});
    }).catch(e => { if (!request.signal.aborted) warn(errorMessage(e)); });
    return () => request.abort();
  }, [activeTab, drawerEpisode, openEpisodeDrawer, release.version]);

  if (!drawerEpisode) return null;

  const ep = drawerEpisode;
  const standalone = ep.visitTypeStd==="独立资料" || ep.alignmentMethod==="STANDALONE";
  const labs = first(ep.lisDetails ?? [], "measurementId").filter(r=>!term ||
    [r.localCode,r.localItemName,r.loincStdName,r.loincCode,r.unitStd].join(" ").toLowerCase().includes(term.toLowerCase()));
  const current = Math.min(page,Math.max(1,Math.ceil(labs.length/20)));
  const canPreview=session.user.role!=="VIEWER" && (!!ep.sourceImages?.length ||
    ep.pacsSeriesList.some(s=>s.hasPixels) || ep.emrNotes?.some(n=>!!n.pdfPages));
  const sourceDataset=ep.focus?.sourceDataset;
  const currentTab=activeTab==="sources"&&!canPreview?"overview":activeTab;
  const pendingPixels = ep.pacsSeriesList.some(series => !series.pixelDeidVerified);
  const canArchive = canEdit && !ep.archiveNo && ep.crossModalQcStatus === "PASS" && !pendingPixels;

  const handleUnlinkModality = async (modality: "LIS" | "PACS", recordId: string) => {
    try {
      await governanceClient.manualFusionLink(ep.episodeId, modality, recordId, "UNLINK", "360° 档案中人工解绑");
      bumpRefresh();
      notify(`已将 ${modality} 记录 ${recordId} 解绑并退回孤儿池`, "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "解绑失败", "danger");
    }
  };

  const handleQuickArchive = async () => {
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
      <div className="drawer-panel">
        <div className="drawer-header">
          <div style={{ minWidth: 0 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span className="mono" style={{ fontSize: 14, fontWeight: 600 }}>
                {ep.episodeId}
              </span>
              <span className="neutral-chip">{ep.episodeCategory}</span>
              {ep.crossModalQcStatus === "PASS" ? (
                <StatusDot tone="success" label="跨模态质控通过" />
              ) : (
                <StatusDot tone="danger" label="跨模态冲突拦截" />
              )}
            </div>
            <div className="text-secondary" style={{ fontSize: 12, marginTop: 4 }}>
              {standalone?"独立资料 · 未关联患者或就诊":<>主索引 <span className="mono">{ep.personId}</span> · 主诊断{" "}
              <span className="mono">{ep.primaryIcd10Code}</span> {ep.primaryIcd10Name}
              {ep.deptName ? ` · ${ep.deptName}` : ""}</>}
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
              onClick={() => setActiveTab(key)}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="drawer-body">
          {ep.conflictDetail && (
            <div className="inline-banner danger">
              <span>跨模态质控拦截原因：{ep.conflictDetail}</span>
            </div>
          )}

          {currentTab === "overview" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="panel" style={{ marginBottom: 0 }}>
                <div className="panel-header">
                  <h4 className="panel-title">{standalone?"独立资料及来源":"核心人口学与融合指标"}</h4>
                </div>
                <div className="panel-body">
                  <div className="kv-grid">
                    {!standalone&&<><div className="kv-item">
                      <div className="kv-key">伪匿名主索引 (EMPI)</div>
                      <div className="kv-val mono">{ep.personId}</div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">就诊主标识 (Visit ID)</div>
                      <div className="kv-val mono">{ep.visitOccurrenceId}</div>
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
                      <div className="kv-key">来源批次</div><div className="kv-val mono">{ep.batchId}</div>
                    </div>}
                    {!standalone&&<>{(ep.localDiagName || ep.localDiagCode) && <div className="kv-item">
                      <div className="kv-key">原诊断</div><div className="kv-val">{ep.localDiagCode} {ep.localDiagName}</div>
                    </div>}
                    <div className="kv-item">
                      <div className="kv-key">诊断 {ep.diagnosisRevision ? "· 映射 #"+ep.diagnosisRevision+" · "+ep.diagnosisVersion : ""}</div>
                      <div className="kv-val">{ep.primaryIcd10Code || "无标准码"} {ep.primaryIcd10Name}</div>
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
                          ep.primaryProcName || "无手术操作记录"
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
                    <div className="kv-item">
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
                    </div>
                  </div>
                </div>
              </div>

            </div>
          )}

          {currentTab === "sources" && canPreview && <Suspense fallback={<p role="status">读取原件…</p>}>
            {sourceDataset&&<p className="rb-note">正在核对该版本对应的当前来源原片，原片不随快照导出。</p>}
            <SourceViewer key={ep.episodeId} episode={ep} sourceId={sourceId}/>
          </Suspense>}
          {currentTab === "lis" && ep.labsDeferred && (labError ?
            <p role="alert">{labError}</p> : <p role="status">正在读取本次就诊的检验明细…</p>)}
          {currentTab === "lis" && !ep.labsDeferred && (
            <div className="panel" style={{ marginBottom: 0 }}>
              <div className="panel-header">
                <h4 className="panel-title">检验明细 · {labs.length} 条</h4>
                <input type="search" aria-label="筛选本次检验" placeholder="项目、编码或单位" value={term} onChange={e=>{setTerm(e.target.value);setPage(1);}}/>
                <Pager page={current} go={setPage} size={20} total={labs.length}/>
              </div>
              <div className="panel-body-flush">
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>LOINC 编码</th>
                        <th>项目名称</th>
                        <th>结果</th>
                        <th>记录单位</th>
                        <th>参考区间</th>
                        <th>状态标记</th>
                        <th>偏移检验时间</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {labs.length === 0 ? (
                        <tr>
                          <td colSpan={8} className="empty-state">
                            没有符合条件的检验记录
                          </td>
                        </tr>
                      ) : (
                        labs.slice((current-1)*20,current*20).map((row) => (
                          <tr key={row.measurementId} className={row.measurementId===target?"rb-hit":""}>
                            <td className="mono">{row.loincCode==="LOINC-UNMAPPED"?"未映射":row.loincCode}
                              {row.mappingRevision && <small> · #{row.mappingRevision} / {row.standardVersion}</small>}</td>
                            <td>
                              <div>{row.localCode} {row.localItemName}</div>
                              {row.measurementId===target && <small>当前记录 · {row.measurementId} · {row.batchId}</small>}
                              <div className="text-muted" style={{ fontSize: 11 }}>
                                {row.loincStdName!==row.localItemName && row.loincStdName}{row.alignmentSource ? ` · ${sourceLabel(row.alignmentSource)}` : ""}
                              </div>
                            </td>
                            <td className="mono" style={{ fontWeight: 600 }}>
                              {row.resultTextWithheld ? "文本已隐藏" : ((row.valueAsConcept || row.valueAsNumber) ?? "未提供")}
                            </td>
                            <td className="mono">{row.unitStd}</td>
                            <td className="mono text-secondary">
                              {row.rangeLow != null && row.rangeHigh != null
                                ? `${row.rangeLow} - ${row.rangeHigh}`
                                : "--"}
                            </td>
                            <td>
                              {row.abnormalFlag === "CRITICAL_PANIC" ? (
                                <StatusDot tone="danger" label="危急值" />
                              ) : row.abnormalFlag === "HIGH" ? (
                                <StatusDot tone="warning" label="偏高" />
                              ) : row.abnormalFlag === "LOW" ? (
                                <StatusDot tone="info" label="偏低" />
                              ) : row.abnormalFlag === "NORMAL" ? (
                                <StatusDot tone="success" label="正常" />
                              ) : row.abnormalFlag === "ABNORMAL" ? (
                                <StatusDot tone="warning" label="原表异常" />
                              ) : (
                                <span className="text-secondary">未提供</span>
                              )}
                            </td>
                            <td className="mono text-secondary">{row.measureTimeShifted}</td>
                            <td>
                              {canEdit && <button type="button" className="btn-link btn-link-danger" onClick={() => void handleUnlinkModality("LIS", row.measurementId)}>
                                解绑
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
                first(ep.emrNotes ?? [],"noteChunkId").map((note) => (
                  <div key={note.noteChunkId} className="panel" style={{ marginBottom: 0 }}>
                    <div className="panel-header">
                      <div>
                        <span className="panel-title">{note.noteDomain}</span>
                        <span className="panel-subtitle mono">{note.sectionStdCode}{note.docDateShifted && " · 平移日期 "+note.docDateShifted}</span>
                      </div>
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
                            lineHeight: 1.65,
                          }}
                        >
                          {note.deidCleanText}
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
              {sourceDataset&&<small>版本快照保留序列信息，不含原片。</small>}
              {first(ep.pacsSeriesList,"imageOccurrenceId").map(series => (
                <div key={series.imageOccurrenceId} className="panel" style={{ marginBottom: 0 }}>
                  <div className="panel-header">
                    <div>
                      <span className="panel-title">序列 {ep.pacsSeriesList.indexOf(series)+1} · {series.stdProtocolName} · {series.instanceSliceCount} 帧</span>
                      <span className="panel-subtitle mono">{series.stdProtocolCode} {series.mappingRevision && "· 复核 #"+series.mappingRevision+" · "+series.standardVersion}</span>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span className="neutral-chip">{series.modalityCode}</span>
                      {canPreview&&series.hasPixels?<button className="btn-link" onClick={()=>{selectSource(series.imageOccurrenceId);setActiveTab("sources");}}>查看原片</button>:
                        sourceDataset?<small>当前版本仅提供索引</small>:
                        series.hasPixels===false&&<small>仅索引</small>}
                      {canEdit && <button type="button" className="btn-link btn-link-danger" onClick={() => void handleUnlinkModality("PACS", series.imageOccurrenceId)}>
                        解绑序列
                      </button>}
                    </div>
                  </div>
                  <div className="panel-body">
                    <div className="kv-grid">
                      <div className="kv-item">
                        <div className="kv-key">解剖部位 (RadLex) / 侧别</div>
                        <div className="kv-val">
                          {series.bodyPartStdName} (<span className="mono">{series.radlexBodyPartCode}</span>) ·{" "}
                          <span className="mono">{series.lateralityStd}</span>
                        </div>
                      </div>
                      <div className="kv-item">
                        {series.alignmentSource&&<div className="kv-key">关联依据　{sourceLabel(series.alignmentSource)}</div>}
                        {series.rawSeriesDesc&&<><div className="kv-key">技师原始序列描述</div>
                          <div className="kv-val mono">{series.rawSeriesDesc}</div></>}
                      </div>
                      <div className="kv-item">
                        <div className="kv-key">层厚 / 层数 / 增强期相</div>
                        <div className="kv-val mono">
                          {series.sliceThicknessMm != null ? `${series.sliceThicknessMm} mm` : "N/A"} ·{" "}
                          {series.instanceSliceCount} 层 · {series.contrastPhase}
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
              ))}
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
