"""Index DICOM instances by UIDs. Never infer the series or frame count from directory names."""
from __future__ import annotations

import datetime as dt
import io
import json
import math
import re
from collections import defaultdict
from pathlib import Path
import uuid

import numpy as np
import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage

from app.dicom_pathology_utils import resolve_uploaded_series_file

MAX_FRAME = 64 * 1024**2
MAX_FRAMES = 16384
MAX_DECODED_BYTES = 512 * 1024**2


def is_mosaic(meta):
    """Siemens stores multiple slice planes in different tiles of one frame."""
    return bool(re.search(r"\bMOSAIC\b", meta.get("imageType") or "", re.I))


def _first(value, fallback=None):
    if value is None:
        return fallback
    try:
        number = float(value if isinstance(value, (int, float, str)) else value[0])
        return number if math.isfinite(number) else fallback
    except (IndexError, TypeError, ValueError):
        return fallback


def _attribute(ds, index, sequence, key):
    """Enhanced CT/MR can store geometry and transforms per frame or in a shared group."""
    for group, n in (("PerFrameFunctionalGroupsSequence", index), ("SharedFunctionalGroupsSequence", 0)):
        items = ds.get(group, [])
        if n < len(items):
            seq = items[n].get(sequence, [])
            if seq and key in seq[0]:
                return seq[0].get(key)
    return ds.get(key)


def _read(raw):
    ds = pydicom.dcmread(io.BytesIO(raw), force=raw[128:132] != b"DICM")
    if "TransferSyntaxUID" not in ds.file_meta:
        implicit, little = ds.original_encoding
        ds.file_meta.TransferSyntaxUID = (pydicom.uid.ImplicitVRLittleEndian if implicit else
                                          ExplicitVRLittleEndian if little else pydicom.uid.ExplicitVRBigEndian)
    return ds


def _pixels(ds, index):
    frame = pydicom.pixels.pixel_array(ds, index=index)
    if frame.shape[:2] != (ds.Rows, ds.Columns):
        raise ValueError("DICOM 帧与图像尺寸不符")
    return frame


def _anatomy(ds):
    body = str(ds.get("BodyPartExamined") or "").strip()
    if body or ds.Modality != "CT":
        return body
    # Only infer a single region when both descriptions agree. Never copy free text.
    for tag in ("StudyDescription", "ProtocolName"):
        words = set(re.findall(r"[^\W\d_]+", str(ds.get(tag, "")).upper()))
        if not words.intersection({"CHEST", "THORAX"}) or words - {"CT", "CTA", "CTPA", "PE", "CHEST", "THORAX"}:
            return ""
    return "CHEST"


def inspect_dicom(raw, rel, remaining=MAX_DECODED_BYTES):
    try:
        ds = _read(raw)
        rows, cols = int(ds.Rows), int(ds.Columns)
        frames = int(ds.get("NumberOfFrames", 1))
        if min(rows, cols, frames) < 1 or frames > MAX_FRAMES:
            raise ValueError("DICOM 帧数或尺寸超出限制")
        if (ds.SamplesPerPixel not in (1, 3) or ds.BitsAllocated not in (8, 16, 32)
                or rows * cols * ds.SamplesPerPixel * ds.BitsAllocated // 8 > MAX_FRAME):
            raise ValueError("单帧解码超过 64 MiB 或像素格式不受支持")
        if not all(ds.get(tag) for tag in ("StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID", "Modality")):
            raise ValueError("DICOM 缺少检查、序列、实例 UID 或模态")
        decoded_bytes = rows * cols * frames * ds.SamplesPerPixel * ds.BitsAllocated // 8
        if decoded_bytes > remaining:
            raise ValueError("DICOM 批次解码总量超过 512 MiB，请分批上传")
        # Decode one frame at a time. A damaged intermediate frame must fail the upload.
        count = 0
        for frame in pydicom.pixels.iter_pixels(ds):
            count += 1
            if count > frames or frame.shape[:2] != (rows, cols):
                raise ValueError("DICOM 实际帧数或尺寸与元数据不符")
            if count == 1:
                pixel = frame
        if count != frames:
            raise ValueError("DICOM 帧不完整")
        spacing = _attribute(ds, 0, "PixelMeasuresSequence", "PixelSpacing")
        col_spacing = _first(spacing[1], 0.0) if spacing is not None and len(spacing) == 2 else 0.0
        row_spacing = _first(spacing, 0.0)
        if min(row_spacing, col_spacing) <= 0:
            row_spacing = col_spacing = 0.0
        thk = _attribute(ds, 0, "PixelMeasuresSequence", "SliceThickness")
        slope = _first(_attribute(ds, 0, "PixelValueTransformationSequence", "RescaleSlope"), 1.0)
        intercept = _first(_attribute(ds, 0, "PixelValueTransformationSequence", "RescaleIntercept"), 0.0)
        center = _first(_attribute(ds, 0, "FrameVOILUTSequence", "WindowCenter"))
        width = _first(_attribute(ds, 0, "FrameVOILUTSequence", "WindowWidth"))
        if width is None or width <= 0 or center is None:
            lo, hi = float(pixel.min()) * slope + intercept, float(pixel.max()) * slope + intercept
            center, width = (lo + hi) / 2, max(1.0, abs(hi - lo))
        pos = _attribute(ds, 0, "PlanePositionSequence", "ImagePositionPatient")
        ori = _attribute(ds, 0, "PlaneOrientationSequence", "ImageOrientationPatient")
        distance = None
        if pos is not None and ori is not None and len(pos) == 3 and len(ori) == 6:
            distance = _first(np.dot(np.cross(ori[:3], ori[3:]), pos))
        study_date = next((str(ds[k].value).strip() for k in ("StudyDate", "AcquisitionDate", "ContentDate")
                           if k in ds and ds[k].value), "")
        if study_date:
            study_date = dt.datetime.strptime(study_date[:8], "%Y%m%d").date().isoformat()
        ts = ds.file_meta.TransferSyntaxUID
        viewer = {
            "rows": rows, "cols": cols, "modality": ds.Modality, "transferSyntaxUid": str(ts),
            "isCompressed": ts.is_compressed, "pixelSpacingMm": row_spacing, "columnSpacingMm": col_spacing,
            "sliceThicknessMm": _first(thk), "bitsAllocated": int(ds.BitsAllocated),
            "bitsStored": int(ds.BitsStored), "windowCenter": center, "windowWidth": width,
            "rescaleIntercept": intercept, "rescaleSlope": slope,
            "manufacturer": str(ds.get("Manufacturer", "")), "modelName": str(ds.get("ManufacturerModelName", "")),
            "protocolName": str(ds.get("ProtocolName", "")), "imageType": str(ds.get("ImageType", "")),
            "photometricInterpretation": str(ds.PhotometricInterpretation),
            "samplesPerPixel": int(ds.SamplesPerPixel),
        }
        return {
            "rel": rel, "frames": frames, "decoded_bytes": decoded_bytes, "hdr": viewer, "uid": str(ds.SOPInstanceUID),
            "study": str(ds.StudyInstanceUID), "series": str(ds.SeriesInstanceUID),
            "patient": str(ds.get("PatientID", "")).strip(), "issuer": str(ds.get("IssuerOfPatientID", "")),
            "sex": str(ds.get("PatientSex") or "").strip(),
            "studyDescription": str(ds.get("StudyDescription") or "").strip(),
            "position": [float(v) for v in pos] if distance is not None else None,
            "orientation": [float(v) for v in ori] if distance is not None else None,
            "reference": str(ds.get("FrameOfReferenceUID", "")),
            "studyDate": study_date, "hasStudyDate": bool(ds.get("StudyDate")), "location": distance, "instance": int(ds.get("InstanceNumber") or 0),
            "desc": str(ds.get("SeriesDescription") or ds.get("ProtocolName") or ds.Modality),
            "anatomy": _anatomy(ds),
            "contrast": str(ds.get("ContrastBolusAgent") or "").strip(),
            "laterality": {"L": "LEFT", "R": "RIGHT", "B": "BILATERAL"}.get(
                str(ds.get("ImageLaterality") or ds.get("Laterality") or ""), "UNPAIRED"),
            "burned": ds.get("BurnedInAnnotation", "") != "NO",
        }
    except Exception as exc:
        if type(exc) is ValueError and str(exc).startswith(("DICOM", "单帧")):
            raise
        raise ValueError("DICOM 元数据或像素解码失败，请核对原件及传输语法") from exc


def series_groups(files):
    by_series = defaultdict(list)
    study_owner = {}
    seen = set()
    for f in files:
        owner = (f["issuer"], f["patient"], f["studyDate"])
        if study_owner.setdefault(f["study"], owner) != owner:
            raise ValueError("同一影像检查的患者或日期冲突，请分批核对")
        if f["uid"] in seen:
            raise ValueError("批次含重复的 DICOM 实例 UID，请去重后再试")
        seen.add(f["uid"])
        by_series[(f["study"], f["series"])].append(f)
    for group in by_series.values():
        total = sum(f["frames"] for f in group)
        if total > MAX_FRAMES:
            raise ValueError("单序列帧数超过上限")
        if len({tuple(f["hdr"][k] for k in ("modality", "rows", "cols", "samplesPerPixel")) for f in group}) != 1:
            raise ValueError("同一序列的图像尺寸或模态不一致，请核对原件")
        if len({is_mosaic(f["hdr"]) for f in group}) != 1:
            raise ValueError("同一序列不能混用拼接图和普通切面")
        by_distance = all(f["location"] is not None for f in group)
        group.sort(key=lambda f: (f["location"] if by_distance else 0, f["instance"], f["rel"]))
        yield group


def volume_geometry(group):
    """Only offer MPR for a regular stack with a single frame of reference, never a cine loop."""
    first = group[0]
    header = first["hdr"]
    if (len(group) < 4 or header["modality"] not in ("CT", "MR") or header["samplesPerPixel"] != 1
            or not first["reference"] or not header["pixelSpacingMm"]
            or header["rows"] * header["cols"] * len(group) > 32 * 1024**2):
        return None
    if any(is_mosaic(f["hdr"]) or f["frames"] != 1 or f["location"] is None or f["reference"] != first["reference"]
           or f["hdr"]["pixelSpacingMm"] != header["pixelSpacingMm"]
           or f["hdr"]["columnSpacingMm"] != header["columnSpacingMm"]
           or not np.allclose(f["orientation"], first["orientation"], atol=1e-5)
           for f in group):
        return None
    axes = np.asarray(first["orientation"]).reshape((2, 3))
    if not np.allclose(axes @ axes.T, np.eye(2), atol=1e-4):
        return None
    normal = np.cross(*axes)
    steps = np.diff([f["position"] for f in group], axis=0)
    spacing = float(np.median(steps @ normal))
    if spacing <= 0 or not np.allclose(steps, normal * spacing, rtol=1e-3, atol=1e-3):
        return None
    plane = ("SAGITTAL", "CORONAL", "AXIAL")[int(np.argmax(np.abs(normal)))]
    return {"sourcePlane": plane, "spacingBetweenSlices": round(spacing, 6)}


def _render_frame(ds, frame, tenant=""):
    """Build a display-only uncompressed frame. Never overwrite or export the original."""
    arr = _pixels(ds, frame)
    if tenant:
        from app.asset_events import remap_uid
        for tag in ("SOPInstanceUID","StudyInstanceUID","SeriesInstanceUID","FrameOfReferenceUID"):
            if ds.get(tag):
                setattr(ds, tag, remap_uid(str(ds.get(tag)), tenant))
        ds.pop("RescaleType", None)
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    meta.MediaStorageSOPInstanceUID = "2.25." + str(uuid.uuid5(
        uuid.NAMESPACE_OID, f"{ds.SOPInstanceUID}:display:{frame}").int)
    target = FileDataset(None, {}, file_meta=meta, preamble=b"\0"*128)
    target.SOPClassUID, target.SOPInstanceUID = meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID
    target.ImageType = ["DERIVED", "SECONDARY"]
    target.InstanceNumber = frame + 1 if int(ds.get("NumberOfFrames", 1)) > 1 else int(ds.get("InstanceNumber") or 1)
    for key in ("Rows", "Columns", "BitsAllocated", "BitsStored", "HighBit", "PixelRepresentation", "Modality",
                "PhotometricInterpretation", "SamplesPerPixel", "StudyInstanceUID", "SeriesInstanceUID",
                "FrameOfReferenceUID", "PixelAspectRatio", "SpacingBetweenSlices", "RescaleType"):
        if key in ds:
            setattr(target, key, ds.get(key))
    if arr.ndim == 3:
        target.PhotometricInterpretation = "RGB"
        target.PlanarConfiguration = 0
    for group, keys in (("PixelMeasuresSequence", ["PixelSpacing", "SliceThickness"]),
                        ("PlanePositionSequence", ["ImagePositionPatient"]),
                        ("PlaneOrientationSequence", ["ImageOrientationPatient"]),
                        ("PixelValueTransformationSequence", ["RescaleSlope", "RescaleIntercept"]),
                        ("FrameVOILUTSequence", ["WindowCenter", "WindowWidth"])):
        for key in keys:
            value = _attribute(ds, frame, group, key)
            if value is not None:
                setattr(target, key, value)
    if "GridFrameOffsetVector" in ds and "ImagePositionPatient" in target:
        pos = list(target.ImagePositionPatient)
        if list(target.get("ImageOrientationPatient", [])) == [1, 0, 0, 0, 1, 0]:
            pos[2] = float(pos[2]) + float(ds.GridFrameOffsetVector[frame])
            target.ImagePositionPatient = pos
    target.PixelData = arr.astype(arr.dtype.newbyteorder("<"), copy=False).tobytes()
    buf = io.BytesIO()
    pydicom.dcmwrite(buf, target, enforce_file_format=True)
    return buf.getvalue()


def indexed_frame(db, tid, series, index, *, uncompressed=False, preview=False):
    if not 1 <= index <= series["slice_count"]:
        raise ValueError("影像帧编号超出当前序列范围")
    for rel, count in json.loads(series["frame_index_json"]):
        if index > count:
            index -= count
            continue
        path = resolve_uploaded_series_file(db.upload_store, tid, series["batch_id"], rel, 1)
        if not path or not path.is_file():
            raise ValueError("影像原件缺失，请核对配套备份")
        raw = db.upload_store.read(path)
        if count == 1 and not preview and not uncompressed and raw[128:132] == b"DICM":
            return raw
        return _render_frame(_read(raw), index - 1, tid if preview else "")
    raise ValueError("影像帧索引不完整")
