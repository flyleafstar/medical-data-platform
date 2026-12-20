import React, { useState } from "react";
import { useNavigate } from "react-router-dom";
import { governanceClient } from "../api/governanceClient";
import { usePlatform } from "../context/PlatformContext";
import { IconClose } from "./Icons";
import { StatusDot } from "./StatusDot";

type DrawerTab = "overview" | "lis" | "emr" | "pacs" | "lineage";

export const Episode360Drawer: React.FC = () => {
  const navigate = useNavigate();
  const { drawerEpisode, closeEpisodeDrawer, openEpisodeDrawer, notify, bumpRefresh } =
    usePlatform();
  const [activeTab, setActiveTab] = useState<DrawerTab>("overview");
  const [archiving, setArchiving] = useState(false);

  if (!drawerEpisode) return null;

  const ep = drawerEpisode;
  const canArchive = !ep.archiveNo && ep.crossModalQcStatus === "PASS";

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
              主索引 <span className="mono">{ep.personId}</span> · 主诊断{" "}
              <span className="mono">{ep.primaryIcd10Code}</span> {ep.primaryIcd10Name}
              {ep.deptName ? ` · ${ep.deptName}` : ""}
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                const targetId = ep.episodeId;
                closeEpisodeDrawer();
                navigate(`/annotation?episodeId=${encodeURIComponent(targetId)}`);
              }}
            >
              前往临床标注
            </button>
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
            padding: "0 16px",
            borderBottom: "1px solid var(--border-default)",
            background: "#ffffff",
            flexShrink: 0,
          }}
        >
          {(
            [
              ["overview", "事件概览"],
              ["lis", `LIS检验 (${ep.lisDetails?.length ?? ep.lisMetricCount})`],
              ["emr", `EMR结构化 (${ep.emrNotes?.length ?? 0})`],
              ["pacs", `PACS影像 (${ep.pacsSeriesList.length})`],
              ["lineage", `血缘与存证 (${ep.lineageTrace?.length ?? 0})`],
            ] as Array<[DrawerTab, string]>
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`tab-btn${activeTab === key ? " active" : ""}`}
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

          {activeTab === "overview" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="panel" style={{ marginBottom: 0 }}>
                <div className="panel-header">
                  <h4 className="panel-title">L1/L2 核心标准化人口学与融合指标</h4>
                </div>
                <div className="panel-body">
                  <div className="kv-grid">
                    <div className="kv-item">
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
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">锚点事件日期（保距偏移）</div>
                      <div className="kv-val mono">{ep.anchorEventDate}</div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">多模态对齐算法与置信度</div>
                      <div className="kv-val">
                        {ep.alignmentMethod === "EXACT_APPLY_NO"
                          ? "申请单精确关联 (EXACT_APPLY_NO)"
                          : "临床时间窗对齐 (TEMPORAL_WINDOW)"}{" "}
                        · <span className="mono">{ep.alignmentConfidence.toFixed(1)}%</span>
                      </div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">主手术 / 操作 (ICD-9-CM-3)</div>
                      <div className="kv-val">
                        {ep.primaryProcIcd9 ? (
                          <>
                            <span className="mono">{ep.primaryProcIcd9}</span> {ep.primaryProcName}
                          </>
                        ) : (
                          "无手术操作记录"
                        )}
                      </div>
                    </div>
                    <div className="kv-item">
                      <div className="kv-key">四域模态完整度</div>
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
                        ) : (
                          <StatusDot tone="info" label="已融合，待提交归档" />
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              {ep.imageFeatures && ep.imageFeatures.length > 0 && (
                <div className="panel" style={{ marginBottom: 0 }}>
                  <div className="panel-header">
                    <h4 className="panel-title">MI-CDM 关键影像定量征象摘要</h4>
                  </div>
                  <div className="panel-body-flush">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>标准征象类型</th>
                          <th>解剖定位</th>
                          <th>侧别</th>
                          <th>定量参数</th>
                          <th>分级</th>
                          <th>抽取来源</th>
                        </tr>
                      </thead>
                      <tbody>
                        {ep.imageFeatures.map((feat) => (
                          <tr key={feat.imageFeatureId}>
                            <td>{feat.findingTypeStd}</td>
                            <td>{feat.anatomicSiteStd}</td>
                            <td className="mono">{feat.lateralityStd}</td>
                            <td className="mono">
                              {feat.maxDiameterMm != null ? `长径 ${feat.maxDiameterMm}mm` : ""}
                              {feat.solidRatioPct != null ? ` / 实性 ${feat.solidRatioPct}%` : ""}
                              {feat.stenosisPct != null ? `狭窄率 ${feat.stenosisPct}%` : ""}
                              {feat.maxDiameterMm == null && feat.stenosisPct == null ? "--" : ""}
                            </td>
                            <td className="mono">{feat.radsGrade ?? "--"}</td>
                            <td className="mono text-secondary">{feat.extractorProvenance}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          )}

          {activeTab === "lis" && (
            <div className="panel" style={{ marginBottom: 0 }}>
              <div className="panel-header">
                <h4 className="panel-title">LIS 标准化检验明细 (CDM_MEASUREMENT_LIS)</h4>
              </div>
              <div className="panel-body-flush">
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>LOINC 编码</th>
                        <th>项目名称</th>
                        <th>标准数值</th>
                        <th>国标单位</th>
                        <th>参考区间</th>
                        <th>状态标记</th>
                        <th>偏移检验时间</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ep.lisDetails ?? []).length === 0 ? (
                        <tr>
                          <td colSpan={8} className="empty-state">
                            当前事件包暂无已展开的 LIS 明细记录
                          </td>
                        </tr>
                      ) : (
                        (ep.lisDetails ?? []).map((row) => (
                          <tr key={row.measurementId}>
                            <td className="mono">{row.loincCode}</td>
                            <td>
                              <div>{row.localItemName}</div>
                              <div className="text-muted" style={{ fontSize: 11 }}>
                                {row.loincStdName}{row.alignmentSource ? ` · ${row.alignmentSource}` : ""}
                              </div>
                            </td>
                            <td className="mono" style={{ fontWeight: 600 }}>
                              {row.valueAsNumber ?? row.valueAsConcept ?? "--"}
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
                              ) : (
                                <StatusDot tone="success" label="正常" />
                              )}
                            </td>
                            <td className="mono text-secondary">{row.measureTimeShifted}</td>
                            <td>
                              <button type="button" className="btn-link btn-link-danger" onClick={() => void handleUnlinkModality("LIS", row.measurementId)}>
                                解绑
                              </button>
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

          {activeTab === "emr" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {(ep.emrNotes ?? []).length === 0 ? (
                <div className="panel">
                  <div className="empty-state">暂无 EMR 后结构化文书记录</div>
                </div>
              ) : (
                (ep.emrNotes ?? []).map((note) => (
                  <div key={note.noteChunkId} className="panel" style={{ marginBottom: 0 }}>
                    <div className="panel-header">
                      <div>
                        <span className="panel-title">{note.noteDomain}</span>
                        <span className="panel-subtitle mono">{note.sectionStdCode}</span>
                      </div>
                      <span className="neutral-chip">Qwen3-32B Guided JSON</span>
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
                      <div className="kv-grid">
                        <div className="kv-item">
                          <div className="kv-key">患者本人阳性概念 (Affirmative)</div>
                          <div className="neutral-chip-list" style={{ marginTop: 4 }}>
                            {note.affirmativeConcepts.map((c) => (
                              <span key={c} className="neutral-chip">
                                {c}
                              </span>
                            ))}
                          </div>
                        </div>
                        <div className="kv-item">
                          <div className="kv-key">已隔离的否认 / 家族史词条</div>
                          <div className="neutral-chip-list" style={{ marginTop: 4 }}>
                            {note.negatedOrFamilyTerms.map((c) => (
                              <span key={c} className="neutral-chip">
                                {c}
                              </span>
                            ))}
                          </div>
                        </div>
                      </div>
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>实体类型</th>
                            <th>实体文本</th>
                            <th>标准码</th>
                            <th>极性隔离</th>
                          </tr>
                        </thead>
                        <tbody>
                          {note.extractedEntities.map((ent, i) => (
                            <tr key={`${ent.stdCode}-${i}`}>
                              <td className="mono">{ent.entityType}</td>
                              <td>{ent.text}</td>
                              <td className="mono">{ent.stdCode}</td>
                              <td>
                                {ent.polarity === "POSITIVE" ? (
                                  <StatusDot tone="info" label="阳性确认" />
                                ) : ent.polarity === "FAMILY_HISTORY" ? (
                                  <StatusDot tone="neutral" label="家族史（检索默认排除）" />
                                ) : (
                                  <StatusDot tone="neutral" label="否认排除" />
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ))
              )}
            </div>
          )}

          {activeTab === "pacs" && (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {ep.pacsSeriesList.map((series) => (
                <div key={series.imageOccurrenceId} className="panel" style={{ marginBottom: 0 }}>
                  <div className="panel-header">
                    <div>
                      <span className="panel-title">{series.stdProtocolName}</span>
                      <span className="panel-subtitle mono">{series.stdProtocolCode}</span>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <span className="neutral-chip">{series.modalityCode}</span>
                      <button type="button" className="btn-link btn-link-danger" onClick={() => void handleUnlinkModality("PACS", series.imageOccurrenceId)}>
                        解绑序列
                      </button>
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
                        <div className="kv-key">技师原始序列描述</div>
                        <div className="kv-val mono">{series.rawSeriesDesc}</div>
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
                      <div className="kv-item" style={{ gridColumn: "1 / -1" }}>
                        <div className="kv-key">合规重映射 StudyInstanceUID / DICOMweb WADO-RS URI</div>
                        <div className="code-block" style={{ marginTop: 4 }}>
                          UID: {series.studyInstanceUid}
                          {"\n"}URI: {series.dicomwebWadoUri}
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}

          {activeTab === "lineage" && (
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
