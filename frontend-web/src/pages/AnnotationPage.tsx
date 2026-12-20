import React, { Suspense, useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { governanceClient } from "../api/governanceClient";
import { PathologyOpenSeadragonAnnotator } from "../components/annotation/PathologyOpenSeadragonAnnotator";
import { PreannotationHubModal } from "../components/annotation/PreannotationHubModal";

const DicomPixelAnnotator = React.lazy(() =>
  import("../components/annotation/DicomPixelAnnotator").then((m) => ({ default: m.DicomPixelAnnotator }))
);
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  AnnotationEntitySpan,
  AnnotationRelationItem,
  AnnotationTaskRecord,
  AnnotationWorkspaceData,
  EntityAssertion,
  ImageRoiBBox,
  PreannotationEngineRecord,
} from "../types/cdm";

type AnnoSubTab = "emr" | "pacs_roi" | "pathology" | "arbitration";
type RoleMode = "A" | "B" | "FINAL";

const ASSERTION_BADGE: Record<EntityAssertion, string> = {
  AFFIRMED: "阳性",
  NEGATED: "否认",
  HISTORICAL: "既往",
  FAMILY_HISTORY: "家族",
};

const STAGE_META: Record<string, { tone: "success" | "warning" | "info" | "danger"; label: string }> = {
  APPROVED: { tone: "success", label: "已定稿" },
  ARBITRATING: { tone: "danger", label: "待双盲仲裁" },
  IN_REVIEW: { tone: "warning", label: "复核中" },
  PRE_LABELED: { tone: "info", label: "AI 预标注" },
};

export const AnnotationPage: React.FC = () => {
  const [searchParams] = useSearchParams();
  const { notify, openEpisodeDrawer, refreshTrigger, bumpRefresh, runtimeMode } = usePlatform();

  const [ws, setWs] = useState<AnnotationWorkspaceData | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedTaskId, setSelectedTaskId] = useState<string>("");
  const [queueFilter, setQueueFilter] = useState<"ALL" | "ARBITRATING" | "APPROVED" | "HAS_PACS" | "HAS_PATHOLOGY">("ALL");

  const [subTab, setSubTab] = useState<AnnoSubTab>("emr");
  const [roleMode, setRoleMode] = useState<RoleMode>("A");
  const [activeLabel, setActiveLabel] = useState<string>("疾病诊断");
  const [activeAssertion, setActiveAssertion] = useState<EntityAssertion>("AFFIRMED");
  const [editingSpanId, setEditingSpanId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // 实体关系连线模式
  const [relationMode, setRelationMode] = useState<boolean>(false);
  const [activeRelationType, setActiveRelationType] = useState<string>("DRUG_DOSAGE");
  const [relationSourceSpanId, setRelationSourceSpanId] = useState<string | null>(null);

  // 开源预标注引擎选择与配置中心弹窗
  const [selectedTextEngine, setSelectedTextEngine] = useState<string>("QWEN3_VLLM");
  const [hubOpen, setHubOpen] = useState<boolean>(false);

  // 临床表型表单
  const [riskTier, setRiskTier] = useState("");
  const [cohortEligible, setCohortEligible] = useState("纳入科研队列");
  const [outcomeConfirmed, setOutcomeConfirmed] = useState(false);
  const [clinicalNote, setClinicalNote] = useState("");

  const loadWorkspace = useCallback(async () => {
    setLoading(true);
    try {
      const res = await governanceClient.getAnnotationWorkspace();
      setWs(res.data);
      const targetEpisodeId = searchParams.get("episodeId");
      setSelectedTaskId((prev) => {
        if (targetEpisodeId) {
          const byEp = res.data.tasks.find((t) => t.episodeId === targetEpisodeId);
          if (byEp) return byEp.taskId;
        }
        if (prev && res.data.tasks.some((t) => t.taskId === prev)) return prev;
        return res.data.tasks[0]?.taskId ?? "";
      });
    } finally {
      setLoading(false);
    }
  }, [searchParams]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace, refreshTrigger]);

  const tasks = ws?.tasks ?? [];
  const filteredTasks = tasks.filter((t) => {
    if (queueFilter === "ARBITRATING") return t.stage === "ARBITRATING";
    if (queueFilter === "APPROVED") return t.stage === "APPROVED";
    if (queueFilter === "HAS_PACS") return t.pacsSeriesList.length > 0;
    if (queueFilter === "HAS_PATHOLOGY") return (t.pathologySlides?.length ?? 0) > 0;
    return true;
  });

  const activeTask: AnnotationTaskRecord | null =
    tasks.find((t) => t.taskId === selectedTaskId) ?? filteredTasks[0] ?? null;

  useEffect(() => {
    if (!activeTask) return;
    setRiskTier(activeTask.phenotype?.riskStratification || "高危病灶待手术评估");
    setCohortEligible(activeTask.phenotype?.cohortEligible || "纳入科研队列");
    setOutcomeConfirmed(Boolean(activeTask.phenotype?.primaryOutcomeConfirmed));
    setClinicalNote(activeTask.phenotype?.clinicalNote || "");
    setEditingSpanId(null);
    setRelationSourceSpanId(null);
  }, [activeTask?.taskId]); // eslint-disable-line react-hooks/exhaustive-deps

  const activeSpans: AnnotationEntitySpan[] = activeTask
    ? roleMode === "A"
      ? activeTask.annotatorASpans
      : roleMode === "B"
        ? activeTask.annotatorBSpans
        : activeTask.finalSpans.length > 0
          ? activeTask.finalSpans
          : activeTask.annotatorASpans
    : [];

  const activeRelations: AnnotationRelationItem[] = activeTask?.relations ?? [];
  const relationSchema = ws?.relationSchema ?? [
    { code: "DRUG_DOSAGE", label: "给药剂量", fromLabels: ["药物名称"], toLabels: ["剂量频次"], color: "#165dff" },
    { code: "LESION_SITE", label: "病灶部位", fromLabels: ["影像病灶特征"], toLabels: ["解剖部位"], color: "#0e7490" },
    { code: "DIAG_EVIDENCE", label: "循证依据", fromLabels: ["检验指标"], toLabels: ["疾病诊断"], color: "#7c3aed" },
    { code: "PROC_TARGET", label: "手术靶点", fromLabels: ["手术操作"], toLabels: ["疾病诊断"], color: "#008026" },
  ];
  const engines: PreannotationEngineRecord[] = ws?.preannotationEngines ?? [];
  const schemaMap = Object.fromEntries((ws?.entitySchema ?? []).map((s) => [s.label, s]));

  const persistSpansAndRelations = async (
    nextSpans?: AnnotationEntitySpan[],
    nextRelations?: AnnotationRelationItem[],
    toastText?: string
  ) => {
    if (!activeTask) return;
    if (runtimeMode !== "ONLINE") {
      notify("请连接本地后端（在线模式）以持久化保存标注", "warning");
      return;
    }
    setSaving(true);
    try {
      const res = await governanceClient.updateAnnotationTask(activeTask.taskId, {
        role: roleMode,
        spans: nextSpans,
        relations: nextRelations,
      });
      setWs(res.data);
      bumpRefresh();
      if (toastText) notify(toastText, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存标注失败", "danger");
    } finally {
      setSaving(false);
    }
  };

  const handleEmrMouseUp = () => {
    if (!activeTask || relationMode) return;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed) return;
    const selectedText = sel.toString().trim();
    sel.removeAllRanges();
    if (selectedText.length < 2) return;

    const pos = activeTask.deidText.indexOf(selectedText);
    if (pos === -1) {
      notify("请仅在脱敏病历正文内划选连续文本", "warning");
      return;
    }
    const start = pos;
    const end = pos + selectedText.length;
    const kept = activeSpans.filter((sp) => end <= sp.start || start >= sp.end);
    const created: AnnotationEntitySpan = {
      id: `sp_doc_${Date.now()}`,
      start,
      end,
      text: selectedText,
      label: activeLabel,
      assertion: activeAssertion,
      stdCode: "",
      source: `HUMAN_${roleMode}`,
    };
    const next = [...kept, created].sort((a, b) => a.start - b.start);
    void persistSpansAndRelations(next, undefined, `已标定实体【${selectedText}】(${activeLabel} · ${ASSERTION_BADGE[activeAssertion]})`);
  };

  const handleSpanClick = (sp: AnnotationEntitySpan, e: React.MouseEvent) => {
    e.stopPropagation();
    if (!relationMode) {
      setEditingSpanId(sp.id);
      return;
    }
    if (!relationSourceSpanId) {
      setRelationSourceSpanId(sp.id);
      notify(`已选起点实体【${sp.text}】，请继续点击目标实体建立关系`, "info");
      return;
    }
    if (relationSourceSpanId === sp.id) {
      setRelationSourceSpanId(null);
      return;
    }
    const fromSpan = activeSpans.find((s) => s.id === relationSourceSpanId);
    setRelationSourceSpanId(null);
    if (!fromSpan) return;

    const relMeta = relationSchema.find((r) => r.code === activeRelationType) ?? relationSchema[0];
    const dup = activeRelations.some(
      (r) => r.fromSpanId === fromSpan.id && r.toSpanId === sp.id && r.relationType === relMeta.code
    );
    if (dup) {
      notify("该实体关系已存在", "warning");
      return;
    }
    const newRel: AnnotationRelationItem = {
      id: `rel_${Date.now()}`,
      fromSpanId: fromSpan.id,
      toSpanId: sp.id,
      fromText: fromSpan.text,
      toText: sp.text,
      relationType: relMeta.code,
      relationLabel: relMeta.label,
      source: "CLINICIAN_LINK",
    };
    void persistSpansAndRelations(
      undefined,
      [...activeRelations, newRel],
      `已建立临床关系：【${fromSpan.text}】→ (${relMeta.label}) →【${sp.text}】`
    );
  };

  const handleRemoveSpan = (spanId: string) => {
    const nextSpans = activeSpans.filter((s) => s.id !== spanId);
    const nextRels = activeRelations.filter((r) => r.fromSpanId !== spanId && r.toSpanId !== spanId);
    if (editingSpanId === spanId) setEditingSpanId(null);
    void persistSpansAndRelations(nextSpans, nextRels, "已移除实体及关联关系");
  };

  const handleRemoveRelation = (relId: string) => {
    const nextRels = activeRelations.filter((r) => r.id !== relId);
    void persistSpansAndRelations(undefined, nextRels, "已移除实体关系");
  };

  const handleUpdateSpanMeta = (spanId: string, patch: Partial<AnnotationEntitySpan>) => {
    const next = activeSpans.map((s) => (s.id === spanId ? { ...s, ...patch } : s));
    void persistSpansAndRelations(next, undefined, "已更新实体属性");
  };

  const handleAiPrelabel = async () => {
    if (!activeTask) return;
    setSaving(true);
    try {
      const res = await governanceClient.rerunAiPrelabel(activeTask.taskId, selectedTextEngine);
      setWs(res.data);
      bumpRefresh();
      const updated = res.data.tasks.find((t) => t.taskId === activeTask.taskId);
      notify(
        `开源预标注 [${selectedTextEngine}] 执行完成：${updated?.aiSpans.length ?? 0} 项实体，${updated?.relations?.length ?? 0} 条关系`,
        "success"
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "预标注执行失败", "danger");
    } finally {
      setSaving(false);
    }
  };

  const handleSavePhenotypeAndStage = async (nextStage?: string) => {
    if (!activeTask) return;
    setSaving(true);
    try {
      const res = await governanceClient.updateAnnotationTask(activeTask.taskId, {
        phenotype: {
          riskStratification: riskTier,
          cohortEligible,
          primaryOutcomeConfirmed: outcomeConfirmed,
          clinicalNote,
        },
        stage: nextStage,
      });
      setWs(res.data);
      bumpRefresh();
      notify(nextStage === "APPROVED" ? `任务 ${activeTask.taskId} 已审核定稿入库` : "临床表型与备注已保存", "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存失败", "danger");
    } finally {
      setSaving(false);
    }
  };

  const handleArbitrate = async (strategy: "ADOPT_A" | "ADOPT_B" | "MERGE_UNION") => {
    if (!activeTask) return;
    setSaving(true);
    try {
      const res = await governanceClient.updateAnnotationTask(activeTask.taskId, {
        arbitrateStrategy: strategy,
      });
      setWs(res.data);
      setRoleMode("FINAL");
      bumpRefresh();
      notify(`已完成双盲仲裁定稿（策略：${strategy}）`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "双盲仲裁失败", "danger");
    } finally {
      setSaving(false);
    }
  };

  const handleSaveRoiFromViewer = async (payload: {
    pacsId: string;
    sliceIndex: number;
    geometryType: "BBOX" | "POLYGON" | "RULER";
    bbox: ImageRoiBBox;
    polygon: number[][];
    rulerMm: number | null;
    huMean: number | null;
    findingTypeStd: string;
    anatomicSiteStd: string;
    lateralityStd: "LEFT" | "RIGHT" | "BILATERAL" | "UNPAIRED";
    maxDiameterMm: number | null;
    solidRatioPct: number | null;
    radsGrade: string;
    extractorProvenance: string;
    note: string;
  }) => {
    if (!activeTask) return;
    setSaving(true);
    try {
      const res = await governanceClient.saveImageRoi({
        episodeId: activeTask.episodeId,
        ...payload,
      });
      setWs(res.data.workspace);
      bumpRefresh();
      notify(`已保存 PACS 定量标注 ${res.data.roiId} (${payload.geometryType})`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存影像标注失败", "danger");
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteRoi = async (roiId: string) => {
    setSaving(true);
    try {
      const res = await governanceClient.deleteImageRoi(roiId);
      setWs(res.data);
      bumpRefresh();
      notify(`已删除影像标注 ${roiId}`, "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "删除失败", "danger");
    } finally {
      setSaving(false);
    }
  };

  const renderAnnotatedEmrNodes = (task: AnnotationTaskRecord) => {
    const sorted = [...activeSpans].sort((a, b) => a.start - b.start);
    const nodes: React.ReactNode[] = [];
    let cursor = 0;
    for (const sp of sorted) {
      if (sp.start < cursor || sp.end > task.deidText.length) continue;
      if (sp.start > cursor) {
        nodes.push(<React.Fragment key={`t_${cursor}`}>{task.deidText.slice(cursor, sp.start)}</React.Fragment>);
      }
      const cfg = schemaMap[sp.label] ?? { color: "#165dff", bg: "#eef3ff" };
      const isNeg = sp.assertion === "NEGATED";
      const isSelectedHead = relationSourceSpanId === sp.id;
      nodes.push(
        <span
          key={sp.id}
          className={`entity-span${isNeg ? " entity-span-negated" : ""}`}
          style={{
            background: cfg.bg,
            color: cfg.color,
            outline: isSelectedHead
              ? "2px dashed #165dff"
              : editingSpanId === sp.id
                ? `2px solid ${cfg.color}`
                : "none",
          }}
          onClick={(e) => handleSpanClick(sp, e)}
          title={relationMode ? "点击选为关系起点/终点" : "点击编辑该实体语境或标准编码"}
        >
          {task.deidText.slice(sp.start, sp.end)}
          <span className="entity-sup">
            {sp.label}·{ASSERTION_BADGE[sp.assertion] || "阳性"}
            <button
              type="button"
              className="span-del-btn"
              onClick={(e) => {
                e.stopPropagation();
                handleRemoveSpan(sp.id);
              }}
              aria-label="删除实体"
            >
              ×
            </button>
          </span>
        </span>
      );
      cursor = sp.end;
    }
    if (cursor < task.deidText.length) {
      nodes.push(<React.Fragment key="t_end">{task.deidText.slice(cursor)}</React.Fragment>);
    }
    return nodes;
  };

  const editingSpan = activeSpans.find((s) => s.id === editingSpanId) ?? null;
  const openCurrentEpisode360 = () => {
    if (!activeTask) return;
    const ep = governanceClient.getEpisodesSnapshot().find((e) => e.episodeId === activeTask.episodeId);
    if (ep) openEpisodeDrawer(ep);
  };

  const summary = ws?.summary ?? {
    totalTasks: 0,
    approvedCount: 0,
    arbitratingCount: 0,
    avgIaaF1: 100,
    totalImageRois: 0,
    totalPathologyAnnotations: 0,
    totalRelations: 0,
  };

  const spanKey = (s: AnnotationEntitySpan) => `${s.start}:${s.end}:${s.label}:${s.assertion}`;
  const setAKeys = new Set((activeTask?.annotatorASpans ?? []).map(spanKey));
  const setBKeys = new Set((activeTask?.annotatorBSpans ?? []).map(spanKey));

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">临床标注与开源预标注工作台</h1>
          <p className="page-desc">
            集成开源 dicom-parser (MIT) 真实 DICOM 像素分割、OpenSeadragon (BSD-3) 数字病理与 QuPath GeoJSON、临床实体关系抽取，以及 MONAI Label / MedSAM / Label Studio ML / Presidio 预标注网关。
          </p>
        </div>
        <div className="page-actions" style={{ flexWrap: "wrap" }}>
          <button type="button" className="btn" onClick={() => setHubOpen(true)}>
            预标注引擎与格式互操作 ({engines.length || 6})
          </button>
          {activeTask && (
            <>
              <select
                className="field-control"
                style={{ height: 32, width: 176 }}
                value={selectedTextEngine}
                onChange={(e) => setSelectedTextEngine(e.target.value)}
                title="选择文本/报告开源预标注协议引擎"
              >
                <option value="QWEN3_VLLM">Qwen3 实体+关系抽取</option>
                <option value="LS_ML_BACKEND">Label Studio ML 协议</option>
                <option value="PADDLE_OCR">PaddleOCR 报告识别</option>
                <option value="PRESIDIO_PII">Presidio 隐私 PHI 打标</option>
              </select>
              <button type="button" className="btn" disabled={saving} onClick={handleAiPrelabel}>
                执行预标注
              </button>
              <button type="button" className="btn" onClick={openCurrentEpisode360}>
                360° 档案
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={saving}
                onClick={() => handleSavePhenotypeAndStage("APPROVED")}
              >
                审核定稿
              </button>
            </>
          )}
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">标注队列病例数</div>
          <div className="kpi-value">{summary.totalTasks}</div>
          <div className="kpi-sub">已定稿 {summary.approvedCount} 例 · 待仲裁 {summary.arbitratingCount} 例</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">临床实体关系三元组</div>
          <div className="kpi-value">{summary.totalRelations ?? 0}</div>
          <div className="kpi-sub">兼容 Label Studio XML/JSON 与 Doccano</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">平均双盲一致率 (IAA F1)</div>
          <div className="kpi-value">{summary.avgIaaF1}%</div>
          <div className="kpi-sub">基于 Span + 类别 + 语境精确匹配</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">影像 DICOM 与病理标注</div>
          <div className="kpi-value">{summary.totalImageRois + (summary.totalPathologyAnnotations ?? 0)}</div>
          <div className="kpi-sub">
            PACS {summary.totalImageRois} 处 · 病理 QuPath {summary.totalPathologyAnnotations ?? 0} 处
          </div>
        </div>
      </div>

      {loading && !ws ? (
        <div className="panel"><div className="empty-state">正在加载临床多模态标注队列...</div></div>
      ) : !activeTask ? (
        <div className="panel">
          <div className="empty-state">当前科研库暂无含 EMR 文书的病例，请先在「数据接入」上传病历数据。</div>
        </div>
      ) : (
        <div className="anno-workspace">
          {/* 左栏：病例队列 */}
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <h2 className="panel-title">标注队列 ({filteredTasks.length})</h2>
            </div>
            <div className="panel-body" style={{ padding: 10 }}>
              <select
                className="field-control"
                style={{ width: "100%", marginBottom: 10 }}
                value={queueFilter}
                onChange={(e) => setQueueFilter(e.target.value as typeof queueFilter)}
              >
                <option value="ALL">全部病例 ({tasks.length})</option>
                <option value="ARBITRATING">待双盲仲裁 ({summary.arbitratingCount})</option>
                <option value="APPROVED">已定稿 ({summary.approvedCount})</option>
                <option value="HAS_PACS">含 PACS 影像 ({tasks.filter((t) => t.pacsSeriesList.length > 0).length})</option>
                <option value="HAS_PATHOLOGY">
                  含数字病理 ({tasks.filter((t) => (t.pathologySlides?.length ?? 0) > 0).length})
                </option>
              </select>

              {filteredTasks.map((t) => {
                const st = STAGE_META[t.stage] ?? { tone: "info", label: t.stage };
                const pathCnt = t.pathologyAnnotations?.length ?? 0;
                return (
                  <div
                    key={t.taskId}
                    className={`anno-queue-item${t.taskId === activeTask.taskId ? " active" : ""}`}
                    onClick={() => setSelectedTaskId(t.taskId)}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                      <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>{t.episodeId}</span>
                      <StatusDot tone={st.tone} label={st.label} />
                    </div>
                    <div style={{ fontSize: 12.5, marginTop: 4, fontWeight: 500 }}>{t.primaryIcd10Name}</div>
                    <div className="text-muted" style={{ fontSize: 11.5, marginTop: 3 }}>
                      {t.deptName} · IAA {t.iaaF1}%
                      {t.pacsSeriesList.length > 0 ? ` · ROI ${t.imageFeatures.length}` : ""}
                      {pathCnt > 0 ? ` · 病理 ${pathCnt}` : ""}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          {/* 中栏：EMR 文本与关系 / PACS DICOM 真实像素分割 / 数字病理 OpenSeadragon / 双盲仲裁 */}
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">
                  {activeTask.episodeId} · {activeTask.primaryIcd10Code} {activeTask.primaryIcd10Name}
                </h2>
                <span className="panel-subtitle">
                  主索引 {activeTask.personId} · {activeTask.deptName} · {activeTask.patientGender}/{activeTask.patientAgeBand} · 锚点日期 {activeTask.anchorEventDate}
                </span>
              </div>
            </div>

            <div className="panel-body">
              {/* 独立全宽模态切换栏，保证 1280px 视口不拥挤不溢出 */}
              <div className="tab-bar" style={{ marginBottom: 12 }}>
                <button
                  type="button"
                  className={`tab-btn${subTab === "emr" ? " active" : ""}`}
                  onClick={() => setSubTab("emr")}
                >
                  EMR 实体关系 ({activeSpans.length}/{activeRelations.length})
                </button>
                <button
                  type="button"
                  className={`tab-btn${subTab === "pacs_roi" ? " active" : ""}`}
                  onClick={() => setSubTab("pacs_roi")}
                >
                  PACS 分割 ({activeTask.imageFeatures.length})
                </button>
                <button
                  type="button"
                  className={`tab-btn${subTab === "pathology" ? " active" : ""}`}
                  onClick={() => setSubTab("pathology")}
                >
                  数字病理 ({activeTask.pathologyAnnotations?.length ?? 0})
                </button>
                <button
                  type="button"
                  className={`tab-btn${subTab === "arbitration" ? " active" : ""}`}
                  onClick={() => setSubTab("arbitration")}
                >
                  双盲仲裁 ({activeTask.iaaF1}%)
                </button>
              </div>

              {subTab === "emr" && (
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 10 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <span className="text-muted" style={{ fontSize: 12 }}>视角：</span>
                      {(["A", "B", "FINAL"] as RoleMode[]).map((rm) => (
                        <button
                          key={rm}
                          type="button"
                          className={`btn btn-sm${roleMode === rm ? " btn-primary" : ""}`}
                          onClick={() => setRoleMode(rm)}
                        >
                          {rm === "A" ? "标注员 A" : rm === "B" ? "标注员 B" : "终稿 Final"}
                        </button>
                      ))}
                    </div>

                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <select
                        className="field-control"
                        style={{ height: 28, width: 128 }}
                        value={activeAssertion}
                        onChange={(e) => setActiveAssertion(e.target.value as EntityAssertion)}
                        disabled={relationMode}
                      >
                        {(ws?.assertionOptions ?? []).map((opt) => (
                          <option key={opt.code} value={opt.code}>{opt.label}</option>
                        ))}
                      </select>

                      <button
                        type="button"
                        className={`btn btn-sm${relationMode ? " btn-primary" : ""}`}
                        onClick={() => {
                          setRelationMode((v) => !v);
                          setRelationSourceSpanId(null);
                        }}
                      >
                        {relationMode ? "退出连线模式" : "关系连线模式"}
                      </button>
                      {relationMode && (
                        <select
                          className="field-control"
                          style={{ height: 28, width: 124 }}
                          value={activeRelationType}
                          onChange={(e) => setActiveRelationType(e.target.value)}
                        >
                          {relationSchema.map((r) => (
                            <option key={r.code} value={r.code}>{r.label}</option>
                          ))}
                        </select>
                      )}
                    </div>
                  </div>

                  <div style={{ display: "flex", flexWrap: "wrap", gap: 5, marginBottom: 8 }}>
                    {(ws?.entitySchema ?? []).map((s) => (
                      <button
                        key={s.label}
                        type="button"
                        className="btn btn-sm"
                        style={{
                          background: s.bg,
                          color: s.color,
                          borderColor: activeLabel === s.label ? s.color : "transparent",
                          borderWidth: activeLabel === s.label ? 1.5 : 1,
                        }}
                        onClick={() => {
                          setRelationMode(false);
                          setActiveLabel(s.label);
                        }}
                      >
                        {s.label}
                      </button>
                    ))}
                  </div>

                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 6, marginBottom: 8, fontSize: 12 }}>
                    <span className="text-muted">
                      {relationMode
                        ? relationSourceSpanId
                          ? "请点击第二个高亮实体完成关系连线..."
                          : "关系连线模式：依次点击「起点实体」与「终点实体」建立临床关系三元组。"
                        : "划词模式：选择实体类别与语境后划选文字打标；点击已有实体可修订编码。"}
                    </span>
                    <span style={{ display: "inline-flex", gap: 8 }}>
                      <a
                        className="btn-link"
                        href={governanceClient.getAnnotationInteropExportUrl({ taskId: activeTask.taskId, format: "label_studio_json" })}
                        download
                      >
                        导出 Label Studio
                      </a>
                      <a
                        className="btn-link"
                        href={governanceClient.getAnnotationInteropExportUrl({ taskId: activeTask.taskId, format: "doccano_jsonl" })}
                        download
                      >
                        导出 Doccano
                      </a>
                    </span>
                  </div>

                  <div className="emr-anno-canvas" onMouseUp={handleEmrMouseUp}>
                    {renderAnnotatedEmrNodes(activeTask)}
                  </div>

                  {editingSpan && (
                    <div className="panel" style={{ marginTop: 12, marginBottom: 0, background: "#fafbfc" }}>
                      <div className="panel-body" style={{ padding: 12 }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                          <strong>编辑实体：【{editingSpan.text}】</strong>
                          <button type="button" className="btn-link" onClick={() => setEditingSpanId(null)}>关闭</button>
                        </div>
                        <div className="form-grid form-grid-3">
                          <div className="field-group">
                            <label className="field-label">实体类别</label>
                            <select
                              value={editingSpan.label}
                              onChange={(e) => handleUpdateSpanMeta(editingSpan.id, { label: e.target.value })}
                            >
                              {(ws?.entitySchema ?? []).map((s) => (
                                <option key={s.label} value={s.label}>{s.label}</option>
                              ))}
                            </select>
                          </div>
                          <div className="field-group">
                            <label className="field-label">临床语境</label>
                            <select
                              value={editingSpan.assertion}
                              onChange={(e) => handleUpdateSpanMeta(editingSpan.id, { assertion: e.target.value as EntityAssertion })}
                            >
                              {(ws?.assertionOptions ?? []).map((opt) => (
                                <option key={opt.code} value={opt.code}>{opt.label}</option>
                              ))}
                            </select>
                          </div>
                          <div className="field-group">
                            <label className="field-label">标准编码 (ICD/LOINC/RadLex)</label>
                            <input
                              type="text"
                              value={editingSpan.stdCode || ""}
                              placeholder="如 C34.101"
                              onBlur={(e) => handleUpdateSpanMeta(editingSpan.id, { stdCode: e.target.value.trim() })}
                              onChange={(e) => {
                                editingSpan.stdCode = e.target.value;
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* 实体关系三元组列表 */}
                  <div style={{ marginTop: 12 }}>
                    <div style={{ fontWeight: 600, fontSize: 12.5, marginBottom: 6 }}>
                      临床实体关系三元组 ({activeRelations.length})
                    </div>
                    {activeRelations.length === 0 ? (
                      <div className="text-muted" style={{ fontSize: 12 }}>
                        暂无实体关系；可点击顶部「执行预标注」自动抽取或开启「关系连线模式」手动点选连接。
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        {activeRelations.map((rel) => (
                          <div
                            key={rel.id}
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              alignItems: "center",
                              padding: "6px 10px",
                              border: "1px solid var(--border-default)",
                              borderRadius: 4,
                              background: "#fafbfc",
                              fontSize: 12.5,
                            }}
                          >
                            <div>
                              <strong>{rel.fromText}</strong>
                              <span className="neutral-chip" style={{ margin: "0 8px" }}>
                                {rel.relationLabel} ({rel.relationType})
                              </span>
                              <strong>{rel.toText}</strong>
                            </div>
                            <button
                              type="button"
                              className="btn-link btn-link-danger"
                              onClick={() => handleRemoveRelation(rel.id)}
                            >
                              删除
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  {activeTask.allowlistHits.length > 0 && (
                    <div style={{ marginTop: 10, fontSize: 12, color: "var(--text-muted)" }}>
                      脱敏医学白名单已保护术语：{activeTask.allowlistHits.join("、")}
                    </div>
                  )}
                </div>
              )}

              {subTab === "pacs_roi" && (
                <Suspense fallback={<div className="empty-state">正在初始化 Cornerstone3D WebGL2 / WASM 医学影像引擎...</div>}>
                  <DicomPixelAnnotator
                    episodeId={activeTask.episodeId}
                    taskId={activeTask.taskId}
                    seriesList={activeTask.pacsSeriesList}
                    savedFeatures={activeTask.imageFeatures}
                    saving={saving}
                    onSaveRoi={handleSaveRoiFromViewer}
                    onDeleteRoi={handleDeleteRoi}
                    notify={notify}
                  />
                </Suspense>
              )}

              {subTab === "pathology" && (
                <PathologyOpenSeadragonAnnotator
                  episodeId={activeTask.episodeId}
                  taskId={activeTask.taskId}
                  slides={activeTask.pathologySlides ?? []}
                  annotations={activeTask.pathologyAnnotations ?? []}
                  saving={saving}
                  onWorkspaceUpdated={(nextWs) => {
                    setWs(nextWs);
                    bumpRefresh();
                  }}
                  notify={notify}
                />
              )}

              {subTab === "arbitration" && (
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 12 }}>
                    <div>
                      <strong>双盲一致性评估：</strong>
                      <span className="mono" style={{ marginLeft: 6 }}>Span F1 = {activeTask.iaaF1}%</span>
                      <span className="text-muted" style={{ marginLeft: 10, fontSize: 12 }}>
                        （绿边表示 A/B 完全一致，红边表示边界/类别/语境存在分歧）
                      </span>
                    </div>
                    <div style={{ display: "flex", gap: 8 }}>
                      <button type="button" className="btn btn-sm" disabled={saving} onClick={() => handleArbitrate("ADOPT_A")}>采纳 A 定稿</button>
                      <button type="button" className="btn btn-sm" disabled={saving} onClick={() => handleArbitrate("ADOPT_B")}>采纳 B 定稿</button>
                      <button type="button" className="btn btn-sm btn-primary" disabled={saving} onClick={() => handleArbitrate("MERGE_UNION")}>合并并集定稿</button>
                    </div>
                  </div>

                  <div className="blind-diff-grid">
                    <div style={{ border: "1px solid var(--border-default)", borderRadius: 4, padding: 10 }}>
                      <div style={{ fontWeight: 600, marginBottom: 8 }}>{activeTask.annotatorA} ({activeTask.annotatorASpans.length} 项)</div>
                      {activeTask.annotatorASpans.map((sp) => {
                        const matched = setBKeys.has(spanKey(sp));
                        return (
                          <div key={sp.id} className={matched ? "diff-pill-match" : "diff-pill-conflict"} style={{ padding: "6px 8px", marginBottom: 6, borderRadius: 3, fontSize: 12.5 }}>
                            <strong>{sp.text}</strong>
                            <span className="neutral-chip" style={{ marginLeft: 6 }}>{sp.label}</span>
                            <span className="neutral-chip" style={{ marginLeft: 4 }}>{ASSERTION_BADGE[sp.assertion]}</span>
                            <span className="text-muted" style={{ float: "right", fontSize: 11 }}>{matched ? "一致" : "仅 A 标注"}</span>
                          </div>
                        );
                      })}
                    </div>

                    <div style={{ border: "1px solid var(--border-default)", borderRadius: 4, padding: 10 }}>
                      <div style={{ fontWeight: 600, marginBottom: 8 }}>{activeTask.annotatorB} ({activeTask.annotatorBSpans.length} 项)</div>
                      {activeTask.annotatorBSpans.map((sp) => {
                        const matched = setAKeys.has(spanKey(sp));
                        return (
                          <div key={sp.id} className={matched ? "diff-pill-match" : "diff-pill-conflict"} style={{ padding: "6px 8px", marginBottom: 6, borderRadius: 3, fontSize: 12.5 }}>
                            <strong>{sp.text}</strong>
                            <span className="neutral-chip" style={{ marginLeft: 6 }}>{sp.label}</span>
                            <span className="neutral-chip" style={{ marginLeft: 4 }}>{ASSERTION_BADGE[sp.assertion]}</span>
                            <span className="text-muted" style={{ float: "right", fontSize: 11 }}>{matched ? "一致" : "仅 B 标注"}</span>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* 右栏：病例级临床表型与开源生态概览 */}
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <h2 className="panel-title">病例表型与定稿</h2>
            </div>
            <div className="panel-body">
              <div style={{ background: "var(--bg-subtle)", border: "1px solid var(--border-default)", borderRadius: 4, padding: 10, marginBottom: 12, fontSize: 12 }}>
                <div>状态：<strong>{STAGE_META[activeTask.stage]?.label ?? activeTask.stage}</strong></div>
                <div style={{ marginTop: 4 }}>
                  实体/关系：<span className="mono">{activeSpans.length}</span> / <span className="mono">{activeRelations.length}</span>
                </div>
                <div style={{ marginTop: 4 }}>
                  影像/病理：<span className="mono">{activeTask.imageFeatures.length}</span> / <span className="mono">{activeTask.pathologyAnnotations?.length ?? 0}</span>
                </div>
                <div style={{ marginTop: 4 }}>同步 LIS：<span className="mono">{activeTask.lisDetails.length}</span> 项</div>
                {activeTask.note && <div className="text-muted" style={{ marginTop: 4 }}>{activeTask.note}</div>}
              </div>

              <div className="field-group" style={{ marginBottom: 10 }}>
                <label className="field-label">临床风险分层</label>
                <select value={riskTier} onChange={(e) => setRiskTier(e.target.value)}>
                  <option value="高危病灶待手术评估">高危病灶待手术评估</option>
                  <option value="早期根治术后低危">早期根治术后低危</option>
                  <option value="高心血管事件风险">高心血管事件风险</option>
                  <option value="糖肾/眼底微血管高危">糖肾/眼底微血管高危</option>
                  <option value="慢病/心血管随访评估">慢病/心血管随访评估</option>
                  <option value="中度跌倒风险">中度跌倒风险</option>
                </select>
              </div>

              <div className="field-group" style={{ marginBottom: 10 }}>
                <label className="field-label">科研入组判定</label>
                <select value={cohortEligible} onChange={(e) => setCohortEligible(e.target.value)}>
                  <option value="纳入科研队列">纳入科研队列</option>
                  <option value="待补充随访资料">待补充随访资料</option>
                  <option value="排除出队列">排除出队列</option>
                </select>
              </div>

              <label className="batch-check-row" style={{ fontSize: 12.5, marginBottom: 10, cursor: "pointer" }}>
                <input type="checkbox" checked={outcomeConfirmed} onChange={(e) => setOutcomeConfirmed(e.target.checked)} />
                <span>主要临床结局已由病理/金标准确认</span>
              </label>

              <div className="field-group" style={{ marginBottom: 12 }}>
                <label className="field-label">医师科研备注</label>
                <textarea rows={3} value={clinicalNote} placeholder="记录纳入依据、随访计划或特殊征象..." onChange={(e) => setClinicalNote(e.target.value)} />
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                <button type="button" className="btn" disabled={saving} onClick={() => handleSavePhenotypeAndStage()}>
                  保存表型草稿
                </button>
                <button type="button" className="btn btn-primary" disabled={saving} onClick={() => handleSavePhenotypeAndStage("APPROVED")}>
                  确认定稿写入科研库
                </button>
                <button type="button" className="btn" onClick={() => setHubOpen(true)}>
                  开源格式导入 / 导出
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {activeTask && (
        <PreannotationHubModal
          open={hubOpen}
          taskId={activeTask.taskId}
          episodeId={activeTask.episodeId}
          pacsId={activeTask.pacsSeriesList[0]?.imageOccurrenceId}
          slideId={activeTask.pathologySlides?.[0]?.slideId}
          engines={engines}
          onClose={() => setHubOpen(false)}
          onEnginesChange={(next) => setWs((prev) => (prev ? { ...prev, preannotationEngines: next } : prev))}
          onWorkspaceUpdated={(nextWs) => {
            setWs(nextWs);
            bumpRefresh();
          }}
          notify={notify}
        />
      )}
    </div>
  );
};
