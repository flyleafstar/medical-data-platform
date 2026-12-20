import React, { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  FusionWindowPolicy,
  MultimodalEpisode,
  OrphanModalityRecord,
} from "../types/cdm";

export const FusionPage: React.FC = () => {
  const navigate = useNavigate();
  const { openEpisodeDrawer, notify, refreshTrigger, bumpRefresh } = usePlatform();

  const [policies, setPolicies] = useState<FusionWindowPolicy[]>(() =>
    governanceClient.getFusionPoliciesSnapshot()
  );
  const [selectedPolicyId, setSelectedPolicyId] = useState<string>(
    policies[0]?.policyId ?? ""
  );
  const [lisPreDays, setLisPreDays] = useState<number>(14);
  const [lisPostDays, setLisPostDays] = useState<number>(7);
  const [pacsPreDays, setPacsPreDays] = useState<number>(30);
  const [pacsPostDays, setPacsPostDays] = useState<number>(7);
  const [priorityExactKey, setPriorityExactKey] = useState<boolean>(true);
  const [deptMatchHint, setDeptMatchHint] = useState<string>("");
  const [categoryFilter, setCategoryFilter] = useState<string>("ALL");

  const [episodes, setEpisodes] = useState<MultimodalEpisode[]>(() =>
    governanceClient.getEpisodesSnapshot()
  );
  const [orphans, setOrphans] = useState<OrphanModalityRecord[]>(() =>
    governanceClient.getOrphanRecordsSnapshot()
  );
  const [orphanTargets, setOrphanTargets] = useState<Record<string, string>>({});
  const [fusing, setFusing] = useState(false);

  useEffect(() => {
    const nextPolicies = governanceClient.getFusionPoliciesSnapshot();
    const nextEpisodes = governanceClient.getEpisodesSnapshot();
    const nextOrphans = governanceClient.getOrphanRecordsSnapshot();
    setPolicies(nextPolicies);
    setEpisodes(nextEpisodes);
    setOrphans(nextOrphans);
    if (nextPolicies.length > 0 && !nextPolicies.some((p) => p.policyId === selectedPolicyId)) {
      const p0 = nextPolicies[0];
      setSelectedPolicyId(p0.policyId);
      setLisPreDays(p0.lisWindowPreDays);
      setLisPostDays(p0.lisWindowPostDays);
      setPacsPreDays(p0.pacsWindowPreDays);
      setPacsPostDays(p0.pacsWindowPostDays);
      setPriorityExactKey(p0.priorityExactKey);
      setDeptMatchHint(p0.deptMatchHint ?? "");
    }
  }, [refreshTrigger]); // eslint-disable-line react-hooks/exhaustive-deps

  const handlePolicySelect = (policyId: string) => {
    setSelectedPolicyId(policyId);
    const found = policies.find((p) => p.policyId === policyId);
    if (found) {
      setLisPreDays(found.lisWindowPreDays);
      setLisPostDays(found.lisWindowPostDays);
      setPacsPreDays(found.pacsWindowPreDays);
      setPacsPostDays(found.pacsWindowPostDays);
      setPriorityExactKey(found.priorityExactKey);
      setDeptMatchHint(found.deptMatchHint ?? "");
    }
  };

  const handleSaveCurrentPolicy = async () => {
    const found = policies.find((p) => p.policyId === selectedPolicyId);
    if (!found) return;
    setFusing(true);
    try {
      await governanceClient.saveFusionPolicy({
        ...found,
        lisWindowPreDays: lisPreDays,
        lisWindowPostDays: lisPostDays,
        pacsWindowPreDays: pacsPreDays,
        pacsWindowPostDays: pacsPostDays,
        priorityExactKey,
        deptMatchHint,
      });
      bumpRefresh();
      notify(`已保存「${found.episodeType}」融合策略并重新计算全库事件包`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存策略失败", "danger");
    } finally {
      setFusing(false);
    }
  };

  const handleExecuteFusion = async () => {
    setFusing(true);
    try {
      const res = await governanceClient.fusePatientEpisodes(pacsPreDays, pacsPostDays);
      setEpisodes(res.data);
      setOrphans(governanceClient.getOrphanRecordsSnapshot());
      bumpRefresh();
      const conflictCnt = res.data.filter((e) => e.crossModalQcStatus === "CONFLICT_BLOCKED").length;
      notify(
        `多模态融合重算完成（前 ${pacsPreDays}d / 后 ${pacsPostDays}d）：共 ${res.data.length} 个事件包，冲突拦截 ${conflictCnt} 个`,
        conflictCnt > 0 ? "warning" : "success"
      );
    } finally {
      setFusing(false);
    }
  };

  const handleManualLink = async (orphan: OrphanModalityRecord) => {
    const targetEpisodeId =
      orphanTargets[orphan.recordId] ||
      orphan.candidateEpisodeIds[0] ||
      episodes[0]?.episodeId ||
      "";
    if (!targetEpisodeId) {
      notify("请选择要挂接的目标融合事件包", "warning");
      return;
    }
    setFusing(true);
    try {
      await governanceClient.manualFusionLink(
        targetEpisodeId,
        orphan.modality,
        orphan.recordId,
        "LINK",
        "医生手动多模态挂接"
      );
      bumpRefresh();
      notify(`已将 ${orphan.modality} 记录 ${orphan.recordId} 手动融合至事件包 ${targetEpisodeId}`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "手动挂接失败", "danger");
    } finally {
      setFusing(false);
    }
  };

  const categories = Array.from(new Set(episodes.map((e) => e.episodeCategory)));
  const filteredEpisodes =
    categoryFilter === "ALL" ? episodes : episodes.filter((e) => e.episodeCategory === categoryFilter);

  const exactCnt = episodes.filter((e) => e.alignmentMethod === "EXACT_APPLY_NO").length;
  const windowCnt = episodes.filter((e) => e.alignmentMethod === "TEMPORAL_WINDOW").length;
  const conflictCnt = episodes.filter((e) => e.crossModalQcStatus === "CONFLICT_BLOCKED").length;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">数据融合</h1>
          <p className="page-desc">
            支持分病种 LIS/PACS 差异化时间窗融合、无申请单外键智能对齐，以及对时间窗外孤儿检验/影像记录的手动挂接与解绑。
          </p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" disabled={fusing} onClick={handleSaveCurrentPolicy}>
            保存当前病种策略
          </button>
          <button type="button" className="btn btn-primary" disabled={fusing} onClick={handleExecuteFusion}>
            {fusing ? "融合计算中..." : "全局重算多模态融合"}
          </button>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">已融合事件包</div>
          <div className="kpi-value">{episodes.length}</div>
          <div className="kpi-sub">精确主键 {exactCnt} · 时间窗/人工 {windowCnt}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">待人工挂接孤儿记录</div>
          <div className="kpi-value">{orphans.length}</div>
          <div className="kpi-sub">超时间窗或缺失申请单的 LIS/EMR/PACS</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">四域完备事件包</div>
          <div className="kpi-value">{episodes.filter((e) => e.modalitiesBitmap.length >= 4).length}</div>
          <div className="kpi-sub">同时涵盖 HIS + LIS + EMR + PACS</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">跨模态冲突拦截</div>
          <div className="kpi-value">{conflictCnt}</div>
          <div className="kpi-sub">需在质量校验修正侧别或异常后归档</div>
        </div>
      </div>

      {/* 分病种/分模态时间窗策略配置 */}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">分病种 / 分模态临床时间窗策略配置</h2>
            <span className="panel-subtitle">不同临床场景（手术/介入/慢病）可分别设置 LIS 检验与 PACS 影像的前后对齐窗口</span>
          </div>
        </div>
        <div className="panel-body">
          <div className="form-grid form-grid-4" style={{ marginBottom: 10 }}>
            <div className="field-group">
              <label className="field-label">病种融合策略</label>
              <select value={selectedPolicyId} onChange={(e) => handlePolicySelect(e.target.value)}>
                {policies.map((p) => (
                  <option key={p.policyId} value={p.policyId}>
                    {p.episodeType} {p.deptMatchHint ? `(${p.deptMatchHint})` : "(通用兜底)"}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label className="field-label">LIS 检验窗口 (入院前 / 出院后 天)</label>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                <input type="number" min={0} max={180} value={lisPreDays} onChange={(e) => setLisPreDays(Number(e.target.value))} title="LIS 前窗天数" />
                <input type="number" min={0} max={180} value={lisPostDays} onChange={(e) => setLisPostDays(Number(e.target.value))} title="LIS 后窗天数" />
              </div>
            </div>
            <div className="field-group">
              <label className="field-label">PACS 影像窗口 (入院前 / 出院后 天)</label>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                <input type="number" min={0} max={180} value={pacsPreDays} onChange={(e) => setPacsPreDays(Number(e.target.value))} title="PACS 前窗天数" />
                <input type="number" min={0} max={180} value={pacsPostDays} onChange={(e) => setPacsPostDays(Number(e.target.value))} title="PACS 后窗天数" />
              </div>
            </div>
            <div className="field-group">
              <label className="field-label">科室匹配关键词</label>
              <input type="text" value={deptMatchHint} placeholder="留空表示全局默认策略" onChange={(e) => setDeptMatchHint(e.target.value)} />
            </div>
          </div>
        </div>
      </div>

      {/* 未关联孤儿记录池（手动融合） */}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">未关联孤儿记录池 — 手动多模态融合 ({orphans.length})</h2>
            <span className="panel-subtitle">针对超出自动时间窗（如术后远期复查 CT、外院带入检验）的记录，可由医生人工确认挂接到对应事件包</span>
          </div>
        </div>
        <div className="panel-body-flush">
          {orphans.length === 0 ? (
            <div className="empty-state">当前科研库全部 LIS / EMR / PACS 记录均已成功融合，无游离孤儿记录。</div>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>模态 / 记录号</th>
                    <th>归属患者 EMPI</th>
                    <th>检查日期</th>
                    <th>记录摘要</th>
                    <th>未自动融合原因</th>
                    <th>挂接目标事件包</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {orphans.map((o) => {
                    const defaultEp = o.candidateEpisodeIds[0] || episodes[0]?.episodeId || "";
                    const chosenEp = orphanTargets[o.recordId] ?? defaultEp;
                    return (
                      <tr key={`${o.modality}_${o.recordId}`}>
                        <td>
                          <span className="neutral-chip mono">{o.modality}</span>{" "}
                          <span className="mono" style={{ fontWeight: 600 }}>{o.recordId}</span>
                        </td>
                        <td className="mono">{o.personId}</td>
                        <td className="mono">{o.eventDate}</td>
                        <td><strong>{o.summary}</strong></td>
                        <td className="text-muted" style={{ fontSize: 12 }}>{o.reason}</td>
                        <td>
                          <select
                            className="field-control"
                            style={{ minWidth: 190 }}
                            value={chosenEp}
                            onChange={(e) =>
                              setOrphanTargets((prev) => ({ ...prev, [o.recordId]: e.target.value }))
                            }
                          >
                            {episodes.map((ep) => (
                              <option key={ep.episodeId} value={ep.episodeId}>
                                {ep.episodeId} ({ep.primaryIcd10Name})
                                {o.candidateEpisodeIds.includes(ep.episodeId) ? " [同患者]" : ""}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            disabled={fusing || !chosenEp}
                            onClick={() => handleManualLink(o)}
                          >
                            手动挂接
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      {/* 融合事件包列表 */}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">多模态临床事件融合包列表 ({filteredEpisodes.length})</h2>
            <span className="panel-subtitle">点击「360° 档案」可检视全模态明细与解绑误关联项，点击「临床标注」直接进入 EMR/ROI 标注</span>
          </div>
          <select
            className="field-control"
            style={{ width: 200 }}
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
          >
            <option value="ALL">全部事件分类</option>
            {categories.map((cat) => (
              <option key={cat} value={cat}>{cat}</option>
            ))}
          </select>
        </div>
        <div className="panel-body-flush">
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>事件包 ID / EMPI</th>
                  <th>科室 / 锚点日期</th>
                  <th>主诊断 (ICD-10)</th>
                  <th>对齐方式</th>
                  <th>模态覆盖</th>
                  <th>LIS / 实体 / PACS / ROI</th>
                  <th>跨模态质控</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filteredEpisodes.map((ep) => (
                  <tr key={ep.episodeId}>
                    <td>
                      <div className="mono" style={{ fontWeight: 600 }}>{ep.episodeId}</div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>{ep.personId}</div>
                    </td>
                    <td>
                      <div>{ep.deptName ?? "--"}</div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>{ep.anchorEventDate}</div>
                    </td>
                    <td>
                      <div>{ep.primaryIcd10Name}</div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>{ep.primaryIcd10Code}</div>
                    </td>
                    <td>
                      <div>{ep.alignmentMethod === "EXACT_APPLY_NO" ? "主键精确关联" : "时间窗/人工融合"}</div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>{Math.round(ep.alignmentConfidence * 100)}%</div>
                    </td>
                    <td>
                      <div className="neutral-chip-list">
                        {ep.modalitiesBitmap.map((m) => <span key={m} className="neutral-chip">{m}</span>)}
                      </div>
                    </td>
                    <td className="mono">
                      {ep.lisMetricCount} / {ep.emrEntityCount} / {ep.pacsSeriesList.length} / {ep.imageFeatures?.length ?? 0}
                    </td>
                    <td>
                      {ep.crossModalQcStatus === "PASS" ? (
                        <StatusDot tone="success" label="质控通过" />
                      ) : (
                        <StatusDot tone="danger" label="冲突拦截" />
                      )}
                    </td>
                    <td>
                      <div style={{ display: "flex", gap: 8, whiteSpace: "nowrap" }}>
                        <button type="button" className="btn-link" onClick={() => openEpisodeDrawer(ep)}>360° 档案</button>
                        <button type="button" className="btn-link" onClick={() => navigate(`/annotation?episodeId=${encodeURIComponent(ep.episodeId)}`)}>
                          临床标注
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
};
