"""Public, hash-pinned software fixtures. All downloaded and derived files stay under output/."""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output/public-data"
SRC = OUT / "sources"
PACK = OUT / "packages"
NEGATIVE = OUT / "expected-rejections"
LOCK = ROOT / "tests/fixtures/public/sources.json"
VISIT_FIELDS = ["患者编号", "就诊编号", "科室", "就诊日期"]
LAB_FIELDS = ["患者编号", "就诊编号", "检验日期", "检验名称", "检验结果", "单位"]
VISIT_MAP = dict(zip(("patientId", "visitId", "department", "visitDate"), VISIT_FIELDS))
LAB_MAP = {**VISIT_MAP, "testDate": LAB_FIELDS[2], "testName": LAB_FIELDS[3], "value": LAB_FIELDS[4], "unit": LAB_FIELDS[5]}


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def acquire(entry, root, offline):
    path = root / entry["path"]
    if not path.resolve().is_relative_to(root.resolve()) or not entry["url"].startswith("https://"):
        raise ValueError("样本路径或来源异常")
    if not path.exists():
        if offline:
            raise FileNotFoundError(f"本地没有 {entry['path']}，请先执行 make public-data")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            subprocess.run([
                "curl", "--disable", "--http1.1", "--fail", "--location", "--silent", "--show-error",
                "--proto", "=https", "--connect-timeout", "12", "--max-time", "120",
                "--max-filesize", str(entry["size"]), "--retry", "3", "--retry-all-errors",
                "--output", str(tmp_path), entry["url"],
            ], check=True)
            if tmp_path.stat().st_size != entry["size"] or checksum(tmp_path) != entry["sha256"]:
                raise ValueError(f"上游文件大小或 SHA-256 已变更，未使用 {entry['path']}")
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)
    if path.stat().st_size != entry["size"] or checksum(path) != entry["sha256"]:
        raise ValueError(f"本地文件校验失败，未覆盖 {entry['path']}")


def fetch(root=SRC, offline=False):
    root.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(LOCK.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda entry: acquire(entry, root, offline), manifest))
    print(f"已校验 {len(manifest)} 份原文件，共 {sum(e['size'] for e in manifest):,} 字节", flush=True)
    return manifest


def records(table):
    with gzip.open(SRC / f"mimic/hosp/{table}.csv.gz", "rt", encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream, strict=True)


def csv_bytes(rows, delimiter=","):
    stream = io.StringIO(newline="")
    csv.writer(stream, delimiter=delimiter).writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def write_zip(name, members):
    with ZipFile(PACK / name, "w", ZIP_DEFLATED) as archive:
        for filename, data in members.items():
            archive.writestr(ZipInfo(filename), data, compress_type=ZIP_DEFLATED)


def mapped_tables():
    """Project only the columns the pilot accepts. The raw MIMIC run never uses these files."""
    departments = {}
    for row in sorted(records("services"), key=lambda s: s["transfertime"]):
        departments.setdefault((row["subject_id"], row["hadm_id"]), row["curr_service"])
    names = {r["itemid"]: r["label"] for r in records("d_labitems")}
    admissions = {}
    for row in records("admissions"):
        key = (row["subject_id"], row["hadm_id"])
        admissions[key] = [*key, departments[key], row["admittime"][:10]]

    visits = list(admissions.values())
    labs, blank_units = [], []
    eligible = set()
    for row in records("labevents"):
        key = (row["subject_id"], row["hadm_id"])
        if key not in admissions or not row["valuenum"] or not row["valueuom"]:
            continue
        # Sample one reading per admission, item and day for the format/bridge tests.
        lab_key = (key, names[row["itemid"]], row["charttime"][:10])
        if lab_key in eligible:
            continue
        values = [*key, row["charttime"][:10], names[row["itemid"]], row["valuenum"], row["valueuom"]]
        if not row["valueuom"].strip():
            blank_units.append(values)
            continue
        eligible.add(lab_key)
        labs.append(values)
        if len(labs) >= 1000:
            break
    assert len(visits) == 275 and len(labs) == 1000
    # MIMIC times are offset to the future. Keep intervals by applying the same constant everywhere.
    def past(day):
        return (dt.date.fromisoformat(day) - dt.timedelta(days=73048)).isoformat()

    projected_visits = [[p, v, d, past(date)] for p, v, d, date in visits]
    def project(items):
        return [[p, v, admissions[p, v][2], past(admissions[p, v][3]), past(t), name, val, unit]
                for p, v, t, name, val, unit in items]
    projected_labs = project(labs)
    assert len(blank_units) == 2
    (NEGATIVE / "pilot-blank-units.csv").write_bytes(csv_bytes([[*VISIT_FIELDS, *LAB_FIELDS[2:]], *project(blank_units)]))
    (PACK / "pilot-visits.csv").write_bytes(csv_bytes([VISIT_FIELDS, *projected_visits]))
    (PACK / "pilot-labs.csv").write_bytes(csv_bytes([[*VISIT_FIELDS, *LAB_FIELDS[2:]], *projected_labs]))
    return [VISIT_FIELDS, *visits], [LAB_FIELDS, *labs]


def tables():
    import openpyxl
    import xlwt
    source_tables = sorted(p for p in (SRC / "mimic/hosp").glob("*.csv.gz")
                           if p.name.split(".")[0] in {"admissions", "patients", "services", "diagnoses_icd",
                                                       "d_icd_diagnoses", "d_labitems", "labevents"})
    assert len(source_tables) == 7
    write_zip("mimic-hosp.zip", {"hosp/" + p.name: p.read_bytes() for p in source_tables})
    visits, labs = mapped_tables()
    data = {"visits.csv": csv_bytes(visits), "labs.tsv": csv_bytes(labs, "\t")}
    write_zip("tables-plain.zip", data)
    write_zip("tables-gzip.zip", {n + ".gz": gzip.compress(raw, mtime=0) for n, raw in data.items()})
    wb = openpyxl.Workbook(write_only=True)
    old = xlwt.Workbook()
    for title, lines in (("HIS", visits), ("LIS", labs)):
        sheet = wb.create_sheet(title)
        old_sheet = old.add_sheet(title)
        for index, row in enumerate(lines):
            sheet.append(row)
            for col, value in enumerate(row):
                old_sheet.write(index, col, value)
    wb.save(PACK / "tables.xlsx")
    old.save(str(PACK / "tables.xls"))


def documents():
    import pypdfium2
    from pypdf import PdfReader
    for suffix, output in [("", PACK / "report.pdf"), ("-pgx", NEGATIVE / "invalid.pdf")]:
        doc = json.loads((SRC / f"docs/diagnosticreport-example{suffix}.json").read_bytes())
        report = doc if "presentedForm" in doc else next(r["resource"] for r in doc["entry"] if r["resource"].get("presentedForm"))
        raw = base64.b64decode(report["presentedForm"][0]["data"], validate=True)
        output.write_bytes(raw)
    text = PdfReader(PACK / "report.pdf").pages[0].extract_text()
    (PACK / "report.txt").write_text(text, encoding="utf-8")
    # Derived image-only PDF exercises the scan path independently of the text layer.
    with pypdfium2.PdfDocument(PACK / "report.pdf") as pdf:
        raster = pdf[0].render(scale=2.5).to_pil().convert("RGB")
        raster.save(PACK / "scan.pdf", resolution=180.0, quality=95)
    assert not PdfReader(PACK / "scan.pdf").pages[0].extract_text()


def images():
    import openslide
    import pydicom
    with openslide.OpenSlide(SRC / "slides/CMU-1-Small-Region.svs") as slide:
        # Same region under five different encodings. Never relabel an image as another codec.
        image = slide.read_region((400, 900), 0, (672, 512)).convert("RGB")
        image.info.clear()
        for ext in ("tif", "tiff", "png", "jpg", "jpeg"):
            image.save(PACK / ("region." + ext), quality=94)
    # Actual MR intensities, downsampled and encoded as rectangles, solely for the SVG parser.
    pixels = pydicom.dcmread(SRC / "dicom/MR_small.dcm").pixel_array.astype(float)
    gray = ((pixels - pixels.min()) * 255 / (pixels.max() - pixels.min())).astype(int)
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 64 64">'
    for y, row in enumerate(gray):
        for x, value in enumerate(row):
            svg += f'<rect x="{x}" y="{y}" width="1" height="1" fill="#{value:02x}{value:02x}{value:02x}"/>'
    (PACK / "mr-grid.svg").write_text(svg + "</svg>", encoding="ascii")
    for source, dest in (("MR_small_implicit.dcm", "mr.ima"), ("MR_small_bigendian.dcm", "mr.dicom")):
        (PACK / dest).write_bytes((SRC / "dicom" / source).read_bytes())
    source = pydicom.dcmread(SRC / "dicom/CT_small.dcm")
    columns = ["pacs_id", "study_date", "study_uid", "series_uid", "modality", "slice_count"]
    values = ["INDEX_1", str(source.StudyDate), str(source.StudyInstanceUID), str(source.SeriesInstanceUID), "CT", "1"]
    (PACK / "pacs.csv").write_bytes(csv_bytes([columns, values]))
    write_zip("indexed-ct.zip", {"pacs.csv": csv_bytes([columns, values]),
                                 "images/CT_small.dcm": (SRC / "dicom/CT_small.dcm").read_bytes()})


def reversed_mr():
    # This pinned Slicer archive is in physical order. Keep every instance intact.
    with ZipFile(SRC / "volume/deidentifiedMRHead-dcm-one-series.zip") as original:
        members = [item for item in original.infolist() if not item.is_dir()]
        if len(members) != 130:
            raise ValueError("MR 原始序列应含 130 层")
        write_zip("reverse-mr.zip", {f"MR/{i:04d}.dcm": original.read(item)
                                      for i, item in enumerate(reversed(members))})


def prepare(offline=False):
    os.umask(0o077)
    manifest = fetch(offline=offline)
    PACK.mkdir(parents=True, exist_ok=True)
    NEGATIVE.mkdir(parents=True, exist_ok=True)
    tables()
    documents()
    images()
    reversed_mr()
    print("已生成本地表格、扫描件、切片和影像格式转换样本", flush=True)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="校验缓存，不访问上游")
    prepare(parser.parse_args().offline)
