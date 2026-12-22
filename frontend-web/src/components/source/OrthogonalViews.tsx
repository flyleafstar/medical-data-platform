import { useEffect, useId, useRef, useState } from "react";
import { cache, Enums, imageLoader, RenderingEngine, setVolumesForViewports, volumeLoader } from "@cornerstonejs/core";
import { ToolGroupManager } from "@cornerstonejs/tools";
import { syncRadiologyToolGroup } from "./cornerstoneInit";
import type { PacsSeriesViewerMetadata } from "../../types/cdm";

type Geometry = NonNullable<PacsSeriesViewerMetadata["volumeGeometry"]>;
const labels = { CORONAL: "冠状位", AXIAL: "轴位", SAGITTAL: "矢状位" };

export function OrthogonalViews({ images, geometry }: {images: string[]; geometry: Geometry}) {
  const id = "mpr" + useId().replace(/:/g, "");
  const first = useRef<HTMLDivElement>(null);
  const second = useRef<HTMLDivElement>(null);
  const [status, setStatus] = useState("正在载入切片…");
  const [failure, setFailure] = useState(false);
  const {sourcePlane: source} = geometry;
  const a = source === "CORONAL" ? "AXIAL" : "CORONAL";
  const b = source === "SAGITTAL" ? "AXIAL" : "SAGITTAL";

  useEffect(() => {
    let closed = false;
    let render: RenderingEngine | undefined;
    let observer: ResizeObserver | undefined;
    const volume = id + "-volume";
    const panes = [id + "-1", id + "-2"];
    const elements = [first.current!, second.current!];
    // Only server-verified, evenly spaced series have geometry. Load every slice in acquisition order.
    async function open() {
      for (let pos = 0; pos < images.length; pos += 6) {
        if (closed) return;
        await Promise.all(images.slice(pos, pos + 6).map(key => imageLoader.loadAndCacheImage(key)));
        if (closed) return;
        setStatus("读取切片 " + Math.min(pos + 6, images.length) + " / " + images.length);
      }
      volumeLoader.createAndCacheVolumeFromImagesSync(volume, [...images]);
      const engine = render = new RenderingEngine(id);
      const orientations = [Enums.OrientationAxis[a], Enums.OrientationAxis[b]];
      elements.forEach((element, i) => engine.enableElement({
        element, viewportId: panes[i], type: Enums.ViewportType.ORTHOGRAPHIC,
        defaultOptions: {orientation: orientations[i]},
      }));
      await setVolumesForViewports(engine, [{volumeId: volume}], panes);
      if (closed) return;
      syncRadiologyToolGroup(id, panes, id, "WL");
      engine.render();
      observer = new ResizeObserver(() => { if (!closed) engine.resize(true, true); });
      elements.forEach(element => observer?.observe(element));
      setStatus("");
    }
    void open().catch(() => {
      if (!closed) {
        setFailure(true);
        setStatus("当前环境无法重建正交视图，仍可按帧检查原片。");
      }
    });
    return () => {
      closed = true;
      observer?.disconnect();
      if (ToolGroupManager.getToolGroup(id)) ToolGroupManager.destroyToolGroup(id);
      render?.destroy();
      if (cache.getVolume(volume)) cache.removeVolumeLoadObject(volume);
    };
  }, [a,b,id,images]);

  return <section className="src-mpr" aria-label="三维正交核对">
    <p>原序列为{labels[source]}，层间距 {geometry.spacingBetweenSlices} mm。滚轮可切换重建层面。</p>
    {status && <p role={failure ? "alert" : "status"}>{status}</p>}
    <div className="src-planes" hidden={failure}>
      <div>{labels[a]}<div ref={first} aria-label={labels[a]} className="src-frame" onContextMenu={e=>e.preventDefault()}/></div>
      <div>{labels[b]}<div ref={second} aria-label={labels[b]} className="src-frame" onContextMenu={e=>e.preventDefault()}/></div>
    </div>
  </section>;
}
