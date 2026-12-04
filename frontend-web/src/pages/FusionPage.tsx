import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type { FusionWindowPolicy, MultimodalEpisode } from "../types/cdm";

export const FusionPage: React.FC = () => {
  const { openEpisodeDrawer, notify, refreshTrigger } = usePlatform();

  const [policies] = useState<FusionWindowPolicy[]>(() =>
    governanceClient.getFusionPoliciesSnapshot()
  );
  const [selectedPolicyId, setSelectedPolicyId] = useState<string>(
    policies[0]?.policyId ?? "POL_PERIOP_TUMOR"
  );
  const [windowPreDays, setWindowPreDays] = useState<number>(14);
  const [windowPostDays, setWindowPostDays] = useState<number>(7);
  const [priorityExactKey, setPriorityExactKey] = useState<boolean>(true);
  const [categoryFilter, setCategoryFilter] = useState<string>("ALL");

  const [episodes, setEpisodes] = useState<MultimodalEpisode[]>(() =>
    governanceClient.getEpisodesSnapshot()
  );
  const [fusing, setFusing] = useState(false);

  useEffect(() => {
    setEpisodes(governanceClient.getEpisodesSnapshot());
  }, [refreshTrigger]);

  const handlePolicySelect = (policyId: string) => {
    setSelectedPolicyId(policyId);
    const found = policies.find((p) => p.policyId === policyId);
    if (found) {
      setWindowPreDays(found.pacsWindowPreDays);
      setWindowPostDays(found.pacsWindowPostDays);
      setPriorityExactKey(found.priorityExactKey);
    }
  };

  const handleExecuteFusion = async () => {
    if (windowPreDays < 0 || windowPostDays < 0) {
      notify("时间窗天数必须为非负整数", "warning");
      return;
    }
    setFusing(true);
    try {
      const res = await governanceClient.fusePatientEpisodes(windowPreDays, windowPostDays);
      setEpisodes(res.data);
      const conflictCnt = res.data.filter((e) => e.crossModalQcStatus === "CONFLICT_BLOCKED").length;
      notify(
        `多模态融合执行完成（前窗 ${windowPreDays} 天 / 后窗 ${windowPostDays} 天）：共生成 ${res.data.length} 个事件包，其中跨模态冲突拦截 ${conflictCnt} 个`,
        conflictCnt > 0 ? "warning" : "success"
      );
    } finally {
      setFusing(false);
    }
  };

  const filteredEpisodes =
    categoryFilter === "ALL"
      ? episodes
      : episodes.filter((e) => e.episodeCategory === categoryFilter);

  const exactCnt = episodes.filter((e) => e.alignmentMethod === "EXACT_APPLY_NO").length;
  const windowCnt = episodes.filter((e) => e.alignmentMethod === "TEMPORAL_WINDOW").length;
  const conflictCnt = episodes.filter((e) => e.crossModalQcStatus === "CONFLICT_BLOCKED").length;

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">数据融合</h1>
          <p className="page-desc">
            L2 病程时空多模态融合工作台：优先使用申请单号硬关联，缺失外键时按临床时间窗自动聚合 HIS、LIS、EMR 与 PACS 序列并执行跨模态侧别质控。
          </p>
        </div>
        <div className="page-actions">
          <button
            type="button"
            className="btn btn-primary"
            disabled={fusing}
            onClick={handleExecuteFusion}
          >
            {fusing ? "融合计算中..." : "执行多模态融合"}
          </button>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">已融合事件包总数</div>
          <div className="kpi-value">{episodes.length}</div>
          <div className="kpi-sub">写入 Doris cdm_episode_fusion</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">申请单精确关联</div>
          <div className="kpi-value">{exactCnt}</div>
          <div className="kpi-sub">EXACT_APPLY_NO 硬主键对齐</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">时间窗智能对齐</div>
          <div className="kpi-value">{windowCnt}</div>
          <div className="kpi-sub">TEMPORAL_WINDOW (前 {windowPreDays}d / 后 {windowPostDays}d)</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">跨模态冲突拦截</div>
          <div className="kpi-value">{conflictCnt}</div>
          <div className="kpi-sub">须在质量校验队列修正后方可归档</div>
        </div>
      </div>

      {/* 时间窗融合策略配置面板 */}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">临床时间窗对齐参数配置 (POST /api/v1/fusion/execute)</h2>
            <span className="panel-subtitle">调整锚点事件前后时间窗参数后可重新触发全量/增量事件包融合</span>
          </div>
        </div>
        <div className="panel-body">
          <div className="form-grid form-grid-4">
            <div className="field-group">
              <label className="field-label">病程融合策略模板</label>
              <select
                value={selectedPolicyId}
                onChange={(e) => handlePolicySelect(e.target.value)}
              >
                {policies.map((p) => (
                  <option key={p.policyId} value={p.policyId}>
                    {p.episodeType} (锚点: {p.anchorEventDomain})
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label className="field-label">前向时间窗 windowPreDays (天)</label>
              <input
                type="number"
                min={0}
                max={90}
                value={windowPreDays}
                onChange={(e) => setWindowPreDays(Number(e.target.value))}
              />
            </div>
            <div className="field-group">
              <label className="field-label">后向时间窗 windowPostDays (天)</label>
              <input
                type="number"
                min={0}
                max={90}
                value={windowPostDays}
                onChange={(e) => setWindowPostDays(Number(e.target.value))}
              />
            </div>
            <div className="field-group">
              <label className="field-label">申请单精确键优先策略</label>
              <select
                value={priorityExactKey ? "1" : "0"}
                onChange={(e) => setPriorityExactKey(e.target.value === "1")}
              >
                <option value="1">优先申请单号，缺失降级时间窗</option>
                <option value="0">全量按临床时间窗聚合对齐</option>
              </select>
            </div>
          </div>
        </div>
      </div>

      {/* 融合事件包列表 */}
      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">多模态临床事件融合包列表 (CDM_EPISODE_FUSION)</h2>
            <span className="panel-subtitle">点击任意行「360° 档案」即可在右侧抽屉查看 HIS/LIS/EMR/PACS 全景明细</span>
          </div>
          <div className="toolbar-group">
            <select
              className="field-control"
              style={{ width: 180 }}
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value)}
            >
              <option value="ALL">全部事件分类</option>
              <option value="围手术期多模态包">围手术期多模态包</option>
              <option value="急性冠脉PCI多模态包">急性冠脉PCI多模态包</option>
              <option value="慢病随访多模态包">慢病随访多模态包</option>
            </select>
          </div>
        </div>
        <div className="panel-body-flush">
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>事件包 ID / EMPI</th>
                  <th>事件分类 / 科室</th>
                  <th>锚点日期</th>
                  <th>主诊断 (ICD-10)</th>
                  <th>对齐方式与置信度</th>
                  <th>模态完整度</th>
                  <th>LIS / EMR / PACS</th>
                  <th>跨模态质控</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filteredEpisodes.map((ep) => (
                  <tr key={ep.episodeId}>
                    <td>
                      <div className="mono" style={{ fontWeight: 500 }}>
                        {ep.episodeId}
                      </div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>
                        {ep.personId}
                      </div>
                    </td>
                    <td>
                      <div>{ep.episodeCategory}</div>
                      <div className="text-muted" style={{ fontSize: 11 }}>
                        {ep.deptName ?? "--"}
                      </div>
                    </td>
                    <td className="mono">{ep.anchorEventDate}</td>
                    <td>
                      <div>{ep.primaryIcd10Name}</div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>
                        {ep.primaryIcd10Code}
                      </div>
                    </td>
                    <td>
                      <div>
                        {ep.alignmentMethod === "EXACT_APPLY_NO"
                          ? "申请单精确关联"
                          : "时间窗智能对齐"}
                      </div>
                      <div className="mono text-muted" style={{ fontSize: 11 }}>
                        置信度 {ep.alignmentConfidence.toFixed(1)}%
                      </div>
                    </td>
                    <td>
                      <div className="neutral-chip-list">
                        {ep.modalitiesBitmap.map((m) => (
                          <span key={m} className="neutral-chip">
                            {m}
                          </span>
                        ))}
                      </div>
                    </td>
                    <td className="mono">
                      {ep.lisMetricCount} / {ep.emrEntityCount} / {ep.pacsSeriesList.length}
                    </td>
                    <td>
                      {ep.crossModalQcStatus === "PASS" ? (
                        <StatusDot tone="success" label="质控通过" />
                      ) : (
                        <StatusDot tone="danger" label="冲突拦截" />
                      )}
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => openEpisodeDrawer(ep)}
                      >
                        360° 档案
                      </button>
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
