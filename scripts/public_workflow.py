"""Acceptance of the two public cohorts through the normal research HTTP API.

The runner in public-check.py creates an isolated server. No patient identifiers,
credentials, image pixels or free-text notes are written to the test report.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

from public_fixtures import PACK, SRC, records

SERIES = (
    "CT_small.dcm", "eCT_Supplemental.dcm", "JPEG-LL.dcm", "RG1_UNCR.dcm",
    "US1_UNCR.dcm", "examples_ybr_color.dcm", "rtdose.dcm", "MR_small.dcm",
    "MR2_J2KR.dcm", "MR-SIEMENS-DICOM-WithOverlays.dcm", "emri_small_RLE.dcm", "siemens-mr.IMA",
)
DERIVED = {"EMR_TXT", "EMR_PDF", "EMR_PDF_OCR"}
MARKERS = (b"coyote", b"mrn:23453", b"bobsmith", b"henrylevin", b"kathymadison",
           b"drdavis", b"petepathologist", b"file:///", b"patient/pat2", b"practitioner/example",
           b"3-mar2011", b"9/01/2012", b"june22,2015", b"blc200461h", b"00643169007222",
           b"organization/4829", b"servicerequest/", b"observation/", b"mimic_h_", b"mimic_p_",
           b"rawsyxh", b"source_record_id", b"storage_rel_path", b"sm3identityhash")
PURPOSE = "本机公开样本软件验收，仅核对去标识结果和流程，禁止临床使用"


def masked(content):
    compact = content.lower().translate(None, b" \r\n\t")
    assert not any(m in compact for m in MARKERS), "已知标识符或内部字段出现在去标识输出中"


def import_public(audit, folder, manifest):
    audit.new("MIMIC-IV Demo")
    mimic = audit.tid
    batch = audit.upload(PACK / "mimic-hosp.zip")
    assert batch["mimic"] == dict(admissions=275, labRows=107727, linkedLabs=79307,
                                  noAdmissionId=28420, unmatchedVisit=0)
    audit.query("POST", "/datasets", {"name": "MIMIC-IV 住院与检验", "versionTag": "v1.0.0"})
    audit.new("多模态原件及同源练习件")
    media = audit.tid
    ids = upload_media(audit, folder, manifest)
    audit.query("POST", "/datasets", {"name": "公开多模态原件", "versionTag": "v1.0.0",
                                     "episodeIds": ids})
    audit.ok("原表、文书、切片和影像接入完成", batches=18, files=169)
    return mimic, media


def upload_media(audit, folder, manifest):
    # Only package files whose digest was verified in prepare(). A local copy,
    # Finder metadata or an unrelated user file must never enter the upload.
    verified = sorted(SRC / entry["path"] for entry in manifest)
    slides = [p for p in verified if p.parent == SRC / "slides"]
    groups = {
        "docs": [p for p in verified if p.parent == SRC / "docs" and p.name != "CCD.xml"],
        "derived": [PACK / name for name in ("report.txt", "report.pdf", "scan.pdf")],
        "wsi": [p for p in slides if p.suffix in (".svs", ".ndpi")],
        "images": [p for p in slides if p.suffix not in (".svs", ".ndpi")],
    }
    for name, sources in groups.items():
        path = folder / (name + ".zip")
        with ZipFile(path, "w") as z:
            for src in sources:
                z.write(src, src.name)
        audit.upload(path)
    for name in SERIES:
        path = SRC / "dicom" / name
        assert path in verified
        audit.upload(path)
    audit.upload(PACK / "reverse-mr.zip")
    episodes = audit.query("GET", "/bootstrap")["episodes"]
    ids = [ep["episodeId"] for ep in episodes if not any(n["noteDomain"] in DERIVED for n in ep["emrNotes"])]
    assert len(ids) == 30
    return ids


def check_labs(episodes, exported=None):
    admissions = {r["hadm_id"]: r for r in records("admissions")}
    patient_indices, offsets, groups = defaultdict(set), defaultdict(set), defaultdict(set)
    observed = Counter()
    by_id = {ep["episode_id"]: ep for ep in exported} if exported else {}
    identities = set()
    withheld = empty = 0
    for ep in episodes:
        hadm = ep["rawSyxh"].removeprefix("MIMIC_H_")
        adm = admissions[hadm]
        sid = adm["subject_id"]
        sample = by_id.get(ep["episodeId"])
        if exported:
            assert sample and sample["person_id"] == ep["personId"]
            assert sample["anchor_date_shifted"] == ep["anchorEventDate"]
            groups[sid].add(sample["split"])
        patient_indices[sid].add(ep["personId"])
        offset = dt.date.fromisoformat(ep["anchorEventDate"]) - dt.date.fromisoformat(adm["admittime"][:10])
        assert offset.days != 0
        offsets[sid].add(offset)
        labs = sample["lis_measurements"] if exported else ep["lisDetails"]
        assert ep["alignmentMethod"] == ("EXACT_APPLY_NO" if labs else "VISIT_ONLY")
        for lab in labs:
            original = (dt.date.fromisoformat(lab["measureTimeShifted"]) - offset).isoformat()
            observed[hadm, original, lab["localCode"], lab["unitStd"], lab["valueAsNumber"]] += 1
            identities.add(lab["measurementId"])
            if lab.get("resultTextWithheld"):
                assert lab["valueAsConcept"] is None and lab["valueAsNumber"] is None
                withheld += 1
            elif lab["valueAsConcept"] is None:
                empty += 1
    assert len(episodes) == len(admissions) == 275 and len(patient_indices) == 100
    assert all(len(s) == 1 for s in list(patient_indices.values()) + list(offsets.values()))
    assert len(set.union(*patient_indices.values())) == 100 and len(identities) == 79307
    missing = 0
    for r in records("labevents"):
        if not r["hadm_id"]:
            missing += 1
            continue
        assert admissions[r["hadm_id"]]["subject_id"] == r["subject_id"]
        key = (r["hadm_id"], r["charttime"][:10], r["itemid"], r["valueuom"],
               float(r["valuenum"]) if r["valuenum"] else None)
        assert observed[key] > 0, "检验的住院归属、时间、项目、单位或结果与原表不符"
        observed[key] -= 1
    assert missing == 28420 and not any(observed.values())
    if exported:
        assert len(groups) == 100 and all(len(s) == 1 for s in groups.values())
        assert empty == 5424
    return dict(patients=100, visits=275, linked=79307, noAdmissionId=missing,
                shiftedPatients=len(offsets), hiddenText=withheld, sourceEmpty=empty,
                splitPatients=dict(Counter(next(iter(s)) for s in groups.values())))


def check_state(audit, kind, expected_id=None):
    media = kind == "media"
    total, files, batches = (33, 162, 17) if media else (275, 7, 1)
    state = audit.query("GET", "/bootstrap")
    assert state["tenantId"] == audit.tid and not state["orphanRecords"]
    assert len(state["episodes"]) == total
    assert len(state["qcRules"]) == 5 and all(rule["enabled"] for rule in state["qcRules"])
    assert len(state["importBatches"]) == batches and all(
        b["parseStatus"] == "STAGED" for b in state["importBatches"])
    assert sum(b["fileCount"] for b in state["importBatches"]) == files
    dataset, = state["datasets"]
    assert not expected_id or dataset["datasetId"] == expected_id
    assert dataset["versionTag"] == "v1.0.0" and len(dataset["episodeIds"]) == (30 if media else 275)
    release = audit.query("GET", "/release", client=audit.review_a)
    assert release["status"] == "DRAFT" and not release["isSample"]
    assert release["blockedRows"] == int(media) and release["validRows"] == total - int(media)
    assert not release["openBlockers"]
    sample = "手机号 13900001111，日期 2024-01-15，Device/4829，(01)00643169007222(17)160128(21)BLC200461H"
    preview = audit.query("POST", "/deid/preview", {"rawText": sample, "offsetDays": -97})["deid_text"]
    assert "13900001111" not in preview and "2023-10-10" in preview and "Device/4829" not in preview
    masked(preview.encode())
    if media:
        issue, = [i for i in state["qcIssues"] if i["status"] == "OPEN"]
        assert issue["ruleCode"] == "EMR-OCR-REVIEW"
        audit.query("POST", f"/qc/issues/{issue['issueId']}/resolve", {"status": "AUTO_CLEANED"}, expected=400)
        assert all(ep["alignmentMethod"] == "STANDALONE" and ep["alignmentConfidence"] is None
                   for ep in state["episodes"])
        image = [s for ep in state["episodes"] for s in ep["pacsSeriesList"]]
        assert len(image) == 13 and sum(s["instanceSliceCount"] for s in image) == 195
        assert not any(s["pixelDeidVerified"] for s in image)
        target = next(e["episodeId"] for e in state["episodes"] if e["pacsSeriesList"])
        audit.query("POST", "/archive/commit", {"episodeIds": [target]}, expected=400)
    else:
        assert not [i for i in state["qcIssues"] if i["status"] == "OPEN"]
        audit.ok("原表与接入结果逐项对照并验证患者内日期平移", **check_labs(state["episodes"]))
    audit.ok(kind + " 核对原批次、脱敏及质控", batches=batches, files=files, events=total,
             waitingOCR=release["blockedRows"])
    return dataset, state["fusionPolicies"]


def fuse(audit, policies):
    episodes = audit.query("POST", "/fusion/execute", {})
    state = audit.query("GET", "/bootstrap")
    assert len(episodes) == len(state["episodes"])
    assert {ep["episodeId"] for ep in episodes} == {ep["episodeId"] for ep in state["episodes"]}
    assert state["fusionPolicies"] == policies, "重算意外改动了用户的策略"
    audit.ok("重算保留原策略", policies=len(policies),
             methods=dict(Counter(e["alignmentMethod"] for e in episodes)))
    return episodes


def corrected_text(notes):
    # Compare independent extractions of the matching text/PDF pair. Only replace
    # the result table. Keep the scan's own protected header, footer and dates.
    raw, = [t["deidCleanText"] for t in notes if t["noteDomain"] == "EMR_TXT"]
    pdf, = [t["deidCleanText"] for t in notes if t["noteDomain"] == "EMR_PDF"]
    scan, = [t["deidCleanText"] for t in notes if t["noteDomain"] == "EMR_PDF_OCR"]
    assert raw == pdf and "Haemoglobin" in scan and "176" in scan and "0.92+++" in scan
    table = pdf[pdf.index("Test"):pdf.index("Acme Laboratory")].strip()
    assert "Mean Cell Volume" in table and table.count("%") == 5 and "0.9---" in table
    return scan[:scan.index("Test")] + table + "\n" + scan[scan.index("AcmeLaboratory"):]


def verify_sources(audit, original, *, project=False):
    """Check the original inputs and resolve the one blocked scan using its paired report."""
    q = audit.query
    q("GET", "/annotations/workspace", expected=410)
    state = q("GET", "/bootstrap")
    episodes = state["episodes"]
    assert len(episodes) == len({ep["episodeId"] for ep in episodes}) == 33
    notes = [dict(n, episodeId=ep["episodeId"]) for ep in episodes for n in ep["emrNotes"]]
    assert Counter(n["noteDomain"] for n in notes) == {
        "EMR_XML": 2, "EMR_JSON": 4, "EMR_PDF_OCR": 1, "EMR_TXT": 1, "EMR_PDF": 1,
    }
    assert {ep["episodeId"] for ep in episodes if not any(n["noteDomain"] in DERIVED
            for n in ep["emrNotes"])} == set(original["episodeIds"])
    assert sum(len(ep["sourceImages"]) for ep in episodes) == 22
    assert sum(len(ep["pacsSeriesList"]) for ep in episodes) == 13
    for n in notes:
        masked(n["deidCleanText"].encode())
    scan, = [n for n in notes if n["noteDomain"] == "EMR_PDF_OCR"]
    doc = scan["noteChunkId"]
    assert q("GET", f"/qc/documents/{doc}/pages/1").startswith(b"\x89PNG")
    if any(i["ruleCode"] == "EMR-OCR-REVIEW" and i["status"] == "OPEN" for i in state["qcIssues"]):
        body = dict(episodeId=scan["episodeId"], docId=doc, revision=scan["ocrRevision"],
                    text=corrected_text(notes), confirmed=True)
        q("POST", "/datasets", {"name": "未复核扫描件", "episodeIds": [scan["episodeId"]]}, expected=403 if project else 400)
        q("POST", "/qc/verify-ocr", {**body, "confirmed": False}, expected=400)
        q("POST", "/qc/verify-ocr", {**body, "text": body["text"] + " 13900001111"}, expected=400)
        q("POST", "/qc/verify-ocr", body, client=audit.viewer, expected=403)
        result = q("POST", "/qc/verify-ocr", body)
        assert result["verified"] and result["revision"] == scan["ocrRevision"] + 1
        q("POST", "/qc/verify-ocr", body, expected=409)
        state = q("GET", "/bootstrap")
        latest, = [n for e in state["episodes"] for n in e["emrNotes"] if n["noteChunkId"] == doc]
        assert latest["deidCleanText"] == body["text"]
    assert not any(i["status"] == "OPEN" for i in state["qcIssues"])
    audit.ok("核对独立来源、扫描件原页及复核结果", documents=9, series=13, pages=22)
    return state["episodes"]


def publish_and_search(audit, kind, episodes):
    media = kind == "media"
    n = 33 if media else 275
    before = audit.query("GET", "/release", client=audit.review_a)
    assert before["canPublish"] and before["validRows"] == n and not before["blockedRows"]
    assert not before["openBlockers"] and before["status"] == "DRAFT"
    body = {"version": before["version"], "comment": PURPOSE}
    audit.query("POST", "/release/publish", body, client=audit.operator, expected=403)
    release = audit.query("POST", "/release/publish", body, client=audit.review_a)
    assert release["status"] == "PUBLISHED" and release["version"] == before["version"]
    audit.ok(kind + " 独立测试角色发布", version=release["version"], validRows=n)
    visible = audit.query("GET", "/bootstrap", client=audit.viewer)
    assert len(visible["episodes"]) == n and not visible["importBatches"] and not visible["empiRecords"]
    for ep in visible["episodes"]:
        assert not {"rawSyxh", "lineage", "identityHash"}.intersection(ep)
    expected = {"EMR": 9, "PACS": 13, "PATHOLOGY": 11} if media else {"LIS": 252}
    for domain, count in expected.items():
        result = audit.query("POST", "/cdr/multimodal-search", {"requireModalities": [domain]}, client=audit.viewer)
        assert result["total"] == count, (domain, result["total"])
    if media:
        series = next(s for ep in episodes for s in ep["pacsSeriesList"])
        slide = next(s for ep in episodes for s in ep["sourceImages"])
        pdf = next(n for ep in episodes for n in ep["emrNotes"] if n["noteDomain"] == "EMR_PDF")
        assert not any(ep.get("sourceImages") for ep in visible["episodes"])
        for path in ("/pacs/series/" + series["imageOccurrenceId"] + "/dicom?slice=1",
                     "/pathology/slides/" + slide["slideId"] + "/tiles/0/0/0",
                     "/qc/documents/" + pdf["noteChunkId"] + "/pages/1"):
            audit.query("GET", path, client=audit.viewer, expected=403)
    audit.ok("查询账号检索及权限核对", **expected)
    return release


def download(audit, dataset, kind, fmt, folder):
    path = folder / f"{kind}-{dataset['versionTag']}.{fmt}"
    assert not path.exists(), "请使用新的输出目录"
    request = audit.query("POST", "/exports", {
        "datasetId": dataset["datasetId"], "format": fmt, "purpose": PURPOSE,
        "expiresInHours": 1, "maxDownloads": 1,
    }, client=audit.viewer)
    url = "/exports/" + request["id"]
    review = {"decision": "APPROVE", "comment": PURPOSE}
    assert request["status"] == "PENDING_FIRST"
    audit.query("POST", url + "/download", {}, expected=403, client=audit.viewer)
    first = audit.query("POST", url + "/review", review, client=audit.review_a)
    assert first["status"] == "PENDING_SECOND"
    audit.query("POST", url + "/review", review, expected=403, client=audit.review_a)
    last = audit.query("POST", url + "/review", review, client=audit.review_b)
    assert last["status"] == "APPROVED"
    assert len({last["firstReviewer"], last["secondReviewer"], last["requestedBy"]}) == 3
    audit.query("POST", url + "/download", {}, expected=403, client=audit.review_b)
    data = audit.query("POST", url + "/download", {}, client=audit.viewer)
    assert hashlib.sha256(data).hexdigest() == request["fileHash"]
    with path.open("xb") as out:
        out.write(data)
    audit.query("POST", url + "/download", {}, expected=403, client=audit.viewer)
    audit.ok("双审、限次下载与文件摘要", file=path.name, size=len(data),
             sha256=request["fileHash"], exportId=request["id"])
    return path


def export_all(audit, dataset, kind, folder):
    folder.mkdir(parents=True, exist_ok=True)
    for fmt in ("csv", "jsonl", "zip"):
        download(audit, dataset, kind, fmt, folder)
    log = audit.query("GET", "/audit/verify", client=audit.review_b)
    assert log["valid"]
    audit.ok(kind + " 审计链有效")


def verify_governed(rows, episodes):
    originals = {ep["episodeId"]: ep for ep in episodes
                 if not any(n["noteDomain"] in DERIVED for n in ep["emrNotes"])}
    assert set(originals) == {r["episode_id"] for r in rows}
    for row in rows:
        ep = originals[row["episode_id"]]
        assert row["alignment_method"] == ep["alignmentMethod"] == "STANDALONE"
        assert row["qc_status"] == ep["crossModalQcStatus"]
        assert [n["deidCleanText"] for n in row["emr_notes"]] == [n["deidCleanText"] for n in ep["emrNotes"]]
        assert [s["imageOccurrenceId"] for s in row["pacs_series"]] == [s["imageOccurrenceId"] for s in ep["pacsSeriesList"]]
        assert row["pathology_slide_count"] == len(ep["sourceImages"])
    stats = dict(documents=sum(len(r["emr_notes"]) for r in rows),
                 series=sum(len(r["pacs_series"]) for r in rows),
                 slides=sum(r["pathology_slide_count"] for r in rows))
    assert stats == dict(documents=6, series=13, slides=22)
    return stats


def verify(audit, dataset, kind, folder, episodes):
    def contents(ext):
        return (folder / f"{kind}-{dataset['versionTag']}.{ext}").read_bytes()

    table, lines = contents("csv"), contents("jsonl")
    rows = [json.loads(line) for line in lines.splitlines()]
    wide = list(csv.DictReader(io.StringIO(table.decode("utf-8-sig"))))
    assert len(rows) == len(wide) == len(dataset["episodeIds"])
    assert {r["episode_id"] for r in rows} == set(dataset["episodeIds"])
    for row, csv_row in zip(rows, wide):
        assert all(csv_row[k] == row[k] for k in ("episode_id", "person_id", "split", "alignment_method"))
        assert row["dataset_id"] == dataset["datasetId"] and row["version_tag"] == dataset["versionTag"]
        assert row["split"] == dataset["splits"][row["episode_id"]]
        assert int(csv_row["lis_count"]) == len(row["lis_measurements"])
        assert csv_row["qc_status"] == row["qc_status"]
        assert not {"roi_count", "annotation_stage", "pacs_roi_annotations"}.intersection(set(row) | set(csv_row))
        assert all("extractedEntities" not in n for n in row["emr_notes"])
        assert int(csv_row["pathology_slide_count"]) == row["pathology_slide_count"]
    with ZipFile(io.BytesIO(contents("zip"))) as z:
        entries = z.namelist()
        manifest = json.loads(z.read("manifest.json"))
        assert z.testzip() is None and len(entries) == len(set(entries))
        assert set(entries) == set(manifest["files"]) == {
            "manifest.json", "episodes.jsonl", "cohort_wide_table.csv", "README_DATA_DICTIONARY.md"}
        assert manifest["format"] == "lingshu-governed-v2" and manifest["originalPixels"] is False
        assert manifest["datasetId"] == dataset["datasetId"] and dataset["stats"].items() <= manifest["stats"].items()
        assert manifest["sm3Fingerprint"] == dataset["sm3Fingerprint"]
        assert z.read("episodes.jsonl") == lines and z.read("cohort_wide_table.csv") == table
        for name in entries:
            assert Path(name).suffix in {".json", ".jsonl", ".csv", ".xml", ".geojson", ".md"}
            masked(z.read(name))
        if kind == "mimic":
            stats = check_labs(episodes, rows)
            assert stats["hiddenText"] == 276
        else:
            stats = verify_governed(rows, episodes)
        audit.ok(kind + " CSV、JSONL、ZIP 全量一致及已知标识符检查", files=len(entries),
                 markers=len(MARKERS), rows=len(rows), **stats)
    return stats


def isolated(audit, folder, manifest):
    mimic, media = import_public(audit, folder, manifest)
    for tid, kind in ((mimic, "mimic"), (media, "media")):
        audit.tid = tid
        original, policies = check_state(audit, kind)
        episodes = fuse(audit, policies)
        if kind == "media":
            episodes = verify_sources(audit, original)
        dataset = original
        publish_and_search(audit, kind, episodes)
        export_all(audit, dataset, kind, folder)
        verify(audit, dataset, kind, folder, episodes)
