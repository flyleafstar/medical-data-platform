"""Join TCIA and IDC by exact public study/series IDs. No date-based matching."""
from __future__ import annotations

import csv
from bisect import bisect_left
from collections import Counter, defaultdict
import hashlib
import io
import json
import os
from pathlib import Path
import re
import uuid
import zipfile

import numpy as np
import openpyxl
from PIL import Image
import pydicom

from app.oncology_msk import band, packed
from app.oncology_schema import PHASES, partitions

CLINICAL = "I-SPY-1-All-Patient-Clinical-and-Outcome-Data.xlsx"
DIGEST = "doiJNLP-ISPY1-full-09-26-2016-nbia-digest-1.xlsx"
SERIES_LIST = "doiJNLP-ISPY1-full-09-26-2016.tcia"

INDEX_DIGEST = "b9a26202976c65dae95dd217ad7dcf8ba6962dd30484241b08f386f427c2b173"
MEASUREMENTS = ("MRI LD Baseline", "MRI LD 1-3dAC", "MRI LD InterReg", "MRI LD PreSurg")
IDENTIFIERS = ["PatientID", "StudyInstanceUID", "SeriesInstanceUID", "Modality",
               "ClinicalTrialTimePointID", "Rows", "Columns", "NumberOfFrames", "SamplesPerPixel"]


def clinical_tables(path):
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    def keyed(sheet):
        iterator = iter(book[sheet].values)
        columns = next(iterator)
        result = {}
        for row in iterator:
            if not any(v is not None for v in row):
                continue
            item = dict(zip(columns, row))
            key = int(item["SUBJECTID"])
            if key in result:
                raise ValueError("临床表内患者重复")
            result[key] = item
        return result
    try:
        return keyed("TCIA Patient Clinical Subset"), keyed("TCIA Outcomes Subset")
    finally:
        book.close()


def site_index(root):
    ids = set((root / SERIES_LIST).read_text().split("ListOfSeriesToDownload=")[1].strip().splitlines())
    with (root / "idc.csv").open(encoding="utf-8", newline="") as stream:
        entries = {r["SeriesInstanceUID"]: (r["crdc_series_uuid"], round(float(r["series_size_MB"])*1e6))
                   for r in csv.DictReader(stream) if r["SeriesInstanceUID"] in ids}
    text = "".join(f"{key}\t{archive}\t{size}\n" for key, (archive, size) in sorted(entries.items()))
    if set(entries) != ids or hashlib.sha256(text.encode()).hexdigest() != INDEX_DIGEST:
        raise ValueError("NCI IDC 目录版本不符，请重新生成固定版本的索引")
    return entries


def cache_path(folder: Path, key: str):
    if not re.fullmatch("[a-f0-9-]{36}", key):
        raise ValueError("影像索引无效")
    return folder / key[:2] / (key + ".zip")


def preparation(root: Path, folder: Path):
    """Count expected archive pairs and check files without opening any image or returning identifiers."""
    status = {"index": False, "expected": 9032, "downloaded": 0, "checked": 0}
    if not (root / "idc.csv").is_file() or not (root / SERIES_LIST).is_file():
        return status
    try:
        index = site_index(root)
    except (KeyError, IndexError, ValueError, OSError, csv.Error):
        return status
    status["index"] = True
    groups = defaultdict(list)
    for key, _ in index.values():
        groups[key[:2]].append(key)
    for prefix, keys in groups.items():
        path = folder / prefix
        if not path.is_dir() or path.is_symlink():
            continue
        with os.scandir(path) as entries:
            files = {e.name for e in entries if e.is_file(follow_symlinks=False)}
        pairs = [key for key in keys if key + ".zip" in files and key + ".json" in files]
        status["downloaded"] += len(pairs)
        status["checked"] += sum(key + ".check" in files for key in pairs)
    return status


def digest(path: Path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def frame_layout(planes, meta):
    """First frame is the default. Retain exceptions and multiframe offsets without changing pixels."""
    if (not isinstance(planes, list) or len(planes) != meta["instances"] or not planes
            or any(not isinstance(p, list) or len(p) != 4 or any(type(n) is not int or n < 1 for n in p)
                   or p[3] not in (1, 3) or max(p[:3]) > 65535 for p in planes)
            or planes[0][:2] != [meta["rows"], meta["cols"]] or sum(p[2] for p in planes) != meta["frames"]):
        raise ValueError("影像实例尺寸、颜色或帧数不一致")
    sizes, rgb, ends = {}, [], []
    start = 0
    for rows, cols, count, channels in planes:
        end = start + count
        if [rows, cols] != planes[0][:2]:
            sizes.update({str(i): [rows, cols] for i in range(start + 1, end + 1)})
        if channels == 3:
            rgb.extend(range(start + 1, end + 1))
        ends.append(end)
        start = end
    layout = {}
    if sizes:
        layout["frameSizes"] = sizes
    if rgb:
        layout["rgbFrames"] = rgb
    if len(planes) > 1 and len(planes) != meta["frames"]:
        layout["ends"] = ends
    return layout


def frame_info(row, frame):
    if type(frame) is not int or not 1 <= frame <= row["frames"]:
        raise ValueError("影像帧号越界")
    layout = json.loads(row["layout"])
    ends = layout.get("ends", [])
    if ends:
        position = bisect_left(ends, frame)
        offset = frame - (ends[position - 1] if position else 0) - 1
    else:
        position, offset = (0, frame-1) if row["instances"] == 1 else (frame-1, 0)
    rows, cols = layout.get("frameSizes", {}).get(str(frame), [row["rows"], row["cols"]])
    return position, offset, rows, cols, frame in layout.get("rgbFrames", [])


def series_record(folder, key, size, record):
    archive = cache_path(folder, key)
    marker = archive.with_suffix(".json")
    check = archive.with_suffix(".check")
    if not (archive.is_file() and marker.is_file() and check.is_file()):
        raise ValueError("I-SPY 1 仍有序列未下载或未校验，请先完成影像准备与校验")
    meta = json.loads(marker.read_text())
    verified = json.loads(check.read_text())
    hashes = bytes.fromhex(verified["hashes"])
    if (verified.get("schema") != 3 or verified["zip"] != meta["sha256"]
            or verified["content"] != hashlib.sha256(hashes).hexdigest()
            or verified["instances"] != meta["instances"] or verified["rawBytes"] != size
            or verified["phase"] != meta["phases"] or len(hashes) != 32 * meta["instances"]
            or verified["frames"] != meta["frames"]):
        raise ValueError("逐张影像核验记录不完整，请重新校验")
    if (meta["series"] != record["Series Instance UID"] or meta["size"] != size or
            meta["instances"] != int(record["Image Count"]) or digest(archive) != meta["sha256"]):
        raise ValueError("影像摘要或清单不符，已停止接入")
    with zipfile.ZipFile(archive) as z:
        parts = z.infolist()
        if (len(parts) != meta["instances"] or sum(f.file_size for f in parts) != size or
                any(f.file_size > 32 * 1024**2 or f.filename != f"{n:04}.dcm" for n, f in enumerate(parts))):
            raise ValueError("影像实例目录不完整")
        ds = pydicom.dcmread(io.BytesIO(z.read(parts[0])), stop_before_pixels=True, specific_tags=IDENTIFIERS)
        if (ds.PatientID != record["Patient ID"] or ds.StudyInstanceUID != record["Study Instance UID"]
                or ds.SeriesInstanceUID != meta["series"] or ds.Modality != record["Modality"]
                or ds.Rows != meta["rows"] or ds.Columns != meta["cols"]):
            raise ValueError("原片、影像序列与患者信息不一致")
        phase = str(ds.get("ClinicalTrialTimePointID", "")).strip().upper()
        phases = {p.strip().upper() for p in meta["phases"] if p.strip()}
        if len(phases) > 1 or (phase and phase not in phases):
            raise ValueError("同一序列存在不同的临床试验阶段")
        phase = next(iter(phases & set(PHASES)), "")
        layout = frame_layout(verified["planes"], meta)
        layout["sex"] = verified["sex"]
        if verified["burnedInUnknown"]:
            layout["burnedInUnknown"] = True
        if verified["burnedInYes"]:
            raise ValueError("序列声明存在烧录文字，需人工核对后再处理")
        if verified.get("charsetWarning"):
            layout["charsetWarning"] = True
        if verified["planes"][0][2:] != [int(ds.get("NumberOfFrames", 1)), ds.SamplesPerPixel]:
            raise ValueError("原片与帧索引不一致")
    return verified["content"], hashes, meta["frames"], meta["rows"], meta["cols"], phase, layout


def sequence_name(r):
    # No free-text protocol names, study dates, patient IDs, UIDs or institution fields in the viewer.
    text = str(r["Series Description"] or "").upper()
    if "CAD" in text and "VOLUME" in text:
        return "CAD 二次采集"
    if "SUMMARY SERIES" in text:
        return "汇总图"
    if r["Modality"] == "SEG":
        return ("VOI " if "VOI" in text else "") + ("乳腺组织分割" if "TISSUE" in text else "强化区域分割")
    if "SER" in text.split() or ": SER" in text:
        return "SER 图"
    for phrase, label in (("PE1", "PE1 图"), ("PE2", "PE2 图"), ("LOCAL", "定位像"), ("SCOUT", "定位像"),
                          ("DYNAMIC", "动态增强"), ("DCE", "动态增强"), ("T2", "T2"), ("T1", "T1")):
        if phrase in text:
            return label
    return "MR"


def read_series(root, folder):
    index = site_index(root)
    book = openpyxl.load_workbook(root / DIGEST, read_only=True, data_only=True)
    patients = defaultdict(lambda: defaultdict(list))
    ownership = {}
    counts = Counter()
    try:
        rows = iter(book["Metadata"].values)
        headers = next(rows)
        for row in rows:
            record = dict(zip(headers, row))
            sid, exam, pid = record["Series Instance UID"], record["Study Instance UID"], record["Patient ID"]
            if not re.fullmatch(r"ISPY1_\d+", pid) or not exam or ownership.setdefault(exam, pid) != pid:
                raise ValueError("影像检查没有唯一归属")
            if sid not in index:
                raise ValueError("影像序列重复或不存在")
            key, size = index.pop(sid)
            if size != int(record["File Size"]):
                raise ValueError("TCIA 与 IDC 文件大小不一致")
            sha, hashes, frames, height, width, phase, layout = series_record(folder, key, size, record)
            mod, n = record["Modality"], int(record["Image Count"])
            counts[mod] += 1
            counts["instances"] += n
            counts["loaded"] += bool(sha)
            counts["loadedInstances"] += n if sha else 0
            counts["frames"] += frames
            counts["variableSizes"] += bool(layout.get("frameSizes"))
            counts["rgbFrames"] += len(layout.get("rgbFrames", []))
            counts["charsetWarnings"] += int(layout.get("charsetWarning", False))
            counts["pixelReview"] += int(layout.get("burnedInUnknown", False))
            counts["rawBytes"] += size if sha else 0
            patients[int(pid.split("_")[1])][exam].append((phase, mod, sequence_name(record), n, key, sha, hashes,
                                                          frames, height, width, json.dumps(layout)))
    finally:
        book.close()
    if index or len(ownership) != 847 or len(patients) != 222 or counts["instances"] != 387680:
        raise ValueError("I-SPY 1 清单数量不符")
    counts.update({"series": counts["MR"] + counts["SEG"], "exams": len(ownership)})
    return patients, counts


def import_ispy(root, folder, conn, tid, make_ref):
    clinical_path = root / CLINICAL
    clinical, outcomes = clinical_tables(clinical_path)
    exams, counts = read_series(root, folder)
    if set(clinical) != set(outcomes) or not set(clinical) <= exams.keys():
        raise ValueError("临床和影像清单存在无法归属的患者")
    num_events = 0
    visits = Counter()
    splits = partitions({pid: {"ISPY"} for pid in exams})
    for pid, studies in exams.items():
        ref = make_ref()
        c, o = clinical.get(pid, {}), outcomes.get(pid, {})
        status = {7: "LIVING", 8: "DECEASED", 9: "LOST", None: "UNKNOWN"}[o.get("sstat")]
        profile = {"receptor": c.get("HR_HER2_STATUS"), "er": c.get("ERpos"), "pr": c.get("PgRpos"),
                   "her2": c.get("Her2MostPos"), "pcr": o.get("PCR"), "rcb": o.get("RCBClass"),
                   "rfsDays": o.get("RFS"), "rfsEvent": o.get("rfs_ind"), "survivalDays": o.get("survDtD2 (tx)")}
        issues = [] if c and o else ["NO_CLINICAL"]
        mr, pending, mr_phases = [], [], set()
        for exam, series in studies.items():
            codes = {s[0] for s in series if s[0]}
            if len(codes) > 1:
                raise ValueError("一次检查有多个阶段，不能推断时间")
            phase = next(iter(codes), "NA")
            # SEG masks are useful evidence, but cannot stand in for a verified MR acquisition.
            if any(s[1] == "MR" and s[5] for s in series):
                mr_phases.add(phase)
            exam_ref = "MR_" + uuid.uuid4().hex[:12].upper()
            mr.append([phase, exam_ref, len(series), sum(s[3] for s in series)])
            for s in series:
                pending.append((tid, ref, "SR_" + uuid.uuid4().hex[:16].upper(), exam_ref, phase, *s[1:]))
        if any(event[0] == "NA" for event in mr):
            issues.append("UNCONFIRMED_PHASE")
        if any(not s[9] for s in pending):
            raise ValueError("影像缺少核验记录，整批导入已取消")
        layouts = [json.loads(x[-1]) for x in pending]
        for field, code in (("frameSizes", "VARIABLE_SIZES"), ("rgbFrames", "RGB_CAPTURE"),
                            ("charsetWarning", "DICOM_CHARSET")):
            if any(layout.get(field) for layout in layouts):
                issues.append(code)
        if any(sum(row[0] == phase for row in mr) > 1 for phase in PHASES):
            issues.append("REPEATED_PHASE")
        # The clinical workbook has no sex column. Only use consistent nonblank DICOM values.
        sex_values = {v for layout in layouts for v in layout.get("sex", [])}
        sex = "Female" if sex_values == {"F"} else "Male" if sex_values == {"M"} else "Unknown"
        if sex == "Unknown":
            issues.append("UNCONFIRMED_SEX")
        visits["unknownSex"] += int(sex == "Unknown")
        measured = [[phase, c[field]] for phase, field in zip(PHASES, MEASUREMENTS) if c.get(field) is not None]
        if len(measured) != 4:
            issues.append("MISSING_LD")
        if profile["pcr"] not in (0, 1):
            issues.append("MISSING_PCR")
        has_followup = profile["rfsDays"] is not None and profile["rfsEvent"] in (0, 1)
        if not has_followup:
            issues.append("MISSING_RFS")
        if any(r[0] not in mr_phases for r in measured):
            issues.append("LD_WITHOUT_PHASE")
        complete = set(PHASES) <= mr_phases
        usable = len(measured) == 4 and profile["pcr"] in (0, 1) and has_followup
        visits["measurementsAndOutcome"] += usable
        visits["fourPhasePatients"] += complete
        visits["fourPhaseWithOutcome"] += complete and usable
        visits["measurements"] += len(measured)
        groups = {"mr": sorted(mr), "diameter": measured}
        if o:
            groups["pathology"] = [["POST", o.get("PCR"), o.get("RCBClass")]]
            groups["followup"] = [["FOLLOW", profile["rfsDays"], profile["rfsEvent"], profile["survivalDays"], status]]
        count = sum(map(len, groups.values()))
        num_events += count
        # Trial enrolment alone does not establish individual medication or surgery dates.
        row = (tid, ref, sex, band(c.get("age")), "", status, count, int(o.get("PCR") in (0, 1)),
               False, False, False, False, bool(o), usable, int(has_followup), complete, ",".join(issues),
               packed({"profile": profile, "events": groups, "samples": []}))
        conn.execute("INSERT INTO oncology_patients VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*row, splits[pid]))
        conn.execute("INSERT INTO oncology_members VALUES (?,?,?,?,?)",
                     (tid, ref, "ISPY", profile["receptor"] or "未提供", ""))
        conn.executemany("INSERT INTO oncology_facets VALUES (?,?,?,?)", (
            (tid, ref, field, str(int(profile[field]))) for field in ("pcr", "rfsEvent") if profile[field] in (0, 1)))
        conn.executemany("INSERT INTO oncology_series VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", pending)
    return {"patients": len(exams), "cohorts": {"ISPY": len(exams)}, "clinical": len(clinical), "events": num_events,
            "outcomes": len(outcomes), "files": {clinical_path.name: len(clinical) + len(outcomes),
            DIGEST: counts["series"], SERIES_LIST: counts["series"]},
            **counts, **visits}


def display_dicom(row, frame, pixels, photo, window):
    """Single-frame display object. Only decoded pixels and newly constructed tags leave the archive."""
    from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage, generate_uid

    def uid(*parts):
        return generate_uid(entropy_srcs=[row["tenant_id"], row["series_key"], row["checksum"], *parts])

    meta = pydicom.dataset.FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    image = pydicom.dataset.FileDataset(None, {}, file_meta=meta, preamble=bytes(128))
    image.SOPClassUID, image.SOPInstanceUID = SecondaryCaptureImageStorage, uid("frame", str(frame))
    image.StudyInstanceUID = generate_uid(entropy_srcs=[row["tenant_id"], row["exam"], "study"])
    image.SeriesInstanceUID = uid("series")
    image.InstanceNumber, image.ConversionType = frame, "WSD"
    image.ImageType = ["DERIVED", "SECONDARY"]
    image.Modality = "MR" if row["modality"] == "MR" else "OT"
    image.Rows, image.Columns = pixels.shape[:2]
    image.PhotometricInterpretation = photo
    image.SamplesPerPixel = 3 if photo == "RGB" else 1
    if photo == "RGB":
        image.PlanarConfiguration = 0
    else:
        low, high = window
        image.WindowCenter = round(float(low + high) / 2, 3)
        image.WindowWidth = max(1, round(float(high - low), 3))
    bits = pixels.dtype.itemsize * 8
    if bits not in (8, 16) or pixels.dtype.kind not in "iu":
        raise ValueError("不支持该像素编码")
    image.BitsAllocated = image.BitsStored = bits
    image.HighBit, image.PixelRepresentation = bits - 1, int(pixels.dtype.kind == "i")
    image.PixelData = pixels.astype(pixels.dtype.newbyteorder("<"), copy=False).tobytes()
    result = io.BytesIO()
    image.save_as(result, enforce_file_format=True)
    return result.getvalue()


def render_frame(folder, row, frame, *, dicom=False):
    """Only return pixels to authorized local reviewers. No embedded source tags."""
    if not row["checksum"] or not 1 <= frame <= row["frames"]:
        raise ValueError("没有可用的原片或帧号越界")
    archive = cache_path(folder, row["archive"])
    if not archive.is_file() or hashlib.sha256(row["frame_hashes"]).hexdigest() != row["checksum"]:
        raise ValueError("影像缓存丢失或摘要变化，请先按清单恢复")
    position, offset, height, width, rgb = frame_info(row, frame)
    try:
        with zipfile.ZipFile(archive) as z:
            item = z.getinfo(f"{position:04}.dcm")
            if not 0 < item.file_size <= 32 * 1024**2:
                raise ValueError("实例文件大小异常")
            raw = z.read(item)
    except (KeyError, OSError, zipfile.BadZipFile) as exc:
        raise ValueError("原片无法读取，请重新校验影像缓存") from exc
    if hashlib.sha256(raw).digest() != row["frame_hashes"][position*32:(position+1)*32]:
        raise ValueError("实例摘要与当前患者不匹配，已阻止预览")
    ds = pydicom.dcmread(io.BytesIO(raw))
    if ds.Rows != height or ds.Columns != width or ds.SamplesPerPixel != (3 if rgb else 1):
        raise ValueError("图像尺寸或颜色模式异常")
    pixels = pydicom.pixels.pixel_array(ds, index=offset)
    if pixels.shape != ((height, width, 3) if rgb else (height, width)):
        raise ValueError("图像维度异常")
    photo = ds.PhotometricInterpretation
    if rgb:
        if photo != "RGB" or ds.BitsAllocated != 8:
            raise ValueError("不是受支持的 RGB 格式")
        window = None
    elif row["modality"] == "SEG":
        pixels = (pixels != 0).astype(np.uint8) * 255
        photo, window = "MONOCHROME2", (0, 255)
    else:
        if photo not in ("MONOCHROME1", "MONOCHROME2"):
            raise ValueError("未识别的灰度图像格式")
        low, high = np.percentile(pixels, [0.5, 99.8])
        if high <= low:
            low, high = float(pixels.min()), float(pixels.max())
        window = (low, high)
    if dicom:
        return display_dicom(row, frame, pixels, photo, window)
    rendered = pixels
    if not rgb and row["modality"] != "SEG":
        rendered = np.clip((pixels.astype(np.float32) - low) * (255.0 / max(1, high - low)), 0, 255).astype(np.uint8)
        if photo == "MONOCHROME1":
            rendered = 255 - rendered
    image = io.BytesIO()
    Image.fromarray(rendered).save(image, format="PNG")
    return image.getvalue()
