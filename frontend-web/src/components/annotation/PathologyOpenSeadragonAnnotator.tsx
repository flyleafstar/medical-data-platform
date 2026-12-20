import OpenSeadragon from "openseadragon";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { governanceClient } from "../../api/governanceClient";
import type {
  AnnotationWorkspaceData,
  PathologyAnnotationRecord,
  PathologySlideRecord,
} from "../../types/cdm";

type PathToolMode = "PAN" | "POLYGON" | "POINT" | "MEDSAM_CLICK";

const QUPATH_CLASSES = [
  { label: "肿瘤浸润区 (Tumor)", color: "#cb2634" },
  { label: "间质淋巴细胞 (TILs)", color: "#165dff" },
  { label: "PD-L1 阳性肿瘤区", color: "#d25f00" },
  { label: "坏死灶 (Necrosis)", color: "#7c3aed" },
  { label: "正常肺泡组织 (Normal)", color: "#008026" },
];

interface Props {
  episodeId: string;
  taskId: string;
  slides: PathologySlideRecord[];
  annotations: PathologyAnnotationRecord[];
  saving: boolean;
  onWorkspaceUpdated: (ws: AnnotationWorkspaceData) => void;
  notify: (msg: string, tone?: "info" | "success" | "warning" | "danger") => void;
}

export const PathologyOpenSeadragonAnnotator: React.FC<Props> = ({
  episodeId,
  taskId,
  slides,
  annotations,
  saving,
  onWorkspaceUpdated,
  notify,
}) => {
  const viewerContainerRef = useRef<HTMLDivElement | null>(null);
  const osdViewerRef = useRef<OpenSeadragon.Viewer | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const fallbackSlide: PathologySlideRecord = {
    slideId: `SLIDE_${episodeId}`,
    episodeId,
    specimenNo: `PA-${episodeId.slice(-6)}`,
    stainType: "H&E",
    objectiveMag: "40x",
    organSite: "组织学切片视野",
    histologyDiag: "支持本地上传切片或导入 QuPath GeoJSON 协同审阅",
    widthPx: 1600,
    heightPx: 1100,
    mppUm: 0.25,
    imageUrl: governanceClient.getPathologySlideImageUrl(`SLIDE_${episodeId}`),
  };

  const effectiveSlides = slides.length > 0 ? slides : [fallbackSlide];
  const [selectedSlideId, setSelectedSlideId] = useState<string>(effectiveSlides[0].slideId);
  const activeSlide = effectiveSlides.find((s) => s.slideId === selectedSlideId) ?? effectiveSlides[0];

  const [toolMode, setToolMode] = useState<PathToolMode>("PAN");
  const [selectedClass, setSelectedClass] = useState(QUPATH_CLASSES[0]);
  const [draftCoords, setDraftCoords] = useState<number[][]>([]);
  const [positivePct, setPositivePct] = useState<string>("35");
  const [annoNote, setAnnoNote] = useState<string>("");
  const [zoomMag, setZoomMag] = useState<string>("10x");
  const [viewportTick, setViewportTick] = useState<number>(0);
  const [busy, setBusy] = useState<boolean>(false);

  useEffect(() => {
    if (!effectiveSlides.some((s) => s.slideId === selectedSlideId)) {
      setSelectedSlideId(effectiveSlides[0].slideId);
    }
  }, [effectiveSlides, selectedSlideId]);

  // 初始化开源 OpenSeadragon (BSD-3-Clause) 深度缩放病理阅读器
  useEffect(() => {
    const el = viewerContainerRef.current;
    if (!el) return;

    const slideUrl = governanceClient.getPathologySlideImageUrl(activeSlide.slideId);
    const viewer = OpenSeadragon({
      element: el,
      showNavigationControl: false,
      showNavigator: true,
      navigatorPosition: "BOTTOM_RIGHT",
      navigatorHeight: "68px",
      navigatorWidth: "98px",
      animationTime: 0.25,
      minZoomImageRatio: 0.85,
      maxZoomPixelRatio: 6.0,
      gestureSettingsMouse: {
        clickToZoom: false,
        dblClickToZoom: false,
        scrollToZoom: true,
      },
      tileSources: {
        type: "image",
        url: slideUrl,
      },
    });

    const syncOverlay = () => {
      setViewportTick((t) => (t + 1) % 1000000);
      const z = viewer.viewport?.getZoom(true) ?? 1;
      const mag = Math.min(40, Math.max(4, Math.round(z * 10)));
      setZoomMag(`${mag}x`);
    };

    viewer.addHandler("open", syncOverlay);
    viewer.addHandler("animation", syncOverlay);
    viewer.addHandler("update-viewport", syncOverlay);
    viewer.addHandler("resize", syncOverlay);
    osdViewerRef.current = viewer;

    return () => {
      viewer.destroy();
      osdViewerRef.current = null;
    };
  }, [activeSlide.slideId]);

  // 将归一化切片坐标 [0..1, 0..1] 转换为当前 OpenSeadragon 容器像素坐标
  const normToScreen = useCallback(
    (nx: number, ny: number): { x: number; y: number } | null => {
      const viewer = osdViewerRef.current;
      if (!viewer || !viewer.world || viewer.world.getItemCount() === 0) return null;
      const item = viewer.world.getItemAt(0);
      const size = item.getContentSize();
      if (!size || size.x <= 0 || size.y <= 0) return null;
      const pt = item.imageToViewerElementCoordinates(new OpenSeadragon.Point(nx * size.x, ny * size.y));
      return { x: pt.x, y: pt.y };
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [viewportTick]
  );

  const screenToNorm = (offsetX: number, offsetY: number): [number, number] | null => {
    const viewer = osdViewerRef.current;
    if (!viewer || !viewer.world || viewer.world.getItemCount() === 0) return null;
    const item = viewer.world.getItemAt(0);
    const size = item.getContentSize();
    if (!size || size.x <= 0 || size.y <= 0) return null;
    const imgPt = item.viewerElementToImageCoordinates(new OpenSeadragon.Point(offsetX, offsetY));
    const nx = Math.max(0, Math.min(1, imgPt.x / size.x));
    const ny = Math.max(0, Math.min(1, imgPt.y / size.y));
    return [Number(nx.toFixed(4)), Number(ny.toFixed(4))];
  };

  const handleOverlayClick = async (e: React.MouseEvent<SVGSVGElement>) => {
    if (toolMode === "PAN") return;
    const rect = e.currentTarget.getBoundingClientRect();
    const norm = screenToNorm(e.clientX - rect.left, e.clientY - rect.top);
    if (!norm) return;

    if (toolMode === "MEDSAM_CLICK") {
      setBusy(true);
      try {
        const res = await governanceClient.runImagePresegmentation({
          engineCode: "MEDSAM_PROMPT",
          modality: "PATHOLOGY",
          slideId: activeSlide.slideId,
          promptPoint: { x: norm[0], y: norm[1] },
        });
        const seg = res.data;
        if (seg.coordinates && seg.coordinates.length >= 3) {
          setDraftCoords(seg.coordinates);
          const matchedCls = QUPATH_CLASSES.find((c) => c.label === seg.cellClass);
          if (matchedCls) setSelectedClass(matchedCls);
          if (seg.positivePct != null) setPositivePct(String(seg.positivePct));
          notify(
            `MedSAM 病理预分割完成 (${seg.latencyMs}ms)：识别 ${seg.cellClass}，面积 ${seg.areaUm2 ?? "--"} um²`,
            "success"
          );
        }
      } catch (err) {
        notify(err instanceof Error ? err.message : "病理预分割失败", "danger");
      } finally {
        setBusy(false);
      }
      return;
    }

    if (toolMode === "POINT") {
      setDraftCoords([norm]);
      return;
    }

    // POLYGON 逐顶点勾画
    setDraftCoords((prev) => [...prev, norm]);
  };

  const handleZoomTo = (factor: number) => {
    const viewer = osdViewerRef.current;
    if (!viewer || !viewer.viewport) return;
    if (factor <= 0) {
      viewer.viewport.goHome();
    } else {
      viewer.viewport.zoomTo(factor);
    }
  };

  const handleSavePathologyAnno = async () => {
    if (draftCoords.length === 0) {
      notify("请先在病理切片上点选或多边形勾画目标组织区域（或使用 MedSAM 点选预分割）", "warning");
      return;
    }
    if (toolMode === "POLYGON" && draftCoords.length < 3) {
      notify("多边形区域至少需要 3 个顶点", "warning");
      return;
    }
    setBusy(true);
    try {
      const res = await governanceClient.savePathologyAnnotation({
        episodeId,
        slideId: activeSlide.slideId,
        geometryType: draftCoords.length === 1 ? "POINT" : "POLYGON",
        coordinates: draftCoords,
        cellClass: selectedClass.label,
        qupathColor: selectedClass.color,
        positivePct: positivePct.trim() ? Number(positivePct) : null,
        provenance: toolMode === "MEDSAM_CLICK" ? "MEDSAM_ASSIST" : "PATHOLOGIST_QC",
        note: annoNote.trim(),
      });
      setDraftCoords([]);
      onWorkspaceUpdated(res.data.workspace);
      notify(`已保存病理标注 ${res.data.pathAnnoId}（兼容 QuPath GeoJSON）`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "保存病理标注失败", "danger");
    } finally {
      setBusy(false);
    }
  };

  const handleDeletePathologyAnno = async (pathAnnoId: string) => {
    setBusy(true);
    try {
      const res = await governanceClient.deletePathologyAnnotation(pathAnnoId);
      onWorkspaceUpdated(res.data);
      notify(`已删除病理标注 ${pathAnnoId}`, "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "删除病理标注失败", "danger");
    } finally {
      setBusy(false);
    }
  };

  const handleImportQuPathFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setBusy(true);
    try {
      const text = await file.text();
      const res = await governanceClient.importOpenAnnotationFormat({
        taskId,
        format: "qupath_geojson",
        content: text,
        slideId: activeSlide.slideId,
      });
      onWorkspaceUpdated(res.data.workspace);
      notify(`已从 QuPath GeoJSON 导入 ${res.data.importedCount} 处组织学标注`, "success");
    } catch (err) {
      notify(err instanceof Error ? err.message : "导入 QuPath GeoJSON 失败", "danger");
    } finally {
      setBusy(false);
    }
  };

  const slideAnnotations = annotations.filter((a) => a.slideId === activeSlide.slideId);

  return (
    <div>
      {/* 顶部切片选择器 + 物镜倍率控制 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <select
            className="field-control"
            style={{ width: 210, height: 28 }}
            value={activeSlide.slideId}
            onChange={(e) => {
              setSelectedSlideId(e.target.value);
              setDraftCoords([]);
            }}
          >
            {effectiveSlides.map((s) => (
              <option key={s.slideId} value={s.slideId}>
                {s.stainType} · {s.specimenNo} ({s.objectiveMag})
              </option>
            ))}
          </select>
          <button type="button" className="btn btn-sm" onClick={() => handleZoomTo(0)}>全局</button>
          <button type="button" className="btn btn-sm" onClick={() => handleZoomTo(1.5)}>15x</button>
          <button type="button" className="btn btn-sm" onClick={() => handleZoomTo(2.5)}>25x</button>
          <button type="button" className="btn btn-sm" onClick={() => handleZoomTo(4.0)}>40x</button>
          <span className="neutral-chip mono">OpenSeadragon (BSD-3) · {zoomMag}</span>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12 }}>
          <a
            className="btn-link"
            href={governanceClient.getAnnotationInteropExportUrl({
              taskId,
              format: "qupath_geojson",
              slideId: activeSlide.slideId,
            })}
            download
          >
            导出 QuPath .geojson
          </a>
          <button type="button" className="btn-link" onClick={() => fileInputRef.current?.click()}>
            导入 QuPath .geojson
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".geojson,.json"
            style={{ display: "none" }}
            onChange={handleImportQuPathFile}
          />
        </div>
      </div>

      {/* 第二行：漫游/多边形/细胞点标/MedSAM 病理预分割 + 组织细胞分类 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 6, marginBottom: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 5, flexWrap: "wrap" }}>
          <button type="button" className={`btn btn-sm${toolMode === "PAN" ? " btn-primary" : ""}`} onClick={() => setToolMode("PAN")}>
            漫游缩放
          </button>
          <button type="button" className={`btn btn-sm${toolMode === "POLYGON" ? " btn-primary" : ""}`} onClick={() => setToolMode("POLYGON")}>
            多边形勾画
          </button>
          <button type="button" className={`btn btn-sm${toolMode === "POINT" ? " btn-primary" : ""}`} onClick={() => setToolMode("POINT")}>
            阳性细胞点标
          </button>
          <button
            type="button"
            className={`btn btn-sm${toolMode === "MEDSAM_CLICK" ? " btn-primary" : ""}`}
            disabled={busy}
            onClick={() => setToolMode("MEDSAM_CLICK")}
          >
            MedSAM 点选分割
          </button>
          {draftCoords.length > 0 && (
            <button type="button" className="btn btn-sm" onClick={() => setDraftCoords([])}>
              清除草稿 ({draftCoords.length})
            </button>
          )}
        </div>

        <select
          className="field-control"
          style={{ height: 28, width: 176 }}
          value={selectedClass.label}
          onChange={(e) => {
            const found = QUPATH_CLASSES.find((c) => c.label === e.target.value);
            if (found) setSelectedClass(found);
          }}
        >
          {QUPATH_CLASSES.map((c) => (
            <option key={c.label} value={c.label}>{c.label}</option>
          ))}
        </select>
      </div>

      {/* OpenSeadragon 高清病理切片视窗 + 同步矢量 GeoJSON 图层 */}
      <div
        style={{
          position: "relative",
          width: "100%",
          height: 325,
          borderRadius: 4,
          border: "1px solid var(--border-default)",
          overflow: "hidden",
          background: "#f8fafc",
        }}
      >
        <div ref={viewerContainerRef} style={{ width: "100%", height: "100%" }} />

        <svg
          onClick={handleOverlayClick}
          style={{
            position: "absolute",
            inset: 0,
            width: "100%",
            height: "100%",
            pointerEvents: toolMode === "PAN" ? "none" : "auto",
            cursor: toolMode === "PAN" ? "grab" : "crosshair",
          }}
        >
          {/* 已保存病理标注 */}
          {slideAnnotations.map((anno) => {
            const pts = anno.coordinates
              .map((c) => normToScreen(c[0], c[1]))
              .filter((p): p is { x: number; y: number } => p !== null);
            if (pts.length === 0) return null;
            if (anno.geometryType === "POINT" || pts.length === 1) {
              return (
                <g key={anno.pathAnnoId}>
                  <circle cx={pts[0].x} cy={pts[0].y} r={5} fill={anno.qupathColor} stroke="#ffffff" strokeWidth={1.5} />
                  <text x={pts[0].x + 8} y={pts[0].y + 4} fontSize={11} fill={anno.qupathColor} fontWeight={600}>
                    {anno.cellClass}
                  </text>
                </g>
              );
            }
            const pointsAttr = pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
            return (
              <g key={anno.pathAnnoId}>
                <polygon
                  points={pointsAttr}
                  fill={anno.qupathColor}
                  fillOpacity={0.18}
                  stroke={anno.qupathColor}
                  strokeWidth={2}
                />
                <text x={pts[0].x + 4} y={Math.max(14, pts[0].y - 5)} fontSize={11} fill={anno.qupathColor} fontWeight={600}>
                  {anno.cellClass}{anno.positivePct != null ? ` (${anno.positivePct}%)` : ""}
                </text>
              </g>
            );
          })}

          {/* 当前绘制中的草稿多边形/点 */}
          {(() => {
            const draftPts = draftCoords
              .map((c) => normToScreen(c[0], c[1]))
              .filter((p): p is { x: number; y: number } => p !== null);
            if (draftPts.length === 0) return null;
            if (draftPts.length === 1) {
              return <circle cx={draftPts[0].x} cy={draftPts[0].y} r={5.5} fill={selectedClass.color} stroke="#0f172a" strokeWidth={1.5} />;
            }
            const polyStr = draftPts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
            return (
              <g>
                <polygon
                  points={polyStr}
                  fill={selectedClass.color}
                  fillOpacity={0.22}
                  stroke={selectedClass.color}
                  strokeWidth={2}
                  strokeDasharray="5,3"
                />
                {draftPts.map((p, idx) => (
                  <circle key={idx} cx={p.x} cy={p.y} r={3} fill="#ffffff" stroke={selectedClass.color} strokeWidth={1.5} />
                ))}
              </g>
            );
          })()}
        </svg>
      </div>

      <div className="text-muted" style={{ fontSize: 11.5, marginTop: 6, marginBottom: 10 }}>
        病理诊断摘要：{activeSlide.histologyDiag} · 分辨率 {activeSlide.mppUm} μm/px（支持滚轮无级缩放与 QuPath 桌面端无损协同，无 GPL 服务端依赖）
      </div>

      {/* 保存表单 */}
      <div style={{ border: "1px solid var(--border-default)", borderRadius: 4, padding: 12 }}>
        <div className="form-grid form-grid-3" style={{ alignItems: "end" }}>
          <div className="field-group">
            <label className="field-label">阳性细胞占比 TPS/Ki-67 (%)</label>
            <input type="number" step="0.5" value={positivePct} onChange={(e) => setPositivePct(e.target.value)} />
          </div>
          <div className="field-group">
            <label className="field-label">组织病理学备注</label>
            <input
              type="text"
              value={annoNote}
              placeholder="如腺泡型浸润巢、间质 TILs 密集区"
              onChange={(e) => setAnnoNote(e.target.value)}
            />
          </div>
          <button
            type="button"
            className="btn btn-primary"
            disabled={saving || busy}
            onClick={handleSavePathologyAnno}
          >
            保存病理标注 ({draftCoords.length} 点)
          </button>
        </div>
      </div>

      {/* 已保存病理标注台账 */}
      <div style={{ marginTop: 12 }}>
        <div style={{ fontWeight: 600, marginBottom: 6 }}>本切片组织学标注台账 ({slideAnnotations.length})</div>
        <div className="table-wrap" style={{ border: "1px solid var(--border-default)", borderRadius: 4 }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>标注编号</th>
                <th>QuPath 组织分类</th>
                <th>面积 (μm²) / 阳性率</th>
                <th>来源</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {slideAnnotations.length === 0 ? (
                <tr><td colSpan={5} className="text-muted" style={{ textAlign: "center" }}>当前切片暂无标注</td></tr>
              ) : (
                slideAnnotations.map((a) => (
                  <tr key={a.pathAnnoId}>
                    <td className="mono">{a.pathAnnoId}</td>
                    <td>
                      <span
                        style={{
                          display: "inline-block",
                          width: 8,
                          height: 8,
                          borderRadius: 2,
                          background: a.qupathColor,
                          marginRight: 6,
                        }}
                      />
                      <strong>{a.cellClass}</strong>
                    </td>
                    <td className="mono">
                      {a.areaUm2 ? `${a.areaUm2.toLocaleString()} μm²` : "--"}
                      {a.positivePct != null ? ` / ${a.positivePct}%` : ""}
                    </td>
                    <td><span className="neutral-chip">{a.provenance}</span></td>
                    <td>
                      <button
                        type="button"
                        className="btn-link btn-link-danger"
                        onClick={() => handleDeletePathologyAnno(a.pathAnnoId)}
                      >
                        删除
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
  );
};
