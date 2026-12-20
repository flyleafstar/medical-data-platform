import {
  cache,
  Enums,
  imageLoader,
  RenderingEngine,
  setVolumesForViewports,
  type Types as CsTypes,
  utilities as csUtilities,
  volumeLoader,
} from "@cornerstonejs/core";
import { ToolGroupManager } from "@cornerstonejs/tools";
import * as dicomParser from "dicom-parser";
import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { governanceClient } from "../../api/governanceClient";
import type {
  DicomSeriesOccurrence,
  ImageFeatureFinding,
  ImagePresegmentationResult,
  ImageRoiBBox,
  PacsSeriesViewerMetadata,
} from "../../types/cdm";
import {
  ensureCornerstoneInitialized,
  type LeftMouseNavMode,
  syncRadiologyToolGroup,
  wadouri,
} from "./cornerstoneInit";

export type DicomInteractMode =
  | "WL"
  | "PAN"
  | "ZOOM"
  | "BBOX"
  | "POLYGON"
  | "RULER"
  | "MEDSAM_POINT";

const TRANSFER_SYNTAX_LABELS: Record<string, string> = {
  "1.2.840.10008.1.2": "Implicit VR LE",
  "1.2.840.10008.1.2.1": "Explicit VR LE",
  "1.2.840.10008.1.2.2": "Explicit VR BE",
  "1.2.840.10008.1.2.4.50": "JPEG Baseline (WASM)",
  "1.2.840.10008.1.2.4.57": "JPEG Lossless P14",
  "1.2.840.10008.1.2.4.70": "JPEG Lossless SV1",
  "1.2.840.10008.1.2.4.80": "JPEG-LS Lossless (WASM)",
  "1.2.840.10008.1.2.4.81": "JPEG-LS Near-Lossless (WASM)",
  "1.2.840.10008.1.2.4.90": "JPEG 2000 Lossless (WASM)",
  "1.2.840.10008.1.2.4.91": "JPEG 2000 (WASM)",
  "1.2.840.10008.1.2.5": "RLE Lossless",
};

interface Props {
  episodeId: string;
  taskId: string;
  seriesList: DicomSeriesOccurrence[];
  savedFeatures: ImageFeatureFinding[];
  saving: boolean;
  onSaveRoi: (payload: {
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
  }) => Promise<void>;
  onDeleteRoi: (roiId: string) => Promise<void>;
  notify: (msg: string, tone?: "info" | "success" | "warning" | "danger") => void;
}

export const DicomPixelAnnotator: React.FC<Props> = ({
  episodeId,
  taskId,
  seriesList,
  savedFeatures,
  saving,
  onSaveRoi,
  onDeleteRoi,
  notify,
}) => {
  const reactUid = useId().replace(/[^a-zA-Z0-9]/g, "");
  const engineId = `csEngine_${reactUid}`;
  const axialVpId = `csAxial_${reactUid}`;
  const coronalVpId = `csCoronal_${reactUid}`;
  const sagittalVpId = `csSagittal_${reactUid}`;
  const toolGroupId = `csTg_${reactUid}`;

  const axialElRef = useRef<HTMLDivElement | null>(null);
  const coronalElRef = useRef<HTMLDivElement | null>(null);
  const sagittalElRef = useRef<HTMLDivElement | null>(null);
  const engineRef = useRef<RenderingEngine | null>(null);
  const localFileInputRef = useRef<HTMLInputElement | null>(null);

  const [selectedPacsId, setSelectedPacsId] = useState<string>(seriesList[0]?.imageOccurrenceId ?? "");
  const activeSeries = seriesList.find((s) => s.imageOccurrenceId === selectedPacsId) ?? seriesList[0];

  const [csReady, setCsReady] = useState<boolean>(false);
  const [seriesMeta, setSeriesMeta] = useState<PacsSeriesViewerMetadata | null>(null);
  const [imageIds, setImageIds] = useState<string[]>([]);
  const [localFileLabel, setLocalFileLabel] = useState<string>("");
  const [loadingStack, setLoadingStack] = useState<boolean>(false);

  const [sliceIndex, setSliceIndex] = useState<number>(1);
  const [totalSlices, setTotalSlices] = useState<number>(1);
  const [windowCenter, setWindowCenter] = useState<number>(-550);
  const [windowWidth, setWindowWidth] = useState<number>(1200);
  const [inverted, setInverted] = useState<boolean>(false);
  const [overlayTick, setOverlayTick] = useState<number>(0);

  // 3D MPR 正交多平面重建状态
  const [mprOpen, setMprOpen] = useState<boolean>(false);
  const [mprBuilding, setMprBuilding] = useState<boolean>(false);
  const [mprProgress, setMprProgress] = useState<string>("");

  // 交互模式：专业阅片导航 (WL / PAN / ZOOM) 与科研标注 (BBOX / POLYGON / RULER / MEDSAM_POINT)
  const [interactMode, setInteractMode] = useState<DicomInteractMode>("WL");
  const [draftBBox, setDraftBBox] = useState<ImageRoiBBox>({ x: 0.27, y: 0.33, w: 0.14, h: 0.16 });
  const [draftPolygon, setDraftPolygon] = useState<number[][]>([]);
  const [polygonClosed, setPolygonClosed] = useState<boolean>(false);
  const [rulerPoints, setRulerPoints] = useState<{ p1: { x: number; y: number }; p2: { x: number; y: number } } | null>(null);
  const [dragOrigin, setDragOrigin] = useState<{ x: number; y: number } | null>(null);
  const [hoverProbe, setHoverProbe] = useState<{ col: number; row: number; hu: number } | null>(null);
  const [segmenting, setSegmenting] = useState<boolean>(false);
  const [showBridgeInfo, setShowBridgeInfo] = useState<boolean>(false);

  // 定量结构化入库字段
  const [findingType, setFindingType] = useState("混合磨玻璃结节(mGGN)");
  const [anatomicSite, setAnatomicSite] = useState("右肺上叶");
  const [laterality, setLaterality] = useState<"LEFT" | "RIGHT" | "BILATERAL" | "UNPAIRED">("RIGHT");
  const [diameterMm, setDiameterMm] = useState("18.5");
  const [solidRatio, setSolidRatio] = useState("48");
  const [huMeanVal, setHuMeanVal] = useState<string>("-245");
  const [radsGrade, setRadsGrade] = useState("Lung-RADS 4B");
  const [provenance, setProvenance] = useState("RADIOLOGIST_QC");
  const [roiNote, setRoiNote] = useState("");

  useEffect(() => {
    if (!seriesList.length) return;
    if (!seriesList.some((s) => s.imageOccurrenceId === selectedPacsId)) {
      setSelectedPacsId(seriesList[0].imageOccurrenceId);
      setLocalFileLabel("");
      setMprOpen(false);
    }
  }, [seriesList, selectedPacsId]);

  // 1. 初始化真实 Cornerstone3D WebGL2 渲染引擎与 StackViewport
  useEffect(() => {
    let disposed = false;
    const mountEngine = async () => {
      await ensureCornerstoneInitialized();
      if (disposed || !axialElRef.current) return;

      const engine = new RenderingEngine(engineId);
      engine.enableElement({
        viewportId: axialVpId,
        type: Enums.ViewportType.STACK,
        element: axialElRef.current,
        defaultOptions: {
          background: [0.02, 0.03, 0.05] as CsTypes.Point3,
        },
      });
      engineRef.current = engine;
      syncRadiologyToolGroup(toolGroupId, [axialVpId], engineId, "WL");
      setCsReady(true);
    };

    void mountEngine();
    return () => {
      disposed = true;
      try {
        ToolGroupManager.destroyToolGroup(toolGroupId);
      } catch {
        // ignore
      }
      try {
        engineRef.current?.destroy();
      } catch {
        // ignore
      }
      engineRef.current = null;
    };
  }, [engineId, axialVpId, toolGroupId]);

  // 2. 切换左键模式时同步 Cornerstone3D ToolGroup（滚轮始终翻层、右键始终调窗、中键始终平移）
  useEffect(() => {
    if (!csReady || !engineRef.current) return;
    const leftNav: LeftMouseNavMode =
      interactMode === "WL" || interactMode === "PAN" || interactMode === "ZOOM"
        ? interactMode
        : "ANNOTATE";
    const vpIds = mprOpen ? [axialVpId, coronalVpId, sagittalVpId] : [axialVpId];
    syncRadiologyToolGroup(toolGroupId, vpIds, engineId, leftNav);
  }, [csReady, interactMode, mprOpen, toolGroupId, axialVpId, coronalVpId, sagittalVpId, engineId]);

  // 3. 拉取当前 PACS 序列真实元数据并构建 WADO-URI Stack
  useEffect(() => {
    if (!activeSeries || localFileLabel) return;
    let cancelled = false;
    const loadSeriesMeta = async () => {
      setLoadingStack(true);
      setMprOpen(false);
      try {
        const res = await governanceClient.getPacsSeriesViewerMetadata(activeSeries.imageOccurrenceId);
        if (cancelled) return;
        const meta = res.data;
        setSeriesMeta(meta);
        const count = Math.max(1, meta.sliceCount);
        const urls = Array.from({ length: count }, (_, idx) => {
          const relUrl = governanceClient.getSeriesDicomUrl(activeSeries.imageOccurrenceId, idx + 1);
          return `wadouri:${window.location.origin}${relUrl}`;
        });
        setTotalSlices(count);
        const mid = Math.max(1, Math.floor(count * 0.5));
        setSliceIndex(mid);
        setWindowCenter(Math.round(meta.windowCenter));
        setWindowWidth(Math.max(10, Math.round(meta.windowWidth)));
        setImageIds(urls);
      } catch {
        if (cancelled) return;
        const fallbackUrl = `wadouri:${window.location.origin}${governanceClient.getSeriesDicomUrl(activeSeries.imageOccurrenceId, 1)}`;
        setTotalSlices(1);
        setSliceIndex(1);
        setImageIds([fallbackUrl]);
      } finally {
        if (!cancelled) setLoadingStack(false);
      }
    };
    void loadSeriesMeta();
    return () => {
      cancelled = true;
    };
  }, [activeSeries, localFileLabel]);

  // 4. 将 WADO-URI / 本地 File Stack 挂载到 Cornerstone3D StackViewport 并监听滚轮/调窗/相机事件
  useEffect(() => {
    if (!csReady || !engineRef.current || imageIds.length === 0 || !axialElRef.current) return;
    const el = axialElRef.current;
    const vp = engineRef.current.getViewport(axialVpId) as CsTypes.IStackViewport | undefined;
    if (!vp) return;

    let cancelled = false;
    const applyStack = async () => {
      setLoadingStack(true);
      try {
        const startIdx = Math.max(0, Math.min(imageIds.length - 1, Math.floor(imageIds.length * 0.5)));
        await vp.setStack(imageIds, startIdx);
        if (cancelled) return;
        vp.resetCamera();
        const wc = seriesMeta?.windowCenter ?? -550;
        const ww = Math.max(10, seriesMeta?.windowWidth ?? 1200);
        vp.setProperties({
          voiRange: { lower: wc - ww * 0.5, upper: wc + ww * 0.5 },
          invert: false,
        });
        vp.render();
        setSliceIndex(startIdx + 1);
        setInverted(false);
        setOverlayTick((t) => t + 1);
      } catch (err) {
        if (!cancelled) {
          notify(`DICOM 解码异常: ${err instanceof Error ? err.message : String(err)}`, "danger");
        }
      } finally {
        if (!cancelled) setLoadingStack(false);
      }
    };

    void applyStack();

    const onNewImage = () => {
      const idx = vp.getCurrentImageIdIndex();
      setSliceIndex(idx + 1);
      setOverlayTick((t) => (t + 1) % 1000000);
    };
    const onVoiModified = (evt: Event) => {
      const detail = (evt as CustomEvent).detail;
      if (detail?.range) {
        const lower = Number(detail.range.lower);
        const upper = Number(detail.range.upper);
        const nextWw = Math.max(1, Math.round(upper - lower));
        const nextWc = Math.round((lower + upper) * 0.5);
        setWindowCenter(nextWc);
        setWindowWidth(nextWw);
      }
    };
    const onCameraModified = () => {
      setOverlayTick((t) => (t + 1) % 1000000);
    };

    el.addEventListener(Enums.Events.STACK_NEW_IMAGE, onNewImage);
    el.addEventListener(Enums.Events.VOI_MODIFIED, onVoiModified);
    el.addEventListener(Enums.Events.CAMERA_MODIFIED, onCameraModified);
    el.addEventListener(Enums.Events.IMAGE_RENDERED, onCameraModified);

    return () => {
      cancelled = true;
      el.removeEventListener(Enums.Events.STACK_NEW_IMAGE, onNewImage);
      el.removeEventListener(Enums.Events.VOI_MODIFIED, onVoiModified);
      el.removeEventListener(Enums.Events.CAMERA_MODIFIED, onCameraModified);
      el.removeEventListener(Enums.Events.IMAGE_RENDERED, onCameraModified);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [csReady, imageIds]);

  // 5. 开启/关闭真实 3D 正交 MPR 重建（冠状位 Coronal + 矢状位 Sagittal WebGL2 VolumeViewport）
  useEffect(() => {
    if (!csReady || !engineRef.current) return;
    const engine = engineRef.current;

    if (!mprOpen) {
      try {
        if (engine.getViewport(coronalVpId)) engine.disableElement(coronalVpId);
        if (engine.getViewport(sagittalVpId)) engine.disableElement(sagittalVpId);
      } catch {
        // ignore
      }
      return;
    }

    if (imageIds.length < 4 || !coronalElRef.current || !sagittalElRef.current) return;
    let cancelled = false;
    const volumeId = `mprVol_${reactUid}_${selectedPacsId}_${imageIds.length}`;

    const build3dMpr = async () => {
      setMprBuilding(true);
      try {
        // 对超长薄层序列（如 326 帧 1mm HRCT）均匀采样最多 72 层构建亚秒级实时三维体纹理
        const maxMprSlices = 72;
        const step = Math.max(1, Math.floor(imageIds.length / maxMprSlices));
        const sampledIds: string[] = [];
        for (let i = 0; i < imageIds.length; i += step) {
          sampledIds.push(imageIds[i]);
        }

        let loaded = 0;
        setMprProgress(`加载三维体数据 0/${sampledIds.length}...`);
        const concurrency = 8;
        for (let i = 0; i < sampledIds.length; i += concurrency) {
          if (cancelled) return;
          const chunk = sampledIds.slice(i, i + concurrency);
          await Promise.all(chunk.map((id) => imageLoader.loadAndCacheImage(id)));
          loaded += chunk.length;
          setMprProgress(`加载三维体数据 ${loaded}/${sampledIds.length}...`);
        }
        if (cancelled || !coronalElRef.current || !sagittalElRef.current) return;

        if (!cache.getVolume(volumeId)) {
          volumeLoader.createAndCacheVolumeFromImagesSync(volumeId, sampledIds);
        }

        engine.enableElement({
          viewportId: coronalVpId,
          type: Enums.ViewportType.ORTHOGRAPHIC,
          element: coronalElRef.current,
          defaultOptions: {
            orientation: Enums.OrientationAxis.CORONAL,
            background: [0.02, 0.03, 0.05] as CsTypes.Point3,
          },
        });
        engine.enableElement({
          viewportId: sagittalVpId,
          type: Enums.ViewportType.ORTHOGRAPHIC,
          element: sagittalElRef.current,
          defaultOptions: {
            orientation: Enums.OrientationAxis.SAGITTAL,
            background: [0.02, 0.03, 0.05] as CsTypes.Point3,
          },
        });

        await setVolumesForViewports(engine, [{ volumeId }], [coronalVpId, sagittalVpId]);
        const voi = { lower: windowCenter - windowWidth * 0.5, upper: windowCenter + windowWidth * 0.5 };
        for (const vid of [coronalVpId, sagittalVpId]) {
          const v = engine.getViewport(vid) as CsTypes.IVolumeViewport | undefined;
          if (v) {
            v.setProperties({ voiRange: voi });
            v.resetCamera();
            v.render();
          }
        }
        syncRadiologyToolGroup(toolGroupId, [axialVpId, coronalVpId, sagittalVpId], engineId, "WL");
        setMprProgress("");
      } catch (err) {
        if (!cancelled) {
          notify(`当前序列无法重建三维 MPR（需具备连续三维空间坐标）: ${err instanceof Error ? err.message : ""}`, "warning");
          setMprOpen(false);
        }
      } finally {
        if (!cancelled) setMprBuilding(false);
      }
    };

    void build3dMpr();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mprOpen, csReady, imageIds]);

  const applyWindowLevel = (wc: number, ww: number, nextInvert = inverted) => {
    setWindowCenter(wc);
    setWindowWidth(ww);
    setInverted(nextInvert);
    const engine = engineRef.current;
    if (!engine) return;
    const voiRange = { lower: wc - ww * 0.5, upper: wc + ww * 0.5 };
    for (const vid of [axialVpId, coronalVpId, sagittalVpId]) {
      const vp = engine.getViewport(vid) as CsTypes.IStackViewport | CsTypes.IVolumeViewport | undefined;
      if (vp) {
        vp.setProperties({ voiRange, invert: nextInvert });
        vp.render();
      }
    }
  };

  const handleSliderSliceChange = (nextSlice1Based: number) => {
    const clamped = Math.max(1, Math.min(totalSlices, nextSlice1Based));
    setSliceIndex(clamped);
    const vp = engineRef.current?.getViewport(axialVpId) as CsTypes.IStackViewport | undefined;
    if (vp && imageIds.length >= clamped) {
      void vp.setImageIdIndex(clamped - 1);
    }
  };

  const handleResetView = () => {
    const engine = engineRef.current;
    if (!engine) return;
    for (const vid of [axialVpId, coronalVpId, sagittalVpId]) {
      const vp = engine.getViewport(vid);
      if (vp) {
        vp.resetCamera();
        vp.render();
      }
    }
    const defWc = Math.round(seriesMeta?.windowCenter ?? -550);
    const defWw = Math.max(10, Math.round(seriesMeta?.windowWidth ?? 1200));
    applyWindowLevel(defWc, defWw, false);
    setOverlayTick((t) => t + 1);
  };

  // 支持医生在浏览器中直接拖入或选择本地任意医院 .dcm 原片（含压缩语法）即开即看
  const loadLocalDicomFiles = async (fileList: FileList | File[]) => {
    const files = Array.from(fileList).filter(
      (f) => f.name.toLowerCase().endsWith(".dcm") || f.name.toLowerCase().endsWith(".dicom") || f.name.toLowerCase().endsWith(".ima") || !f.name.includes(".")
    );
    if (files.length === 0) {
      notify("请选择有效的 .dcm / .dicom 医学影像原片文件", "warning");
      return;
    }
    setLoadingStack(true);
    setMprOpen(false);
    try {
      const indexed: Array<{ file: File; inst: number; z: number; hdr?: dicomParser.DataSet }> = [];
      for (const f of files) {
        let inst = 999999;
        let z = 0;
        let ds: dicomParser.DataSet | undefined;
        try {
          const headBuf = await f.slice(0, 32768).arrayBuffer();
          ds = dicomParser.parseDicom(new Uint8Array(headBuf), { untilTag: "x00282000" });
          const instParsed = ds.intString("x00200013");
          if (instParsed !== undefined && !Number.isNaN(instParsed)) inst = instParsed;
          const posStr = ds.string("x00200032");
          if (posStr) {
            const parts = posStr.split("\\").map(Number);
            if (parts.length >= 3 && !Number.isNaN(parts[2])) z = parts[2];
          }
        } catch {
          // ignore header sort error
        }
        indexed.push({ file: f, inst, z, hdr: ds });
      }
      indexed.sort((a, b) => (a.inst !== b.inst ? a.inst - b.inst : a.z !== b.z ? a.z - b.z : a.file.name.localeCompare(b.file.name)));

      const midDs = indexed[Math.floor(indexed.length / 2)].hdr;
      const localIds = indexed.map((item) => wadouri.fileManager.add(item.file));
      const rows = midDs?.uint16("x00280010") ?? 512;
      const cols = midDs?.uint16("x00280011") ?? 512;
      const tsUid = midDs?.string("x00020010") ?? "1.2.840.10008.1.2.1";
      const sp = midDs?.floatString("x00280030", 0) ?? 0.8;
      const thk = midDs?.floatString("x00180050") ?? null;
      const wc = midDs?.floatString("x00281050", 0) ?? -550;
      const ww = midDs?.floatString("x00281051", 0) ?? 1200;
      const mfg = midDs?.string("x00080070") ?? "";
      const mdl = midDs?.string("x00081090") ?? "";
      const proto = midDs?.string("x0008103e") || midDs?.string("x00181030") || indexed[0].file.name;

      setSeriesMeta({
        pacsId: activeSeries?.imageOccurrenceId ?? "LOCAL_DCM",
        sourceMode: "HOSPITAL_UPLOADED_DICOM",
        isUploadedMultiSlice: indexed.length > 1,
        sliceCount: indexed.length,
        nominalSliceCount: indexed.length,
        modality: midDs?.string("x00080060") ?? "CT",
        transferSyntaxUid: tsUid,
        isCompressed: tsUid.startsWith("1.2.840.10008.1.2.4.") || tsUid === "1.2.840.10008.1.2.5",
        rows,
        cols,
        pixelSpacingMm: sp,
        sliceThicknessMm: thk,
        bitsAllocated: midDs?.uint16("x00280100") ?? 16,
        bitsStored: midDs?.uint16("x00280101") ?? 12,
        windowCenter: wc,
        windowWidth: ww,
        rescaleIntercept: midDs?.floatString("x00281052") ?? -1024,
        rescaleSlope: midDs?.floatString("x00281053") ?? 1,
        manufacturer: mfg,
        modelName: mdl,
        protocolName: proto,
        imageType: midDs?.string("x00080008") ?? "",
      });
      setLocalFileLabel(`本地直开 (${indexed.length} 帧 · ${cols}×${rows})`);
      setTotalSlices(indexed.length);
      setImageIds(localIds);
      notify(`已通过 Cornerstone3D 直接载入本地 ${indexed.length} 帧真实 DICOM 原片 (${cols}×${rows})`, "success");
    } finally {
      setLoadingStack(false);
    }
  };

  // 将归一化图像坐标 [0..1, 0..1] 与 Cornerstone3D WebGL 视窗像素坐标双向映射（自动跟随缩放与平移）
  const normToCanvas = useCallback(
    (nx: number, ny: number): { x: number; y: number } | null => {
      const vp = engineRef.current?.getViewport(axialVpId) as CsTypes.IStackViewport | undefined;
      if (!vp) return null;
      const img = vp.getCornerstoneImage();
      const imageId = vp.getCurrentImageId();
      const cols = img?.width ?? seriesMeta?.cols ?? 512;
      const rows = img?.height ?? seriesMeta?.rows ?? 512;
      const ix = nx * cols;
      const iy = ny * rows;
      try {
        if (imageId) {
          const world = csUtilities.imageToWorldCoords(imageId, [ix, iy]);
          if (world) {
            const canvasPt = vp.worldToCanvas(world);
            return { x: canvasPt[0], y: canvasPt[1] };
          }
        }
      } catch {
        // 无 ImagePlaneModule 的二次捕获帧（如 Dose Info）使用默认世界平面坐标回退
      }
      try {
        const canvasPt = vp.worldToCanvas([ix, iy, 0]);
        return { x: canvasPt[0], y: canvasPt[1] };
      } catch {
        return null;
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [axialVpId, seriesMeta, overlayTick]
  );

  const canvasToNorm = (canvasX: number, canvasY: number): { nx: number; ny: number; col: number; row: number } | null => {
    const vp = engineRef.current?.getViewport(axialVpId) as CsTypes.IStackViewport | undefined;
    if (!vp) return null;
    const img = vp.getCornerstoneImage();
    const imageId = vp.getCurrentImageId();
    const cols = img?.width ?? seriesMeta?.cols ?? 512;
    const rows = img?.height ?? seriesMeta?.rows ?? 512;
    let ix = 0;
    let iy = 0;
    try {
      const world = vp.canvasToWorld([canvasX, canvasY]);
      if (imageId) {
        try {
          const imgCoords = csUtilities.worldToImageCoords(imageId, world);
          if (imgCoords) {
            ix = imgCoords[0];
            iy = imgCoords[1];
          } else {
            ix = world[0];
            iy = world[1];
          }
        } catch {
          ix = world[0];
          iy = world[1];
        }
      }
    } catch {
      return null;
    }
    const nx = Math.max(0, Math.min(1, ix / Math.max(1, cols)));
    const ny = Math.max(0, Math.min(1, iy / Math.max(1, rows)));
    const col = Math.max(0, Math.min(cols - 1, Math.floor(ix)));
    const row = Math.max(0, Math.min(rows - 1, Math.floor(iy)));
    return { nx: Number(nx.toFixed(4)), ny: Number(ny.toFixed(4)), col, row };
  };

  const computePhysicalRulerMm = useCallback(
    (p1: { x: number; y: number }, p2: { x: number; y: number }) => {
      const vp = engineRef.current?.getViewport(axialVpId) as CsTypes.IStackViewport | undefined;
      const img = vp?.getCornerstoneImage();
      const cols = img?.width ?? seriesMeta?.cols ?? 512;
      const rows = img?.height ?? seriesMeta?.rows ?? 512;
      const colSp = img?.columnPixelSpacing || seriesMeta?.pixelSpacingMm || 0.8;
      const rowSp = img?.rowPixelSpacing || seriesMeta?.pixelSpacingMm || 0.8;
      const dxMm = (p2.x - p1.x) * cols * colSp;
      const dyMm = (p2.y - p1.y) * rows * rowSp;
      return Number(Math.hypot(dxMm, dyMm).toFixed(1));
    },
    [axialVpId, seriesMeta]
  );

  const applyPresegmentationResult = (seg: ImagePresegmentationResult, engineTag: string) => {
    if (seg.bbox) setDraftBBox(seg.bbox);
    if (seg.polygon && seg.polygon.length >= 3) {
      setDraftPolygon(seg.polygon);
      setPolygonClosed(true);
    }
    if (seg.findingType) setFindingType(seg.findingType);
    if (seg.anatomicSite) setAnatomicSite(seg.anatomicSite);
    if (seg.laterality) setLaterality(seg.laterality);
    if (seg.maxDiameterMm != null) setDiameterMm(String(seg.maxDiameterMm));
    if (seg.solidRatioPct != null) setSolidRatio(String(seg.solidRatioPct));
    if (seg.huMean != null) setHuMeanVal(String(seg.huMean));
    if (seg.radsGrade != null) setRadsGrade(seg.radsGrade);
    setProvenance(engineTag);
  };

  const triggerImagePresegmentation = async (
    engineCode: "MONAI_LABEL" | "MEDSAM_PROMPT",
    opts?: { promptBBox?: ImageRoiBBox; promptPoint?: { x: number; y: number } }
  ) => {
    if (!activeSeries) return;
    setSegmenting(true);
    try {
      const res = await governanceClient.runImagePresegmentation({
        engineCode,
        modality: "PACS",
        pacsId: activeSeries.imageOccurrenceId,
        sliceIndex,
        promptBBox: opts?.promptBBox,
        promptPoint: opts?.promptPoint,
      });
      applyPresegmentationResult(res.data, engineCode);
      notify(
        `${engineCode} 预分割完成 (${res.data.latencyMs}ms)：生成 ${res.data.polygon?.length ?? 0} 顶点掩码，长径 ${res.data.maxDiameterMm ?? "--"}mm，均值 ${res.data.huMean ?? "--"} HU`,
        "success"
      );
    } catch (err) {
      notify(err instanceof Error ? err.message : "影像预分割失败", "danger");
    } finally {
      setSegmenting(false);
    }
  };

  const isAnnotationMode =
    interactMode === "BBOX" ||
    interactMode === "POLYGON" ||
    interactMode === "RULER" ||
    interactMode === "MEDSAM_POINT";

  const handleViewportMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mapped = canvasToNorm(e.clientX - rect.left, e.clientY - rect.top);
    if (mapped) {
      const vp = engineRef.current?.getViewport(axialVpId) as CsTypes.IStackViewport | undefined;
      const img = vp?.getCornerstoneImage();
      if (img && typeof img.getPixelData === "function") {
        const pxData = img.getPixelData();
        const idx = mapped.row * img.width + mapped.col;
        if (idx >= 0 && idx < pxData.length) {
          // Cornerstone3D preScale 开启时 pxData 已为真实 HU 值；未开启时乘 slope + intercept
          const rawVal = Number(pxData[idx]);
          const isPreScaled = Boolean((img as unknown as { preScale?: { scaled?: boolean } }).preScale?.scaled);
          const hu = isPreScaled
            ? Math.round(rawVal)
            : Math.round(rawVal * (img.slope ?? 1) + (img.intercept ?? 0));
          setHoverProbe({ col: mapped.col, row: mapped.row, hu });
        }
      }
      if (dragOrigin && isAnnotationMode) {
        const pt = { x: mapped.nx, y: mapped.ny };
        if (interactMode === "RULER") {
          setRulerPoints({ p1: dragOrigin, p2: pt });
          setDiameterMm(String(computePhysicalRulerMm(dragOrigin, pt)));
        } else if (interactMode === "BBOX") {
          const x = Math.min(dragOrigin.x, pt.x);
          const y = Math.min(dragOrigin.y, pt.y);
          const w = Math.max(0.015, Math.abs(pt.x - dragOrigin.x));
          const h = Math.max(0.015, Math.abs(pt.y - dragOrigin.y));
          setDraftBBox({ x: Number(x.toFixed(4)), y: Number(y.toFixed(4)), w: Number(w.toFixed(4)), h: Number(h.toFixed(4)) });
        }
      }
    }
  };

  const handleAnnotationOverlayMouseDown = (e: React.MouseEvent<SVGSVGElement>) => {
    if (!isAnnotationMode || e.button !== 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const mapped = canvasToNorm(e.clientX - rect.left, e.clientY - rect.top);
    if (!mapped) return;
    const pt = { x: mapped.nx, y: mapped.ny };

    if (interactMode === "MEDSAM_POINT") {
      void triggerImagePresegmentation("MEDSAM_PROMPT", { promptPoint: pt });
      return;
    }
    if (interactMode === "POLYGON") {
      if (polygonClosed) {
        setDraftPolygon([[pt.x, pt.y]]);
        setPolygonClosed(false);
      } else {
        setDraftPolygon((prev) => [...prev, [pt.x, pt.y]]);
      }
      return;
    }
    if (interactMode === "RULER") {
      setDragOrigin(pt);
      setRulerPoints({ p1: pt, p2: pt });
      return;
    }
    if (interactMode === "BBOX") {
      setDragOrigin(pt);
      setDraftPolygon([]);
      setPolygonClosed(false);
      setDraftBBox({ x: pt.x, y: pt.y, w: 0.01, h: 0.01 });
    }
  };

  const closeCurrentPolygon = () => {
    if (draftPolygon.length < 3) {
      notify("多边形至少需要 3 个顶点", "warning");
      return;
    }
    setPolygonClosed(true);
    const xs = draftPolygon.map((p) => p[0]);
    const ys = draftPolygon.map((p) => p[1]);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    setDraftBBox({
      x: Number(minX.toFixed(4)),
      y: Number(minY.toFixed(4)),
      w: Number(Math.max(0.015, maxX - minX).toFixed(4)),
      h: Number(Math.max(0.015, maxY - minY).toFixed(4)),
    });
    setDiameterMm(String(computePhysicalRulerMm({ x: minX, y: minY }, { x: maxX, y: maxY })));
  };

  const handleCommitRoi = async () => {
    if (!activeSeries) return;
    if (!findingType.trim()) {
      notify("请填写病灶类型", "warning");
      return;
    }
    const hasPoly = draftPolygon.length >= 3;
    const rulerVal = rulerPoints ? computePhysicalRulerMm(rulerPoints.p1, rulerPoints.p2) : null;
    await onSaveRoi({
      pacsId: activeSeries.imageOccurrenceId,
      sliceIndex,
      geometryType: hasPoly ? "POLYGON" : rulerPoints && interactMode === "RULER" ? "RULER" : "BBOX",
      bbox: draftBBox,
      polygon: hasPoly ? draftPolygon : [],
      rulerMm: rulerVal,
      huMean: huMeanVal.trim() ? Number(huMeanVal) : null,
      findingTypeStd: findingType.trim(),
      anatomicSiteStd: anatomicSite.trim() || "胸部",
      lateralityStd: laterality,
      maxDiameterMm: diameterMm.trim() ? Number(diameterMm) : null,
      solidRatioPct: solidRatio.trim() ? Number(solidRatio) : null,
      radsGrade: radsGrade.trim(),
      extractorProvenance: provenance,
      note: roiNote.trim(),
    });
  };

  if (!activeSeries) {
    return (
      <div className="empty-state">
        该病例暂未关联 PACS 影像序列；可在「数据融合」页将孤儿影像序列手动挂接到此事件包。
      </div>
    );
  }

  const seriesFeatures = savedFeatures.filter((f) => f.imageOccurrenceId === activeSeries.imageOccurrenceId);
  const tsDisplay =
    TRANSFER_SYNTAX_LABELS[seriesMeta?.transferSyntaxUid ?? ""] ||
    seriesMeta?.transferSyntaxUid ||
    "Explicit VR LE";
  const scannerBadge = localFileLabel
    ? localFileLabel
    : seriesMeta?.sourceMode === "HOSPITAL_UPLOADED_DICOM"
      ? `医院真实原片 · ${[seriesMeta.manufacturer, seriesMeta.modelName].filter(Boolean).join(" ") || "DICOM"} (${seriesMeta.cols}×${seriesMeta.rows})`
      : `公开脱敏临床原片 (${seriesMeta?.cols ?? 512}×${seriesMeta?.rows ?? 400} · ${tsDisplay})`;

  return (
    <div>
      {/* 第一栏：序列选择 + 真实临床窗宽窗位预设 + 本地直开 .dcm + 3D MPR 重建 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 6, marginBottom: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 5, flexWrap: "wrap" }}>
          <select
            className="field-control"
            style={{ width: 230, height: 28 }}
            value={activeSeries.imageOccurrenceId}
            onChange={(e) => {
              setLocalFileLabel("");
              setSelectedPacsId(e.target.value);
            }}
          >
            {seriesList.map((s) => (
              <option key={s.imageOccurrenceId} value={s.imageOccurrenceId}>
                [{s.modalityCode}] {s.stdProtocolName} ({s.instanceSliceCount}帧)
              </option>
            ))}
          </select>

          <button type="button" className="btn btn-sm" onClick={() => applyWindowLevel(-550, 1200)}>肺窗</button>
          <button type="button" className="btn btn-sm" onClick={() => applyWindowLevel(40, 400)}>纵隔窗</button>
          <button type="button" className="btn btn-sm" onClick={() => applyWindowLevel(300, 1500)}>骨窗</button>
          <button type="button" className="btn btn-sm" onClick={() => applyWindowLevel(40, 80)}>脑窗</button>
          <button type="button" className={`btn btn-sm${inverted ? " btn-primary" : ""}`} onClick={() => applyWindowLevel(windowCenter, windowWidth, !inverted)}>
            反相
          </button>
          <button type="button" className="btn btn-sm" onClick={handleResetView}>重置</button>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          {totalSlices >= 6 && (
            <button
              type="button"
              className={`btn btn-sm${mprOpen ? " btn-primary" : ""}`}
              disabled={mprBuilding}
              onClick={() => setMprOpen((v) => !v)}
            >
              {mprOpen ? "关闭 3D MPR" : "3D 正交 MPR"}
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => localFileInputRef.current?.click()}
            title="无需入库即可直接打开本地医院任意压缩/未压缩 .dcm 文件或序列"
          >
            直开本地 .dcm
          </button>
          <input
            ref={localFileInputRef}
            type="file"
            multiple
            accept=".dcm,.dicom,.ima"
            style={{ display: "none" }}
            onChange={(e) => {
              if (e.target.files && e.target.files.length > 0) {
                void loadLocalDicomFiles(e.target.files);
              }
              e.target.value = "";
            }}
          />
        </div>
      </div>

      {/* 第二栏：Cornerstone3D 专业阅片交互工具 + 科研标注工具 + MONAI/MedSAM 预分割 */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 6, marginBottom: 8 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 4, flexWrap: "wrap" }}>
          <button type="button" className={`btn btn-sm${interactMode === "WL" ? " btn-primary" : ""}`} onClick={() => setInteractMode("WL")}>
            调窗 W/L
          </button>
          <button type="button" className={`btn btn-sm${interactMode === "PAN" ? " btn-primary" : ""}`} onClick={() => setInteractMode("PAN")}>
            平移
          </button>
          <button type="button" className={`btn btn-sm${interactMode === "ZOOM" ? " btn-primary" : ""}`} onClick={() => setInteractMode("ZOOM")}>
            缩放
          </button>
          <button type="button" className={`btn btn-sm${interactMode === "BBOX" ? " btn-primary" : ""}`} onClick={() => setInteractMode("BBOX")}>
            框选 ROI
          </button>
          <button type="button" className={`btn btn-sm${interactMode === "POLYGON" ? " btn-primary" : ""}`} onClick={() => setInteractMode("POLYGON")}>
            多边形
          </button>
          {interactMode === "POLYGON" && draftPolygon.length >= 3 && !polygonClosed && (
            <button type="button" className="btn btn-sm" onClick={closeCurrentPolygon}>闭合</button>
          )}
          <button type="button" className={`btn btn-sm${interactMode === "RULER" ? " btn-primary" : ""}`} onClick={() => setInteractMode("RULER")}>
            卡尺(mm)
          </button>
          <button type="button" className={`btn btn-sm${interactMode === "MEDSAM_POINT" ? " btn-primary" : ""}`} onClick={() => setInteractMode("MEDSAM_POINT")}>
            MedSAM点选
          </button>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
          <button type="button" className="btn btn-sm" disabled={segmenting} onClick={() => triggerImagePresegmentation("MONAI_LABEL")}>
            MONAI 预分割
          </button>
          <button type="button" className="btn btn-sm" disabled={segmenting} onClick={() => triggerImagePresegmentation("MEDSAM_PROMPT", { promptBBox: draftBBox })}>
            MedSAM 框分割
          </button>
        </div>
      </div>

      {/* 第三栏：真实 Cornerstone3D WebGL2 视窗（支持拖拽本地 .dcm 直开 + 滚轮翻层 + 右键调窗） */}
      <div className="roi-editor-grid">
        <div>
          <div
            className="roi-canvas-frame"
            style={{ position: "relative", padding: 0, overflow: "hidden", background: "#05080f" }}
            onContextMenu={(e) => e.preventDefault()}
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                void loadLocalDicomFiles(e.dataTransfer.files);
              }
            }}
          >
            {/* 主轴位 StackViewport 容器 */}
            <div
              style={{ position: "relative", width: "100%", height: 390 }}
              onMouseMove={handleViewportMouseMove}
              onMouseUp={() => setDragOrigin(null)}
              onMouseLeave={() => setDragOrigin(null)}
            >
              <div
                ref={axialElRef}
                style={{ width: "100%", height: "100%", userSelect: "none" }}
              />

              {/* 与 Cornerstone3D 相机实时同步的矢量 ROI / 多边形掩码 / 物理卡尺叠加层 */}
              <svg
                onMouseDown={handleAnnotationOverlayMouseDown}
                onDoubleClick={() => {
                  if (interactMode === "POLYGON" && draftPolygon.length >= 3) closeCurrentPolygon();
                }}
                style={{
                  position: "absolute",
                  inset: 0,
                  width: "100%",
                  height: "100%",
                  pointerEvents: isAnnotationMode ? "auto" : "none",
                  cursor: isAnnotationMode ? "crosshair" : "default",
                }}
              >
                {/* 已持久化保存的当前层或序列标注 */}
                {seriesFeatures
                  .filter((f) => totalSlices <= 1 || !f.sliceIndex || Math.abs(f.sliceIndex - sliceIndex) <= 3)
                  .map((roi) => {
                    if (roi.polygon && roi.polygon.length >= 3) {
                      const pts = roi.polygon
                        .map((pt) => normToCanvas(pt[0], pt[1]))
                        .filter((p): p is { x: number; y: number } => p !== null);
                      if (pts.length < 3) return null;
                      return (
                        <g key={roi.imageFeatureId}>
                          <polygon
                            points={pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ")}
                            fill="rgba(34, 197, 94, 0.16)"
                            stroke="#22c55e"
                            strokeWidth={1.8}
                          />
                          <text x={pts[0].x} y={Math.max(18, pts[0].y - 6)} fill="#86efac" fontSize={11} fontFamily="monospace">
                            {roi.radsGrade || roi.findingTypeStd} {roi.maxDiameterMm ? `${roi.maxDiameterMm}mm` : ""}
                          </text>
                        </g>
                      );
                    }
                    if (roi.bbox && roi.bbox.w) {
                      const tl = normToCanvas(roi.bbox.x, roi.bbox.y);
                      const br = normToCanvas(roi.bbox.x + roi.bbox.w, roi.bbox.y + roi.bbox.h);
                      if (!tl || !br) return null;
                      return (
                        <g key={roi.imageFeatureId}>
                          <rect
                            x={Math.min(tl.x, br.x)}
                            y={Math.min(tl.y, br.y)}
                            width={Math.abs(br.x - tl.x)}
                            height={Math.abs(br.y - tl.y)}
                            fill="rgba(34, 197, 94, 0.12)"
                            stroke="#22c55e"
                            strokeWidth={1.8}
                          />
                          <text x={Math.min(tl.x, br.x)} y={Math.max(18, Math.min(tl.y, br.y) - 5)} fill="#86efac" fontSize={11} fontFamily="monospace">
                            {roi.radsGrade || roi.findingTypeStd} {roi.maxDiameterMm ? `${roi.maxDiameterMm}mm` : ""}
                          </text>
                        </g>
                      );
                    }
                    return null;
                  })}

                {/* 草稿多边形或 BBox */}
                {draftPolygon.length >= 2 ? (
                  (() => {
                    const pts = draftPolygon
                      .map((pt) => normToCanvas(pt[0], pt[1]))
                      .filter((p): p is { x: number; y: number } => p !== null);
                    if (pts.length < 2) return null;
                    return (
                      <g>
                        <polygon
                          points={pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ")}
                          fill={polygonClosed ? "rgba(56, 189, 248, 0.18)" : "none"}
                          stroke="#38bdf8"
                          strokeWidth={2}
                        />
                        {pts.map((p, idx) => (
                          <circle key={idx} cx={p.x} cy={p.y} r={2.8} fill="#e0f2fe" />
                        ))}
                      </g>
                    );
                  })()
                ) : isAnnotationMode && draftBBox.w > 0.01 ? (
                  (() => {
                    const tl = normToCanvas(draftBBox.x, draftBBox.y);
                    const br = normToCanvas(draftBBox.x + draftBBox.w, draftBBox.y + draftBBox.h);
                    if (!tl || !br) return null;
                    return (
                      <rect
                        x={Math.min(tl.x, br.x)}
                        y={Math.min(tl.y, br.y)}
                        width={Math.abs(br.x - tl.x)}
                        height={Math.abs(br.y - tl.y)}
                        fill="rgba(239, 68, 68, 0.10)"
                        stroke="#ef4444"
                        strokeWidth={1.8}
                        strokeDasharray="5,3"
                      />
                    );
                  })()
                ) : null}

                {/* 物理距离测量卡尺 */}
                {rulerPoints && (() => {
                  const s1 = normToCanvas(rulerPoints.p1.x, rulerPoints.p1.y);
                  const s2 = normToCanvas(rulerPoints.p2.x, rulerPoints.p2.y);
                  if (!s1 || !s2) return null;
                  const dist = computePhysicalRulerMm(rulerPoints.p1, rulerPoints.p2);
                  return (
                    <g>
                      <line x1={s1.x} y1={s1.y} x2={s2.x} y2={s2.y} stroke="#facc15" strokeWidth={2} />
                      <circle cx={s1.x} cy={s1.y} r={3.2} fill="#fde047" />
                      <circle cx={s2.x} cy={s2.y} r={3.2} fill="#fde047" />
                      <text x={(s1.x + s2.x) * 0.5 + 6} y={(s1.y + s2.y) * 0.5 - 5} fill="#fef08a" fontSize={11.5} fontFamily="monospace">
                        {dist} mm
                      </text>
                    </g>
                  );
                })()}
              </svg>

              {/* 放射科标准四角 DICOM HUD 信息层 */}
              <div
                className="mono"
                style={{
                  position: "absolute",
                  top: 8,
                  left: 10,
                  color: "#93c5fd",
                  fontSize: 11,
                  lineHeight: 1.45,
                  pointerEvents: "none",
                  textShadow: "0 1px 2px rgba(0,0,0,0.9)",
                }}
              >
                <div>Cornerstone3D v5 (WebGL2 + WASM) | {scannerBadge}</div>
                <div>
                  Slice {sliceIndex}/{totalSlices}
                  {seriesMeta?.sliceThicknessMm ? ` · Thick ${seriesMeta.sliceThicknessMm}mm` : ""}
                  {seriesMeta?.pixelSpacingMm ? ` · Spacing ${seriesMeta.pixelSpacingMm}mm` : ""}
                  {" · "}WL {windowCenter} / WW {windowWidth}
                </div>
              </div>

              {loadingStack && (
                <div
                  className="mono"
                  style={{
                    position: "absolute",
                    top: 8,
                    right: 10,
                    color: "#fde047",
                    fontSize: 11,
                    pointerEvents: "none",
                  }}
                >
                  解码 16-bit DICOM 流...
                </div>
              )}

              <div
                className="mono"
                style={{
                  position: "absolute",
                  bottom: 8,
                  left: 10,
                  right: 10,
                  display: "flex",
                  justifyContent: "space-between",
                  color: "#cbd5e1",
                  fontSize: 11,
                  pointerEvents: "none",
                  textShadow: "0 1px 2px rgba(0,0,0,0.9)",
                }}
              >
                <span>
                  {hoverProbe ? `Px(${hoverProbe.col}, ${hoverProbe.row}) · HU: ${hoverProbe.hu}` : "滚轮连续翻层 · 右键拖拽调窗 · 中键平移 · 支持拖入本地 .dcm"}
                </span>
                <span>{tsDisplay}</span>
              </div>
            </div>

            {/* 真实 3D 正交 MPR 重建双副视窗（冠状位 Coronal + 矢状位 Sagittal） */}
            {mprOpen && (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr",
                  gap: 2,
                  borderTop: "1px solid #1e293b",
                  background: "#0f172a",
                }}
              >
                <div style={{ position: "relative", height: 195, background: "#05080f" }}>
                  <div ref={coronalElRef} style={{ width: "100%", height: "100%" }} />
                  <span className="mono" style={{ position: "absolute", top: 6, left: 8, color: "#86efac", fontSize: 11, pointerEvents: "none" }}>
                    冠状位 (Coronal 3D MPR) {mprProgress}
                  </span>
                </div>
                <div style={{ position: "relative", height: 195, background: "#05080f" }}>
                  <div ref={sagittalElRef} style={{ width: "100%", height: "100%" }} />
                  <span className="mono" style={{ position: "absolute", top: 6, left: 8, color: "#fca5a5", fontSize: 11, pointerEvents: "none" }}>
                    矢状位 (Sagittal 3D MPR)
                  </span>
                </div>
              </div>
            )}
          </div>

          {/* 切片快速定位滑块 + 细粒度 WL/WW + COCO/DICOM-SR 导出条 */}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginTop: 8, fontSize: 11.5 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              <span className="mono text-muted">层序:</span>
              <input
                type="range"
                min={1}
                max={Math.max(1, totalSlices)}
                value={sliceIndex}
                style={{ width: 110 }}
                onChange={(e) => handleSliderSliceChange(Number(e.target.value))}
              />
              <span className="mono">{sliceIndex}/{totalSlices}</span>
              <span className="mono text-muted" style={{ marginLeft: 4 }}>WL:</span>
              <input
                type="range"
                min={-1000}
                max={800}
                value={windowCenter}
                style={{ width: 64 }}
                onChange={(e) => applyWindowLevel(Number(e.target.value), windowWidth)}
              />
              <span className="mono text-muted">WW:</span>
              <input
                type="range"
                min={40}
                max={2500}
                value={windowWidth}
                style={{ width: 64 }}
                onChange={(e) => applyWindowLevel(windowCenter, Number(e.target.value))}
              />
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <a
                className="btn-link"
                href={governanceClient.getAnnotationInteropExportUrl({
                  taskId,
                  format: "coco_json",
                  pacsId: activeSeries.imageOccurrenceId,
                })}
                download
              >
                导出 COCO
              </a>
              <a
                className="btn-link"
                href={governanceClient.getAnnotationInteropExportUrl({
                  taskId,
                  format: "dicom_sr_json",
                  pacsId: activeSeries.imageOccurrenceId,
                })}
                download
              >
                导出 DICOM-SR
              </a>
              <button type="button" className="btn-link" onClick={() => setShowBridgeInfo((v) => !v)}>
                {showBridgeInfo ? "收起协同" : "OHIF/Slicer"}
              </button>
            </div>
          </div>

          {showBridgeInfo && (
            <div style={{ marginTop: 8, padding: 10, background: "var(--bg-subtle)", border: "1px solid var(--border-default)", borderRadius: 4, fontSize: 12 }}>
              <div style={{ fontWeight: 600, marginBottom: 4 }}>外部 OHIF Viewer v3 / 3D Slicer 联邦直连参数</div>
              <div className="mono" style={{ fontSize: 11.5, wordBreak: "break-all" }}>
                WADO-URI：{window.location.origin}{governanceClient.getSeriesDicomUrl(activeSeries.imageOccurrenceId, sliceIndex)}
              </div>
            </div>
          )}
        </div>

        {/* 定量影像特征入库表单 */}
        <div style={{ border: "1px solid var(--border-default)", borderRadius: 4, padding: 12 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
            <strong>保存定量病灶标注 ({draftPolygon.length >= 3 ? `多边形 ${draftPolygon.length} 顶点` : "BBox 矩形框"})</strong>
            <span className="neutral-chip">{provenance}</span>
          </div>
          <div className="form-grid form-grid-3" style={{ marginBottom: 8 }}>
            <div className="field-group">
              <label className="field-label">病灶形态类型</label>
              <input type="text" value={findingType} onChange={(e) => setFindingType(e.target.value)} />
            </div>
            <div className="field-group">
              <label className="field-label">解剖部位 (RadLex)</label>
              <input type="text" value={anatomicSite} onChange={(e) => setAnatomicSite(e.target.value)} />
            </div>
            <div className="field-group">
              <label className="field-label">解剖侧别</label>
              <select value={laterality} onChange={(e) => setLaterality(e.target.value as typeof laterality)}>
                <option value="RIGHT">右侧 (RIGHT)</option>
                <option value="LEFT">左侧 (LEFT)</option>
                <option value="BILATERAL">双侧 (BILATERAL)</option>
                <option value="UNPAIRED">中线/不分侧</option>
              </select>
            </div>
          </div>
          <div className="form-grid form-grid-2" style={{ marginBottom: 8 }}>
            <div className="field-group">
              <label className="field-label">最大径 (mm)</label>
              <input type="number" step="0.1" value={diameterMm} onChange={(e) => setDiameterMm(e.target.value)} />
            </div>
            <div className="field-group">
              <label className="field-label">实性成分比例 (%)</label>
              <input type="number" step="0.1" value={solidRatio} onChange={(e) => setSolidRatio(e.target.value)} />
            </div>
            <div className="field-group">
              <label className="field-label">病灶平均衰减 (HU)</label>
              <input type="number" step="0.1" value={huMeanVal} onChange={(e) => setHuMeanVal(e.target.value)} />
            </div>
            <div className="field-group">
              <label className="field-label">RADS 分级</label>
              <input type="text" value={radsGrade} onChange={(e) => setRadsGrade(e.target.value)} />
            </div>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "flex-end" }}>
            <div className="field-group" style={{ flex: 1 }}>
              <label className="field-label">影像学征象备注（病例 {episodeId}）</label>
              <input type="text" value={roiNote} placeholder="如分叶、毛刺、微血管穿行、胸膜牵拉" onChange={(e) => setRoiNote(e.target.value)} />
            </div>
            <button type="button" className="btn btn-primary" disabled={saving} onClick={handleCommitRoi}>
              保存影像标注
            </button>
          </div>
        </div>
      </div>

      {/* 已保存影像 ROI / 多边形分割台账 */}
      <div style={{ marginTop: 12 }}>
        <div style={{ fontWeight: 600, marginBottom: 6 }}>本病例已保存影像标注台账 ({savedFeatures.length})</div>
        <div className="table-wrap" style={{ border: "1px solid var(--border-default)", borderRadius: 4 }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>标注编号</th>
                <th>几何 / 引擎</th>
                <th>病灶类型 / 部位</th>
                <th>径线 / HU / RADS</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {savedFeatures.length === 0 ? (
                <tr><td colSpan={5} className="text-muted" style={{ textAlign: "center" }}>暂无已保存影像标注</td></tr>
              ) : (
                savedFeatures.map((f) => (
                  <tr key={f.imageFeatureId}>
                    <td className="mono">{f.imageFeatureId}<div className="text-muted">Slice #{f.sliceIndex ?? 1}</div></td>
                    <td>
                      <span className="neutral-chip">{f.geometryType || (f.polygon?.length ? "POLYGON" : "BBOX")}</span>
                      <div className="text-muted mono" style={{ fontSize: 10.5, marginTop: 2 }}>{f.extractorProvenance}</div>
                    </td>
                    <td><strong>{f.findingTypeStd}</strong><div className="text-muted">{f.anatomicSiteStd} ({f.lateralityStd})</div></td>
                    <td className="mono">
                      {f.maxDiameterMm ? `${f.maxDiameterMm}mm` : "--"}
                      {f.huMean != null ? ` / ${f.huMean}HU` : ""}
                      {f.radsGrade ? <div className="text-muted">{f.radsGrade}</div> : null}
                    </td>
                    <td>
                      <button type="button" className="btn-link btn-link-danger" onClick={() => onDeleteRoi(f.imageFeatureId)}>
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
