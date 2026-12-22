import * as dicomParser from "dicom-parser";
import type { PacsSeriesViewerMetadata } from "../../types/cdm";

const MiB = 1024 * 1024;

// Only retain selected fields. Holding a parsed DataSet per file also retains all pixel buffers.
async function inspectLocalFile(file: File) {
  let ds: dicomParser.DataSet;
  try {
    // Large private headers (including Siemens mosaics) can precede the pixel description.
    ds = dicomParser.parseDicom(new Uint8Array(await file.arrayBuffer()), { untilTag: "x7fe00010" });
  } catch {
    throw new Error("无法读取 DICOM 文件头，可从数据接入页上传原件检查格式。");
  }
  const rows = ds.uint16("x00280010") ?? 0;
  const cols = ds.uint16("x00280011") ?? 0;
  const samples = ds.uint16("x00280002") ?? 0;
  const bits = ds.uint16("x00280100") ?? 0;
  const frames = Number(ds.string("x00280008") ?? 1);
  const bytes = rows * cols * samples * bits / 8;
  const study = ds.string("x0020000d");
  const series = ds.string("x0020000e");
  const sop = ds.string("x00080018");
  if (!study || !series || !sop || !ds.elements.x7fe00010 || !bytes || !Number.isSafeInteger(frames)
      || frames < 1 || frames > 16384 || bytes > 64 * MiB || ![8, 16, 32].includes(bits) || ![1, 3].includes(samples)) {
    throw new Error("影像索引、帧数或像素参数不适合直接预览，请核对原片。");
  }
  const ts = ds.string("x00020010") ?? "";
  const orientation = ds.string("x00200037")?.split("\\").map(Number);
  const position = ds.string("x00200032")?.split("\\").map(Number);
  let distance: number | null = null;
  if (orientation?.length === 6 && position?.length === 3 && [...orientation, ...position].every(Number.isFinite)) {
    const [a,b,c,d,e,f] = orientation;
    const [x,y,z] = position;
    distance = (b*f - c*e) * x + (c*d - a*f) * y + (a*e - b*d) * z;
  }
  const meta: PacsSeriesViewerMetadata = {
    pacsId: "LOCAL_DCM", sourceMode: "HOSPITAL_UPLOADED_DICOM",
    isUploadedMultiSlice: frames > 1, sliceCount: frames, nominalSliceCount: frames,
    modality: ds.string("x00080060") ?? "OT", transferSyntaxUid: ts,
    isCompressed: ts.startsWith("1.2.840.10008.1.2.4.") || ts === "1.2.840.10008.1.2.5",
    rows, cols, pixelSpacingMm: ds.floatString("x00280030", 0) ?? 0,
    columnSpacingMm: ds.floatString("x00280030", 1) ?? 0, samplesPerPixel: samples,
    sliceThicknessMm: ds.floatString("x00180050") ?? null,
    bitsAllocated: bits, bitsStored: ds.uint16("x00280101") ?? bits,
    windowCenter: ds.floatString("x00281050", 0) ?? 0,
    windowWidth: ds.floatString("x00281051", 0) ?? 0,
    rescaleIntercept: ds.floatString("x00281052") ?? 0,
    rescaleSlope: ds.floatString("x00281053") ?? 1,
    manufacturer: ds.string("x00080070") ?? "", modelName: ds.string("x00081090") ?? "",
    protocolName: ds.string("x0008103e") || ds.string("x00181030") || "",
    imageType: ds.string("x00080008") ?? "",
  };
  // These keys stay in this function's caller and are never added to viewer metadata or requests.
  const owner = JSON.stringify([study, series, ds.string("x00100020"), ds.string("x00100021"),
    rows, cols, samples, bits, meta.modality, /\bMOSAIC\b/i.test(meta.imageType)]);
  return {file, meta, sop, owner, frames, bytes, distance, orientation: orientation?.join(","),
    instance: ds.intString("x00200013") ?? 0};
}

export async function readLocalStack(files: File[]) {
  if (!files.length || files.some(f => f.name.includes(".") && !/\.(dcm|dicom|ima)$/i.test(f.name))) {
    throw new Error("请选择同一序列的 DCM、DICOM 或 IMA 文件。");
  }
  if (files.reduce((n, f) => n + f.size, 0) > 128 * MiB) throw new Error("本地预览每组最多 128 MiB。");
  const instances: Awaited<ReturnType<typeof inspectLocalFile>>[] = [];
  const uids = new Set<string>();
  let total = 0, decoded = 0;
  for (const file of files) {
    const item = await inspectLocalFile(file);
    if (instances.length && item.owner !== instances[0].owner) {
      throw new Error("本地预览每次只能打开一个序列。多个序列请使用数据接入。");
    }
    if (uids.has(item.sop)) throw new Error("检测到重复 DICOM 实例，请去重后打开。");
    uids.add(item.sop);
    total += item.frames;
    decoded += item.frames * item.bytes;
    if (total > 16384 || decoded > 512 * MiB) throw new Error("预览帧数或解码体积超过限制，请分批打开。");
    instances.push(item);
  }
  const spatial = instances.every(i => i.distance !== null && i.orientation === instances[0].orientation);
  instances.sort((a, b) => (spatial ? Number(a.distance) - Number(b.distance) : 0)
    || a.instance - b.instance || a.file.name.localeCompare(b.file.name));
  const mid = instances[Math.floor(instances.length / 2)].meta;
  return {
    meta: {...mid, isUploadedMultiSlice: total > 1, sliceCount: total, nominalSliceCount: total},
    parts: instances.map(({file, frames}) => ({file, frames})),
  };
}
