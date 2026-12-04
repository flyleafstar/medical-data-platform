import React, { useCallback, useEffect, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  CrossModalSearchRequest,
  ModalityDomain,
  MultimodalEpisode,
} from "../types/cdm";

const ALL_MODALITIES: ModalityDomain[] = ["HIS", "LIS", "EMR", "PACS"];

const QUERY_PRESETS = [
  {
    label: "右肺上叶磨玻璃结节 薄层CT",
    query: "右肺上叶 磨玻璃结节 CT",
    pacsModality: "CT",
    maxSlice: "1.5",
    minHba1c: "",
  },
  {
    label: "急性心梗 + 糖化 HbA1c >= 8%",
    query: "前降支 心肌梗死",
    pacsModality: "ALL",
    maxSlice: "",
    minHba1c: "8.0",
  },
  {
    label: "帕金森病 MR SWI 黑质燕尾征",
    query: "帕金森 黑质燕尾征 SWI",
    pacsModality: "MR",
    maxSlice: "2.0",
    minHba1c: "",
  },
];

export const SearchPage: React.FC = () => {
  const { openEpisodeDrawer, notify, refreshTrigger } = usePlatform();

  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<CrossModalSearchRequest["mode"]>("HYBRID_QWEN3");
  const [excludeNegated, setExcludeNegated] = useState(true);
  const [requireModalities, setRequireModalities] = useState<ModalityDomain[]>(["HIS", "PACS"]);
  const [pacsModality, setPacsModality] = useState<string>("ALL");
  const [maxSliceText, setMaxSliceText] = useState<string>("");
  const [minHba1cText, setMinHba1cText] = useState<string>("");
  const [icd10Prefix, setIcd10Prefix] = useState<string>("");
  const [deptName, setDeptName] = useState<string>("ALL");

  const [results, setResults] = useState<MultimodalEpisode[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [latencyMs, setLatencyMs] = useState<number>(0);
  const [rerankModel, setRerankModel] = useState<string>(
    "Qwen3-Embedding-4B + Qwen3-Reranker-4B"
  );
  const [searching, setSearching] = useState(false);

  const runSearch = useCallback(
    async (overrides?: Partial<{
      query: string;
      mode: CrossModalSearchRequest["mode"];
      excludeNegated: boolean;
      requireModalities: ModalityDomain[];
      pacsModality: string;
      maxSliceText: string;
      minHba1cText: string;
      icd10Prefix: string;
      deptName: string;
    }>) => {
      const q = overrides?.query ?? query;
      const m = overrides?.mode ?? mode;
      const excl = overrides?.excludeNegated ?? excludeNegated;
      const reqMods = overrides?.requireModalities ?? requireModalities;
      const pMod = overrides?.pacsModality ?? pacsModality;
      const maxS = overrides?.maxSliceText ?? maxSliceText;
      const minH = overrides?.minHba1cText ?? minHba1cText;
      const icd = overrides?.icd10Prefix ?? icd10Prefix;
      const dept = overrides?.deptName ?? deptName;

      setSearching(true);
      try {
        const req: CrossModalSearchRequest = {
          naturalLanguageQuery: q,
          mode: m,
          excludeNegatedAndFamilyHistory: excl,
          requireModalities: reqMods,
          pacsModality: pMod === "ALL" ? undefined : pMod,
          maxSliceThicknessMm: maxS.trim() ? Number(maxS) : undefined,
          minHba1c: minH.trim() ? Number(minH) : undefined,
          icd10Prefix: icd.trim() || undefined,
          deptName: dept === "ALL" ? undefined : dept,
        };
        const res = await governanceClient.searchMultimodalCdr(req);
        setResults(res.data.items);
        setTotal(res.data.total);
        setLatencyMs(res.data.latencyMs ?? 48);
        setRerankModel(res.data.rerankModel ?? "Qwen3-Embedding-4B + Qwen3-Reranker-4B");
      } finally {
        setSearching(false);
      }
    },
    [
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
    runSearch();
  }, [refreshTrigger]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggleModality = (mod: ModalityDomain) => {
    setRequireModalities((prev) =>
      prev.includes(mod) ? prev.filter((item) => item !== mod) : [...prev, mod]
    );
  };

  const handleReset = () => {
    setQuery("");
    setMode("HYBRID_QWEN3");
    setExcludeNegated(true);
    setRequireModalities(["HIS", "PACS"]);
    setPacsModality("ALL");
    setMaxSliceText("");
    setMinHba1cText("");
    setIcd10Prefix("");
    setDeptName("ALL");
    runSearch({
      query: "",
      mode: "HYBRID_QWEN3",
      excludeNegated: true,
      requireModalities: ["HIS", "PACS"],
      pacsModality: "ALL",
      maxSliceText: "",
      minHba1cText: "",
      icd10Prefix: "",
      deptName: "ALL",
    });
  };

  const handleExportCohortJson = () => {
    if (results.length === 0) {
      notify("当前无命中结果可导出", "warning");
      return;
    }
    const blob = new Blob([JSON.stringify({ total, exportedAt: new Date().toISOString(), items: results }, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `lingshu_cdr_cohort_${Date.now()}.json`;
    a.click();
    URL.revokeObjectURL(url);
    notify(`已导出 ${results.length} 条脱敏多模态事件包队列元数据 (JSON)`, "success");
  };

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">数据检索</h1>
          <p className="page-desc">
            面向 Doris 2.1 倒排索引与 Qwen3-Embedding-4B 1024 维向量的跨模态临床科研检索（POST /api/v1/cdr/multimodal-search）。
          </p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" onClick={handleExportCohortJson}>
            导出命中队列 JSON
          </button>
        </div>
      </div>

      <div className="search-workspace">
        {/* 左侧结构化过滤面板：全部容器与输入控件严格 min-width: 0; width: 100% 防溢出 */}
        <aside className="filter-panel" aria-label="多模态结构化筛选条件">
          <div className="filter-section-title">检索策略与多模态筛选</div>

          <div className="field-group">
            <span className="field-label">检索引擎模式</span>
            <div className="radio-stack">
              {(
                [
                  ["HYBRID_QWEN3", "混合检索 (Qwen3 向量 + 倒排重排)"],
                  ["SEMANTIC_ONLY", "纯语义检索 (Qwen3-Embedding)"],
                  ["LEXICAL_ONLY", "精确关键词检索 (Doris BM25)"],
                ] as Array<[CrossModalSearchRequest["mode"], string]>
              ).map(([val, label]) => (
                <label key={val} className="check-label">
                  <input
                    type="radio"
                    name="searchMode"
                    checked={mode === val}
                    onChange={() => setMode(val)}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>
          </div>

          <div className="field-group">
            <span className="field-label">必含临床模态</span>
            <div className="checkbox-grid">
              {ALL_MODALITIES.map((mod) => (
                <label key={mod} className="check-label">
                  <input
                    type="checkbox"
                    checked={requireModalities.includes(mod)}
                    onChange={() => toggleModality(mod)}
                  />
                  <span>{mod}</span>
                </label>
              ))}
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="filter-pacs-modality">
              PACS 影像设备模态
            </label>
            <select
              id="filter-pacs-modality"
              style={{ minWidth: 0, width: "100%" }}
              value={pacsModality}
              onChange={(e) => setPacsModality(e.target.value)}
            >
              <option value="ALL">不限设备模态</option>
              <option value="CT">CT (电子计算机断层扫描)</option>
              <option value="MR">MR (磁共振成像)</option>
              <option value="XA">XA (数字减影血管造影)</option>
              <option value="DR">DR (数字化 X 线)</option>
              <option value="US">US (超声)</option>
            </select>
          </div>

          <div className="form-grid form-grid-2">
            <div className="field-group">
              <label className="field-label" htmlFor="filter-max-slice">
                最大层厚 (mm)
              </label>
              <input
                id="filter-max-slice"
                type="number"
                step="0.25"
                min="0"
                style={{ minWidth: 0, width: "100%" }}
                value={maxSliceText}
                onChange={(e) => setMaxSliceText(e.target.value)}
                placeholder="如 1.5"
              />
            </div>
            <div className="field-group">
              <label className="field-label" htmlFor="filter-min-hba1c">
                最低 HbA1c (%)
              </label>
              <input
                id="filter-min-hba1c"
                type="number"
                step="0.1"
                min="0"
                style={{ minWidth: 0, width: "100%" }}
                value={minHba1cText}
                onChange={(e) => setMinHba1cText(e.target.value)}
                placeholder="如 6.5"
              />
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="filter-icd10">
              主诊断 ICD-10 前缀
            </label>
            <input
              id="filter-icd10"
              type="text"
              style={{ minWidth: 0, width: "100%" }}
              value={icd10Prefix}
              onChange={(e) => setIcd10Prefix(e.target.value)}
              placeholder="如 C34 / I21 / E11 / G20"
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="filter-dept">
              临床业务科室
            </label>
            <select
              id="filter-dept"
              style={{ minWidth: 0, width: "100%" }}
              value={deptName}
              onChange={(e) => setDeptName(e.target.value)}
            >
              <option value="ALL">全部科室</option>
              <option value="胸外科">胸外科</option>
              <option value="心血管内科">心血管内科</option>
              <option value="内分泌科">内分泌科</option>
              <option value="神经内科">神经内科</option>
            </select>
          </div>

          <div
            style={{
              paddingTop: 6,
              borderTop: "1px solid var(--border-light)",
            }}
          >
            <label className="check-label">
              <input
                type="checkbox"
                checked={excludeNegated}
                onChange={(e) => setExcludeNegated(e.target.checked)}
              />
              <span>排除否认与家族史（仅匹配本人阳性）</span>
            </label>
          </div>

          <div style={{ display: "flex", gap: 8, paddingTop: 4 }}>
            <button
              type="button"
              className="btn btn-primary"
              style={{ flex: 1, minWidth: 0 }}
              disabled={searching}
              onClick={() => runSearch()}
            >
              {searching ? "检索中..." : "应用筛选"}
            </button>
            <button type="button" className="btn" onClick={handleReset}>
              重置
            </button>
          </div>
        </aside>

        {/* 右侧自然语言检索栏与命中列表 */}
        <section className="search-main" aria-label="多模态检索结果">
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-body">
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  runSearch();
                }}
              >
                <div className="search-bar-row">
                  <input
                    type="text"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="输入自然语言或专业临床检索式，如：右肺上叶磨玻璃结节 薄层CT、前降支狭窄、帕金森黑质燕尾征..."
                  />
                  <button
                    type="submit"
                    className="btn btn-primary"
                    style={{ height: 36, padding: "0 18px" }}
                    disabled={searching}
                  >
                    {searching ? "检索中..." : "执行检索"}
                  </button>
                </div>
              </form>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  marginTop: 10,
                  flexWrap: "wrap",
                  fontSize: 12,
                }}
              >
                <span className="text-muted">常用科研检索式：</span>
                {QUERY_PRESETS.map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    className="btn-link"
                    onClick={() => {
                      setQuery(preset.query);
                      setPacsModality(preset.pacsModality);
                      setMaxSliceText(preset.maxSlice);
                      setMinHba1cText(preset.minHba1c);
                      runSearch({
                        query: preset.query,
                        pacsModality: preset.pacsModality,
                        maxSliceText: preset.maxSlice,
                        minHba1cText: preset.minHba1c,
                      });
                    }}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="inline-banner" style={{ marginBottom: 0 }}>
            <span>
              共命中 <strong className="num">{total}</strong> 个多模态事件包 · 检索耗时{" "}
              <span className="mono">{latencyMs} ms</span> · 排序引擎{" "}
              <span className="mono">{rerankModel}</span>
            </span>
            <span className="text-muted">
              极性过滤：{excludeNegated ? "已隔离否认及家族史" : "含全文匹配"}
            </span>
          </div>

          {results.length === 0 ? (
            <div className="panel">
              <div className="empty-state">
                未检索到符合当前多模态条件与极性过滤的事件包，请放宽层厚、HbA1c 阈值或切换检索模式后重试。
              </div>
            </div>
          ) : (
            results.map((ep) => (
              <div key={ep.episodeId} className="result-card">
                <div className="result-card-top">
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <span className="mono" style={{ fontWeight: 600, fontSize: 13 }}>
                      {ep.episodeId}
                    </span>
                    <span style={{ fontWeight: 600 }}>
                      {ep.primaryIcd10Name}
                    </span>
                    <span className="mono text-secondary">{ep.primaryIcd10Code}</span>
                    <span className="neutral-chip">{ep.episodeCategory}</span>
                    {ep.archiveNo ? (
                      <StatusDot tone="success" label={`已归档 (${ep.archiveNo})`} />
                    ) : ep.crossModalQcStatus === "CONFLICT_BLOCKED" ? (
                      <StatusDot tone="danger" label="质控冲突拦截" />
                    ) : (
                      <StatusDot tone="info" label="已融合" />
                    )}
                  </div>

                  <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                    {typeof ep.matchScore === "number" && (
                      <span className="mono text-secondary" style={{ fontSize: 12 }}>
                        相关度 {(ep.matchScore * 100).toFixed(1)}%
                      </span>
                    )}
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => openEpisodeDrawer(ep)}
                    >
                      打开 360° 档案
                    </button>
                  </div>
                </div>

                <div className="result-card-meta">
                  <span>
                    EMPI: <span className="mono">{ep.personId}</span>
                  </span>
                  <span>科室: {ep.deptName ?? "--"}</span>
                  <span>
                    锚点日期: <span className="mono">{ep.anchorEventDate}</span>
                  </span>
                  <span>
                    HbA1c: <span className="mono">{ep.hba1cValue != null ? `${ep.hba1cValue}%` : "--"}</span>
                  </span>
                  <span>
                    检验 {ep.lisMetricCount} 项 · EMR 实体 {ep.emrEntityCount} 个 · PACS{" "}
                    {ep.pacsSeriesList.length} 序列
                  </span>
                </div>

                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 12,
                    flexWrap: "wrap",
                  }}
                >
                  <div className="neutral-chip-list">
                    {ep.pacsSeriesList.map((s) => (
                      <span key={s.imageOccurrenceId} className="neutral-chip">
                        {s.modalityCode} · {s.bodyPartStdName} ·{" "}
                        {s.sliceThicknessMm != null ? `${s.sliceThicknessMm}mm` : s.contrastPhase}
                      </span>
                    ))}
                    {(ep.matchedHighlights ?? []).map((h) => (
                      <span key={h} className="neutral-chip">
                        {h}
                      </span>
                    ))}
                  </div>
                </div>
              </div>
            ))
          )}
        </section>
      </div>
    </div>
  );
};
