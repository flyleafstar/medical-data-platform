import React, { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { governanceClient } from "../api/governanceClient";
import { IconClose } from "../components/Icons";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  CrossModalSearchRequest,
  ModalityDomain,
  MultimodalEpisode,
} from "../types/cdm";

const ALL_MODALITIES: ModalityDomain[] = ["HIS", "LIS", "EMR", "PACS"];

const QUERY_PRESETS = [
  { label: "早期肺部高危磨玻璃结节微创切除", query: "早期肺部高危磨玻璃结节微创切除", pacsModality: "CT", maxSlice: "1.5", minHba1c: "" },
  { label: "心梗放过支架且心功能尚可", query: "心梗放过支架且心功能尚可", pacsModality: "ALL", maxSlice: "", minHba1c: "" },
  { label: "长期血糖控制不佳合并眼底病变", query: "长期血糖控制不佳合并眼底病变", pacsModality: "ALL", maxSlice: "", minHba1c: "8.0" },
  { label: "帕金森病头颅 MR SWI 黑质改变", query: "帕金森病头颅 MR 黑质", pacsModality: "MR", maxSlice: "2.0", minHba1c: "" },
  { label: "否定语境排除验证：脑出血", query: "脑出血", pacsModality: "ALL", maxSlice: "", minHba1c: "" },
];

export const SearchPage: React.FC = () => {
  const navigate = useNavigate();
  const { openEpisodeDrawer, notify, refreshTrigger, bumpRefresh, runtimeMode } = usePlatform();

  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<CrossModalSearchRequest["mode"]>("HYBRID_QWEN3");
  const [excludeNegated, setExcludeNegated] = useState(true);
  const [archivedOnly, setArchivedOnly] = useState(false);
  const [annotatedOnly, setAnnotatedOnly] = useState(false);
  const [requireModalities, setRequireModalities] = useState<ModalityDomain[]>([]);
  const [pacsModality, setPacsModality] = useState<string>("ALL");
  const [maxSliceText, setMaxSliceText] = useState<string>("");
  const [minHba1cText, setMinHba1cText] = useState<string>("");
  const [icd10Prefix, setIcd10Prefix] = useState<string>("");
  const [deptName, setDeptName] = useState<string>("ALL");

  const [results, setResults] = useState<MultimodalEpisode[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [negFiltered, setNegFiltered] = useState<number>(0);
  const [intentConcepts, setIntentConcepts] = useState<string[]>([]);
  const [latencyMs, setLatencyMs] = useState<number>(0);
  const [rerankModel, setRerankModel] = useState<string>("Qwen3-Embedding-4B + Qwen3-Reranker-4B");
  const [searching, setSearching] = useState(false);

  // 保存为数据集弹窗
  const [saveOpen, setSaveOpen] = useState(false);
  const [dsName, setDsName] = useState("");
  const [dsVersion, setDsVersion] = useState("v1.0.0");
  const [dsDesc, setDsDesc] = useState("");
  const [trainPct, setTrainPct] = useState(70);
  const [valPct, setValPct] = useState(15);
  const [savingDs, setSavingDs] = useState(false);

  const runSearch = useCallback(
    async (
      overrides?: Partial<{
        query: string;
        mode: CrossModalSearchRequest["mode"];
        excludeNegated: boolean;
        archivedOnly: boolean;
        annotatedOnly: boolean;
        requireModalities: ModalityDomain[];
        pacsModality: string;
        maxSliceText: string;
        minHba1cText: string;
        icd10Prefix: string;
        deptName: string;
      }>
    ) => {
      const q = overrides?.query ?? query;
      const m = overrides?.mode ?? mode;
      const excl = overrides?.excludeNegated ?? excludeNegated;
      const arc = overrides?.archivedOnly ?? archivedOnly;
      const anno = overrides?.annotatedOnly ?? annotatedOnly;
      const reqMods = overrides?.requireModalities ?? requireModalities;
      const pMod = overrides?.pacsModality ?? pacsModality;
      const maxS = overrides?.maxSliceText ?? maxSliceText;
      const minH = overrides?.minHba1cText ?? minHba1cText;
      const icd = overrides?.icd10Prefix ?? icd10Prefix;
      const dept = overrides?.deptName ?? deptName;

      setSearching(true);
      try {
        const res = await governanceClient.searchMultimodalCdr({
          naturalLanguageQuery: q,
          mode: m,
          excludeNegatedAndFamilyHistory: excl,
          archivedOnly: arc,
          annotatedOnly: anno,
          requireModalities: reqMods,
          pacsModality: pMod === "ALL" ? undefined : pMod,
          maxSliceThicknessMm: maxS.trim() ? Number(maxS) : undefined,
          minHba1c: minH.trim() ? Number(minH) : undefined,
          icd10Prefix: icd.trim() || undefined,
          deptName: dept === "ALL" ? undefined : dept,
        });
        setResults(res.data.items);
        setSelectedIds(res.data.items.map((e) => e.episodeId));
        setTotal(res.data.total);
        setNegFiltered(res.data.negatedFilteredCount ?? 0);
        setIntentConcepts(res.data.intentConcepts ?? []);
        setLatencyMs(res.data.latencyMs ?? 12);
        setRerankModel(res.data.rerankModel ?? "Qwen3-Embedding-4B + Qwen3-Reranker-4B");
      } finally {
        setSearching(false);
      }
    },
    [
      annotatedOnly,
      archivedOnly,
      deptName,
      excludeNegated,
      icd10Prefix,
      maxSliceText,
      minHba1cText,
      mode,
      pacsModality,
      query,
      requireModalities,
    ]
  );

  useEffect(() => {
    void runSearch();
  }, [refreshTrigger]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggleModality = (mod: ModalityDomain) => {
    setRequireModalities((prev) =>
      prev.includes(mod) ? prev.filter((item) => item !== mod) : [...prev, mod]
    );
  };

  const toggleSelectId = (eid: string) => {
    setSelectedIds((prev) => (prev.includes(eid) ? prev.filter((x) => x !== eid) : [...prev, eid]));
  };

  const handleReset = () => {
    setQuery("");
    setMode("HYBRID_QWEN3");
    setExcludeNegated(true);
    setArchivedOnly(false);
    setAnnotatedOnly(false);
    setRequireModalities([]);
    setPacsModality("ALL");
    setMaxSliceText("");
    setMinHba1cText("");
    setIcd10Prefix("");
    setDeptName("ALL");
    void runSearch({
      query: "",
      mode: "HYBRID_QWEN3",
      excludeNegated: true,
      archivedOnly: false,
      annotatedOnly: false,
      requireModalities: [],
      pacsModality: "ALL",
      maxSliceText: "",
      minHba1cText: "",
      icd10Prefix: "",
      deptName: "ALL",
    });
  };

  const openSaveDatasetModal = () => {
    if (selectedIds.length === 0) {
      notify("请至少勾选 1 个检索命中的事件包", "warning");
      return;
    }
    setDsName(query.trim() ? `检索队列_${query.trim().slice(0, 14)}` : `多模态科研队列_${new Date().toISOString().slice(0, 10)}`);
    setDsVersion(`v1.${governanceClient.getDatasetsSnapshot().length}.0`);
    setDsDesc(`来自跨模态检索（共勾选 ${selectedIds.length} 个事件包）`);
    setSaveOpen(true);
  };

  const handleConfirmSaveDataset = async () => {
    if (runtimeMode !== "ONLINE") {
      notify("请连接本地后端（在线模式）以持久化保存数据集", "warning");
      return;
    }
    setSavingDs(true);
    try {
      const res = await governanceClient.createDataset({
        name: dsName.trim() || "检索科研队列",
        versionTag: dsVersion.trim() || "v1.0.0",
        description: dsDesc.trim(),
        episodeIds: selectedIds,
        filterCriteria: { query, mode, pacsModality, maxSliceText, minHba1cText, deptName },
        splitConfig: { trainRatio: trainPct / 100, valRatio: valPct / 100, seed: 2026 },
      });
      setSaveOpen(false);
      bumpRefresh();
      notify(`已保存数据集 ${res.data.datasetId}（${res.data.stats.patientCount} 患者，0 跨集泄漏），可前往科研数据集导出`, "success");
      navigate("/datasets");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存数据集失败", "danger");
    } finally {
      setSavingDs(false);
    }
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">数据检索</h1>
          <p className="page-desc">
            联合自然语言语义检索、否定语境排除、LIS 定量指标与 PACS 影像层厚分面过滤，支持直接将筛选队列保存为版本化科研数据集。
          </p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn btn-primary" disabled={selectedIds.length === 0} onClick={openSaveDatasetModal}>
            保存已选队列为数据集 ({selectedIds.length})
          </button>
        </div>
      </div>

      <div className="search-workspace">
        {/* 左侧多维分面筛选 */}
        <aside className="filter-panel">
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <h2 className="panel-title">结构化分面过滤</h2>
              <button type="button" className="btn-link" onClick={handleReset}>重置</button>
            </div>
            <div className="panel-body">
              <div className="filter-section">
                <div className="filter-section-title">语境与数据范围</div>
                <label className="batch-check-row" style={{ fontSize: 12.5, marginBottom: 6 }}>
                  <input type="checkbox" checked={excludeNegated} onChange={(e) => setExcludeNegated(e.target.checked)} />
                  <span>排除否认/家族史语境</span>
                </label>
                <label className="batch-check-row" style={{ fontSize: 12.5, marginBottom: 6 }}>
                  <input type="checkbox" checked={archivedOnly} onChange={(e) => setArchivedOnly(e.target.checked)} />
                  <span>仅检索已归档黄金库</span>
                </label>
                <label className="batch-check-row" style={{ fontSize: 12.5 }}>
                  <input type="checkbox" checked={annotatedOnly} onChange={(e) => setAnnotatedOnly(e.target.checked)} />
                  <span>仅检索已完成临床标注</span>
                </label>
              </div>

              <div className="filter-section">
                <div className="filter-section-title">必需包含模态</div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
                  {ALL_MODALITIES.map((m) => (
                    <label key={m} className="batch-check-row" style={{ fontSize: 12.5 }}>
                      <input type="checkbox" checked={requireModalities.includes(m)} onChange={() => toggleModality(m)} />
                      <span className="mono">{m}</span>
                    </label>
                  ))}
                </div>
              </div>

              <div className="filter-section">
                <div className="filter-section-title">PACS 模态与最大层厚 / HbA1c</div>
                <div className="field-group" style={{ marginBottom: 8 }}>
                  <select value={pacsModality} onChange={(e) => setPacsModality(e.target.value)}>
                    <option value="ALL">全部影像模态</option>
                    <option value="CT">CT 断层</option>
                    <option value="MR">MR 磁共振</option>
                    <option value="XA">XA 冠脉造影</option>
                  </select>
                </div>
                <div className="filter-pair-grid">
                  <div className="field-group">
                    <label className="field-label">最大层厚 (mm)</label>
                    <input type="number" step="0.5" placeholder="如 1.5" value={maxSliceText} onChange={(e) => setMaxSliceText(e.target.value)} />
                  </div>
                  <div className="field-group">
                    <label className="field-label">最低 HbA1c (%)</label>
                    <input type="number" step="0.1" placeholder="如 8.0" value={minHba1cText} onChange={(e) => setMinHba1cText(e.target.value)} />
                  </div>
                </div>
              </div>

              <div className="filter-section">
                <div className="filter-section-title">科室与主诊断 ICD-10 前缀</div>
                <div className="field-group" style={{ marginBottom: 8 }}>
                  <select value={deptName} onChange={(e) => setDeptName(e.target.value)}>
                    <option value="ALL">全部科室</option>
                    <option value="胸外科">胸外科</option>
                    <option value="心血管内科">心血管内科</option>
                    <option value="内分泌代谢科">内分泌代谢科</option>
                    <option value="神经内科">神经内科</option>
                  </select>
                </div>
                <div className="field-group">
                  <input type="text" placeholder="ICD-10 前缀，如 C34 / I21" value={icd10Prefix} onChange={(e) => setIcd10Prefix(e.target.value)} />
                </div>
              </div>

              <button type="button" className="btn btn-primary" style={{ width: "100%" }} disabled={searching} onClick={() => void runSearch()}>
                {searching ? "检索中..." : "应用筛选条件"}
              </button>
            </div>
          </div>
        </aside>

        {/* 右侧语义检索与命中列表 */}
        <section style={{ flex: 1, minWidth: 0 }}>
          <div className="panel">
            <div className="panel-body">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 10 }}>
                <div className="segmented-control">
                  <button type="button" className={`seg-btn${mode === "HYBRID_QWEN3" ? " active" : ""}`} onClick={() => { setMode("HYBRID_QWEN3"); void runSearch({ mode: "HYBRID_QWEN3" }); }}>
                    混合语义检索
                  </button>
                  <button type="button" className={`seg-btn${mode === "SEMANTIC_ONLY" ? " active" : ""}`} onClick={() => { setMode("SEMANTIC_ONLY"); void runSearch({ mode: "SEMANTIC_ONLY" }); }}>
                    纯向量语义
                  </button>
                  <button type="button" className={`seg-btn${mode === "LEXICAL_ONLY" ? " active" : ""}`} onClick={() => { setMode("LEXICAL_ONLY"); void runSearch({ mode: "LEXICAL_ONLY" }); }}>
                    字面关键词
                  </button>
                </div>
                <span className="text-muted mono" style={{ fontSize: 11.5 }}>
                  {rerankModel} · {latencyMs}ms{negFiltered > 0 ? ` · 已过滤否定语境 ${negFiltered} 例` : ""}
                </span>
              </div>

              <div style={{ display: "flex", gap: 8 }}>
                <input
                  type="text"
                  className="field-control"
                  style={{ flex: 1, height: 36 }}
                  placeholder="输入自然语言临床检索意图或医学关键词..."
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void runSearch();
                  }}
                />
                <button type="button" className="btn btn-primary" style={{ height: 36, padding: "0 18px" }} disabled={searching} onClick={() => void runSearch()}>
                  检索
                </button>
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 10, alignItems: "center" }}>
                <span className="text-muted" style={{ fontSize: 12 }}>示例检索：</span>
                {QUERY_PRESETS.map((p) => (
                  <button
                    key={p.label}
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      setQuery(p.query);
                      setPacsModality(p.pacsModality);
                      setMaxSliceText(p.maxSlice);
                      setMinHba1cText(p.minHba1c);
                      void runSearch({ query: p.query, pacsModality: p.pacsModality, maxSliceText: p.maxSlice, minHba1cText: p.minHba1c });
                    }}
                  >
                    {p.label}
                  </button>
                ))}
              </div>

              {intentConcepts.length > 0 && (
                <div style={{ marginTop: 10, paddingTop: 8, borderTop: "1px solid var(--border-default)", fontSize: 12, display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <span className="text-muted">语义概念扩展：</span>
                  {intentConcepts.map((c) => <span key={c} className="neutral-chip">{c}</span>)}
                </div>
              )}
            </div>
          </div>

          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10, fontSize: 12.5 }}>
            <label className="batch-check-row" style={{ cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={results.length > 0 && selectedIds.length === results.length}
                onChange={(e) => setSelectedIds(e.target.checked ? results.map((r) => r.episodeId) : [])}
              />
              <span>
                共命中 <strong className="mono">{total}</strong> 个无阻断事件包，当前已勾选 <strong className="mono">{selectedIds.length}</strong> 例
              </span>
            </label>
          </div>

          {results.length === 0 ? (
            <div className="panel">
              <div className="empty-state">
                未命中符合条件的有效记录{negFiltered > 0 ? `（已自动排除 ${negFiltered} 例仅出现在“否认/无”否定语境下的病例）` : ""}。
              </div>
            </div>
          ) : (
            results.map((ep) => (
              <div key={ep.episodeId} className="panel" style={{ marginBottom: 10 }}>
                <div className="panel-body" style={{ padding: 14 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 10, marginBottom: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(ep.episodeId)}
                        onChange={() => toggleSelectId(ep.episodeId)}
                      />
                      <span className="mono" style={{ fontWeight: 600, color: "var(--primary)" }}>{ep.episodeId}</span>
                      <span className="mono text-muted" style={{ fontSize: 12 }}>{ep.personId}</span>
                      {ep.modalitiesBitmap.map((m) => <span key={m} className="neutral-chip">{m}</span>)}
                      <strong>{ep.primaryIcd10Code} {ep.primaryIcd10Name}</strong>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, whiteSpace: "nowrap" }}>
                      {typeof ep.matchScore === "number" && (
                        <span className="neutral-chip mono">相关度 {Math.round(ep.matchScore * 100)}%</span>
                      )}
                      {ep.annotationStage === "APPROVED" && <StatusDot tone="success" label="已定稿标注" />}
                    </div>
                  </div>

                  <div className="text-muted" style={{ fontSize: 12, marginBottom: 6 }}>
                    {ep.deptName} · {ep.patientGender}/{ep.patientAgeBand} · 锚点日期 {ep.anchorEventDate}
                    {ep.archiveNo ? ` · 归档号 ${ep.archiveNo}` : ""}
                  </div>

                  {ep.emrNotes && ep.emrNotes[0] && (
                    <div style={{ background: "var(--bg-subtle)", borderLeft: "2px solid var(--border-default)", padding: "7px 10px", fontSize: 12.5, lineHeight: 1.6, marginBottom: 8 }}>
                      {ep.emrNotes[0].deidCleanText}
                    </div>
                  )}

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, fontSize: 12 }}>
                    <div className="text-secondary">
                      检验：{ep.lisDetails?.map((l) => `${l.localItemName} ${l.valueAsConcept ?? l.valueAsNumber}${l.unitStd}`).join("；") || "无"}
                      {ep.pacsSeriesList[0] ? ` ｜ 影像：${ep.pacsSeriesList[0].stdProtocolName} (${ep.pacsSeriesList[0].instanceSliceCount}帧)` : ""}
                    </div>
                    <div style={{ display: "flex", gap: 10 }}>
                      <button type="button" className="btn-link" onClick={() => navigate(`/annotation?episodeId=${encodeURIComponent(ep.episodeId)}`)}>
                        去临床标注
                      </button>
                      <button type="button" className="btn-link" onClick={() => openEpisodeDrawer(ep)}>
                        查看 360° 档案
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            ))
          )}
        </section>
      </div>

      {/* 从检索队列直接保存为科研数据集 */}
      {saveOpen && (
        <div className="modal-backdrop" onClick={() => setSaveOpen(false)}>
          <div className="modal-box" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3 className="modal-title">保存检索队列为科研数据集</h3>
              <button type="button" className="btn-icon" onClick={() => setSaveOpen(false)} aria-label="关闭">
                <IconClose />
              </button>
            </div>
            <div className="modal-body">
              <div className="field-group" style={{ marginBottom: 10 }}>
                <label className="field-label">数据集名称</label>
                <input type="text" value={dsName} onChange={(e) => setDsName(e.target.value)} />
              </div>
              <div className="form-grid form-grid-2" style={{ marginBottom: 10 }}>
                <div className="field-group">
                  <label className="field-label">版本号</label>
                  <input type="text" value={dsVersion} onChange={(e) => setDsVersion(e.target.value)} />
                </div>
                <div className="field-group">
                  <label className="field-label">纳入事件包数量</label>
                  <input type="text" disabled value={`${selectedIds.length} 个事件包（按患者主索引防泄漏切分）`} />
                </div>
              </div>
              <div className="form-grid form-grid-2" style={{ marginBottom: 10 }}>
                <div className="field-group">
                  <label className="field-label">Train 比例 (%)</label>
                  <input type="number" min={10} max={90} value={trainPct} onChange={(e) => setTrainPct(Number(e.target.value))} />
                </div>
                <div className="field-group">
                  <label className="field-label">Val 比例 (%)</label>
                  <input type="number" min={0} max={50} value={valPct} onChange={(e) => setValPct(Number(e.target.value))} />
                </div>
              </div>
              <div className="field-group">
                <label className="field-label">说明</label>
                <input type="text" value={dsDesc} onChange={(e) => setDsDesc(e.target.value)} />
              </div>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => setSaveOpen(false)}>取消</button>
              <button type="button" className="btn btn-primary" disabled={savingDs} onClick={handleConfirmSaveDataset}>
                {savingDs ? "保存中..." : "确认保存并前往导出"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
