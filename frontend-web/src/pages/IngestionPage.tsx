import React, { useEffect, useRef, useState } from "react";
import { governanceClient } from "../api/governanceClient";
import { IconClose, IconUploadCloud } from "../components/Icons";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import {
  SAMPLE_UNMAPPED_CSV_COLUMNS,
  STANDARD_CDM_TARGET_FIELDS,
} from "../mock/demoData";
import type {
  ColumnMappingItem,
  DatasourceConnection,
  ImportBatchRecord,
  IngestionChannel,
  MappingTemplate,
  ModalityDomain,
} from "../types/cdm";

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
  if (lower.endsWith(".zip")) {
    return "HIS";
  }
  if (lower.endsWith(".dcm") || lower.endsWith(".dicom") || lower.includes("dicom") || lower.includes("pacs") || /(^|[^a-z])ct([^a-z]|$)/.test(lower)) {
    return "PACS";
  }
  if (lower.includes("lis") || lower.includes("lab") || lower.includes("hba1c")) {
    return "LIS";
  }
  if (lower.endsWith(".pdf") || lower.endsWith(".xml") || lower.includes("emr") || lower.includes("note")) {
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
  const { notify, refreshTrigger, bumpRefresh, createWorkspace, activeTenant } = usePlatform();
  const [activeTab, setActiveTab] = useState<IngestionTab>("offline");

  const [connections, setConnections] = useState<DatasourceConnection[]>(() =>
    governanceClient.getConnectionsSnapshot()
  );
  const [batches, setBatches] = useState<ImportBatchRecord[]>(() =>
    governanceClient.getImportBatchesSnapshot()
  );
  const [templates, setTemplates] = useState<MappingTemplate[]>([]);
  const [syncingConnId, setSyncingConnId] = useState<string | null>(null);
  const [lastUploadedBatch, setLastUploadedBatch] = useState<ImportBatchRecord | null>(null);
  const [inspectBatch, setInspectBatch] = useState<ImportBatchRecord | null>(null);

  // 新建医生个人科研数据库弹窗
  const [newDbOpen, setNewDbOpen] = useState(false);
  const [newDbName, setNewDbName] = useState("");
  const [newDbOwner, setNewDbOwner] = useState("林主治医师");
  const [newDbDesc, setNewDbDesc] = useState("");
  const [newDbWithSeed, setNewDbWithSeed] = useState(false);
  const [creatingDb, setCreatingDb] = useState(false);

  // 离线上传队列状态
  const [pendingFiles, setPendingFiles] = useState<PendingUploadItem[]>([]);
  const [dragging, setDragging] = useState(false);
  const [packageName, setPackageName] = useState("");
  const [sourceDept, setSourceDept] = useState("胸外科");
  const [hasForeignApplyNo, setHasForeignApplyNo] = useState(true);
  const [selectedTemplateId, setSelectedTemplateId] = useState<string>("");
  const [uploading, setUploading] = useState(false);

  // 字段映射向导状态
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardColumns, setWizardColumns] = useState<ColumnMappingItem[]>(() =>
    structuredClone(SAMPLE_UNMAPPED_CSV_COLUMNS)
  );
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
    setConnections(governanceClient.getConnectionsSnapshot());
    setBatches(governanceClient.getImportBatchesSnapshot());
    let mounted = true;
    governanceClient.listMappingTemplates().then((res) => {
      if (!mounted) return;
      setTemplates(res.data);
      if (res.data.length > 0 && !selectedTemplateId) {
        setSelectedTemplateId(res.data[0].templateId);
      }
    });
    return () => {
      mounted = false;
    };
  }, [refreshTrigger, selectedTemplateId]);

  const inspectCsvColumnsIfPresent = (files: File[]) => {
    const csvFile = files.find((f) => f.name.toLowerCase().endsWith(".csv"));
    if (!csvFile) return;
    const reader = new FileReader();
    reader.onload = async () => {
      const content = typeof reader.result === "string" ? reader.result : "";
      const lines = content
        .split(/\r?\n/)
        .map((l) => l.trim())
        .filter(Boolean);
      if (lines.length === 0) return;
      const headers = lines[0].split(",").map((h) => h.trim().replace(/^"|"$/g, "")).filter(Boolean);
      const samples = lines[1]
        ? lines[1].split(",").map((v) => v.trim().replace(/^"|"$/g, ""))
        : [];
      const sampleRowObj: Record<string, string> = {};
      headers.forEach((h, i) => {
        sampleRowObj[h] = samples[i] ?? "";
      });
      try {
        const aiRes = await governanceClient.previewCsvHeaders(headers, [sampleRowObj]);
        if (aiRes.data.mappings.length > 0) {
          setWizardDomain((aiRes.data.detectedDomain as ModalityDomain) || "HIS");
          setWizardColumns(
            aiRes.data.mappings.map((m) => ({
              sourceColumn: m.sourceColumn,
              sampleValue: m.sampleValue || "--",
              targetField: m.targetField,
              autoMatched: m.autoMatched,
            }))
          );
          return;
        }
      } catch {
        // 回落前端轻量规则
      }
      const parsed: ColumnMappingItem[] = headers.map((col, idx) => {
        const lower = col.toLowerCase();
        let targetField = "";
        if (lower.includes("pat") || lower.includes("patient") || lower.includes("身份证")) {
          targetField = "id_card";
        } else if (lower.includes("visit") || lower.includes("syxh") || lower.includes("就诊")) {
          targetField = "syxh";
        } else if (lower.includes("diag") || lower.includes("诊断")) {
          targetField = "local_diag_name";
        } else if (lower.includes("series")) {
          targetField = "raw_series_desc";
        }
        return {
          sourceColumn: col,
          sampleValue: samples[idx] ?? "--",
          targetField,
          autoMatched: Boolean(targetField),
        };
      });
      if (parsed.length > 0) {
        setWizardColumns(parsed);
        notify(
          `已从 ${csvFile.name} 解析出 ${parsed.length} 列 CSV 表头，可在字段映射向导中配置映射`,
          "info"
        );
      }
    };
    reader.readAsText(csvFile.slice(0, 8192));
  };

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
    inspectCsvColumnsIfPresent(arr);
  };

  const handleLoadSamplePackage = () => {
    const sampleItems: PendingUploadItem[] = [
      {
        id: `sample-1-${Date.now()}`,
        name: "his_inpatient_202604.csv",
        relativePath: "thoracic_cohort_202604/his_inpatient_202604.csv",
        size: 184320,
        modality: "HIS",
      },
      {
        id: `sample-2-${Date.now()}`,
        name: "lis_hba1c_cea_export.csv",
        relativePath: "thoracic_cohort_202604/lis_hba1c_cea_export.csv",
        size: 262144,
        modality: "LIS",
      },
      {
        id: `sample-3-${Date.now()}`,
        name: "emr_discharge_notes.xml",
        relativePath: "thoracic_cohort_202604/emr_discharge_notes.xml",
        size: 512000,
        modality: "EMR",
      },
      {
        id: `sample-4-${Date.now()}`,
        name: "pacs_chest_thin_1mm.zip",
        relativePath: "thoracic_cohort_202604/pacs_chest_thin_1mm.zip",
        size: 48234496,
        modality: "PACS",
      },
    ];
    setPendingFiles(sampleItems);
    setPackageName("胸外科_肺结节多模态科研样本包_202604.zip");
    setWizardColumns(structuredClone(SAMPLE_UNMAPPED_CSV_COLUMNS));
    notify("已载入示例四模态离线数据包（含 4 个待解析文件与 4 列待映射字段）", "info");
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragging(false);
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      enqueueBrowserFiles(e.dataTransfer.files);
    }
  };

  const handleUploadSubmit = async () => {
    if (pendingFiles.length === 0) {
      notify("请先选择 ZIP 压缩包、文件夹或拖拽待上传文件", "warning");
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
      setPendingFiles([]);
      setPackageName("");
      bumpRefresh();
      const c = res.data.ingestedCounts;
      const summaryTxt = c
        ? `就诊 ${c.visits} 例 · 检验 ${c.labs} 项 · 病历 ${c.emrDocs} 份 · 影像 ${c.pacsSeries} 序列`
        : `解析 ${res.data.parsedRecordCnt} 条`;
      notify(
        `批次 ${res.data.batchId} 已持久化入库（共 ${res.data.fileCount} 个文件，${summaryTxt}）`,
        "success"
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
    setSavingTpl(true);
    try {
      const res = await governanceClient.saveMappingTemplate({
        templateName: wizardTplName.trim(),
        sourceDomain: wizardDomain,
        vendorTag: wizardVendor.trim() || "CUSTOM_HOSP",
        mappings: wizardColumns,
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

  const handleTriggerSync = async (conn: DatasourceConnection) => {
    setSyncingConnId(conn.connId);
    const channel: IngestionChannel =
      conn.channelType === "DB_READONLY_REPLICA"
        ? "DB_READONLY_REPLICA"
        : "MIDDLE_PLATFORM";
    try {
      const res = await governanceClient.triggerChannelSync(conn.connId, channel);
      setConnections(governanceClient.getConnectionsSnapshot());
      bumpRefresh();
      notify(
        `通道 ${conn.connId} 增量同步完成：新增贴源事件 ${res.data.stagedCount} 条`,
        "success"
      );
    } finally {
      setSyncingConnId(null);
    }
  };

  const handleCreateNewDb = async () => {
    if (!newDbName.trim()) {
      notify("请输入医生个人科研数据库名称", "warning");
      return;
    }
    setCreatingDb(true);
    try {
      await createWorkspace({
        hospitalName: newDbName.trim(),
        ownerName: newDbOwner.trim() || "林主治医师",
        description: newDbDesc.trim() || "医生本地上传多模态专病科研数据库",
        withSampleCases: newDbWithSeed,
      });
      setNewDbOpen(false);
      setNewDbName("");
      setNewDbDesc("");
      setLastUploadedBatch(null);
    } catch (err) {
      notify(err instanceof Error ? err.message : "新建科研库失败", "danger");
    } finally {
      setCreatingDb(false);
    }
  };

  const unmappedCount = wizardColumns.filter((c) => !c.targetField).length;
  const totalStagedRecords = batches.reduce((acc, b) => acc + b.parsedRecordCnt, 0);

  return (
    <div>
      <div className="page-header">
        <div>
          <h1 className="page-title">数据接入 · {activeTenant?.hospitalName || "科研数据库"}</h1>
          <p className="page-desc">
            支持医生本地上传 ZIP 压缩包 / 多模态文件夹直接构建持久化个人科研数据库，亦兼容院内中台与只读备库增量接入。
          </p>
        </div>
        <div className="page-actions">
          <a className="btn" href={governanceClient.getSampleZipUrl()}>
            下载标准示例包 (.zip)
          </a>
          <button type="button" className="btn" onClick={() => setNewDbOpen(true)}>
            新建个人科研库
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => setWizardOpen(true)}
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

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">在线采集连接器</div>
          <div className="kpi-value">{connections.length}</div>
          <div className="kpi-sub">
            在线正常 {connections.filter((c) => c.healthStatus === "ONLINE").length} / 降级{" "}
            {connections.filter((c) => c.healthStatus !== "ONLINE").length}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">离线导入批次</div>
          <div className="kpi-value">{batches.length}</div>
          <div className="kpi-sub">覆盖 HIS / LIS / EMR / PACS 四域</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">离线已解析贴源记录</div>
          <div className="kpi-value">{totalStagedRecords.toLocaleString()}</div>
          <div className="kpi-sub">写入 Doris ods_unified_staging_event</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已存字段映射模板</div>
          <div className="kpi-value">{templates.length}</div>
          <div className="kpi-sub">支持跨院 CSV/Excel 自动列对齐</div>
        </div>
      </div>

      <div className="tab-bar">
        <button
          type="button"
          className={`tab-btn${activeTab === "offline" ? " active" : ""}`}
          onClick={() => setActiveTab("offline")}
        >
          离线数据包导入与字段映射
          <span className="tab-count">{pendingFiles.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "connectors" ? " active" : ""}`}
          onClick={() => setActiveTab("connectors")}
        >
          在线数据源连接池 (通道 A)
          <span className="tab-count">{connections.length}</span>
        </button>
        <button
          type="button"
          className={`tab-btn${activeTab === "batches" ? " active" : ""}`}
          onClick={() => setActiveTab("batches")}
        >
          导入批次台账 (通道 B)
          <span className="tab-count">{batches.length}</span>
        </button>
      </div>

      {activeTab === "offline" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">多模态离线包上传区 (POST /api/v1/ingestion/upload)</h2>
                <span className="panel-subtitle">
                  支持 .zip 压缩包、本地多模态文件夹目录树、以及 CSV / Excel / XML / PDF / DICOM 拖拽导入
                </span>
              </div>
              <button
                type="button"
                className="btn btn-sm"
                onClick={handleLoadSamplePackage}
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
                  将多模态压缩包、DICOM 目录或 CSV/XML 文件拖拽至此处，或使用下方按钮选择
                </div>
                <p className="dropzone-hint">
                  选择 CSV 文件时自动读取表头并供「字段映射向导」配置；PACS 影像序列自动识别并路由至 SeaweedFS / dcm4chee。
                </p>

                <input
                  ref={zipInputRef}
                  type="file"
                  accept=".zip"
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
                    选择 ZIP 文件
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
                    onClick={() => setWizardOpen(true)}
                  >
                    打开字段映射向导
                  </button>
                </div>
              </div>

              {lastUploadedBatch && (
                <div className="inline-banner info" style={{ marginBottom: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span>
                    最近入库批次 <strong className="mono">{lastUploadedBatch.batchId}</strong>（{lastUploadedBatch.packageName}）：
                    共 {lastUploadedBatch.fileCount} 个文件
                    {lastUploadedBatch.ingestedCounts
                      ? ` · 就诊 ${lastUploadedBatch.ingestedCounts.visits} / 检验 ${lastUploadedBatch.ingestedCounts.labs} / 病历 ${lastUploadedBatch.ingestedCounts.emrDocs} / 影像 ${lastUploadedBatch.ingestedCounts.pacsSeries}`
                      : ""}
                    {lastUploadedBatch.unmappedColumns && lastUploadedBatch.unmappedColumns.length > 0
                      ? ` · ${lastUploadedBatch.unmappedColumns.length} 个文件含待映射字段`
                      : ""}
                  </span>
                  <div style={{ display: "flex", gap: 10 }}>
                    <button type="button" className="btn-link" onClick={() => setInspectBatch(lastUploadedBatch)}>查看批次清单</button>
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
                        {tpl.templateName} ({tpl.sourceDomain})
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
                  {uploading ? "上传解析中..." : "提交入湖批次"}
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
                          当前待上传清单为空。请选择 ZIP 文件、选择文件夹、拖拽本地文件，或点击右上角「载入示例数据包」。
                        </td>
                      </tr>
                    ) : (
                      pendingFiles.map((item) => (
                        <tr key={item.id}>
                          <td className="mono">{item.name}</td>
                          <td className="mono text-secondary">{item.relativePath}</td>
                          <td>
                            <span className="neutral-chip">{item.modality}</span>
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
                <h2 className="panel-title">已保存字段映射模板 (GET /api/v1/ingestion/mapping-templates)</h2>
                <span className="panel-subtitle">用于复用不同医院厂商导出表的列映射方案</span>
              </div>
              <button type="button" className="btn btn-sm" onClick={() => setWizardOpen(true)}>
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
                              setWizardTplName(tpl.templateName);
                              setWizardDomain(tpl.sourceDomain);
                              setWizardVendor(tpl.vendorTag);
                              setWizardColumns(structuredClone(tpl.mappings));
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

      {activeTab === "connectors" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">医院数据中台与只读备库连接池 (GOV_DATASOURCE_CONN)</h2>
              <span className="panel-subtitle">国密 SM4 加密保存连接串，支持双水位增量抽取</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>连接器 ID</th>
                    <th>数据域</th>
                    <th>接入通道类型</th>
                    <th>引擎 / 厂商画像</th>
                    <th>同步模式 / Cron</th>
                    <th>最新水位线</th>
                    <th>限流 QPS</th>
                    <th>健康状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {connections.map((conn) => (
                    <tr key={conn.connId}>
                      <td className="mono">{conn.connId}</td>
                      <td>
                        <span className="neutral-chip">{conn.sourceDomain}</span>
                      </td>
                      <td className="mono text-secondary">{conn.channelType}</td>
                      <td>
                        <div>{conn.engineType}</div>
                        <div className="text-muted mono" style={{ fontSize: 11 }}>
                          {conn.vendorProfile}
                        </div>
                      </td>
                      <td>
                        <div className="mono" style={{ fontSize: 12 }}>
                          {conn.syncMode}
                        </div>
                        <div className="text-muted mono" style={{ fontSize: 11 }}>
                          {conn.cronExpr}
                        </div>
                      </td>
                      <td className="mono">{conn.lastWatermarkVal}</td>
                      <td className="num">{conn.rateLimitQps}</td>
                      <td>
                        <StatusDot
                          tone={
                            conn.healthStatus === "ONLINE"
                              ? "success"
                              : conn.healthStatus === "DEGRADED"
                                ? "warning"
                                : "danger"
                          }
                          label={
                            conn.healthStatus === "ONLINE"
                              ? "在线"
                              : conn.healthStatus === "DEGRADED"
                                ? "延迟降级"
                                : "离线"
                          }
                        />
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={syncingConnId === conn.connId}
                          onClick={() => handleTriggerSync(conn)}
                        >
                          {syncingConnId === conn.connId ? "同步中..." : "立即同步"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}

      {activeTab === "batches" && (
        <div className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">离线多模态数据包导入台账 (GOV_IMPORT_BATCH)</h2>
              <span className="panel-subtitle">按批次追踪 SeaweedFS 原始包解析与 ODS 贴源记录数</span>
            </div>
          </div>
          <div className="panel-body-flush">
            <div className="table-wrap">
              <table className="data-table">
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
                  {batches.map((b) => (
                    <tr key={b.batchId}>
                      <td className="mono">{b.batchId}</td>
                      <td>{b.packageName}</td>
                      <td>{b.sourceDept}</td>
                      <td>
                        <div className="neutral-chip-list">
                          {b.modalitiesIncluded.map((m) => (
                            <span key={m} className="neutral-chip">
                              {m}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td className="mono">
                        {b.fileCount} / {b.parsedRecordCnt}
                      </td>
                      <td>{b.hasForeignApplyNo ? "含申请单键" : "时间窗对齐"}</td>
                      <td className="text-secondary">{b.templateName ?? "--"}</td>
                      <td>
                        <StatusDot
                          tone={
                            b.parseStatus === "STAGED"
                              ? "success"
                              : b.parseStatus === "FAILED"
                                ? "danger"
                                : "info"
                          }
                          label={b.parseStatus === "STAGED" ? "已入库" : b.parseStatus}
                        />
                      </td>
                      <td className="mono text-secondary">{b.createdAt}</td>
                      <td>
                        <button type="button" className="btn-link" onClick={() => setInspectBatch(b)}>
                          查看清单
                        </button>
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
                  共检测到 {wizardColumns.length} 列源字段，当前未映射 {unmappedCount} 列。为未映射列选择标准 WS/T 445 / OMOP MI-CDM 字段后即可保存为可复用模板。
                </span>
              </div>

              <div className="form-grid form-grid-3">
                <div className="field-group">
                  <label className="field-label">模板名称</label>
                  <input
                    type="text"
                    value={wizardTplName}
                    onChange={(e) => setWizardTplName(e.target.value)}
                    placeholder="输入模板名称"
                  />
                </div>
                <div className="field-group">
                  <label className="field-label">适用数据域</label>
                  <select
                    value={wizardDomain}
                    onChange={(e) => setWizardDomain(e.target.value as ModalityDomain)}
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
                            {STANDARD_CDM_TARGET_FIELDS.map((opt) => (
                              <option key={opt.value || "EMPTY"} value={opt.value}>
                                {opt.label}
                              </option>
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

      {/* 新建医生个人科研数据库弹窗 */}
      {newDbOpen && (
        <div className="modal-backdrop" onClick={() => setNewDbOpen(false)}>
          <div className="modal-box" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3 className="modal-title">新建医生个人科研数据库</h3>
              <button type="button" className="btn-icon" onClick={() => setNewDbOpen(false)} aria-label="关闭">
                <IconClose />
              </button>
            </div>
            <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div className="field-group">
                <label className="field-label">科研数据库名称</label>
                <input
                  type="text"
                  placeholder="如：张医生_早期肺腺癌随访科研库"
                  value={newDbName}
                  onChange={(e) => setNewDbName(e.target.value)}
                />
              </div>
              <div className="field-group">
                <label className="field-label">课题负责人 / 医师</label>
                <input type="text" value={newDbOwner} onChange={(e) => setNewDbOwner(e.target.value)} />
              </div>
              <div className="field-group">
                <label className="field-label">科研库说明</label>
                <textarea rows={2} placeholder="记录专病方向、纳排范围与数据来源" value={newDbDesc} onChange={(e) => setNewDbDesc(e.target.value)} />
              </div>
              <label className="batch-check-row" style={{ fontSize: 12.5, cursor: "pointer" }}>
                <input type="checkbox" checked={newDbWithSeed} onChange={(e) => setNewDbWithSeed(e.target.checked)} />
                <span>预置多模态演示病例（取消勾选则创建纯净空白个人科研库）</span>
              </label>
            </div>
            <div className="modal-footer">
              <button type="button" className="btn" onClick={() => setNewDbOpen(false)}>取消</button>
              <button type="button" className="btn btn-primary" disabled={creatingDb} onClick={handleCreateNewDb}>
                {creatingDb ? "创建中..." : "确认创建并切换"}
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
                <div className="kv-item"><div className="kv-key">应用模板</div><div className="kv-val">{inspectBatch.templateName || "自动识别"}</div></div>
                {inspectBatch.storagePath && (
                  <div className="kv-item" style={{ gridColumn: "1 / -1" }}><div className="kv-key">本地落盘目录</div><div className="kv-val mono" style={{ fontSize: 11.5 }}>{inspectBatch.storagePath}</div></div>
                )}
              </div>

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
                          <td style={{ fontSize: 12 }}>{f.detail}</td>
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
