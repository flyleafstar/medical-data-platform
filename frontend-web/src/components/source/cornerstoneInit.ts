import { init as csRenderInit, Enums } from "@cornerstonejs/core";
import { metaData } from "@cornerstonejs/metadata";
import { init as csDicomImageLoaderInit, wadouri } from "@cornerstonejs/dicom-image-loader";
import {
  addTool,
  Enums as csToolsEnums,
  init as csToolsInit,
  PanTool,
  StackScrollTool,
  ToolGroupManager,
  WindowLevelTool,
  ZoomTool,
} from "@cornerstonejs/tools";

let initPromise: Promise<void> | null = null;
let toolsRegistered = false;

// A zero spacing (e.g. RG1_UNCR) makes the display transform singular. Use an
// uncalibrated pixel grid for rendering only. Keep source pixels and tags intact.
const displayPlane: metaData.TypedProvider = (next, id, data, options) => {
  const plane = next(id, data, options) as { rowPixelSpacing: number; columnPixelSpacing: number } | undefined;
  if (!plane || !/^(wadouri|dicomfile):/.test(id)) return plane;
  const valid = [plane.rowPixelSpacing, plane.columnPixelSpacing].every(v => Number.isFinite(v) && v > 0);
  return valid ? plane : { ...plane, usingDefaultValues: true, pixelSpacing: null, rowPixelSpacing: 1, columnPixelSpacing: 1 };
};

export async function ensureCornerstoneInitialized(): Promise<void> {
  if (!initPromise) {
    initPromise = (async () => {
      await csRenderInit();
      await csToolsInit();
      csDicomImageLoaderInit({
        maxWebWorkers: Math.max(1, Math.min(4, Math.floor((navigator.hardwareConcurrency || 4) / 2))),
        wasmBasePath: "/wasm/",
      });
      metaData.addTypedProvider(Enums.MetadataModules.IMAGE_PLANE, displayPlane, { priority: 10000 });
      if (!toolsRegistered) {
        addTool(WindowLevelTool);
        addTool(PanTool);
        addTool(ZoomTool);
        addTool(StackScrollTool);
        toolsRegistered = true;
      }
    })();
  }
  return initPromise;
}

export type LeftMouseNavMode = "WL" | "PAN" | "ZOOM";

export function syncRadiologyToolGroup(
  toolGroupId: string,
  viewportIds: string[],
  renderingEngineId: string,
  leftMode: LeftMouseNavMode
): void {
  let tg = ToolGroupManager.getToolGroup(toolGroupId);
  if (!tg) {
    tg = ToolGroupManager.createToolGroup(toolGroupId);
    if (!tg) return;
    tg.addTool(WindowLevelTool.toolName);
    tg.addTool(PanTool.toolName);
    tg.addTool(ZoomTool.toolName);
    tg.addTool(StackScrollTool.toolName);
    for (const vpId of viewportIds) tg.addViewport(vpId, renderingEngineId);
  }

  // 先重置各工具绑定，再按放射科标准快捷键绑定（滚轮=翻层，右键=调窗，中键=平移）
  tg.setToolPassive(WindowLevelTool.toolName, {removeAllBindings:true});
  tg.setToolPassive(PanTool.toolName, {removeAllBindings:true});
  tg.setToolPassive(ZoomTool.toolName, {removeAllBindings:true});

  tg.setToolActive(StackScrollTool.toolName, {
    bindings: [{ mouseButton: csToolsEnums.MouseBindings.Wheel }],
  });

  const left = (mode:LeftMouseNavMode) => leftMode===mode
    ? [{ mouseButton:csToolsEnums.MouseBindings.Primary }, { numTouchPoints:1 }] : [];
  tg.setToolActive(WindowLevelTool.toolName, {
    bindings: [{mouseButton:csToolsEnums.MouseBindings.Secondary}, ...left("WL")],
  });
  tg.setToolActive(PanTool.toolName, {
    bindings: [{mouseButton:csToolsEnums.MouseBindings.Auxiliary}, ...left("PAN")],
  });
  tg.setToolActive(ZoomTool.toolName, {bindings:[{numTouchPoints:2}, ...left("ZOOM")]});
}

export { wadouri };
