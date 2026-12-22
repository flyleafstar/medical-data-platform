import React, { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { catalogLink } from "../types/batches";
import { useDatasetLedger } from "../components/Ledger";
import { governanceClient } from "../api/governanceClient";
import { SnapshotTools } from "../components/SnapshotTools";
import { RecordBrowser } from "../components/RecordBrowser";
import { IconClose } from "../components/Icons";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  ModalityDomain,
  ResearchDatasetRecord,
} from "../types/cdm";

const ALL_MODS: ModalityDomain[] = ["HIS", "LIS", "EMR", "PACS", "PATHOLOGY"];

export const DatasetsPage: React.FC = () => {
  const { notify, index: episodes = [], reload, canEdit, release, activeTenant } = usePlatform();

  const [params]=useSearchParams();
  const requested=params.get("datasetId");
  const allDatasets = governanceClient.getDatasetsSnapshot();
  const tenantId = activeTenant.tenantId;
  const link = (datasetId: string) => "/datasets?" + new URLSearchParams({tenantId, datasetId});

  // 新建数据集弹窗
  const [createOpen, setCreateOpen] = useState(false);
  const [dsName, setDsName] = useState("胸外科多模态专病科研集");
  const [dsVersion, setDsVersion] = useState("v1.0.0");
  const [dsDesc, setDsDesc] = useState("包含脱敏病历、检验明细、影像索引与融合结果");
  const [selectMode, setSelectMode] = useState<"FILTER" | "MANUAL">("FILTER");
  const [deptFilter, setDeptFilter] = useState("ALL");
  const [archivedOnly, setArchivedOnly] = useState(false);
  const [requireMods, setRequireMods] = useState<ModalityDomain[]>(["HIS"]);
  const [manualIds, setManualIds] = useState<string[]>([]);
  const [trainPct, setTrainPct] = useState(70);
  const [valPct, setValPct] = useState(15);
  const [seed, setSeed] = useState(2026);
  const [creating, setCreating] = useState(false);

  const validEpisodes = episodes.filter((e) => e.crossModalQcStatus === "PASS");
  const uniqueDepts = Array.from(new Set(episodes.map((e) => e.deptName).filter(Boolean) as string[]));

  const openCreateModal = (baseDataset?: ResearchDatasetRecord) => {
    if (baseDataset) {
      const m = baseDataset.versionTag.match(/^v(\d+)\.(\d+)\.(\d+)$/);
      const used=new Set(allDatasets.filter(d=>d.name.toLowerCase()===baseDataset.name.toLowerCase())
        .map(d=>d.versionTag.toLowerCase()));
      let nextVer="", offset=0;
      do {
        offset+=1;
        nextVer=m&&m[2].length<10 ? `v${m[1]}.${Number(m[2]) + offset}.0` :
          `${baseDataset.versionTag.slice(0,20)}-next${offset===1?"":offset}`;
      } while(used.has(nextVer.toLowerCase()));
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
    if (!dsName.trim() || !dsVersion.trim()) {
      notify("数据集名称与版本号不能为空", "warning");
      return;
    }
    if (selectMode === "MANUAL" && !manualIds.length) {
      notify("请至少选择一条记录。", "warning");
      return;
    }
    if (trainPct + valPct > 95) {
      notify("Train + Val 比例之和不能超过 95%", "warning");
      return;
    }
    setCreating(true);
    try {
      const res = await governanceClient.createDataset({
        expectedVersion: release.version,
        name: dsName.trim(),
        versionTag: dsVersion.trim(),
        description: dsDesc.trim(),
        episodeIds: selectMode === "MANUAL" ? manualIds : undefined,
        filterCriteria:
          selectMode === "FILTER"
            ? { deptName: deptFilter, archivedOnly, requireModalities: requireMods }
            : undefined,
        splitConfig: { trainRatio: trainPct / 100, valRatio: valPct / 100, seed },
      });
      await reload();
      ledger.reset();
      setCreateOpen(false);
      notify(
        `已保存数据集 ${res.data.datasetId} (${res.data.versionTag})：共 ${res.data.stats.patientCount} 个主索引 / ${res.data.stats.episodeCount} 事件包，跨组主索引 ${res.data.stats.crossSplitPatientOverlap} 个`,
        "success"
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存数据集失败", "danger");
    } finally {
      setCreating(false);
    }
  };

  const datasets = allDatasets.filter(d=>!d.archived||d.datasetId===requested);
  const ledger = useDatasetLedger(datasets);
  const handleDeleteDataset = async (datasetId: string) => {
    try {
      await governanceClient.deleteDataset(datasetId);
      await reload();
      notify(`已删除数据集 ${datasetId}`, "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "删除失败", "danger");
    }
  };

  const exportLink = (id: string) => allDatasets.find(d=>d.datasetId===id)?.archived ? <span>已归档</span> : release.status === "PUBLISHED" ? (
    <Link className="btn btn-sm" to={"/release?" + new URLSearchParams({ tenantId: activeTenant.tenantId, datasetId: id })}>申请导出</Link>
  ) : <Link to={"/release?tenantId=" + encodeURIComponent(activeTenant.tenantId)}>查看发布状态</Link>;

  const includedIds = new Set(datasets.flatMap((ds) => ds.episodeIds));
  const members = episodes.filter((ep) => includedIds.has(ep.episodeId));
  const totalPatientsAcross = new Set(members.map((ep) => ep.personId)).size;
  const totalSeries = members.reduce((sum, ep) => sum + ep.seriesCount, 0);

  if (requested !== null) {
    const ds = allDatasets.find(d => d.datasetId === requested);
    return <>
      <div className="page-header">
        <div>
          <h1 className="page-title">{ds ? ds.name + " · " + ds.versionTag : "科研数据集"}</h1>
          {ds && <p className="page-desc">{ds.stats.patientCount} 个主索引 · {ds.stats.episodeCount} 个事件 · {ds.versionTag}</p>}
        </div>
        <div className="page-actions">
          <Link className="btn" to={"/datasets?" + new URLSearchParams({tenantId})}>返回数据集</Link>
          {ds && exportLink(ds.datasetId)}
        </div>
      </div>
      {ds && <SnapshotTools key={"version-"+ds.datasetId} dataset={ds}/>}
      {ds ? <RecordBrowser key={requested} dataset={ds}/> : <p className="panel empty-state" role="alert">该版本不存在或当前账号不可见。</p>}
    </>;
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">科研数据集</h1>
          <p className="page-desc">
            新版本固定成员、分组与可发布内容。历史版本保留原有记录。独立资料的主索引不能当作患者人数。
          </p>
        </div>
        <div className="page-actions">
          {canEdit&&<Link className="btn" to={catalogLink(activeTenant.tenantId,"dataset")}>管理科研数据集</Link>}
          {canEdit && <button type="button" className="btn btn-primary" onClick={() => openCreateModal()}>
            新建并保存数据集
          </button>}
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">已保存科研数据集版本</div>
          <div className="kpi-value">{datasets.length}</div>
          <div className="kpi-sub">持久化存储于本地 SQLite 科研库</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">当前通过质控的事件</div>
          <div className="kpi-value">{validEpisodes.length}</div>
          <div className="kpi-sub">总事件包 {episodes.length} 项（自动排除未通过记录）</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已入选的主索引数</div>
          <div className="kpi-value">{totalPatientsAcross}</div>
          <div className="kpi-sub">跨版本去重，当前共 {totalSeries} 个影像序列</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">各版本内的跨组重叠</div>
          <div className="kpi-value">{datasets.length ? datasets.reduce((sum, ds) => sum + ds.stats.crossSplitPatientOverlap, 0) + " 次重叠" : "—"}</div>
          <div className="kpi-sub">同一主索引只进入一个分组</div>
        </div>
      </div>

      <div className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">版本化科研数据集台账</h2>
            <span className="panel-subtitle">打开版本可查看内容快照和差异。发布后可申请导出，两名审核人通过后可下载。</span>
          </div>
        </div>
        {ledger.controls}
        <div className="panel-body-flush">
          <div className="table-wrap">
            <table className="data-table ledger-table">
              <thead>
                <tr>
                  <th>数据集编号 / 版本 / SM3</th>
                  <th>名称与研究说明</th>
                  <th>样本规模</th>
                  <th>Train / Val / Test</th>
                  <th>主索引重叠</th>
                  <th>导出科研文件</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {!ledger.rows.length ? (
                  <tr>
                    <td colSpan={7}>
                      <div className="empty-state">
                        {datasets.length ? "没有匹配的版本，请修改检索条件。" :
                          canEdit ? "请新建并保存数据集，或在数据检索中筛选队列后保存。" : "当前科研库暂无可见数据集。"}
                      </div>
                    </td>
                  </tr>
                ) : (
                  ledger.rows.map((ds) => (
                    <tr key={ds.datasetId}>
                      <td data-field="编号 / 版本">
                        <div className="mono" style={{ fontWeight: 600 }}>{ds.datasetId}</div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 2 }}>
                          <span className="neutral-chip mono">{ds.versionTag}</span>
                          <span>{ds.stats.snapshot?"内容快照":"仅成员"}</span>
                          <span className="mono text-muted" style={{ fontSize: 11 }} title={ds.sm3Fingerprint}>
                            SM3:{ds.sm3Fingerprint.slice(0, 8)}
                          </span>
                        </div>
                      </td>
                      <td data-field="名称与说明" style={{ maxWidth: 210 }}>
                        <Link to={link(ds.datasetId)}><strong>{ds.name}</strong></Link>
                        <div className="text-muted" style={{ fontSize: 11.5 }}>{ds.description || "无说明"}</div>
                      </td>
                      <td data-field="样本规模" className="mono">
                        <div>{ds.stats.patientCount} 个主索引 / {ds.stats.episodeCount} 包</div>
                      </td>
                      <td data-field="训练/验证/测试" className="mono">
                        {ds.stats.trainPatients} / {ds.stats.valPatients} / {ds.stats.testPatients}
                        <div className="text-muted" style={{ fontSize: 11 }}>
                          seed={ds.splitConfig.seed}
                        </div>
                      </td>
                      <td data-field="主索引重叠">
                        <StatusDot
                          tone={ds.stats.crossSplitPatientOverlap === 0 ? "success" : "danger"}
                          label={ds.stats.crossSplitPatientOverlap === 0 ? "无跨组重叠" : `重叠 ${ds.stats.crossSplitPatientOverlap}`}
                        />
                      </td>
                      <td data-field="导出">
                        <div style={{ display: "flex", gap: 5, flexWrap: "nowrap" }}>
                          {exportLink(ds.datasetId)}
                        </div>
                      </td>
                      <td data-field="操作">
                        <div className="ledger-actions">
                          <Link className="btn btn-sm btn-primary" to={link(ds.datasetId)}>查看数据</Link>
                          {canEdit&&<Link to={catalogLink(activeTenant.tenantId,"dataset",ds.datasetId)}>管理</Link>}
                          {canEdit && <button type="button" className="btn-link" onClick={() => openCreateModal(ds)}>派生</button>}
                          {canEdit && !ds.retained && <button type="button" className="btn-link btn-link-danger" onClick={() => { if (window.confirm("删除该数据集会使当前发布与导出授权失效，确认删除？")) void handleDeleteDataset(ds.datasetId); }}>删除</button>}
                          {ds.projectId && <Link to={"/projects?"+new URLSearchParams({tenantId:activeTenant.tenantId,projectId:ds.projectId})}>所属项目</Link>}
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
              <h3 className="modal-title">新建数据集并固定分组和内容</h3>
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
                      <span>仅纳入已归档事件包</span>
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
    </div>
  );
};
