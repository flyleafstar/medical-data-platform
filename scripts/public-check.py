#!/usr/bin/env python3
"""End-to-end fixture audit against an isolated pilot, never the user's running server."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

import numpy as np
from PIL import Image
import pydicom

from public_fixtures import ROOT, OUT, PACK, NEGATIVE, SRC, LAB_MAP, VISIT_MAP, prepare, records
from public_report import rows_for, write_html

SPEC = importlib.util.spec_from_file_location("smoke", ROOT / "scripts/smoke-test.py")
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)
JAR = ROOT / "backend-java/target/med-multimodal-gov-server-1.0.0-SNAPSHOT.jar"
REPORT = OUT / "reports"
REPORT.mkdir(parents=True, exist_ok=True)
DICOM_NEGATIVE = "JPEG-lossy.dcm"
APPROVE = {"decision": "APPROVE", "comment": "公开样本软件流程测试，已核对数量与范围"}


class Audit:
    def __init__(self, server):
        self.server = server
        self.password = "Public1-" + secrets.token_urlsafe(20)
        self.results = []
        self.formats = set()
        self.tid = "DOC_LUNG_COHORT"
        self.started = time.monotonic()
        admin = smoke.Client(server.base)
        admin.call("POST", "/setup", {"username": "bootstrap", "password": self.password, "displayName": "验收管理员"})
        for user, role in (("operator", "OPERATOR"), ("review_a", "REVIEWER"),
                           ("review_b", "REVIEWER"), ("viewer", "VIEWER")):
            admin.call("POST", "/users", {"username": user, "displayName": "验收 " + user,
                                          "role": role, "password": self.password})
        self.login()

    def login(self):
        for name in ("operator", "review_a", "review_b", "viewer"):
            client = smoke.Client(self.server.base)
            client.call("POST", "/auth/login", {"username": name, "password": self.password})
            setattr(self, name, client)

    def ok(self, name, **metrics):
        self.results.append(dict(test=name, **metrics))
        print("通过", name, json.dumps(metrics, ensure_ascii=False)[:240], flush=True)

    def query(self, method, path, body=None, *, client=None, **kw):
        return (client or self.operator).study(method, path, body, workspace=self.tid, **kw)

    def new(self, name):
        self.tid = self.operator.study("POST", "/workspaces", {
            "hospitalName": "公开样本验收 " + name, "withSampleCases": False,
        })["tenantId"]

    def upload(self, path, expected=200):
        entry = {"filename": path.name, "bytes": path.read_bytes(),
                 "fields": {"metadata": json.dumps({"packageName": path.name, "sourceDept": "公开软件样本"})}}
        result = self.query("POST", "/ingestion/upload", multipart=entry, expected=expected)
        if expected == 200:
            assert result["parseStatus"] == "STAGED" and result["parsedRecordCnt"] > 0, path.name
            assert len(result["manifest"]) == result["fileCount"]
            self.formats.update(entry["ext"].lstrip(".").upper() for entry in result["manifest"]
                                if entry["mappingStatus"] in ("MAPPED", "PARTIAL_MAPPED") and entry["rowCount"] > 0)
            if path.suffix.lower() == ".zip":
                self.formats.add("ZIP")
        return result

    def release(self):
        release = self.query("GET", "/release", client=self.review_a)
        assert release["canPublish"], (release["blockedRows"], release["openBlockers"])
        result = self.query("POST", "/release/publish", {
            "version": release["version"], "comment": "公开数据软件测试，已核对导入和质控结果"
        }, client=self.review_a)
        assert result["status"] == "PUBLISHED"

    def download(self, dataset, fmt):
        request = self.query("POST", "/exports", {
            "datasetId": dataset, "format": fmt, "purpose": "公开样本范围与格式验收",
            "expiresInHours": 1, "maxDownloads": 1,
        }, client=self.viewer)
        path = "/exports/" + request["id"]
        self.query("POST", path + "/download", {}, expected=403, client=self.viewer)
        for reviewer, expected in ((self.review_a, "PENDING_SECOND"), (self.review_b, "APPROVED")):
            assert self.query("POST", path + "/review", APPROVE, client=reviewer)["status"] == expected
        raw = self.query("POST", path + "/download", {}, client=self.viewer)
        assert hashlib.sha256(raw).hexdigest() == request["fileHash"], "下载摘要不匹配"
        self.query("POST", path + "/download", {}, expected=403, client=self.viewer)
        return raw

    def pilot(self):
        self.new("单院流程")
        bad = self.operator.call("POST", "/batches", multipart={
            "filename": "pilot-blank-units.csv", "bytes": (NEGATIVE / "pilot-blank-units.csv").read_bytes(),
            "fields": {"name": "空白单位验证", "purpose": "测试必填项", "domain": "LAB"},
        })
        blocked = self.operator.call("POST", "/batches/" + bad["id"] + "/process", {"mapping": LAB_MAP})
        assert blocked["issueRows"] == 2 and blocked["validRows"] == 0
        self.ok("单院空白单位阻断", blocked=2)
        batches = []
        for domain, name, mapping, expected in (("VISIT", "pilot-visits.csv", VISIT_MAP, 275),
                                                ("LAB", "pilot-labs.csv", LAB_MAP, 1000)):
            fields = {"name": "日期平移副本 " + name, "purpose": "单院流程软件验证", "domain": domain}
            receipt = self.operator.call("POST", "/batches", multipart={
                "filename": name, "bytes": (PACK / name).read_bytes(), "fields": fields,
            })
            endpoint = "/batches/" + receipt["id"]
            batch = self.operator.call("POST", endpoint + "/process", {"mapping": mapping})
            assert batch["totalRows"] == batch["validRows"] == expected, (domain, batch["validRows"])
            assert self.review_a.call("POST", endpoint + "/review", APPROVE)["status"] == "PUBLISHED"
            batches.append((receipt["id"], expected))
        for batch_id, count in batches:
            payload = {"batchId": batch_id, "workspaceId": self.tid}
            result = self.query("POST", "/bridge/import-published", payload)
            assert result["importedRows"] == count
            assert self.query("POST", "/bridge/import-published", payload)["duplicate"]
        state = self.query("GET", "/bootstrap")
        assert len(state["episodes"]) == 275
        assert sum(e["lisMetricCount"] for e in state["episodes"]) == 1000 and not state["orphanRecords"]
        assert len({ep["personId"] for ep in state["episodes"]}) == 100
        self.ok("单院 CSV 上传、映射、复核、转入与重复转入", visits=275, patients=100, labs=1000, dateOffset=-73048)

    def tables(self):
        for name in ("tables-plain.zip", "tables-gzip.zip", "tables.xls", "tables.xlsx"):
            self.new(name)
            batch = self.upload(PACK / name)
            counts = batch["ingestedCounts"]
            assert counts["visits"] == 275 and counts["labs"] == 1000
            if name.startswith("tables.xls"):
                assert batch["fileCount"] == 1 and len(batch["manifest"][0]["sheets"]) == 2
            state = self.query("GET", "/bootstrap")
            assert not state["orphanRecords"] and sum(e["lisMetricCount"] for e in state["episodes"]) == 1000
            expected = defaultdict(list)
            with (PACK / "pilot-labs.csv").open(encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    expected[row["就诊编号"]].append((row["检验名称"], float(row["检验结果"]), row["单位"]))
            for ep in state["episodes"]:
                observed = [(l["localItemName"], l["valueAsNumber"], l["unitStd"]) for l in ep["lisDetails"]]
                assert Counter(observed) == Counter(expected[ep["rawSyxh"]]), "检验未按原就诊匹配"
            self.ok(name, visits=275, labs=1000, files=batch["fileCount"])

    def mimic(self):
        self.new("原生 MIMIC-IV")
        # This independent reader uses the original identifiers, not the adapter's output.
        admissions = {r["hadm_id"]: r["subject_id"] for r in records("admissions")}
        expected = Counter()
        missing, total = 0, 0
        for row in records("labevents"):
            total += 1
            if not row["hadm_id"]:
                missing += 1
                continue
            assert admissions[row["hadm_id"]] == row["subject_id"]
            expected[(row["hadm_id"], row["itemid"], row["valueuom"],
                      float(row["valuenum"]) if row["valuenum"] else None)] += 1
        assert (len(admissions), total, missing, expected.total()) == (275, 107727, 28420, 79307)
        batch = self.upload(PACK / "mimic-hosp.zip")
        assert batch["fileCount"] == 7
        assert batch["mimic"] == dict(admissions=275, labRows=total, linkedLabs=expected.total(),
                                      noAdmissionId=missing, unmatchedVisit=0)
        self.upload(PACK / "mimic-hosp.zip", expected=400)
        self.upload(SRC / "mimic/hosp/labevents.csv.gz", expected=400)
        self.ok("整包和单独检验表重复上传均拒绝", rejected=2)
        state = self.query("GET", "/bootstrap")
        assert not state["orphanRecords"] and len(state["episodes"]) == 275
        subjects, code_to_hadm = defaultdict(set), {}
        seen = Counter()
        for episode in state["episodes"]:
            hadm = episode["rawSyxh"].removeprefix("MIMIC_H_")
            subjects[admissions[hadm]].add(episode["personId"])
            code_to_hadm[episode["episodeId"]] = hadm
            for lab in episode["lisDetails"]:
                seen[(hadm, lab["localCode"], lab["unitStd"], lab["valueAsNumber"])] += 1
        assert len(subjects) == 100 and all(len(ids) == 1 for ids in subjects.values())
        assert len(set.union(*subjects.values())) == 100 and seen == expected
        del state, seen
        self.ok("MIMIC-IV 原始七表与逐项匹配核对", patients=100, **batch["mimic"])
        data = self.query("POST", "/datasets", {"name": "公开原表逐项核对", "versionTag": "v1"})
        assert len(data["episodeIds"]) == 275
        self.release()
        binary = self.download(data["datasetId"], "zip")
        with ZipFile(io.BytesIO(binary)) as z:
            assert z.testzip() is None
            lines = z.read("episodes.jsonl").splitlines()
            assert len(lines) == 275
            split = defaultdict(set)
            out = Counter()
            for line in lines:
                record = json.loads(line)
                assert b"MIMIC_H_" not in line and b"MIMIC_P_" not in line
                hadm = code_to_hadm[record["episode_id"]]
                split[admissions[hadm]].add(record["split"])
                for lab in record["lis_measurements"]:
                    out[(hadm, lab["localCode"], lab["unitStd"], lab["valueAsNumber"])] += 1
            assert out == expected and len(split) == 100 and all(len(s) == 1 for s in split.values())
        self.ok("双审下载后逐项核对与患者级拆分", admissions=len(lines), labs=out.total(), crossedPatients=0,
                zipBytes=len(binary))

    def check_dicom(self, path, batch, upload_name):
        ds = pydicom.dcmread(path)
        frames = int(ds.get("NumberOfFrames", 1))
        counts = batch["ingestedCounts"]
        assert (counts["visits"], counts["pacsSeries"], counts["frames"]) == (0, 1, frames)
        base = "/pacs/series/" + batch["batchId"] + "_DCM01"
        meta = self.query("GET", base + "/metadata")
        assert (meta["rows"], meta["cols"], meta["sliceCount"]) == (ds.Rows, ds.Columns, frames)
        assert meta["modality"] == ds.Modality and meta["transferSyntaxUid"] == ds.file_meta.TransferSyntaxUID
        if upload_name == "siemens-mr.IMA":
            assert "MOSAIC" in ds.ImageType and "MOSAIC" in meta["imageType"]
            assert ds.Manufacturer == "SIEMENS" and (ds.Columns, ds.Rows, frames) == (720, 720, 1)
            assert meta["volumeGeometry"] is None
        source = ds.pixel_array
        for n in range(frames):
            raw = self.query("GET", base + "/dicom?slice=" + str(n + 1))
            if frames == 1:
                assert raw == path.read_bytes()
            decoded = pydicom.dcmread(io.BytesIO(raw)).pixel_array
            expected = source[n] if frames > 1 else source
            assert np.array_equal(decoded, expected), (path.name, n + 1)
            view = self.query("GET", base + "/preview?slice=" + str(n + 1))
            shown = pydicom.dcmread(io.BytesIO(view))
            assert np.array_equal(shown.pixel_array, expected), (path.name, n + 1)
            assert shown.StudyInstanceUID != ds.StudyInstanceUID and shown.SeriesInstanceUID != ds.SeriesInstanceUID
            assert not any(k in shown for k in ("PatientID","PatientName","StudyDate","InstitutionName","DeviceSerialNumber"))
            assert not any(tag.is_private for tag in shown.keys())
        self.query("GET", base + "/dicom?slice=" + str(frames + 1), expected=400)
        self.ok(upload_name, modality=str(ds.Modality), columns=ds.Columns, rows=ds.Rows, frames=frames,
                syntax=str(ds.file_meta.TransferSyntaxUID))
        return frames

    def check_slide(self, path, batch):
        import openslide
        from openslide.deepzoom import DeepZoomGenerator
        base = "/pathology/slides/" + batch["batchId"] + "_SLIDE01"
        raw = self.query("GET", base + "/image")
        if path.suffix == ".svg":
            assert raw == path.read_bytes()
            self.ok(path.name, mode="SVG")
            return
        image = Image.open(io.BytesIO(raw))
        assert image.format == "PNG"
        if path.suffix not in (".svs", ".ndpi"):
            import tifffile
            # Read each page independently, including 16-bit grey and separate floating RGB channels.
            count = batch["ingestedCounts"]["slides"]
            if path.name == "multipage_rgb.tif":
                rgb = tifffile.imread(path)
                assert len(rgb) == count == 2
            else:
                original = Image.open(path)
                assert count == getattr(original, "n_frames", 1)
            for i in range(count):
                if i:
                    url = "/pathology/slides/" + batch["batchId"] + f"_SLIDE{i+1:02d}/image"
                    image = Image.open(io.BytesIO(self.query("GET", url)))
                if path.name == "multipage_rgb.tif":
                    expected = np.round(rgb[i].transpose(1, 2, 0) * 255).astype(np.uint8)
                else:
                    original.seek(i)
                    expected = np.asarray(original if original.mode.startswith("I;16") else original.convert("RGB"))
                assert np.array_equal(expected, np.asarray(image)), (path.name, i + 1, image.mode)
            self.ok(path.name, size=image.size, pages=count, pixelType=str(expected.dtype))
            return
        with openslide.OpenSlide(path) as slide:
            w, h = slide.dimensions
            grid = DeepZoomGenerator(slide, tile_size=512, overlap=0)
            levels = sorted({0, max(0, grid.level_count - 4), grid.level_count - 1})
            for level in levels:
                nx, ny = grid.level_tiles[level]
                coords = (nx // 2, ny // 2)
                expected = np.asarray(grid.get_tile(level, coords))
                tile = self.query("GET", f"{base}/tiles/{level}/{coords[0]}/{coords[1]}")
                assert np.array_equal(np.asarray(Image.open(io.BytesIO(tile))), expected)
            self.query("GET", f"{base}/tiles/{grid.level_count}/0/0", expected=400)
            self.ok(path.name, dimensions=slide.dimensions, nativeLevels=slide.level_count,
                    zoomLevels=grid.level_count, tilesCompared=len(levels))

    def media(self):
        self.new("文书影像病理")
        for path in (SRC / "dicom" / DICOM_NEGATIVE, SRC / "docs/CCD.xml", NEGATIVE / "invalid.pdf"):
            self.upload(path, expected=400)
        state = self.query("GET", "/bootstrap")
        assert not state["episodes"] and not state["importBatches"]
        self.ok("异常 DICOM、XML 和 PDF 整批拒绝", rejected=3)
        self.upload(PACK / "pacs.csv")
        index, = self.query("GET", "/bootstrap")["episodes"]
        assert not any(s["hasPixels"] for s in index["pacsSeriesList"])
        self.ok("仅影像索引不生成虚构原片", originals=0)

        entries = json.loads((ROOT / "tests/fixtures/public/sources.json").read_bytes())
        files = [SRC / i["path"] for i in entries if i["path"].startswith(("dicom/", "docs/", "slides/"))
                 and Path(i["path"]).name not in (DICOM_NEGATIVE, "CCD.xml")]
        files += [PACK / name for name in ("mr.ima", "mr.dicom", "region.png", "region.jpg", "region.jpeg",
                                          "region.tif", "region.tiff", "mr-grid.svg", "report.txt",
                                          "report.pdf", "scan.pdf", "indexed-ct.zip")]
        batch_names = {}
        total_frames = 0
        for path in files:
            batch = self.upload(path)
            counts = batch["ingestedCounts"]
            assert counts["fileEvents"] == 1 and counts["visits"] == 0
            batch_names[batch["batchId"]] = path.name
            if counts["pacsSeries"]:
                source = SRC / "dicom/CT_small.dcm" if path.suffix == ".zip" else path
                total_frames += self.check_dicom(source, batch, path.name)
            elif counts["slides"]:
                self.check_slide(path, batch)
            else:
                assert counts["emrDocs"] == 1
                if path.name == "scan.pdf":
                    assert batch["manifest"][0]["ocrPages"] == [1]
        state = self.query("GET", "/bootstrap")
        assert len(state["episodes"]) == len(files) + 1 and not state["orphanRecords"]
        assert all("HIS" not in e["modalitiesBitmap"] for e in state["episodes"])
        self.sources = {}
        self.media_cases = []
        for ep in state["episodes"]:
            slides, images, notes = ep["sourceImages"], ep["pacsSeriesList"], ep["emrNotes"]
            if images and not images[0]["hasPixels"]:
                continue
            key = slides[0]["slideId"] if slides else images[0]["imageOccurrenceId"] if images else notes[0]["noteChunkId"]
            name = next(v for k, v in batch_names.items() if key.startswith(k + "_"))
            self.sources[name] = ep
            pages = 0
            if not (images or slides):
                doc, = notes
                assert len(doc["deidCleanText"]) > 100
                pages = doc["pdfPages"]
                if pages:
                    endpoint = "/qc/documents/" + doc["noteChunkId"] + "/pages/"
                    page = self.query("GET", endpoint + "1")
                    assert Image.open(io.BytesIO(page)).width > 1000
                    self.query("GET", endpoint + "2", expected=404)
                    self.query("GET", endpoint + "1", client=self.viewer, expected=403)
                self.ok(name, type=doc["noteDomain"], characters=len(doc["deidCleanText"]), pages=pages)
            self.media_cases.append({
                "workspace": self.tid, "name": name, "episode": ep["episodeId"],
                "frames": images[0]["instanceSliceCount"] if images else 0,
                "slide": bool(slides), "tiled": slides[0]["tiled"] if slides else False,
                "slidePages": len(slides), "pages": pages,
            })
        assert len(self.sources) == len(files)
        for name in ("report.pdf", "scan.pdf", "report.txt", "diagnosticreport-example.json"):
            text = "".join(self.sources[name]["emrNotes"][0]["deidCleanText"].split())
            assert "Haemoglobing/L176" in text and "MeanCellVolume" in text, name
            assert "[NAME_REDACTED]" in text and "[MRN_REDACTED]" in text, name
        scan = self.sources["scan.pdf"]
        assert scan["emrNotes"][0]["noteDomain"] == "EMR_PDF_OCR" and scan["crossModalQcStatus"] != "PASS"
        self.ok("独立原件与逐帧对比", sources=len(self.sources), framesIncludingDerived=total_frames)

    def verify_scans_and_publish(self):
        from public_workflow import corrected_text, masked, MARKERS
        q = self.query
        for path in ("rois", "pathology", "interop/import", "tasks/missing"):
            q("POST", "/annotations/" + path, {}, expected=410)
        scan = self.sources["scan.pdf"]
        note, = scan["emrNotes"]
        notes = [n for ep in self.sources.values() for n in ep["emrNotes"]]
        body = dict(docId=note["noteChunkId"], episodeId=scan["episodeId"], revision=0, confirmed=True,
                    text=corrected_text(notes))
        endpoint = "/qc/verify-ocr"
        q("POST", endpoint, {**body, "text": "测试手机号 13900001111"}, expected=400)
        q("POST", endpoint, body, client=self.viewer, expected=403)
        q("POST", endpoint, {**body, "episodeId": self.sources["report.pdf"]["episodeId"]}, expected=404)
        q("POST", endpoint, {**body, "confirmed": False}, expected=400)
        summary = q("GET", "/release", client=self.review_a)
        assert summary["blockedRows"] == 1
        q("POST", "/datasets", {"name": "待核对扫描件", "episodeIds": [scan["episodeId"]]}, expected=400)
        self.release()
        published = q("GET", "/bootstrap", client=self.viewer)["episodes"]
        assert len(published) == summary["validRows"] and not any(e["episodeId"] == scan["episodeId"] for e in published)
        assert q("POST", endpoint, body) == dict(verified=True, revision=1)
        q("POST", endpoint, body, expected=409)
        assert not q("GET", "/bootstrap", client=self.viewer)["episodes"]
        self.ok("扫描件校对、版本冲突、权限和跨事件拦截", revision=1, excludedWhilePending=1)
        data = q("POST", "/datasets", {"name": "公开媒体格式测试", "versionTag": "v1"})
        assert len(data["episodeIds"]) == len(self.sources) + 1
        self.release()
        for domain, field in (("PACS", "pacsSeriesList"), ("EMR", "emrNotes"), ("PATHOLOGY", "sourceImages")):
            found = q("POST", "/cdr/multimodal-search", {"requireModalities": [domain]}, client=self.viewer)
            assert found["total"] == sum(bool(ep[field]) for ep in self.sources.values()) + int(domain == "PACS")
        series = self.sources["emri_small.dcm"]["pacsSeriesList"][0]["imageOccurrenceId"]
        slide = self.sources["Small.ndpi"]["sourceImages"][0]["slideId"]
        for path in ("/pacs/series/" + series + "/dicom?slice=1", "/pacs/series/" + series + "/preview?slice=1",
                     "/pacs/series/" + series + "/metadata?preview=1", "/pathology/slides/" + slide + "/tiles/0/0/0",
                     "/qc/documents/" + note["noteChunkId"] + "/pages/1"):
            q("GET", path, client=self.viewer, expected=403)
        csv_bytes = self.download(data["datasetId"], "csv")
        csv_rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8-sig"))))
        jsonl = self.download(data["datasetId"], "jsonl")
        rows = [json.loads(r) for r in jsonl.splitlines()]
        assert len(csv_rows) == len(rows) == len(data["episodeIds"])
        assert sum(int(r["pathology_slide_count"]) for r in csv_rows) == sum(len(ep["sourceImages"]) for ep in self.sources.values())
        verified, = [r for r in rows if r["episode_id"] == scan["episodeId"]]
        assert verified["emr_notes"][0]["deidCleanText"] == body["text"]
        assert not any("annotation" in k or "roi" in k for row in (rows[0], csv_rows[0]) for k in row)
        with ZipFile(io.BytesIO(self.download(data["datasetId"], "zip"))) as z:
            manifest = json.loads(z.read("manifest.json"))
            assert manifest["format"] == "lingshu-governed-v2" and not manifest["originalPixels"]
            assert z.testzip() is None and z.read("episodes.jsonl") == jsonl
            assert z.read("cohort_wide_table.csv") == csv_bytes
            assert len(z.namelist()) == 4 and sorted(z.namelist()) == sorted(manifest["files"])
            for name in z.namelist():
                masked(z.read(name))
        for n in notes:
            masked(n["deidCleanText"].encode())
        self.ok("检索与治理导出回读", rows=len(rows), documents=manifest["stats"]["documents"],
                knownMarkers=len(MARKERS), zipEntries=len(manifest["files"]))

    def volume(self):
        self.new("多文件影像序列")
        path = SRC / "volume/deidentifiedMRHead-dcm-one-series.zip"
        originals = []
        with ZipFile(path) as z:
            for f in z.infolist():
                if f.is_dir():
                    continue
                raw = z.read(f)
                ds = pydicom.dcmread(io.BytesIO(raw))
                ori = ds.ImageOrientationPatient
                distance = np.dot(np.cross(ori[:3], ori[3:]), ds.ImagePositionPatient)
                originals.append((distance, raw))
        originals.sort()
        assert len(originals) == 130 and np.allclose(np.diff([p for p, raw in originals]), 1.3, atol=0.00005, rtol=0)
        # Validate the fixture independently using physical coordinates, not filenames.
        with ZipFile(PACK / "reverse-mr.zip") as reordered:
            assert len(reordered.namelist()) == len(originals)
            for i, (_, raw) in enumerate(reversed(originals)):
                assert reordered.read(f"MR/{i:04d}.dcm") == raw
        receipt = self.upload(PACK / "reverse-mr.zip")
        assert receipt["ingestedCounts"]["pacsSeries"] == 1 and receipt["ingestedCounts"]["frames"] == 130
        series = receipt["batchId"] + "_DCM01"
        prefix = "/pacs/series/" + series
        meta = self.query("GET", prefix + "/metadata")
        assert meta["volumeGeometry"] == {"sourcePlane": "SAGITTAL", "spacingBetweenSlices": 1.3}
        for index, (_, original) in enumerate(originals, 1):
            assert self.query("GET", f"{prefix}/dicom?slice={index}") == original, index
        ep, = self.query("GET", "/bootstrap")["episodes"]
        self.volume_case = {"name": path.name, "episode": ep["episodeId"],
                            "frames": 130, "volume": True, "workspace": self.tid}
        self.ok("3D Slicer 反序 MR 逐层核对", files=len(originals), **meta["volumeGeometry"])

    def browser(self):
        if not hasattr(self, "media_cases"):
            self.media()
        if not hasattr(self, "volume_case"):
            self.volume()
        self.new("浏览器原表上传")
        mimic_workspace = self.tid
        self.new("浏览器扫描件质控")
        scan_workspace = self.tid
        self.upload(PACK / "scan.pdf")
        self.new("浏览器上传")
        prioritize = ["siemens-mr.IMA", "brain.tiff", "multipage_rgb.tif", "multipage.tif", "emri_small_RLE.dcm", "small2.ndpi", "report.txt", "scan.pdf", "mr-grid.svg", "small.svs"]
        cases = [self.volume_case] + sorted(self.media_cases, key=lambda c: (
            prioritize.index(c["name"]) if c["name"] in prioritize else len(prioritize), c["name"]))
        subprocess.run(["node", "frontend-web/tests/public-browser.mjs"], cwd=ROOT, check=True,
                       input=json.dumps({"port": self.server.port, "password": self.password, "cases": cases,
                                         "uploadWorkspace": self.tid, "mimicWorkspace": mimic_workspace,
                                         "scanWorkspace": scan_workspace}), text=True)
        report = json.loads((ROOT / "output/playwright/public-data/report.json").read_text(encoding="utf-8"))
        assert len(report["results"]) == len(cases) + 2 and not report["errors"]
        assert report["qcVerified"] and all(not r.get("blank") for r in report["results"])
        assert report["local"] == {"files":21, "frames":101, "apiRequests":0}
        self.ok("本地预览、首尾帧与上传隔离", **report["local"])
        self.ok("浏览器真实渲染、扫描件核对和手机布局", views=len(report["results"]),
                mobile=report["mobile"], errors=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="只用已校验的本地缓存")
    parser.add_argument("--skip-browser", action="store_true", help="仅运行接口验收")
    parser.add_argument("--workflow-only", action="store_true", help="复跑公开双库的质控、融合、双审及导出回读")
    parser.add_argument("--jar", type=Path, default=JAR)
    opts = parser.parse_args()
    if not __debug__:
        raise SystemExit("验收脚本不能使用 python -O")
    if not opts.jar.is_file():
        raise SystemExit("请先 make build")
    os.umask(0o077)
    manifest = prepare(opts.offline)
    with tempfile.TemporaryDirectory(prefix="lingshu-public-") as temporary:
        folder = Path(temporary)
        server = smoke.Server(shutil.which("java"), opts.jar.resolve(), folder)
        try:
            server.start(folder / "data")
            audit = Audit(server)
            if opts.workflow_only:
                from public_workflow import isolated
                isolated(audit, folder, manifest)
                report = REPORT / "workflow.json"
                report.write_text(json.dumps({
                    "status": "PASS", "completedUtc": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "checks": audit.results, "elapsedSeconds": round(time.monotonic() - audit.started, 1),
                }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print("双库全流程验收通过", report)
                return
            audit.pilot()
            audit.tables()
            audit.mimic()
            audit.media()
            audit.verify_scans_and_publish()
            audit.volume()
            server.stop()
            backup_tool = [sys.executable, str(ROOT / "scripts/data-backup.py")]
            archive = folder / "public-test.zip"
            subprocess.run(backup_tool + ["backup", "--data-dir", str(folder / "data"), "--output", str(archive)], check=True)
            restored = folder / "restored"
            subprocess.run(backup_tool + ["restore", str(archive), "--destination", str(restored)], check=True)
            server.start(restored)
            audit.login()
            series = audit.query("GET", "/bootstrap")["episodes"][0]["pacsSeriesList"][0]
            assert series["instanceSliceCount"] == 130
            raw = audit.query("GET", "/pacs/series/" + series["imageOccurrenceId"] + "/dicom?slice=130")
            assert pydicom.dcmread(io.BytesIO(raw)).pixel_array.shape == (256, 256)
            audit.ok("备份、隔离恢复、重启后重读加密序列与最后一帧", frames=130)
            if not opts.skip_browser:
                audit.browser()
            result = {
                "status": "PASS", "completedUtc": dt.datetime.now(dt.timezone.utc).isoformat(),
                "sourceFiles": len(manifest), "sourceBytes": sum(i["size"] for i in manifest),
                "browser": not opts.skip_browser, "checks": audit.results,
                "formats": list(rows_for(audit.formats, OUT)),
                "elapsedSeconds": round(time.monotonic() - audit.started, 1),
            }
            report = REPORT / ("http-only.json" if opts.skip_browser else "acceptance.json")
            report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if not opts.skip_browser:
                write_html(result, manifest, REPORT / "acceptance.html")
            print("验收完成", report)
        finally:
            server.stop()


if __name__ == "__main__":
    main()
