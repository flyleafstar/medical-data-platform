import { HospitalFeed } from "../components/HospitalFeed";
import { NewWorkspaceButton } from "../components/NewWorkspaceButton";
import { useLedger } from "../components/Ledger";
import { Link, useSearchParams } from "react-router-dom";
import { catalogLink } from "../types/batches";
import React, { useEffect, useRef, useState } from "react";
import { ImportStudy } from "../components/oncology/ImportStudy";
import { parseCsvPreview } from "./csvPreview";
import { governanceClient, saveBlob } from "../api/governanceClient";
import { IconClose, IconUploadCloud } from "../components/Icons";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
  ColumnMappingItem,
  ImportBatchRecord,
  MappingTemplate,
  ModalityDomain,
} from "../types/cdm";

const LocalPreview = React.lazy(()=>import("../components/source/LocalPreview"));

interface PendingUploadItem {
  id: string;
  name: string;
  relativePath: string;
  size: number;
  modality: ModalityDomain;
  fileObj?: File;
}

type IngestionTab = "offline" | "connectors" | "batches";

function detectModalityFromName(name: string): ModalityDomain {
  const lower = name.toLowerCase();
  if (/\.(?:svs|ndpi|tiff?|png|jpe?g|svg)$/.test(lower)) return "PATHOLOGY";
  if (/\.(?:pdf|txt|xml|json)$/.test(lower)) return "EMR";
  if (/\.(?:dcm|dicom|ima)$/.test(lower) || lower.includes("dicom") || lower.includes("pacs") || /(^|[^a-z])ct([^a-z]|$)/.test(lower)) {
    return "PACS";
  }
  if (lower.includes("lis") || lower.includes("lab") || lower.includes("hba1c")) {
    return "LIS";
  }
  if (lower.includes("emr") || lower.includes("note")) {
    return "EMR";
  }
  return "HIS";
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export const IngestionPage: React.FC = () => {
  const [preview, showPreview] = useState(false);
  const { notify, reportError, refreshTrigger, bumpRefresh, activeTenant, release } = usePlatform();
  const [params] = useSearchParams();
  const requested = params.get("batchId");
  const [activeTab, setActiveTab] = useState<IngestionTab>(requested?"batches":params.get("tab")==="incremental"?"connectors":"offline");

  const [batches, setBatches] = useState<ImportBatchRecord[]>(() =>
    governanceClient.getImportBatchesSnapshot()
  );
  const ledger = useLedger(batches, "检索接入台账", "批次号、数据包名称、科室或模态", b =>
    [b.batchId, b.packageName, b.sourceDept, b.templateName, ...b.modalitiesIncluded]);
  const [templates, setTemplates] = useState<MappingTemplate[]>([]);
  const [lastUploadedBatch, setLastUploadedBatch] = useState<ImportBatchRecord | null>(null);
  const [inspectBatch, setInspectBatch] = useState<ImportBatchRecord | null>(()=>batches.find(b=>b.batchId===requested)||null);

  // 新建医生个人科研数据库弹窗


  // 离线上传队列状态
  const [pendingFiles, setPendingFiles] = useState<PendingUploadItem[]>([]);
  const [dragging, setDragging] = useState(false);
  const [packageName, setPackageName] = useState("");
  const [sourceDept, setSourceDept] = useState("未指定");
  const [hasForeignApplyNo, setHasForeignApplyNo] = useState(true);
  const [selectedTemplateId, setSelectedTemplateId] = useState<string>("");
  const [uploading, setUploading] = useState(false);

  // 字段映射向导状态
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardColumns, setWizardColumns] = useState<ColumnMappingItem[]>([]);
  const [wizardTplName, setWizardTplName] = useState("院内自定义多模态CSV映射模板");
  const [wizardDomain, setWizardDomain] = useState<ModalityDomain>("HIS");
  const [wizardVendor, setWizardVendor] = useState("WINNING_HEALTH");
  const [savingTpl, setSavingTpl] = useState(false);

  const zipInputRef = useRef<HTMLInputElement | null>(null);
  const dirInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    // 兼容非标准目录选择属性 webkitdirectory / directory
    if (dirInputRef.current) {
      dirInputRef.current.setAttribute("webkitdirectory", "");
      dirInputRef.current.setAttribute("directory", "");
    }
  }, [activeTab]);

  useEffect(() => {
    setBatches(governanceClient.getImportBatchesSnapshot());
    let mounted = true;
    governanceClient.listMappingTemplates().then((res) => {
      if (!mounted) return;
      setTemplates(res.data);
    }).catch(reportError);
    return () => {
      mounted = false;
    };
  }, [refreshTrigger, reportError]);

  const previewRevision = useRef(0);
  const [previewName, setPreviewName] = useState("");
  useEffect(() => {
    // 最新加入的 CSV 优先。移除时重新读取仍在清单内的文件，忽略过期的异步结果。
    const revision = ++previewRevision.current;
    const current = () => revision === previewRevision.current;
    const file = [...pendingFiles].reverse().find(item => /\.csv$/i.test(item.name))?.fileObj;
    setWizardColumns([]);
    setWizardOpen(false);
    setSelectedTemplateId("");
    setPreviewName(file?.name ?? "");
    if (!pendingFiles.length) setPackageName("");
    if (!file) return;

    async function inspect(csv: File) {
      const limit = 64 * 1024;
      const truncated = csv.size > limit;
      const bytes = await csv.slice(0, limit).arrayBuffer();
      if (!current()) return;
      const content = new TextDecoder("utf-8", { fatal: true }).decode(bytes, { stream: truncated });
      const { headers, samples } = parseCsvPreview(content, truncated);
      const sampleRows = samples.length ? [Object.fromEntries(headers.map((name, i) => [name, samples[i]]))] : [];
      const manual = headers.map((sourceColumn, i) => ({
        sourceColumn, sampleValue: samples[i] ?? "", targetField: "", autoMatched: false,
      }));
      try {
        const { data } = await governanceClient.previewCsvHeaders(headers, sampleRows);
        if (!current()) return;
        setWizardDomain((data.detectedDomain as ModalityDomain) || "HIS");
        const suggestions = new Map(data.mappings.map(m => [m.sourceColumn, m]));
        setWizardColumns(manual.map(column => {
          const match = suggestions.get(column.sourceColumn);
          return match ? { ...column, targetField: match.targetField, autoMatched: match.autoMatched } : column;
        }));
      } catch (error) {
        if (!current()) return;
        setWizardColumns(manual);
        reportError(error);
      }
    }

    void inspect(file).catch(error => { if (current()) reportError(error); });
    return () => { previewRevision.current++; };
  }, [pendingFiles, reportError]);

  const enqueueBrowserFiles = (fileList: FileList | File[]) => {
    const arr = Array.from(fileList);
    if (arr.length === 0) return;
    const mapped: PendingUploadItem[] = arr.map((f, idx) => {
      const rel = f.webkitRelativePath || f.name;
      return {
        id: `${Date.now()}-${idx}-${f.name}`,
        name: f.name,
        relativePath: rel,
        size: f.size,
        modality: detectModalityFromName(rel),
        fileObj: f,
      };
    });
    setPendingFiles((prev) => [...prev, ...mapped]);
    if (!packageName) {
      const first = arr[0];
      const folderRoot = first.webkitRelativePath
        ? first.webkitRelativePath.split("/")[0]
        : first.name;
      setPackageName(folderRoot);
    }
  };

  const handleLoadSamplePackage = async () => {
    try {
      const file = await governanceClient.samplePackage();
      enqueueBrowserFiles([file]);
      notify("已载入示例包。提交后示例数据将保存到当前科研库。", "info");
    } catch (err) {
      reportError(err);
    }
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      enqueueBrowserFiles(e.dataTransfer.files);
    }
  };

  const handleUploadSubmit = async () => {
    if (pendingFiles.reduce((sum, file) => sum + file.size, 0) > 128 * 1024 * 1024) {
      notify("本批文件超过 128 MiB，请分批上传。", "warning");
      return;
    }
    if (pendingFiles.length === 0) {
      notify("请先选择本地文件、文件夹或拖拽待上传文件", "warning");
      return;
    }
    setUploading(true);
    try {
      const realFiles = pendingFiles
        .map((item) => item.fileObj)
        .filter((f): f is File => Boolean(f));
      const modalitiesSet = Array.from(
        new Set(pendingFiles.map((f) => `${f.modality}_${f.name.split(".").pop()?.toUpperCase() || "DATA"}`))
      );
      const selectedTpl = templates.find((t) => t.templateId === selectedTemplateId);
      const res = await governanceClient.uploadIngestionPackage(realFiles, {
        packageName: packageName.trim() || pendingFiles[0].name,
        sourceDept,
        hasForeignApplyNo,
        templateId: selectedTpl?.templateId,
        templateName: selectedTpl?.templateName,
        modalitiesIncluded: modalitiesSet,
        files: pendingFiles.map((p) => ({
          name: p.name,
          relativePath: p.relativePath,
          size: p.size,
          modality: p.modality,
        })),
      });
      setBatches(governanceClient.getImportBatchesSnapshot());
      setLastUploadedBatch(res.data);
      ledger.reset();
      setPendingFiles([]);
      setPackageName("");
      bumpRefresh();
      const c = res.data.ingestedCounts;
      const summaryTxt = c
        ? `就诊 ${c.visits} 例 · 检验 ${c.labs} 项 · 病历 ${c.emrDocs} 份 · 影像 ${c.pacsSeries} 序列 · 切片或图像 ${c.slides} 张`
        : `解析 ${res.data.parsedRecordCnt} 条`;
      notify(
        res.data.parsedRecordCnt
          ? `已导入 ${res.data.fileCount} 个文件，${summaryTxt}`
          : "已保存原件，尚无可入库记录。请查看批次清单。",
        res.data.parsedRecordCnt ? "success" : "warning"
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "离线数据包上传失败", "danger");
    } finally {
      setUploading(false);
    }
  };

  const handleSaveTemplate = async () => {
    if (!wizardTplName.trim()) {
      notify("请输入映射模板名称", "warning");
      return;
    }
    const mappedCount = wizardColumns.filter((c) => Boolean(c.targetField)).length;
    if (mappedCount === 0) {
      notify("请至少为一列源字段选择标准目标字段", "warning");
      return;
    }
    const chosen = wizardColumns.map(c=>c.targetField).filter(Boolean);
    if (new Set(chosen).size !== chosen.length) return notify("多个源列指向同一字段，请只保留一列","warning");
    setSavingTpl(true);
    try {
      const res = await governanceClient.saveMappingTemplate({
        templateName: wizardTplName.trim(),
        sourceDomain: wizardDomain,
        vendorTag: wizardVendor.trim() || "CUSTOM_HOSP",
        mappings: wizardColumns.map(m=>({...m,sampleValue:""})),
      });
      const listRes = await governanceClient.listMappingTemplates();
      setTemplates(listRes.data);
      setSelectedTemplateId(res.data.templateId);
      setWizardOpen(false);
      notify(`映射模板已保存：${res.data.templateName}（已映射 ${mappedCount} 列）`, "success");
    } finally {
      setSavingTpl(false);
    }
  };

  const unmappedCount = wizardColumns.filter((c) => !c.targetField).length;
  const increments = batches.filter(b=>b.sourceType==="INCREMENTAL").length;
  const totalStagedRecords = batches.reduce((acc, b) => acc + b.parsedRecordCnt, 0);

  return (
    <div>
      {preview && <React.Suspense fallback={<p role="status">正在打开本地预览…</p>}>
        <LocalPreview close={()=>showPreview(false)}/>
      </React.Suspense>}
      <div className="page-header">
        <div>
          <h1 className="page-title">数据接入 · {activeTenant?.hospitalName || "科研数据库"}</h1>
          <p className="page-desc">
            本地保存就诊、检验、病历和影像数据。上传后科研库将进入待审核状态，原导出授权随之失效。
          </p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn" onClick={()=>showPreview(true)}>本地 DICOM 预览</button>
          <Link className="btn" to={catalogLink(activeTenant.tenantId,"ingest")}>管理接入批次</Link>
          <button type="button" className="btn" onClick={() => void governanceClient.samplePackage()
            .then(file => saveBlob(file, file.name)).catch(reportError)}>下载标准示例包 (.zip)</button>
          <NewWorkspaceButton />
          <button
            type="button"
            className="btn"
            onClick={() => wizardColumns.length ? setWizardOpen(true) : notify("请先选择待映射的 CSV 文件。", "warning")}
          >
            字段映射向导 {unmappedCount > 0 ? `(待映射 ${unmappedCount})` : ""}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setActiveTab("offline")}
          >
            新建离线包导入
          </button>
        </div>
      </div>

      {!activeTenant.isSample && !batches.length && !activeTenant.caseCount && <ImportStudy />}
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">增量接入批次</div>
          <div className="kpi-value">{increments}</div>
          <div className="kpi-sub">
            就诊与检验的新增、更正和撤回
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">接入批次合计</div>
          <div className="kpi-value">{batches.length}</div>
          <div className="kpi-sub">覆盖 HIS / LIS / EMR / PACS 四域</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">累计处理记录</div>
          <div className="kpi-value">{totalStagedRecords.toLocaleString()}</div>
          <div className="kpi-sub">包含不同批次的更正和撤回</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已存字段映射模板</div>
          <div className="kpi-value">{templates.length}</div>
          <div className="kpi-sub">支持跨院 CSV/Excel 自动列对齐</div>
        </div>
      </div>

      <div className="tab-bar intake-tabs">
        <button
          type="button"
          className={`tab-btn${activeTab === "offline" ? " active" : ""}`}
          onClick={() => setActiveTab("offline")}
        >
          <span>离线<span className="intake-extra">数据包</span>导入<span className="intake-extra">与字段映射</span></span>
          <span className="tab-count">{pendingFiles.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "connectors" ? " active" : ""}`}
          onClick={() => setActiveTab("connectors")}
        >
          院内增量
          <span className="tab-count">{increments}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "batches" ? " active" : ""}`}
          onClick={() => setActiveTab("batches")}
        >
          导入批次台账
          <span className="tab-count">{batches.length}</span>
        </button>
      </div>

      {activeTab === "offline" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">多模态离线包上传区</h2>
                <span className="panel-subtitle">
                  每批上传和解压后均不能超过 128 MiB。DICOM 原片含敏感信息，尚未核验像素脱敏。
                </span>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleLoadSamplePackage}
                disabled={!release.isSample || uploading}
                title={release.isSample ? "从服务器读取示例 ZIP" : "请切换到示例库后再载入"}
              >
                载入示例数据包
              </button>
            </div>
            <div className="panel-body">
              <div
                className={`dropzone${dragging ? " dragging" : ""}`}
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={handleDrop}
              >
                <div style={{ color: "var(--text-muted)", display: "flex", justifyContent: "center" }}>
                  <IconUploadCloud size={26} />
                </div>
                <div className="dropzone-title">
                  拖入数据文件、DICOM 目录或 ZIP 压缩包
                </div>
                <p className="dropzone-hint">
                  表格支持 CSV、TSV、GZIP 压缩表、XLS 和 XLSX。可直接导入 MIMIC-IV 的 admissions 与 labevents 原表。<br />
                  文书支持 TXT、XML、JSON 和 PDF。扫描页会在本机识别，需对照原页复核。影像与切片支持 DCM、DICOM、IMA、SVS、NDPI、TIF、TIFF、PNG、JPG、JPEG 和 SVG。<br />
                  选择 UTF-8 CSV 后，将发送最近一个 CSV 的表头和首条样本到院内服务端预览字段映射。
                </p>

                <input
                  ref={zipInputRef}
                  type="file"
                  accept=".zip,.dcm,.dicom,.ima,.csv,.tsv,.gz,.xls,.xlsx,.txt,.xml,.json,.pdf,.svs,.ndpi,.tif,.tiff,.png,.jpg,.jpeg,.svg"
                  multiple
                  style={{ display: "none" }}
                  onChange={(e) => {
                    if (e.target.files) enqueueBrowserFiles(e.target.files);
                    e.target.value = "";
                  }}
                />
                <input
                  ref={dirInputRef}
                  type="file"
                  multiple
                  style={{ display: "none" }}
                  onChange={(e) => {
                    if (e.target.files) enqueueBrowserFiles(e.target.files);
                    e.target.value = "";
                  }}
                />

                <div className="dropzone-actions">
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => zipInputRef.current?.click()}
                  >
                    选择本地文件
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => dirInputRef.current?.click()}
                  >
                    选择文件夹
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => wizardColumns.length ? setWizardOpen(true) : notify("请先选择待映射的 CSV 文件。", "warning")}
                  >
                    打开字段映射向导
                  </button>
                </div>
              </div>

              {lastUploadedBatch && (
                <div className="inline-banner info" style={{ marginBottom: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>
                    最近入库批次 <strong className="mono">{lastUploadedBatch.batchId}</strong>（{lastUploadedBatch.packageName}）：
                    共 {lastUploadedBatch.fileCount} 个文件
                    {lastUploadedBatch.ingestedCounts
                      ? ` · 就诊 ${lastUploadedBatch.ingestedCounts.visits} / 检验 ${lastUploadedBatch.ingestedCounts.labs} / 病历 ${lastUploadedBatch.ingestedCounts.emrDocs} / 影像 ${lastUploadedBatch.ingestedCounts.pacsSeries} 序列（${lastUploadedBatch.ingestedCounts.frames} 帧） / 切片或图像 ${lastUploadedBatch.ingestedCounts.slides}`
                      : ""}
                    {lastUploadedBatch.mimic && (
                      <span style={{ display: "block", marginTop: 6 }}>
                        MIMIC-IV 共读入 {lastUploadedBatch.mimic.labRows} 条检验，已关联 {lastUploadedBatch.mimic.linkedLabs} 条。
                        {lastUploadedBatch.mimic.noAdmissionId + lastUploadedBatch.mimic.unmatchedVisit > 0 &&
                          `缺少住院号 ${lastUploadedBatch.mimic.noAdmissionId} 条，未找到对应住院 ${lastUploadedBatch.mimic.unmatchedVisit} 条。这些行仅保留在原件中。`}
                      </span>
                    )}
                    {lastUploadedBatch.unmappedColumns && lastUploadedBatch.unmappedColumns.length > 0
                      ? ` · ${lastUploadedBatch.unmappedColumns.length} 个文件含待映射字段`
                      : ""}
                  </span>
                  <div style={{ display: "flex", gap: 10 }}>
                    <button type="button" className="btn-link" onClick={() => setInspectBatch(lastUploadedBatch)}>查看批次清单</button>
                    <Link to={catalogLink(activeTenant.tenantId,"ingest",lastUploadedBatch.batchId)}>管理此批次</Link>
                    <button type="button" className="btn-link" onClick={() => setLastUploadedBatch(null)}>关闭</button>
                  </div>
                </div>
              )}

              <div className="form-grid form-grid-4" style={{ marginTop: 14 }}>
                <div className="field-group">
                  <label className="field-label">数据包批次名称</label>
                  <input
                    type="text"
                    value={packageName}
                    onChange={(e) => setPackageName(e.target.value)}
                    placeholder="如 胸外科_2026Q2多模态数据包.zip"
                  />
                </div>
                <div className="field-group">
                  <label className="field-label">来源业务科室</label>
                  <select value={sourceDept} onChange={(e) => setSourceDept(e.target.value)}>
                    <option value="未指定">未指定</option>
                    <option value="胸外科">胸外科</option>
                    <option value="心血管内科">心血管内科</option>
                    <option value="内分泌科">内分泌科</option>
                    <option value="神经内科">神经内科</option>
                    <option value="影像放射科">影像放射科</option>
                  </select>
                </div>
                <div className="field-group">
                  <label className="field-label">应用字段映射模板</label>
                  <select
                    value={selectedTemplateId}
                    onChange={(e) => setSelectedTemplateId(e.target.value)}
                  >
                    <option value="">-- 使用默认自动识别 --</option>
                    {templates.map((tpl) => (
                      <option key={tpl.templateId} value={tpl.templateId}>
                        {tpl.templateName} ({tpl.sourceDomain} · {tpl.templateId.slice(-6)})
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field-group">
                  <label className="field-label">外键申请单关联策略</label>
                  <select
                    value={hasForeignApplyNo ? "1" : "0"}
                    onChange={(e) => setHasForeignApplyNo(e.target.value === "1")}
                  >
                    <option value="1">含申请单号（优先精确关联）</option>
                    <option value="0">缺失外键（交由时间窗智能融合）</option>
                  </select>
                </div>
              </div>
            </div>
          </div>

          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">待上传文件清单预览 ({pendingFiles.length})</h2>
                <span className="panel-subtitle">
                  提交前可核对模态分拣类型或移除无关文件
                </span>
              </div>
              <div className="toolbar-group">
                {pendingFiles.length > 0 && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => setPendingFiles([])}
                  >
                    清空清单
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={pendingFiles.length === 0 || uploading}
                  onClick={handleUploadSubmit}
                >
                  {uploading ? "上传解析中..." : "提交上传"}
                </button>
              </div>
            </div>
            <div className="panel-body-flush">
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>文件名</th>
                      <th>相对路径</th>
                      <th>自动识别域</th>
                      <th>文件大小</th>
                      <th>状态</th>
                      <th style={{ width: 80 }}>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {pendingFiles.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="empty-state">
                          当前待上传清单为空。请选择本地文件、选择文件夹、拖拽本地文件，或点击右上角「载入示例数据包」。
                        </td>
                      </tr>
                    ) : (
                      pendingFiles.map((item) => (
                        <tr key={item.id}>
                          <td className="mono">{item.name}</td>
                          <td className="mono text-secondary">{item.relativePath}</td>
                          <td>
                            <span className="neutral-chip">{/\.(zip|xlsx?)$/i.test(item.name) ? "待解析" : item.modality}</span>
                          </td>
                          <td className="mono">{formatBytes(item.size)}</td>
                          <td>
                            <StatusDot tone="info" label="待上传" />
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn-link btn-link-danger"
                              onClick={() =>
                                setPendingFiles((prev) => prev.filter((p) => p.id !== item.id))
                              }
                            >
                              移除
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

          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">已保存字段映射模板</h2>
                <span className="panel-subtitle">用于复用不同医院厂商导出表的列映射方案</span>
              </div>
              <button type="button" className="btn btn-sm" onClick={() => wizardColumns.length ? setWizardOpen(true) : notify("请先选择待映射的 CSV 文件。", "warning")}>
                新建 / 调整映射模板
              </button>
            </div>
            <div className="panel-body-flush">
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>模板编号</th>
                      <th>模板名称</th>
                      <th>目标业务域</th>
                      <th>厂商标签</th>
                      <th>映射列数</th>
                      <th>更新时间</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {templates.map((tpl) => (
                      <tr key={tpl.templateId}>
                        <td className="mono">{tpl.templateId}</td>
                        <td>{tpl.templateName}</td>
                        <td>
                          <span className="neutral-chip">{tpl.sourceDomain}</span>
                        </td>
                        <td className="mono text-secondary">{tpl.vendorTag}</td>
                        <td className="num">
                          {tpl.mappings.filter((m) => Boolean(m.targetField)).length} /{" "}
                          {tpl.mappings.length}
                        </td>
                        <td className="mono text-secondary">{tpl.updatedAt}</td>
                        <td>
                          <button
                            type="button"
                            className="btn-link"
                            onClick={() => {
                              previewRevision.current++;
                              setPreviewName("");
                              setWizardTplName(tpl.templateName);
                              setWizardDomain(tpl.sourceDomain);
                              setWizardVendor(tpl.vendorTag);
                              const fields = governanceClient.targetFields(tpl.sourceDomain);
                              setWizardColumns(tpl.mappings.map(m=>m.targetField in fields ? m : {...m,targetField:"",autoMatched:false}));
                              setWizardOpen(true);
                            }}
                          >
                            在向导中查看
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
      )}

      {activeTab === "connectors" && <HospitalFeed/>}

      {activeTab === "batches" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">导入批次台账</h2>
              <span className="panel-subtitle">按接入时的原名查看文件和解析记录，管理名称与归档状态请到批次管理查看。</span>
            </div>
          </div>
          {ledger.controls}
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table ledger-table">
                <thead>
                  <tr>
                    <th>批次号</th>
                    <th>数据包名称</th>
                    <th>来源科室</th>
                    <th>包含模态</th>
                    <th>文件数 / 解析条数</th>
                    <th>外键关联</th>
                    <th>应用模板</th>
                    <th>解析状态</th>
                    <th>导入时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {!ledger.rows.length && <tr><td className="empty-state" colSpan={10}>
                    {batches.length ? "没有匹配的接入批次，请修改检索条件。" : "尚无导入记录。"}
                  </td></tr>}
                  {ledger.rows.map((b) => (
                    <tr key={b.batchId}>
                      <td data-field="批次号" className="mono">{b.batchId}</td>
                      <td data-field="数据包">{b.packageName}</td>
                      <td data-field="科室">{b.sourceDept}</td>
                      <td data-field="模态">
                        <div className="neutral-chip-list">
                          {b.modalitiesIncluded.map((m) => (
                            <span key={m} className="neutral-chip">
                              {m}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td data-field="文件 / 条数" className="mono">
                        {b.fileCount} / {b.parsedRecordCnt}
                      </td>
                      <td data-field="关联">{b.increment?"就诊键":b.hasForeignApplyNo ? "含申请单键" : "时间窗对齐"}</td>
                      <td data-field="模板" className="text-secondary">{b.templateName ?? "--"}</td>
                      <td data-field="状态">
                        <StatusDot
                          tone={
                            b.parseStatus === "STAGED"
                              ? "success"
                              : b.parseStatus === "FAILED"
                                ? "danger"
                                : "info"
                          }
                          label={b.parseStatus === "STAGED" ? "已入库" : b.parseStatus === "PENDING_MAPPING" ? "待处理" : b.parseStatus}
                        />
                      </td>
                      <td data-field="导入时间" className="mono text-secondary">{b.createdAt}</td>
                      <td data-field="操作">
                        <div className="ledger-actions">
                          <button type="button" className="btn-link" onClick={() => setInspectBatch(b)}>
                            查看清单
                          </button>
                          <Link to={catalogLink(activeTenant.tenantId, "ingest", b.batchId)}>管理</Link>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {/* 字段映射向导 Modal */}
      {wizardOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="CSV 字段映射向导"
          onClick={(e) => {
            if (e.target === e.currentTarget) setWizardOpen(false);
          }}
        >
          <div className="modal-box modal-box-lg">
            <div className="modal-header">
              <h3 className="modal-title">字段映射向导（未映射 CSV 列标准对齐）</h3>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setWizardOpen(false)}
              >
                关闭
              </button>
            </div>

            <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div className="inline-banner info" style={{ marginBottom: 0 }}>
                <span>
                  {previewName && <strong>{previewName} · </strong>}共检测到 {wizardColumns.length} 列源字段，当前未映射 {unmappedCount} 列。请选择实际入库字段。需指定日期和业务列，跳过的列不参与映射。模板不保存样例值。
                </span>
              </div>

              <div className="form-grid form-grid-3">
                <div className="field-group">
                  <label className="field-label">模板名称</label>
                  <input
                    type="text"
                    aria-label="字段模板名称" value={wizardTplName}
                    onChange={(e) => setWizardTplName(e.target.value)}
                    placeholder="输入模板名称"
                  />
                </div>
                <div className="field-group">
                  <label className="field-label">适用数据域</label>
                  <select
                    value={wizardDomain}
                    aria-label="映射数据域"
                    onChange={e=>{
                      const domain=e.target.value as ModalityDomain;
                      const fields=governanceClient.targetFields(domain);
                      setWizardDomain(domain);
                      setWizardColumns(prev=>prev.map(m=>m.targetField in fields ? m : {...m,targetField:"",autoMatched:false}));
                    }}
                  >
                    <option value="HIS">HIS</option>
                    <option value="LIS">LIS</option>
                    <option value="EMR">EMR</option>
                    <option value="PACS">PACS</option>
                  </select>
                </div>
                <div className="field-group">
                  <label className="field-label">院内系统厂商标签</label>
                  <input
                    type="text"
                    value={wizardVendor}
                    onChange={(e) => setWizardVendor(e.target.value)}
                    placeholder="如 WINNING_HEALTH"
                  />
                </div>
              </div>

              <div className="table-wrap" style={{ border: "1px solid var(--border-default)", borderRadius: 4 }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>源 CSV 列名</th>
                      <th>样例值</th>
                      <th>匹配状态</th>
                      <th style={{ width: 290 }}>目标平台标准字段</th>
                    </tr>
                  </thead>
                  <tbody>
                    {wizardColumns.map((col, idx) => (
                      <tr key={`${col.sourceColumn}-${idx}`}>
                        <td className="mono">{col.sourceColumn}</td>
                        <td className="mono text-secondary">{col.sampleValue}</td>
                        <td>
                          {col.targetField ? (
                            <StatusDot
                              tone="success"
                              label={col.autoMatched ? "自动匹配" : "已手工映射"}
                            />
                          ) : (
                            <StatusDot tone="warning" label="待映射" />
                          )}
                        </td>
                        <td>
                          <select
                            className="field-control"
                            aria-label={"映射列 "+col.sourceColumn}
                            value={col.targetField}
                            onChange={(e) => {
                              const nextVal = e.target.value;
                              setWizardColumns((prev) =>
                                prev.map((item, i) =>
                                  i === idx
                                    ? { ...item, targetField: nextVal, autoMatched: false }
                                    : item
                                )
                              );
                            }}
                          >
                            <option value="">跳过此列</option>
                            {Object.entries(governanceClient.targetFields(wizardDomain)).map(([key,label])=>(
                              <option key={key} value={key}>{label} · {key}</option>
                            ))}
                          </select>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="modal-footer">
              <button
                type="button"
                className="btn"
                onClick={() => setWizardOpen(false)}
              >
                取消
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={savingTpl}
                onClick={handleSaveTemplate}
              >
                {savingTpl ? "保存中..." : "保存映射模板"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 批次逐文件解析清单抽屉 */}
      {inspectBatch && (
        <div className="overlay-backdrop" onClick={() => setInspectBatch(null)}>
          <aside className="drawer-panel" onClick={(e) => e.stopPropagation()}>
            <div className="drawer-header">
              <div>
                <h3 className="drawer-title">导入批次清单 · {inspectBatch.batchId}</h3>
                <div className="drawer-sub mono">{inspectBatch.packageName} · {inspectBatch.createdAt}</div>
              </div>
              <button type="button" className="btn btn-sm" onClick={() => setInspectBatch(null)}>
                <IconClose size={14} /> 关闭
              </button>
            </div>
            <div className="drawer-body">
              <div className="kv-grid" style={{ marginBottom: 12 }}>
                <div className="kv-item"><div className="kv-key">文件总数 / 入库记录</div><div className="kv-val mono">{inspectBatch.fileCount} 文件 / {inspectBatch.parsedRecordCnt} 条</div></div>
                <div className="kv-item"><div className="kv-key">应用模板</div><div className="kv-val">{inspectBatch.increment?"增量视图":inspectBatch.templateName || "自动识别"}</div></div>
                {inspectBatch.storagePath && (
                  <div className="kv-item" style={{ gridColumn: "1 / -1" }}><div className="kv-key">本地落盘目录</div><div className="kv-val mono" style={{ fontSize: 11.5 }}>{inspectBatch.storagePath}</div></div>
                )}
              </div>

              {inspectBatch.increment && <div className="rb-box">
                <strong>{inspectBatch.increment.source} · #{inspectBatch.increment.start} → #{inspectBatch.increment.end}</strong>
                <p>新增 {inspectBatch.increment.added} · 更正 {inspectBatch.increment.updated} · 撤回 {inspectBatch.increment.deleted} · 跳过 {inspectBatch.increment.skipped}</p>
              </div>}
              {inspectBatch.unmappedColumns && inspectBatch.unmappedColumns.length > 0 && (
                <div className="inline-banner warning" style={{ marginBottom: 12, display: "block" }}>
                  <strong>待字段映射提醒（{inspectBatch.unmappedColumns.length} 个文件）：</strong>
                  {inspectBatch.unmappedColumns.map((u, idx) => (
                    <div key={idx} className="mono" style={{ fontSize: 11.5, marginTop: 4 }}>
                      · {u.file}：[{u.columns.join(", ")}]
                    </div>
                  ))}
                </div>
              )}

              <div className="table-wrap" style={{ border: "1px solid var(--border-default)", borderRadius: 4 }}>
                <table className="data-table">
                  <thead>
                    <tr><th>文件路径</th><th>模态</th><th>大小</th><th>解析详情</th></tr>
                  </thead>
                  <tbody>
                    {(inspectBatch.manifest ?? []).length === 0 ? (
                      <tr><td colSpan={4} className="empty-state">该批次无逐文件清单记录</td></tr>
                    ) : (
                      (inspectBatch.manifest ?? []).map((f, idx) => (
                        <tr key={`${f.relativePath}_${idx}`}>
                          <td className="mono" style={{ fontSize: 12 }}>{f.relativePath}</td>
                          <td><span className="neutral-chip mono">{f.modality}</span></td>
                          <td className="mono">{formatBytes(f.size)}</td>
                          <td style={{ fontSize: 12 }}>{f.detail}
                            {(f.sheets ?? [{...f,name:""}]).map(sheet=>sheet.fieldMapping &&
                              <details key={sheet.name}><summary>{sheet.name} 查看入库字段 {sheet.templateId?.slice(-6)}</summary>
                                {Object.entries(sheet.fieldMapping).map(([field,raw])=><div key={field}>{raw} → {field}</div>)}
                              </details>)}
                          </td>
                        </tr>
                      ))
                    )}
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
