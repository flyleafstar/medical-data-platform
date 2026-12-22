"""Validate every local I-SPY 1 DICOM and decode all frames before registering it in the platform."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import warnings
import zipfile

import pydicom
from oncology_images import ROOT, catalog, files


def verify(job):
    row, folder, force = job
    zip_path, marker = files(folder, row)
    check = zip_path.with_suffix(".check")
    meta = json.loads(marker.read_text())
    with zip_path.open("rb") as f:
        zip_hash = hashlib.file_digest(f, "sha256").hexdigest()
    if zip_hash != meta["sha256"] or zip_path.stat().st_size != meta["compressed"]:
        raise ValueError("ZIP 长度或摘要不符")
    if not force and check.is_file():
        report = json.loads(check.read_text())
        if report.get("zip") == zip_hash and report.get("schema") == 3:
            return report
    raw_hashes = bytearray()
    seen = set()
    phases = set()
    sex = set()
    burned = set()
    planes = []
    frames = total = 0
    nums = []
    with zipfile.ZipFile(zip_path) as z, warnings.catch_warnings(record=True) as messages:
        warnings.simplefilter("once")
        members = z.infolist()
        if len(members) != int(row["instanceCount"]):
            raise ValueError("实例文件计数与 IDC 不符")
        for index, member in enumerate(members):
            if member.filename != f"{index:04}.dcm" or not 0 < member.file_size <= 32*1024**2:
                raise ValueError("实例目录异常")
            raw = z.read(member)
            raw_hashes.extend(hashlib.sha256(raw).digest())
            total += len(raw)
            ds = pydicom.dcmread(io.BytesIO(raw))
            if any(str(getattr(ds, k)) != row[k] for k in ("PatientID", "StudyInstanceUID", "SeriesInstanceUID", "Modality")):
                raise ValueError("患者、检查或序列不符")
            if not ds.SOPInstanceUID or ds.SOPInstanceUID in seen:
                raise ValueError("实例编号缺失或重复")
            seen.add(ds.SOPInstanceUID)
            phases.add(str(ds.get("ClinicalTrialTimePointID","")).strip())
            value = str(ds.get("PatientSex", "")).strip().upper()
            if value:
                sex.add(value if value in {"F", "M"} else "UNKNOWN")
            burned.add(str(ds.get("BurnedInAnnotation", "")).strip().upper())
            nums.append(int(ds.get("InstanceNumber") or 0))
            count = int(ds.get("NumberOfFrames") or 1)
            channels = int(ds.SamplesPerPixel)
            if channels not in (1, 3) or (channels == 3 and (ds.PhotometricInterpretation != "RGB" or ds.BitsAllocated != 8)):
                raise ValueError("未支持的像素颜色或位深")
            pixels = ds.pixel_array
            expected = ((count,) if count > 1 else ()) + (ds.Rows, ds.Columns) + ((3,) if channels == 3 else ())
            if pixels.shape != expected or pixels.size != count * ds.Rows * ds.Columns * channels:
                raise ValueError("像素解码尺寸与帧数不符")
            planes.append([ds.Rows, ds.Columns, count, channels])
            frames += count
    for warning in messages:
        if "Unknown encoding" not in str(warning.message):
            warnings.warn(warning.message)
    if (total != round(float(row["series_size_MB"]) * 1e6) or frames != meta["frames"]
            or planes[0][:2] != [meta["rows"], meta["cols"]] or nums != sorted(nums)
            or sorted(phases) != meta["phases"]):
        raise ValueError("实例核验汇总与接入清单不符")
    report = {"schema": 3, "zip": zip_hash, "hashes": raw_hashes.hex(), "frames": frames,
              "sex": sorted(sex), "burnedInUnknown": burned != {"NO"}, "burnedInYes": "YES" in burned,
              "planes": planes, "variableSizes": len({tuple(p[:2]) for p in planes}) > 1,
              "rgbFrames": sum(p[2] for p in planes if p[3] == 3),
              "charsetWarning": any("Unknown encoding" in str(w.message) for w in messages),
              "instances": len(seen), "rawBytes": total, "repeatedNumbers": len(set(nums)) != len(nums),
              "phase": sorted(phases), "content": hashlib.sha256(raw_hashes).hexdigest()}
    tmp = check.with_suffix(".check.part")
    tmp.write_text(json.dumps(report))
    tmp.replace(check)
    return report


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT/"ispy-series")
    parser.add_argument("--available", action="store_true", help="只预检已下载部分，不生成全库通过报告")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    rows = catalog()
    if args.available:
        rows = [r for r in rows if files(args.folder, r)[1].is_file()]
    totals = Counter()
    errors = []
    combined = hashlib.sha256()
    with ProcessPoolExecutor(args.workers) as pool:
        work = [(r, pool.submit(verify, (r, args.folder, args.force))) for r in rows]
        for n, (r, task) in enumerate(work, 1):
            try:
                data = task.result()
            except Exception as exc:
                print("FAIL", r["crdc_series_uuid"], type(exc).__name__, str(exc)[:180], flush=True)
                errors.append(r["crdc_series_uuid"])
                continue
            for key in ("instances", "frames", "rawBytes", "repeatedNumbers", "variableSizes", "rgbFrames",
                        "charsetWarning", "burnedInUnknown", "burnedInYes"):
                totals[key] += data[key]
            totals[r["Modality"]] += 1
            combined.update(bytes.fromhex(data["content"]))
            if n % 250 == 0:
                print(n, "/", len(rows), totals["instances"], "verified DICOM", flush=True)
    if errors:
        raise SystemExit(f"{len(errors)} 个序列校验失败")
    report = dict(totals, series=len(rows), hash=combined.hexdigest(), complete=not args.available)
    if not args.available:
        if (len(rows), totals["instances"], totals["rawBytes"]) != (9032, 387680, 78359503950):
            raise ValueError("全库计数未通过")
        (ROOT / "reports").mkdir(parents=True, exist_ok=True)
        (ROOT / "reports/pixels.json").write_text(json.dumps(report,indent=2)+"\n")
    print(report)


if __name__ == "__main__":
    main()
