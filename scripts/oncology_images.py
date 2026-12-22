"""Download TCIA I-SPY 1 through the public IDC mirrors, one lossless ZIP per series.

This is an offline data preparation tool. No client input controls the download hosts.
An interrupted run can be resumed. The clinical service never needs network access.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import time
import xml.etree.ElementTree as ET
import zipfile

import aiohttp
import pydicom

ROOT = Path(__file__).resolve().parents[1] / "output/oncology"
INPUT = ROOT / "sources/ispy"
MIRRORS = ("https://idc-open-data.s3.amazonaws.com/", "https://storage.googleapis.com/idc-open-data/")
UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
TAGS = ["StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID", "PatientID", "Modality",
        "InstanceNumber", "NumberOfFrames", "Rows", "Columns", "BurnedInAnnotation", "ClinicalTrialTimePointID"]


def index():
    import duckdb
    import idc_index_data

    p = Path(idc_index_data.__file__).parent / "idc_index.parquet"
    rows = duckdb.read_parquet(str(p)).filter("collection_id='ispy1'").order("SeriesInstanceUID")
    rows.write_csv(str(INPUT / "idc.csv"), header=True)


def catalog():
    ids = set((INPUT / "doiJNLP-ISPY1-full-09-26-2016.tcia").read_text()
              .split("ListOfSeriesToDownload=")[1].strip().splitlines())
    with (INPUT / "idc.csv").open(encoding="utf-8", newline="") as stream:
        rows = [r for r in csv.DictReader(stream) if r["SeriesInstanceUID"] in ids]
    if (len(rows) != 9032 or len(ids) != 9032 or {r["SeriesInstanceUID"] for r in rows} != ids
            or len({r["crdc_series_uuid"] for r in rows}) != len(rows)
            or sum(int(r["instanceCount"]) for r in rows) != 387680
            or any(not re.fullmatch(UUID, r["crdc_series_uuid"]) or r["Modality"] not in ("MR", "SEG")
                   or r["collection_id"] != "ispy1" or r["aws_bucket"] != "idc-open-data" for r in rows)):
        raise ValueError("IDC 索引与 TCIA 全集清单不一致")
    return sorted(rows, key=lambda r: (r["PatientID"], r["StudyDate"], r["SeriesNumber"], r["SeriesInstanceUID"]))


def files(root, r):
    key = r["crdc_series_uuid"]
    dest = root / key[:2] / key
    return dest.with_suffix(".zip"), dest.with_suffix(".json")


def package(folder, row, pairs):
    file, sidecar = files(folder, row)
    file.parent.mkdir(exist_ok=True, parents=True)
    records = []
    seen = set()
    phases = set()
    for key, raw in pairs:
        ds = pydicom.dcmread(io.BytesIO(raw), stop_before_pixels=True, specific_tags=TAGS)
        if any(str(getattr(ds, tag)) != row[tag] for tag in ("PatientID", "StudyInstanceUID", "SeriesInstanceUID", "Modality")):
            raise ValueError("DICOM 身份与 IDC 目录不一致")
        if ds.SOPInstanceUID in seen or not ds.Rows or not ds.Columns:
            raise ValueError("实例重复或缺少尺寸")
        phases.add(str(ds.get("ClinicalTrialTimePointID", "")).strip())
        seen.add(ds.SOPInstanceUID)
        records.append((int(ds.get("InstanceNumber") or 0), key, int(ds.get("NumberOfFrames") or 1),
                        int(ds.Rows), int(ds.Columns), str(ds.get("BurnedInAnnotation", "")), raw))
    records.sort()
    tmp = file.with_suffix(".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for n, rec in enumerate(records):
            archive.writestr(f"{n:04}.dcm", rec[-1])
    with tmp.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    meta = dict(sha256=sha, compressed=tmp.stat().st_size, size=sum(len(r[-1]) for r in records),
                phases=sorted(phases), instances=len(records), frames=sum(r[2] for r in records), rows=records[0][3], cols=records[0][4],
                burnedIn=sorted(set(r[5] for r in records)), series=row["SeriesInstanceUID"])
    if meta["size"] != round(float(row["series_size_MB"]) * 1_000_000):
        raise ValueError("序列文件总字节数与 IDC 不一致")
    tmp.replace(file)
    marker = sidecar.with_suffix(".json.part")
    marker.write_text(json.dumps(meta, sort_keys=True))
    marker.replace(sidecar)
    return meta


def cached(folder, row, verify):
    p, marker = files(folder, row)
    if not (p.is_file() and marker.is_file()):
        return None
    data = json.loads(marker.read_text())
    if (data["series"] != row["SeriesInstanceUID"] or p.stat().st_size != data["compressed"]
            or data["instances"] != int(row["instanceCount"])):
        raise ValueError("本地序列缓存不完整")
    if "phases" not in data:
        with zipfile.ZipFile(p) as archive:
            data["phases"] = sorted({str(pydicom.dcmread(io.BytesIO(archive.read(name)), stop_before_pixels=True,
                                      specific_tags=TAGS).get("ClinicalTrialTimePointID", "")).strip()
                                     for name in archive.namelist()})
        tmp = marker.with_suffix(".json.part")
        tmp.write_text(json.dumps(data, sort_keys=True))
        tmp.replace(marker)
    if verify:
        with p.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != data["sha256"]:
                raise ValueError("本地序列摘要不匹配")
        with zipfile.ZipFile(p) as archive:
            if len(archive.infolist()) != data["instances"] or archive.testzip() is not None:
                raise ValueError("ZIP 校验失败")
    return data


async def part(session, limit, key, size, start=0, total=None):
    headers = {} if total is None else {"Range": f"bytes={start}-{start + size - 1}"}
    for attempt in range(8):
        try:
            async with limit, session.get(MIRRORS[attempt % 2] + key, headers=headers, allow_redirects=False) as res:
                res.raise_for_status()
                if total is not None:
                    expected = f"bytes {start}-{start + size - 1}/{total}"
                    if res.status != 206 or res.headers.get("Content-Range") != expected:
                        raise ValueError("影像分片范围不符")
                elif res.status != 200:
                    raise ValueError("影像响应状态异常")
                if (res.content_length or 0) > (size or 2**20):
                    raise ValueError("对象响应长度异常")
                data = await res.read()
                if size is not None and len(data) != size:
                    raise ValueError("对象长度不符")
                return data
        except (asyncio.TimeoutError, aiohttp.ClientError, ValueError):
            if attempt == 7:
                raise
            await asyncio.sleep(min(0.5 * 2**attempt, 12))


async def fetch(session, limit, key, size=None, digest=None):
    chunk = 512 * 1024
    if size is not None and size > 2 * chunk:
        data = b"".join(await asyncio.gather(*(part(session, limit, key, min(chunk, size-pos), pos, size)
                                               for pos in range(0, size, chunk))))
    else:
        data = await part(session, limit, key, size)
    if digest is not None and hashlib.md5(data, usedforsecurity=False).hexdigest() != digest:
        raise ValueError("完整对象与 IDC ETag 不符")
    return data


async def series(session, limit, folder, row):
    prefix = row["crdc_series_uuid"]
    raw = await fetch(session, limit, "?prefix=" + prefix + "%2F")
    xml = ET.fromstring(raw)
    items = [(v.findtext("{*}Key"), int(v.findtext("{*}Size")), v.findtext("{*}ETag").strip('"'))
             for v in xml.findall("{*}Contents")]
    if (len(items) != int(row["instanceCount"]) or len({t[0] for t in items}) != len(items)
            or xml.findtext("{*}IsTruncated") != "false"
            or any(not re.fullmatch(prefix + "/" + UUID + r"\.dcm", k) or not 0 < s <= 32*1024**2
                   or not re.fullmatch("[0-9a-f]{32}", d) for k, s, d in items)):
        raise ValueError("IDC 对象列表与索引不一致")
    parts = await asyncio.gather(*(fetch(session, limit, *i) for i in items))
    return await asyncio.to_thread(package, folder, row, zip([i[0] for i in items], parts))


async def run(args):
    records = catalog()
    if args.reverse:
        records.reverse()
    records = records[args.offset:][:args.limit]
    folder = args.folder
    folder.mkdir(mode=0o700, exist_ok=True, parents=True)
    queue = asyncio.Queue()
    for row in records:
        queue.put_nowait(row)
    sem = asyncio.Semaphore(args.connections)
    done = count = size = packed = downloaded = 0
    failed = []
    start = time.monotonic()
    timeout = aiohttp.ClientTimeout(total=50, sock_connect=12, sock_read=26)
    connector = aiohttp.TCPConnector(limit=args.connections, ttl_dns_cache=360, keepalive_timeout=40)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector, auto_decompress=False) as session:
        async def worker():
            nonlocal done, count, size, packed, downloaded
            while not queue.empty():
                row = queue.get_nowait()
                try:
                    meta = await asyncio.to_thread(cached, folder, row, args.verify)
                    if not meta:
                        if args.offline:
                            raise FileNotFoundError("缺少序列")
                        if shutil.disk_usage(folder).free < args.reserve * 1024**3:
                            raise OSError("达到磁盘预留空间，停止下载")
                        meta = await series(session, sem, folder, row)
                        downloaded += meta["size"]
                except OSError as exc:
                    if not isinstance(exc, (FileNotFoundError, aiohttp.ClientError, TimeoutError)):
                        raise
                    failed.append(row["crdc_series_uuid"])
                    print("FAIL", failed[-1], type(exc).__name__, str(exc)[:155], flush=True)
                    continue
                except Exception as exc:
                    failed.append(row["crdc_series_uuid"])
                    print("FAIL", failed[-1], type(exc).__name__, str(exc)[:155], flush=True)
                    continue
                done += 1
                count += meta["instances"]
                size += meta["size"]
                packed += meta["compressed"]
                if done <= 8 or done % 20 == 0 or done == len(records):
                    print(time.strftime("%H:%M:%S"), done, "/", len(records), "series", count, "instances",
                          round(size / 1e9, 3), "GB", round(packed / 1e9, 3), "GB ZIP",
                          round(downloaded / (time.monotonic()-start) / 1e6, 2), "MB/s", flush=True)
        if args.workers < 1 or args.connections < 1:
            raise ValueError("并行度必须为正数")
        await asyncio.gather(*(worker() for _ in range(args.workers)))
    if failed:
        raise SystemExit(f"仍有 {len(failed)} 个序列未完整校验，修复后复跑")
    print(json.dumps(dict(series=done, instances=count, rawBytes=size, zipBytes=packed)))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "ispy-series")
    parser.add_argument("--index", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--connections", type=int, default=32)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--reserve", type=int, default=12)
    parser.add_argument("--reverse", action="store_true", help="Process last series first")
    parser.add_argument("--prefer-gcs", action="store_true", help="Start with the NCI Google mirror")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    if args.prefer_gcs:
        MIRRORS = MIRRORS[::-1]
    if args.index:
        index()
    asyncio.run(run(args))
