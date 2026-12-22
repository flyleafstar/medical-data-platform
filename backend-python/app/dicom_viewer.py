"""Read-only DICOM metadata and original frame access."""
from __future__ import annotations

import json
from typing import Any

from app.db import ResearchDatabase
from app.dicom_pathology_utils import (
    build_dicom_part10_bytes,
    parse_dicom_part10_pixels,
    read_dicom_header_summary,
    resolve_builtin_clinical_sample_dicom,
    resolve_uploaded_series_file,
)


def get_or_build_series_dicom_bytes(
    db: ResearchDatabase,
    tenant_id: str,
    pacs_row: Any,
    slice_index: int = 112,
    for_backend_hu_algo: bool = False,
) -> bytes:
    """优先直读医院本地上传的真实 .dcm 原片（含未压缩及 JPEG-Lossless/JPEG2000 压缩原片）；无上传目录时对阅片端优先返回内置 512×400 真实脱敏临床 CT/MR 原片."""
    if pacs_row:
        if pacs_row["frame_index_json"] != "[]":
            from app.dicom_input import indexed_frame
            return indexed_frame(db, tenant_id, pacs_row, slice_index, uncompressed=for_backend_hu_algo)
        uploaded = resolve_uploaded_series_file(
            db.upload_store,
            tenant_id,
            pacs_row["batch_id"],
            pacs_row["storage_rel_path"],
            slice_index,
        )
        if uploaded and uploaded.suffix.lower() in (".dcm", ".dicom", ".ima"):
            raw = db.upload_store.read(uploaded)
            if not for_backend_hu_algo:
                return raw
            parsed_up = parse_dicom_part10_pixels(raw)
            if parsed_up and not parsed_up.get("isEncapsulated") and parsed_up.get("huPixels"):
                return raw

        if pacs_row["batch_id"] != "BATCH_SEED_001":
            raise ValueError("找不到所选序列的可用原始影像，未使用示例影像替代")
        if not for_backend_hu_algo:
            sample_clinical = resolve_builtin_clinical_sample_dicom(pacs_row["modality"])
            if sample_clinical is not None:
                return sample_clinical

        return build_dicom_part10_bytes(
            study_uid=pacs_row["study_uid"],
            series_uid=pacs_row["series_uid"],
            person_id=pacs_row["pacs_id"],
            modality=pacs_row["modality"],
            series_desc=pacs_row["raw_series_desc"] or pacs_row["std_protocol_name"],
            body_part=pacs_row["body_part"],
            laterality=pacs_row["laterality"],
            slice_index=slice_index,
            total_slices=max(1, int(pacs_row["slice_count"] or 1)),
            slice_thickness_mm=float(pacs_row["slice_thickness_mm"] or 1.0),
            rows=160,
            cols=160,
        )
    raise ValueError("未找到所选影像序列")


def get_pacs_series_viewer_metadata(
    db: ResearchDatabase,
    tenant_id: str,
    pacs_id: str,
) -> dict[str, Any]:
    """返回 PACS 序列的真实 DICOM 影像头信息，供前端 Cornerstone3D WebGL 引擎构建多帧 Stack 与 3D MPR."""
    with db.session() as conn:
        p_row = conn.execute(
            "SELECT * FROM raw_pacs_series WHERE tenant_id = ? AND pacs_id = ?",
            (tenant_id, pacs_id),
        ).fetchone()
    if not p_row:
        raise ValueError(f"影像序列不存在: {pacs_id}")

    slice_cnt = max(1, int(p_row["slice_count"] or 1))
    if p_row["viewer_json"] != "{}":
        return {
            **json.loads(p_row["viewer_json"]), "pacsId": pacs_id, "sourceMode": "HOSPITAL_UPLOADED_DICOM",
            "isUploadedMultiSlice": slice_cnt > 1, "sliceCount": slice_cnt, "nominalSliceCount": slice_cnt,
        }
    mid_slice = max(1, slice_cnt // 2)
    uploaded = resolve_uploaded_series_file(
        db.upload_store, tenant_id, p_row["batch_id"], p_row["storage_rel_path"], mid_slice
    )
    is_uploaded_real = bool(uploaded and uploaded.is_file())
    if is_uploaded_real and uploaded is not None:
        head_bytes = db.upload_store.read(uploaded)[:16384]
        source_mode = "HOSPITAL_UPLOADED_DICOM"
    else:
        if p_row["batch_id"] != "BATCH_SEED_001":
            raise ValueError("影像文件缺失，请重新上传对应序列")
        builtin = resolve_builtin_clinical_sample_dicom(p_row["modality"])
        if builtin is not None:
            head_bytes = builtin[:16384]
            source_mode = "BUILTIN_CLINICAL_SAMPLE_DICOM"
            # 内置临床单帧样本将有效可滚动帧设为 1，避免重复请求同一帧
        else:
            head_bytes = build_dicom_part10_bytes(modality=p_row["modality"], slice_index=1)[:16384]
            source_mode = "SYNTHETIC_FALLBACK"

    hdr = read_dicom_header_summary(head_bytes) or {}
    return {
        "pacsId": pacs_id,
        "sourceMode": source_mode,
        "isUploadedMultiSlice": is_uploaded_real,
        "sliceCount": slice_cnt if is_uploaded_real else (1 if source_mode == "BUILTIN_CLINICAL_SAMPLE_DICOM" else slice_cnt),
        "nominalSliceCount": slice_cnt,
        "modality": hdr.get("modality") or p_row["modality"],
        "transferSyntaxUid": hdr.get("transferSyntaxUid") or "1.2.840.10008.1.2.1",
        "isCompressed": bool(hdr.get("isCompressed", False)),
        "rows": hdr.get("rows") or 512,
        "cols": hdr.get("cols") or 512,
        "pixelSpacingMm": round(float(hdr.get("pixelSpacingMm") or 0.80), 4),
        "sliceThicknessMm": hdr.get("sliceThicknessMm") or p_row["slice_thickness_mm"],
        "bitsAllocated": hdr.get("bitsAllocated") or 16,
        "bitsStored": hdr.get("bitsStored") or 12,
        "windowCenter": hdr.get("windowCenter") if hdr.get("windowCenter") is not None else -550.0,
        "windowWidth": hdr.get("windowWidth") if hdr.get("windowWidth") is not None else 1200.0,
        "rescaleIntercept": hdr.get("rescaleIntercept") if hdr.get("rescaleIntercept") is not None else -1024.0,
        "rescaleSlope": hdr.get("rescaleSlope") if hdr.get("rescaleSlope") is not None else 1.0,
        "manufacturer": hdr.get("manufacturer") or "",
        "modelName": hdr.get("modelName") or "",
        "protocolName": hdr.get("protocolName") or p_row["std_protocol_name"],
        "imageType": hdr.get("imageType") or "",
    }
