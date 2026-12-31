import { ReplayCheck, type Replay } from "../spaces/ReplayCheck";
import { BatchPreview } from "../spaces/Dashboard";
import { HospitalFeed } from "../components/HospitalFeed";
import { NewWorkspaceButton } from "../components/NewWorkspaceButton";
import { useLedger } from "../components/Ledger";
import { Link, useSearchParams } from "react-router-dom";
import { catalogLink } from "../types/batches";
import React, { useEffect, useRef, useState } from "react";
import { ImportStudy } from "../components/oncology/ImportStudy";
import { FieldWizard, fields, type Preview } from "../components/FieldWizard";
import { GatePolicy, IntakeGate, gateBlocked, type Gate, type GateMode } from "../components/IntakeGate";
import { parseCsvPreview } from "./csvPreview";
import { governanceClient, saveBlob } from "../api/governanceClient";
import { IconClose, IconUploadCloud } from "../components/Icons";
import { StatusDot } from "../components/StatusDot";
import { usePlatform } from "../context/PlatformContext";
import type {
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
  const { notify, reportError, refreshTrigger, bumpRefresh, activeTenant, release, canEdit } = usePlatform();
  const [params,change] = useSearchParams();
  const requested = params.get("batchId");
  const activeTab:IngestionTab=requested||params.get("tab")==="batches"?"batches":params.get("tab")==="incremental"?"connectors":"offline";
  function setActiveTab(tab:IngestionTab){
    const q=new URLSearchParams(params);
    q.delete("batchId");
    if(tab==="offline")q.delete("tab");else q.set("tab",tab==="connectors"?"incremental":"batches");
    change(q);
  }

  const [batches, setBatches] = useState<ImportBatchRecord[]>(() =>
    governanceClient.getImportBatchesSnapshot()
  );
  const ledger = useLedger(batches, "检索接入台账", "批次号、数据包名称、科室或模态", b =>
    [b.batchId, b.packageName, b.sourceDept, b.templateName, ...b.modalitiesIncluded]);
  const [templates, setTemplates] = useState<MappingTemplate[]>([]);
  const [lastUploadedBatch, setLastUploadedBatch] = useState<ImportBatchRecord | null>(null);
  const mimic = lastUploadedBatch?.mimic;
  const [inspectBatch, setInspectBatch] = useState<ImportBatchRecord | null>(()=>batches.find(b=>b.batchId===requested)||null);
  useEffect(()=>{setInspectBatch(batches.find(b=>b.batchId===requested)||null);},[requested]);

  // 新建医生个人科研数据库弹窗


  // 离线上传队列状态
  const [pendingFiles, setPendingFiles] = useState<PendingUploadItem[]>([]);
  const [dragging, setDragging] = useState(false);
  const [packageName, setPackageName] = useState("");
  const [sourceDept, setSourceDept] = useState("未指定");
  const [hasForeignApplyNo, setHasForeignApplyNo] = useState(true);
  const [selectedTemplateId, setSelectedTemplateId] = useState<string>("");
  const [uploading, setUploading] = useState(false);
  const [gateMode,setGateMode] = useState<GateMode>("isolate");

  const [fileId,pickFile] = useState("");
  const [previewFields,setPreview] = useState<Preview>();
  const [wizard,open] = useState<{initial:Preview;file:string;template?:MappingTemplate}>();
  const project = !!activeTenant.projectId;
  const options = React.useMemo(() => ({
    projectId:activeTenant.projectId, packageName:(packageName.trim() || pendingFiles[0]?.name || "").slice(0,100),
    sourceDept:sourceDept.trim() || "未指定", hasForeignApplyNo, templateId:selectedTemplateId || undefined, gateMode,
  }), [activeTenant.projectId, packageName, pendingFiles, sourceDept, hasForeignApplyNo, selectedTemplateId, gateMode, fileId]);
  type Check = { proof:string; records:number; held:number; gate:Gate; labReplay:Replay|null };
  const [check, verify] = useState<Check & { options:typeof options; independent:boolean }>();
  const plan = check?.options===options ? check : undefined;
  const blocked = plan && (gateBlocked(plan.gate,gateMode) || (!plan.records && !plan.held) || (plan.labReplay?.suspected && !plan.independent));
  const tables = pendingFiles.filter(f=>/\.(csv|tsv)$/i.test(f.name));
  const current = tables.find(t=>t.id===fileId) || tables[tables.length-1];
  const file = current?.fileObj;
  function showWizard(){
    if(previewFields&&file)open({initial:previewFields,file:file.name});
    else notify(file?"正在核对表头或未能识别，请检查文件。":"请先选择 CSV 或 TSV 文件。","warning");
  }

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

  useEffect(()=>{
    let live=true;
    setPreview(undefined);
    open(undefined);
    setSelectedTemplateId("");
    if(!pendingFiles.length)setPackageName("");
    if(!file)return;
    async function inspect(f:File){
      const limit=64*1024;
      const truncated=f.size>limit;
      const bytes=await f.slice(0,limit).arrayBuffer();
      if(!live)return;
      const text=new TextDecoder("utf-8",{fatal:true}).decode(bytes,{stream:truncated});
      const {headers,samples}=parseCsvPreview(text,truncated,/\.tsv$/i.test(f.name)?"\t":",");
      const result=await fields(headers,samples,project&&canEdit);
      if(live)setPreview(result);
    }
    void inspect(file).catch(err=>{if(live)reportError(err);});
    return ()=>{live=false;};
  },[pendingFiles,file,project,canEdit,reportError]);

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
    if (blocked || uploading) return;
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
      let data: ImportBatchRecord;
      if (project) {
        if (!plan) {
          const result = await governanceClient.prepare<Check>(realFiles,{...options,mode:"preview"});
          verify({...result,options,independent:false});
          return;
        }
        const saved = await governanceClient.prepare<{batchId:string; counts:ImportBatchRecord["ingestedCounts"]; mimic?:ImportBatchRecord["mimic"]}>(
          realFiles,{...options,mode:"commit",proof:plan.proof,confirmIndependent:plan.independent});
        verify(undefined);
        await governanceClient.bootstrapFromBackend();
        const batch = governanceClient.getImportBatchesSnapshot().find(b=>b.batchId===saved.batchId);
        if (!batch) throw Error("提交完成，请刷新接入台账核对批次。");
        data = {...batch,ingestedCounts:saved.counts,mimic:saved.mimic??batch.mimic};
      } else data = (await governanceClient.uploadIngestionPackage(realFiles, {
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
      })).data;
      setBatches(governanceClient.getImportBatchesSnapshot());
      setLastUploadedBatch(data);
      ledger.reset();
      setPendingFiles([]);
      setPackageName("");
      bumpRefresh();
      const c = data.ingestedCounts;
      const summaryTxt = c
        ? `就诊 ${c.visits} 例 · 检验 ${c.labs} 项 · 病历 ${c.emrDocs} 份 · 影像 ${c.pacsSeries} 序列 · 切片或图像 ${c.slides} 张`
        : `解析 ${data.parsedRecordCnt} 条`;
      notify(
        data.parsedRecordCnt
          ? `已导入 ${data.fileCount} 个文件，${summaryTxt}`
          : "已保存原件，尚无可入库记录。请查看批次清单。",
        data.parsedRecordCnt ? "success" : "warning"
      );
    } catch (err) {
      verify(undefined);
      notify(err instanceof Error ? err.message : "离线数据包上传失败", "danger");
    } finally {
      setUploading(false);
    }
  };

  const unmappedCount = previewFields?.columns.filter(c=>!c.targetField).length||0;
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
            {project?"数据只接入当前项目。选择表格可核对字段，导入后再选择治理范围。":"本地保存就诊、检验、病历和影像数据。上传后科研库将进入待审核状态，原导出授权随之失效。"}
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
            onClick={showWizard}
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
                  选择 UTF-8 CSV 或 TSV 即可核对表头，导入前首行样例仅留在浏览器。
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
                    onClick={showWizard}
                  >
                    打开字段映射向导
                  </button>
                </div>
              </div>

              {lastUploadedBatch && <BatchPreview key={lastUploadedBatch.batchId} tid={activeTenant.tenantId}
                batchId={lastUploadedBatch.batchId} name={lastUploadedBatch.packageName}/>}
              {lastUploadedBatch && (
                <div className="inline-banner info" style={{ marginBottom: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>
                    最近入库批次 <strong className="mono">{lastUploadedBatch.batchId}</strong>（{lastUploadedBatch.packageName}）：
                    共 {lastUploadedBatch.fileCount} 个文件
                    {lastUploadedBatch.ingestedCounts
                      ? ` · 就诊 ${lastUploadedBatch.ingestedCounts.visits} / 检验 ${lastUploadedBatch.ingestedCounts.labs} / 病历 ${lastUploadedBatch.ingestedCounts.emrDocs} / 影像 ${lastUploadedBatch.ingestedCounts.pacsSeries} 序列（${lastUploadedBatch.ingestedCounts.frames} 帧） / 切片或图像 ${lastUploadedBatch.ingestedCounts.slides}`
                      : ""}
                    {mimic && mimic.labRows>0 && (
                      <span style={{ display: "block", marginTop: 6 }}>
                        MIMIC-IV 共读入 {mimic.labRows} 条检验，已关联 {mimic.linkedLabs} 条。
                        {mimic.noAdmissionId + mimic.unmatchedVisit > 0 && <>
                          缺少住院号 {mimic.noAdmissionId} 条，未找到对应住院 {mimic.unmatchedVisit} 条。
                          {!project?"这些行仅保留在原件中。":mimic.unmatchedInvalid?
                            `其中 ${mimic.unmatchedInvalid} 条另有准入问题，不能直接关联。其余 ${mimic.noAdmissionId+mimic.unmatchedVisit-mimic.unmatchedInvalid} 条待核对就诊。`:
                            "请到「异常数据复核」核对未关联记录。"}
                        </>}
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
                  {tables.length>1&&<label>待核对的表格
                    <select aria-label="待核对的表格" value={current?.id} onChange={e=>pickFile(e.target.value)}>
                      {tables.map(t=><option key={t.id} value={t.id}>{t.relativePath}</option>)}
                    </select>
                  </label>}
                  <label className="field-label" htmlFor="intake-template">应用字段映射模板</label>
                  <select
                    id="intake-template" value={selectedTemplateId}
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
                {project&&<GatePolicy mode={gateMode} change={setGateMode} disabled={uploading}/>}
                {plan&&<button type="button" className="btn btn-sm" disabled={uploading} onClick={()=>verify(undefined)}>取消预览</button>}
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
                  disabled={pendingFiles.length === 0 || uploading || !!blocked}
                  onClick={handleUploadSubmit}
                >
                  {uploading ? "上传解析中..." : project && !plan ? "预览接入" : "提交上传"}
                </button>
              </div>
            </div>
            {plan&&<div className="panel-body sp-stack">
              <IntakeGate gate={plan.gate} mode={gateMode}/>
              {!!plan.labReplay?.duplicates&&<strong>跳过重复 {plan.labReplay.duplicates} 条</strong>}
              {!plan.records&&!plan.held&&<span>{plan.labReplay?.duplicates?"已接入，无需再导入。":"请核对表头或字段模板。"}</span>}
              {plan.labReplay&&<ReplayCheck key={plan.proof} replay={plan.labReplay} independent={plan.independent}
                confirm={independent=>verify({...plan,independent})} batchName={id=>batches.find(b=>b.batchId===id)?.packageName}/>}
            </div>}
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
                <span className="panel-subtitle">使用已有模板可查看各列的映射并另存新版本</span>
              </div>
              <button type="button" className="btn btn-sm" onClick={showWizard}>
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
                              const targets=governanceClient.targetFields(tpl.sourceDomain);
                              const columns=tpl.mappings.map(m=>({sourceColumn:m.sourceColumn,sampleValue:"",
                                targetField:m.targetField in targets?m.targetField:"",autoMatched:false,originalAdvice:m.adviceId}));
                              open({template:tpl,file:"",initial:{domain:tpl.sourceDomain,columns}});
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
                          <Link to={"/?"+new URLSearchParams({tab:"browse",tenantId:activeTenant.tenantId,batchId:b.batchId})}>预览数据</Link>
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

      {wizard&&<FieldWizard {...wizard} close={()=>open(undefined)} saved={tpl=>{
        verify(undefined);
        setTemplates(prev=>[tpl,...prev.filter(t=>t.templateId!==tpl.templateId)]);
        setSelectedTemplateId(tpl.templateId);
        open(undefined);
        notify("已保存并选中模板「"+tpl.templateName+"」","success");
      }}/>}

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
