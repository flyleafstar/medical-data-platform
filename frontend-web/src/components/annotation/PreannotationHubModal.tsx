import React, { useEffect, useState } from "react";
import { governanceClient } from "../../api/governanceClient";
import { StatusDot } from "../StatusDot";
import type { AnnotationWorkspaceData, PreannotationEngineRecord } from "../../types/cdm";

interface Props {
  open: boolean;
  taskId: string;
  episodeId: string;
  pacsId?: string;
  slideId?: string;
  engines: PreannotationEngineRecord[];
  onClose: () => void;
  onEnginesChange: (next: PreannotationEngineRecord[]) => void;
  onWorkspaceUpdated: (ws: AnnotationWorkspaceData) => void;
  notify: (msg: string, tone?: "info" | "success" | "warning" | "danger") => void;
}

const ENDPOINT_HINTS: Record<string, string> = {
  MONAI_LABEL: "如 http://127.0.0.1:8000 (留空走内置 DICOM HU 分割)",
  MEDSAM_PROMPT: "如 http://127.0.0.1:8008 (留空走内置极坐标轮廓引擎)",
  LS_ML_BACKEND: "如 http://127.0.0.1:9090 (Label Studio ML /predict)",
  QWEN3_VLLM: "如 http://ascend-node:8000/v1 (vLLM-Ascend Guided JSON)",
  PADDLE_OCR: "如 http://127.0.0.1:8866 (PP-OCRv4 / RapidOCR 服务)",
  PRESIDIO_PII: "如 http://127.0.0.1:5002 (Presidio Analyzer /analyze)",
};

export const PreannotationHubModal: React.FC<Props> = ({
  open,
  taskId,
  episodeId,
  pacsId,
  slideId,
  engines,
  onClose,
  onEnginesChange,
  onWorkspaceUpdated,
  notify,
}) => {
  const [activeTab, setActiveTab] = useState<"engines" | "interop">("engines");
  const [draftEndpoints, setDraftEndpoints] = useState<Record<string, string>>({});
  const [draftModels, setDraftModels] = useState<Record<string, string>>({});
  const [busyCode, setBusyCode] = useState<string>("");

  const [importFmt, setImportFmt] = useState<"qupath_geojson" | "label_studio_json" | "doccano_jsonl" | "coco_json">("qupath_geojson");
  const [importContent, setImportContent] = useState<string>("");
  const [importing, setImporting] = useState<boolean>(false);

  useEffect(() => {
    const epMap: Record<string, string> = {};
    const mMap: Record<string, string> = {};
    for (const eng of engines) {
      epMap[eng.engineCode] = eng.endpointUrl;
      mMap[eng.engineCode] = eng.modelName;
    }
    setDraftEndpoints(epMap);
    setDraftModels(mMap);
  }, [engines]);

  if (!open) return null;

  const replaceEngine = (updated: PreannotationEngineRecord) => {
    onEnginesChange(engines.map((e) => (e.engineCode === updated.engineCode ? updated : e)));
  };

  const handleSaveEngine = async (code: string) => {
    setBusyCode(code);
    try {
      const res = await governanceClient.updatePreannotationEngine(code, {
        endpointUrl: draftEndpoints[code] ?? "",
        modelName: draftModels[code] ?? "",
        enabled: true,
        probeNow: true,
      });
      replaceEngine(res.data);
      notify(`${res.data.engineName} 已保存并完成探测：${res.data.probeDetail || res.data.lastStatus}`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存预标注引擎失败", "danger");
    } finally {
      setBusyCode("");
    }
  };

  const handleProbeEngine = async (code: string) => {
    setBusyCode(code);
    try {
      const res = await governanceClient.probePreannotationEngine(code);
      replaceEngine(res.data);
      notify(`${res.data.engineName}：${res.data.probeDetail || res.data.lastStatus}`, "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "探测失败", "danger");
    } finally {
      setBusyCode("");
    }
  };

  const handleLoadLocalImportFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (!f) return;
    const txt = await f.text();
    setImportContent(txt);
    const low = f.name.toLowerCase();
    if (low.endsWith(".geojson")) setImportFmt("qupath_geojson");
    else if (low.endsWith(".jsonl")) setImportFmt("doccano_jsonl");
    else if (txt.includes('"FeatureCollection"')) setImportFmt("qupath_geojson");
    else if (txt.includes('"categories"') && txt.includes('"annotations"')) setImportFmt("coco_json");
    else if (txt.includes('"from_name"')) setImportFmt("label_studio_json");
  };

  const handleExecuteImport = async () => {
    if (!importContent.trim()) {
      notify("请先选择或粘贴外部开源标注文件内容", "warning");
      return;
    }
    setImporting(true);
    try {
      const res = await governanceClient.importOpenAnnotationFormat({
        taskId,
        format: importFmt,
        content: importContent,
        slideId,
        pacsId,
      });
      onWorkspaceUpdated(res.data.workspace);
      notify(`成功从 ${res.data.format} 导入 ${res.data.importedCount} 条标注记录至病例 ${episodeId}`, "success");
      setImportContent("");
    } catch (err) {
      notify(err instanceof Error ? err.message : "导入格式解析失败", "danger");
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-box modal-box-lg" style={{ width: 920, maxWidth: "95vw" }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h3 className="modal-title">开源预标注引擎与跨工具格式互操作中心（Apache-2.0 / MIT / BSD）</h3>
          <button type="button" className="btn btn-sm" onClick={onClose}>关闭</button>
        </div>

        <div className="modal-body">
          <div className="tab-bar" style={{ marginBottom: 12 }}>
            <button
              type="button"
              className={`tab-btn${activeTab === "engines" ? " active" : ""}`}
              onClick={() => setActiveTab("engines")}
            >
              开源预标注连接器 ({engines.length})
            </button>
            <button
              type="button"
              className={`tab-btn${activeTab === "interop" ? " active" : ""}`}
              onClick={() => setActiveTab("interop")}
            >
              开源工具双向导入导出 (Label Studio / Doccano / COCO / QuPath)
            </button>
          </div>

          {activeTab === "engines" ? (
            <div>
              <div className="inline-banner info">
                <span>
                  合规声明：全部连接器均采用标准 HTTP/REST 协议与商业友好开源组件（Apache-2.0 / MIT），未配置远程 GPU 地址时自动运行本地确定性/像素算法兜底。
                </span>
              </div>

              <div className="table-wrap" style={{ border: "1px solid var(--border-default)", borderRadius: 4 }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>开源引擎 / 协议与许可证</th>
                      <th>远程服务 URL（留空启用本地引擎）</th>
                      <th>模型标识</th>
                      <th>状态</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {engines.map((eng) => {
                      const tone =
                        eng.lastStatus === "REMOTE_ONLINE" || eng.lastStatus === "LOCAL_READY"
                          ? "success"
                          : "warning";
                      return (
                        <tr key={eng.engineCode}>
                          <td>
                            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                              <strong>{eng.engineName}</strong>
                              <span className="neutral-chip mono">{eng.licenseSpdx}</span>
                            </div>
                            <div className="text-muted mono" style={{ fontSize: 11, marginTop: 2 }}>
                              {eng.protocolType} · {eng.modalityScope}
                            </div>
                          </td>
                          <td>
                            <input
                              type="text"
                              className="field-control"
                              style={{ width: "100%", minWidth: 168, height: 28, fontSize: 12 }}
                              placeholder={ENDPOINT_HINTS[eng.engineCode] || "http://127.0.0.1:8000"}
                              value={draftEndpoints[eng.engineCode] ?? ""}
                              onChange={(e) =>
                                setDraftEndpoints((prev) => ({ ...prev, [eng.engineCode]: e.target.value }))
                              }
                            />
                          </td>
                          <td>
                            <input
                              type="text"
                              className="field-control"
                              style={{ width: 124, height: 28, fontSize: 12 }}
                              value={draftModels[eng.engineCode] ?? ""}
                              onChange={(e) =>
                                setDraftModels((prev) => ({ ...prev, [eng.engineCode]: e.target.value }))
                              }
                            />
                          </td>
                          <td>
                            <StatusDot tone={tone} label={`${eng.lastStatus} (${eng.lastLatencyMs}ms)`} />
                          </td>
                          <td style={{ whiteSpace: "nowrap" }}>
                            <button
                              type="button"
                              className="btn-link"
                              disabled={busyCode === eng.engineCode}
                              onClick={() => handleSaveEngine(eng.engineCode)}
                            >
                              保存
                            </button>
                            {" · "}
                            <button
                              type="button"
                              className="btn-link"
                              disabled={busyCode === eng.engineCode}
                              onClick={() => handleProbeEngine(eng.engineCode)}
                            >
                              探测
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          ) : (
            <div>
              <div style={{ fontWeight: 600, marginBottom: 8 }}>
                1. 导出当前病例 ({episodeId}) 至外部开源标注软件
              </div>
              <div className="form-grid form-grid-3" style={{ marginBottom: 16 }}>
                <a
                  className="btn"
                  style={{ justifyContent: "center", textDecoration: "none" }}
                  href={governanceClient.getAnnotationInteropExportUrl({ taskId, format: "label_studio_json" })}
                  download
                >
                  导出 Label Studio JSON
                </a>
                <a
                  className="btn"
                  style={{ justifyContent: "center", textDecoration: "none" }}
                  href={governanceClient.getAnnotationInteropExportUrl({ taskId, format: "label_studio_xml" })}
                  download
                >
                  下载 Label Studio XML 配置
                </a>
                <a
                  className="btn"
                  style={{ justifyContent: "center", textDecoration: "none" }}
                  href={governanceClient.getAnnotationInteropExportUrl({ taskId, format: "doccano_jsonl" })}
                  download
                >
                  导出 Doccano JSONL
                </a>
                <a
                  className="btn"
                  style={{ justifyContent: "center", textDecoration: "none" }}
                  href={governanceClient.getAnnotationInteropExportUrl({ taskId, format: "coco_json", pacsId })}
                  download
                >
                  导出 PACS MS-COCO 分割
                </a>
                <a
                  className="btn"
                  style={{ justifyContent: "center", textDecoration: "none" }}
                  href={governanceClient.getAnnotationInteropExportUrl({ taskId, format: "dicom_sr_json", pacsId })}
                  download
                >
                  导出 DICOM-SR TID 1500
                </a>
                <a
                  className="btn"
                  style={{ justifyContent: "center", textDecoration: "none" }}
                  href={governanceClient.getAnnotationInteropExportUrl({ taskId, format: "qupath_geojson", slideId })}
                  download
                >
                  导出病理 QuPath GeoJSON
                </a>
              </div>

              <div style={{ fontWeight: 600, marginBottom: 8 }}>
                2. 从外部开源标注工具回导标注文件至当前病例
              </div>
              <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap", marginBottom: 8 }}>
                <select
                  className="field-control"
                  style={{ width: 260 }}
                  value={importFmt}
                  onChange={(e) => setImportFmt(e.target.value as typeof importFmt)}
                >
                  <option value="qupath_geojson">QuPath 数字病理 (.geojson)</option>
                  <option value="label_studio_json">Label Studio 文本与关系 (.json)</option>
                  <option value="doccano_jsonl">Doccano 序列与关系 (.jsonl)</option>
                  <option value="coco_json">MS-COCO 影像实例分割 (.json)</option>
                </select>
                <input type="file" accept=".geojson,.json,.jsonl" onChange={handleLoadLocalImportFile} />
              </div>

              <div className="field-group" style={{ marginBottom: 10 }}>
                <textarea
                  rows={6}
                  className="mono"
                  placeholder="选择本地导出的 .geojson / .json / .jsonl 文件，或直接在此粘贴标注 JSON 内容..."
                  value={importContent}
                  onChange={(e) => setImportContent(e.target.value)}
                />
              </div>

              <button
                type="button"
                className="btn btn-primary"
                disabled={importing}
                onClick={handleExecuteImport}
              >
                解析并回导至当前病例科研库
              </button>
            </div>
          )}
        </div>

        <div className="modal-footer">
          <button type="button" className="btn" onClick={onClose}>完成</button>
        </div>
      </div>
    </div>
  );
};
