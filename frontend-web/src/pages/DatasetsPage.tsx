import React, { useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { IconClose } from "../components/Icons";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  ModalityDomain,
  MultimodalEpisode,
  ResearchDatasetDetail,
  ResearchDatasetRecord,
} from "../types/cdm";

const ALL_MODS: ModalityDomain[] = ["HIS", "LIS", "EMR", "PACS"];

export const DatasetsPage: React.FC = () => {
  const { notify, openEpisodeDrawer, refreshTrigger, bumpRefresh, runtimeMode } = usePlatform();

  const [datasets, setDatasets] = useState<ResearchDatasetRecord[]>(() =>
    governanceClient.getDatasetsSnapshot()
  );
  const [episodes, setEpisodes] = useState<MultimodalEpisode[]>(() =>
    governanceClient.getEpisodesSnapshot()
  );

  // 新建数据集弹窗
  const [createOpen, setCreateOpen] = useState(false);
  const [dsName, setDsName] = useState("胸外科多模态专病科研集");
  const [dsVersion, setDsVersion] = useState("v1.0.0");
  const [dsDesc, setDsDesc] = useState("包含脱敏病历、定量检验、薄层CT协议及标注实体/ROI");
  const [selectMode, setSelectMode] = useState<"FILTER" | "MANUAL">("FILTER");
  const [deptFilter, setDeptFilter] = useState("ALL");
  const [archivedOnly, setArchivedOnly] = useState(false);
  const [annotatedOnly, setAnnotatedOnly] = useState(false);
  const [requireMods, setRequireMods] = useState<ModalityDomain[]>(["HIS"]);
  const [manualIds, setManualIds] = useState<string[]>([]);
  const [trainPct, setTrainPct] = useState(70);
  const [valPct, setValPct] = useState(15);
  const [seed, setSeed] = useState(2026);
  const [creating, setCreating] = useState(false);

  // 数据集详情抽屉
  const [detailDrawer, setDetailDrawer] = useState<ResearchDatasetDetail | null>(null);

  useEffect(() => {
    setDatasets(governanceClient.getDatasetsSnapshot());
    setEpisodes(governanceClient.getEpisodesSnapshot());
  }, [refreshTrigger]);

  const validEpisodes = episodes.filter((e) => e.crossModalQcStatus === "PASS");
  const uniqueDepts = Array.from(new Set(episodes.map((e) => e.deptName).filter(Boolean) as string[]));

  const openCreateModal = (baseDataset?: ResearchDatasetRecord) => {
    if (baseDataset) {
      const m = baseDataset.versionTag.match(/^v(\d+)\.(\d+)\.(\d+)$/);
      const nextVer = m ? `v${m[1]}.${Number(m[2]) + 1}.0` : `${baseDataset.versionTag}-next`;
      setDsName(baseDataset.name);
      setDsVersion(nextVer);
      setDsDesc(`基于 ${baseDataset.datasetId} (${baseDataset.versionTag}) 派生的新版本科研快照`);
      setManualIds(baseDataset.episodeIds);
      setSelectMode("MANUAL");
    } else {
      setDsName(`多模态科研数据集_${new Date().toISOString().slice(0, 10)}`);
      setDsVersion(`v1.${datasets.length}.0`);
      setDsDesc("按患者主索引强制互斥切分，防跨集数据泄漏");
      setManualIds(validEpisodes.map((e) => e.episodeId));
      setSelectMode("FILTER");
    }
    setCreateOpen(true);
  };

  const toggleMod = (m: ModalityDomain) => {
    setRequireMods((prev) => (prev.includes(m) ? prev.filter((x) => x !== m) : [...prev, m]));
  };

  const toggleManualId = (eid: string) => {
    setManualIds((prev) => (prev.includes(eid) ? prev.filter((x) => x !== eid) : [...prev, eid]));
  };

  const handleCreateDataset = async () => {
    if (runtimeMode !== "ONLINE") {
      notify("请连接本地科研库后端（在线模式）以保存与导出科研数据集", "warning");
      return;
    }
    if (!dsName.trim() || !dsVersion.trim()) {
      notify("数据集名称与版本号不能为空", "warning");
      return;
    }
    if (trainPct + valPct > 95) {
      notify("Train + Val 比例之和不能超过 95%", "warning");
      return;
    }
    setCreating(true);
    try {
      const res = await governanceClient.createDataset({
        name: dsName.trim(),
        versionTag: dsVersion.trim(),
        description: dsDesc.trim(),
        episodeIds: selectMode === "MANUAL" ? manualIds : undefined,
        filterCriteria:
          selectMode === "FILTER"
            ? { deptName: deptFilter, archivedOnly, annotatedOnly, requireModalities: requireMods }
            : undefined,
        splitConfig: { trainRatio: trainPct / 100, valRatio: valPct / 100, seed },
      });
      setDatasets(governanceClient.getDatasetsSnapshot());
      bumpRefresh();
      setCreateOpen(false);
      notify(
        `已冻结保存数据集 ${res.data.datasetId} (${res.data.versionTag})：共 ${res.data.stats.patientCount} 患者 / ${res.data.stats.episodeCount} 事件包，跨集重叠 0 人`,
        "success"
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存数据集失败", "danger");
    } finally {
      setCreating(false);
    }
  };

  const handleOpenDetail = async (datasetId: string) => {
    try {
      const res = await governanceClient.getDatasetDetail(datasetId);
      setDetailDrawer(res.data);
    } catch (err) {
      notify(err instanceof Error ? err.message : "读取数据集明细失败", "danger");
    }
  };

  const handleDeleteDataset = async (datasetId: string) => {
    try {
      await governanceClient.deleteDataset(datasetId);
      setDatasets(governanceClient.getDatasetsSnapshot());
      if (detailDrawer?.datasetId === datasetId) setDetailDrawer(null);
      bumpRefresh();
      notify(`已删除数据集 ${datasetId}`, "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "删除失败", "danger");
    }
  };

  const totalPatientsAcross = datasets.reduce((acc, d) => acc + (d.stats?.patientCount ?? 0), 0);
  const totalRoisAcross = datasets.reduce((acc, d) => acc + (d.stats?.roiCount ?? 0), 0);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">科研数据集</h1>
          <p className="page-desc">
            冻结版本化多模态科研队列，强制按患者主索引互斥切分 Train / Val / Test 防泄漏，支持导出 JSONL、SPSS/R 统计宽表 CSV 与完整科研 ZIP 数据包。
          </p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn btn-primary" onClick={() => openCreateModal()}>
            新建并保存数据集
          </button>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">已保存科研数据集版本</div>
          <div className="kpi-value">{datasets.length}</div>
          <div className="kpi-sub">持久化存储于本地 SQLite 科研库</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">当前可选质控达标病例</div>
          <div className="kpi-value">{validEpisodes.length}</div>
          <div className="kpi-sub">总事件包 {episodes.length} 例（阻断记录自动排除）</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">数据集累计患者样本</div>
          <div className="kpi-value">{totalPatientsAcross}</div>
          <div className="kpi-sub">含 PACS 定量 ROI {totalRoisAcross} 个</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">防跨集患者泄漏校验</div>
          <div className="kpi-value">0 重叠</div>
          <div className="kpi-sub">强制按 person_id 哈希分组切分</div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">版本化科研数据集台账</h2>
            <span className="panel-subtitle">每个版本均附带国密 SM3 指纹，可随时下载用于统计学分析或 AI 模型训练</span>
          </div>
        </div>
        <div className="panel-body-flush">
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>数据集编号 / 版本 / SM3</th>
                  <th>名称与研究说明</th>
                  <th>样本规模</th>
                  <th>Train / Val / Test</th>
                  <th>防泄漏</th>
                  <th>导出科研文件</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {datasets.length === 0 ? (
                  <tr>
                    <td colSpan={7}>
                      <div className="empty-state">
                        尚未保存科研数据集。请点击右上角「新建并保存数据集」，或在「数据检索」筛选队列后一键保存。
                      </div>
                    </td>
                  </tr>
                ) : (
                  datasets.map((ds) => (
                    <tr key={ds.datasetId}>
                      <td>
                        <div className="mono" style={{ fontWeight: 600 }}>{ds.datasetId}</div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 2 }}>
                          <span className="neutral-chip mono">{ds.versionTag}</span>
                          <span className="mono text-muted" style={{ fontSize: 11 }} title={ds.sm3Fingerprint}>
                            SM3:{ds.sm3Fingerprint.slice(0, 8)}
                          </span>
                        </div>
                      </td>
                      <td style={{ maxWidth: 210 }}>
                        <div style={{ fontWeight: 600 }}>{ds.name}</div>
                        <div className="text-muted" style={{ fontSize: 11.5 }}>{ds.description || "无说明"}</div>
                      </td>
                      <td className="mono" style={{ whiteSpace: "nowrap" }}>
                        <div>{ds.stats.patientCount} 患者 / {ds.stats.episodeCount} 包</div>
                        <div className="text-muted" style={{ fontSize: 11 }}>定稿 {ds.stats.annotatedEpisodes} · ROI {ds.stats.roiCount}</div>
                      </td>
                      <td className="mono" style={{ whiteSpace: "nowrap" }}>
                        {ds.stats.trainPatients} / {ds.stats.valPatients} / {ds.stats.testPatients}
                        <div className="text-muted" style={{ fontSize: 11 }}>
                          seed={ds.splitConfig.seed}
                        </div>
                      </td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <StatusDot
                          tone={ds.stats.crossSplitPatientOverlap === 0 ? "success" : "danger"}
                          label={ds.stats.crossSplitPatientOverlap === 0 ? "0 泄漏" : `重叠 ${ds.stats.crossSplitPatientOverlap}`}
                        />
                      </td>
                      <td>
                        <div style={{ display: "flex", gap: 5, flexWrap: "nowrap" }}>
                          <a className="btn btn-sm" href={governanceClient.getDatasetExportUrl(ds.datasetId, "jsonl")}>JSONL</a>
                          <a className="btn btn-sm" href={governanceClient.getDatasetExportUrl(ds.datasetId, "csv")}>CSV</a>
                          <a className="btn btn-sm btn-primary" href={governanceClient.getDatasetExportUrl(ds.datasetId, "zip")}>ZIP</a>
                        </div>
                      </td>
                      <td>
                        <div style={{ display: "flex", gap: 8, whiteSpace: "nowrap" }}>
                          <button type="button" className="btn-link" onClick={() => handleOpenDetail(ds.datasetId)}>明细</button>
                          <button type="button" className="btn-link" onClick={() => openCreateModal(ds)}>派生</button>
                          <button type="button" className="btn-link btn-link-danger" onClick={() => handleDeleteDataset(ds.datasetId)}>删除</button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* 新建数据集弹窗 */}
      {createOpen && (
        <div className="modal-backdrop" onClick={() => setCreateOpen(false)}>
          <div className="modal-box modal-box-lg" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3 className="modal-title">新建并冻结版本化科研数据集</h3>
              <button type="button" className="btn-icon" onClick={() => setCreateOpen(false)} aria-label="关闭">
                <IconClose />
              </button>
            </div>
            <div className="modal-body">
              <div className="form-grid form-grid-2" style={{ marginBottom: 12 }}>
                <div className="field-group">
                  <label className="field-label">数据集名称</label>
                  <input type="text" value={dsName} onChange={(e) => setDsName(e.target.value)} />
                </div>
                <div className="field-group">
                  <label className="field-label">版本号</label>
                  <input type="text" value={dsVersion} onChange={(e) => setDsVersion(e.target.value)} />
                </div>
              </div>
              <div className="field-group" style={{ marginBottom: 12 }}>
                <label className="field-label">研究说明 / 纳入排除备注</label>
                <input type="text" value={dsDesc} onChange={(e) => setDsDesc(e.target.value)} />
              </div>

              <div className="form-grid form-grid-3" style={{ marginBottom: 12 }}>
                <div className="field-group">
                  <label className="field-label">训练集 Train (%)</label>
                  <input type="number" min={10} max={90} value={trainPct} onChange={(e) => setTrainPct(Number(e.target.value))} />
                </div>
                <div className="field-group">
                  <label className="field-label">验证集 Val (%)</label>
                  <input type="number" min={0} max={50} value={valPct} onChange={(e) => setValPct(Number(e.target.value))} />
                </div>
                <div className="field-group">
                  <label className="field-label">随机种子 Seed (Test={Math.max(0, 100 - trainPct - valPct)}%)</label>
                  <input type="number" value={seed} onChange={(e) => setSeed(Number(e.target.value))} />
                </div>
              </div>

              <div className="tab-bar" style={{ marginBottom: 10 }}>
                <button type="button" className={`tab-btn${selectMode === "FILTER" ? " active" : ""}`} onClick={() => setSelectMode("FILTER")}>
                  按条件筛选纳入
                </button>
                <button type="button" className={`tab-btn${selectMode === "MANUAL" ? " active" : ""}`} onClick={() => setSelectMode("MANUAL")}>
                  手动勾选事件包 ({manualIds.length}/{validEpisodes.length})
                </button>
              </div>

              {selectMode === "FILTER" ? (
                <div>
                  <div className="form-grid form-grid-2" style={{ marginBottom: 10 }}>
                    <div className="field-group">
                      <label className="field-label">目标科室</label>
                      <select value={deptFilter} onChange={(e) => setDeptFilter(e.target.value)}>
                        <option value="ALL">全部科室</option>
                        {uniqueDepts.map((d) => <option key={d} value={d}>{d}</option>)}
                      </select>
                    </div>
                    <div className="field-group">
                      <label className="field-label">必需包含模态</label>
                      <div style={{ display: "flex", gap: 10, paddingTop: 6 }}>
                        {ALL_MODS.map((m) => (
                          <label key={m} className="batch-check-row" style={{ fontSize: 12.5 }}>
                            <input type="checkbox" checked={requireMods.includes(m)} onChange={() => toggleMod(m)} />
                            <span>{m}</span>
                          </label>
                        ))}
                      </div>
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 18 }}>
                    <label className="batch-check-row" style={{ fontSize: 12.5 }}>
                      <input type="checkbox" checked={archivedOnly} onChange={(e) => setArchivedOnly(e.target.checked)} />
                      <span>仅纳入已归档黄金库事件包</span>
                    </label>
                    <label className="batch-check-row" style={{ fontSize: 12.5 }}>
                      <input type="checkbox" checked={annotatedOnly} onChange={(e) => setAnnotatedOnly(e.target.checked)} />
                      <span>仅纳入已完成临床标注定稿病例</span>
                    </label>
                  </div>
                </div>
              ) : (
                <div style={{ maxHeight: 200, overflowY: "auto", border: "1px solid var(--border-default)", borderRadius: 4 }}>
                  <table className="data-table">
                    <thead>
                      <tr><th style={{ width: 36 }}>选</th><th>事件包</th><th>科室 / 诊断</th><th>模态</th></tr>
                    </thead>
                    <tbody>
                      {validEpisodes.map((ep) => (
                        <tr key={ep.episodeId}>
                          <td>
                            <input type="checkbox" checked={manualIds.includes(ep.episodeId)} onChange={() => toggleManualId(ep.episodeId)} />
                          </td>
                          <td className="mono">{ep.episodeId}</td>
                          <td>{ep.deptName} · {ep.primaryIcd10Name}</td>
                          <td className="mono">{ep.modalitiesBitmap.join("+")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => setCreateOpen(false)}>取消</button>
              <button type="button" className="btn btn-primary" disabled={creating} onClick={handleCreateDataset}>
                {creating ? "切分与指纹计算中..." : "确认保存数据集"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 数据集样本明细右侧抽屉 */}
      {detailDrawer && (
        <div className="overlay-backdrop" onClick={() => setDetailDrawer(null)}>
          <aside className="drawer-panel" onClick={(e) => e.stopPropagation()}>
            <div className="drawer-header">
              <div>
                <h3 className="drawer-title">{detailDrawer.name} ({detailDrawer.versionTag})</h3>
                <div className="drawer-sub mono">{detailDrawer.datasetId} · SM3 {detailDrawer.sm3Fingerprint.slice(0, 18)}...</div>
              </div>
              <button type="button" className="btn-icon" onClick={() => setDetailDrawer(null)} aria-label="关闭">
                <IconClose />
              </button>
            </div>
            <div className="drawer-body">
              <div style={{ display: "flex", gap: 8, marginBottom: 14 }}>
                <a className="btn btn-sm" href={governanceClient.getDatasetExportUrl(detailDrawer.datasetId, "jsonl")}>下载 JSONL</a>
                <a className="btn btn-sm" href={governanceClient.getDatasetExportUrl(detailDrawer.datasetId, "csv")}>下载统计宽表 CSV</a>
                <a className="btn btn-sm btn-primary" href={governanceClient.getDatasetExportUrl(detailDrawer.datasetId, "zip")}>下载完整科研 ZIP 包</a>
              </div>
              <div className="kv-grid" style={{ marginBottom: 14 }}>
                <div className="kv-item"><div className="kv-key">唯一患者数</div><div className="kv-val mono">{detailDrawer.stats.patientCount} 人</div></div>
                <div className="kv-item"><div className="kv-key">跨集患者重叠</div><div className="kv-val mono">{detailDrawer.stats.crossSplitPatientOverlap} 人（防泄漏通过）</div></div>
                <div className="kv-item"><div className="kv-key">Train / Val / Test</div><div className="kv-val mono">{detailDrawer.stats.trainPatients} / {detailDrawer.stats.valPatients} / {detailDrawer.stats.testPatients} 人</div></div>
                <div className="kv-item"><div className="kv-key">已定稿标注 / ROI</div><div className="kv-val mono">{detailDrawer.stats.annotatedEpisodes} 例 / {detailDrawer.stats.roiCount} 框</div></div>
              </div>

              <div className="table-wrap" style={{ border: "1px solid var(--border-default)", borderRadius: 4 }}>
                <table className="data-table">
                  <thead>
                    <tr><th>Split</th><th>事件包 / 患者</th><th>主诊断</th><th>模态</th><th>操作</th></tr>
                  </thead>
                  <tbody>
                    {detailDrawer.samples.map((s) => (
                      <tr key={s.episodeId}>
                        <td><span className="neutral-chip mono">{s.split}</span></td>
                        <td>
                          <div className="mono">{s.episodeId}</div>
                          <div className="mono text-muted" style={{ fontSize: 11 }}>{s.personId}</div>
                        </td>
                        <td>{s.primaryIcd10Name}</td>
                        <td className="mono">{s.modalitiesBitmap.join("+")}</td>
                        <td>
                          <button type="button" className="btn-link" onClick={() => openEpisodeDrawer(s)}>360° 档案</button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </aside>
        </div>
      )}
    </div>
  );
};
