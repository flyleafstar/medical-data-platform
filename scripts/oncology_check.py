"""Real HTTP acceptance for public longitudinal data. Runs against an isolated pilot."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from zipfile import ZipFile

from PIL import Image
import pydicom
from oncology_reconcile import reconcile

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "output/oncology/reports"
SPEC = importlib.util.spec_from_file_location("pc", ROOT / "scripts/public-check.py")
pc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pc)
STUDIES = {
    "msk": ("MSK-CHORD · 肺癌全病程专题库", "NSCLC", "非小细胞肺癌全病程", 7809),
    "ispy": ("I-SPY 1 · 乳腺癌多期影像库", "ISPY", "乳腺癌多期 MRI 与结局", 222),
}


def version(a):
    return a.query("GET", "/release")["version"]


def save(a, study, criteria, name):
    filters = {"cohort": STUDIES[study][1], "criteria": criteria}
    return a.query("POST", "/oncology/datasets", {"filters": filters, "name": name, "versionTag": "v1.0",
                                                  "version": version(a)})


def imaging_case(a, result):
    """Use a case with an available T2 segmentation for the interactive checks."""
    for item in result["patients"]:
        data = a.query("GET", "/oncology/patients/" + item["ref"])
        if any(s["modality"] == "SEG" and s["phase"] == "T2" for s in data["series"]):
            return item["ref"]
    raise AssertionError("未找到可以核对分割图与原图的病例")


def masked(b):
    if re.search(rb"\bP-\d{7}\b|ISPY1_\d+|1\.3\.6\.1\.4\.1\.14519\.|SOPInstanceUID|StudyInstanceUID|PatientID|"
                 rb"PATIENT_ID|\bSUBJECTID\b|/Users/|storageRelPath|\b\d{4}-\d\d-\d\dT", b):
        raise AssertionError("导出中包含不应出现的原始字段或标识符")


def validate_files(files, dataset, study, stats, *, historical=False):
    table = files["csv"]
    masked(table)
    ns = STUDIES[study][3]
    assert len(dataset["episodeIds"]) == ns and len(set(dataset["episodeIds"])) == ns
    patients = {r["patient"]: r for r in csv.DictReader(io.StringIO(table.decode("utf-8-sig")))}
    assert len(patients) == ns and set(patients) == set(dataset["episodeIds"])
    assert {k: r["split"] for k, r in patients.items()} == dataset["splits"]
    labels, events, series, instances, measurements = 0, Counter(), 0, 0, 0
    samples, segments, mutation_count = 0, 0, 0
    seen = set()
    masked(files["jsonl"])
    for line in io.BytesIO(files["jsonl"]):
        p = json.loads(line)
        assert p["ref"] not in seen
        seen.add(p["ref"])
        row = patients[p["ref"]]
        assert p["study"] == study and row["split"] == p["split"] and p["cohort"] == STUDIES[study][1]
        assert re.fullmatch(r"ONC_[A-F0-9]{16}", p["ref"])
        assert int(row["events"]) == p["eventCount"] == sum(map(len, p["events"].values()))
        assert row["ageBand"] == p["ageBand"] and row["outcome"] == p["outcome"]
        if not historical:
            assert not {"annotations", "regions", "annotationTags"}.intersection(set(p) | set(row))
        labels += p["labels"]
        for key, group in p["events"].items():
            events[key] += len(group)
            if study == "msk":
                assert [i[0] for i in group] == sorted(i[0] for i in group)
        if study == "msk":
            for key in ("diagnosisDay", "drugDay", "assessmentDay", "firstDefiniteDay",
                        "lastDefiniteDay", "firstProgressionDay"):
                assert row[key] == ("" if p["course"][key] is None else str(p["course"][key]))
            assert sum(s["cohort"] == "NSCLC" for s in p["samples"]) == 1
            assert not p["series"]
            samples += len(p["samples"])
            segments += sum(s["segments"] for s in p["samples"])
            mutation_count += sum(len(s["mutations"]) for s in p["samples"])
            for key in ("specimen", "specimen_surgery"):
                assert {r[1] for r in p["events"][key]} == {s["id"] for s in p["samples"]}
        else:
            assert not p["samples"]
            series += len(p["series"])
            instances += sum(x["instances"] for x in p["series"])
            assert all(s["available"] and s["frames"] >= s["instances"] > 0 for s in p["series"])
            measurements += len(p["events"]["diameter"])
            for phase, exam, num, inst in p["events"]["mr"]:
                related = [s for s in p["series"] if s["exam"] == exam]
                assert len(related) == num and all(s["phase"] == phase for s in related)
                assert sum(s["instances"] for s in related) == inst
    assert seen == set(patients) and labels == stats["labels"]
    assert sum(events.values()) == stats["events"]
    if study == "msk":
        assert len(events) == 18 and samples == 7876 and events["progression"] == 142189
        assert events["treatment"] == 28923 and events["diagnosis"] == 7927
    else:
        assert (series, instances, measurements, events["mr"]) == (9032, 387680, 839, 847)
        assert events["followup"] == 221
    with ZipFile(io.BytesIO(files["zip"])) as z:
        assert z.testzip() is None
        expected = {"manifest.json", "patients.csv", "patients.jsonl"}
        if study == "msk":
            expected.add("segments.hg19.tsv")
            data = z.read("segments.hg19.tsv")
            masked(data)
            assert data.count(b"\n") == segments + 1
        assert set(z.namelist()) == expected
        assert z.read("patients.csv") == table and z.read("patients.jsonl") == files["jsonl"]
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["patients"] == ns and manifest["events"] == stats["events"] and not manifest["originalPixels"]
        assert manifest["format"] == ("lingshu-oncology-v1" if historical else "lingshu-oncology-v2")
        if not historical:
            assert not {"annotations", "regions", "annotationTags"}.intersection(manifest)
        assert set(events) <= set(manifest["eventSchema"])
    return {"patients": ns, "events": dict(events), "labels": labels, "samples": samples,
            "segments": segments, "mutations": mutation_count, "series": series, "instances": instances,
            "splits": dict(Counter(dataset["splits"].values())),
            "downloads": {k: {"sha256": hashlib.sha256(v).hexdigest(), "bytes": len(v)} for k, v in files.items()}}


def eligible_for_strict(patient):
    """Recompute the narrow cohort from events, independently of the search index."""
    events = patient["events"]
    if patient["study"] == "msk":
        if {s["cohort"] for s in patient["samples"]} != {"NSCLC"}:
            return False
        first = min((row[0] for row in events.get("diagnosis", [])), default=None)
        if first is None:
            return False
        drug = min((r[0] for r in events.get("treatment", []) if r[0] > first and r[3]), default=None)
        if drug is None:
            return False
        later = {r[0] for r in events.get("progression", []) if r[0] > drug and r[1] in {"Y", "N"}}
        return len(later) >= 2
    phases = {"T1", "T2", "T3", "T4"}
    available = {s["phase"] for s in patient["series"] if s["available"] and s["modality"] == "MR"}
    measured = {r[0] for r in events["diameter"] if r[1] is not None}
    return (phases <= available and phases == measured and patient["profile"]["pcr"] in (0, 1)
            and patient["profile"]["rfsDays"] is not None and patient["profile"]["rfsEvent"] in (0, 1))


def validate_strict(files, raw, dataset, *, historical=False):
    expected, members = io.BytesIO(), {}
    events = 0
    for line in io.BytesIO(files["jsonl"]):
        patient = json.loads(line)
        if not eligible_for_strict(patient):
            continue
        members[patient["ref"]] = patient["split"]
        events += patient["eventCount"]
        if not historical:
            assert "annotations" not in patient
        expected.write(line)
    assert members == dataset["splits"] and len(members) == len(dataset["episodeIds"])
    assert set(members) == set(dataset["episodeIds"])
    with ZipFile(io.BytesIO(raw)) as z, ZipFile(io.BytesIO(files["zip"])) as full:
        assert z.testzip() is None and sorted(z.namelist()) == sorted(full.namelist())
        manifest = json.loads(z.read("manifest.json"))
        original = json.loads(full.read("manifest.json"))
        assert manifest["datasetId"] == dataset["datasetId"] and not manifest["originalPixels"]
        assert all(original[k] == manifest[k] for k in ("version", "sourceHash", "cohort", "eventSchema"))
        assert manifest["patients"] == len(members) and manifest["events"] == events
        if not historical:
            assert not {"annotations", "regions"}.intersection(manifest)
        assert manifest["format"] == original["format"] == ("lingshu-oncology-v1" if historical else "lingshu-oncology-v2")
        assert z.read("patients.jsonl") == expected.getvalue()
        def rows(table):
            return list(csv.DictReader(io.StringIO(table.decode("utf-8-sig"))))
        assert rows(z.read("patients.csv")) == [r for r in rows(files["csv"]) if r["patient"] in members]
        if "segments.hg19.tsv" in z.namelist():
            ids = {m.encode() for m in members}
            with full.open("segments.hg19.tsv") as stream:
                data = next(stream) + b"".join(line for line in stream if line.split(b"\t", 1)[0] in ids)
            assert z.read("segments.hg19.tsv") == data
            assert manifest["segments"] == data.count(b"\n")-1
    return dict(patients=len(members), events=events, splits=dict(Counter(members.values())))


def exercise(a, study, export_dir=None):
    q = a.query
    _, cohort, dataset_name, ns = STUDIES[study]
    summary = q("GET", "/oncology/summary")
    assert summary["study"] == study
    def workspace_size(client):
        return next(w["caseCount"] for w in q("GET", "/workspaces", client=client) if w["tenantId"] == a.tid)
    assert workspace_size(a.operator) == summary["stats"]["patients"] and workspace_size(a.viewer) == 0
    assert len(summary["manifest"]) == (58 if study == "msk" else 3)
    q("POST", "/oncology/import", {"study": study}, expected=409)
    q("GET", "/oncology/summary", expected=403, client=a.viewer)
    q("POST", "/oncology/search", {"filters": {"cohort": "ISPY" if study == "msk" else "NSCLC"}}, expected=400)
    result = q("POST", "/oncology/search", {"filters": {}})
    stats = result["stats"]
    assert result["cohort"] == cohort and stats["total"] == ns
    assert q("POST", "/oncology/search", {"page": 2})["patients"][0]["ref"] not in {p["ref"] for p in result["patients"]}
    if study == "msk":
        assert (stats["events"], stats["path"], stats["repeat"], stats["NO_DIAGNOSIS"],
                stats["MULTIPLE_PRIMARIES"]) == (620354, 5746, 5449, 7, 67)
        for group, n in (("COLON", 5543), ("BREAST", 5368), ("PROSTATE", 3211), ("PANCREAS", 3109)):
            assert q("POST", "/oncology/search", {"filters": {"cohort": group}})["stats"]["total"] == n
        subset = q("POST", "/oncology/search", {"filters": {"gene": "EGFR", "criteria": ["repeat", "single"]}})
        assert 0 < subset["stats"]["total"] < stats["repeat"]
        assert q("POST", "/oncology/search", {"filters": {"criteria": ["progressed"]}})["stats"]["total"] > 0
        for field, value in (("agent", "OSIMERTINIB"), ("site", "CNS/Brain")):
            selected = q("POST", "/oncology/search", {"filters": {field: value}})
            assert selected["stats"]["total"] == next(x["n"] for x in result["facets"][field] if x["value"] == value)
    else:
        assert stats["events"] == 2128 and stats["path"] == 182 and stats["NO_CLINICAL"] == 1
        assert summary["stats"]["loadedInstances"] == 387680
        for field in ("pcr", "rfsEvent"):
            for choice in result["facets"][field]:
                selected = q("POST", "/oncology/search", {"filters": {field: choice["value"]}})
                assert selected["stats"]["total"] == choice["n"]
        for issue, field in (("VARIABLE_SIZES", "frameSizes"), ("RGB_CAPTURE", "rgbFrames")):
            matches = q("POST", "/oncology/search", {"filters": {"issue": issue}})
            assert matches["stats"]["total"] > 0
            ref = matches["patients"][0]["ref"]
            obj = q("GET", "/oncology/patients/" + ref)
            s = next(s for s in obj["series"] if s.get(field))
            frame = int(next(iter(s[field])))
            size = s.get("frameSizes", {}).get(str(frame), (s["rows"], s["cols"]))
            with Image.open(io.BytesIO(q("GET", f"/oncology/frames/{s['seriesKey']}/{frame}"))) as img:
                assert img.size == tuple(reversed(size))
                if field == "rgbFrames":
                    assert img.mode == "RGB"
    ref = imaging_case(a, result) if study == "ispy" else result["patients"][0]["ref"]
    path = "/oncology/patients/" + ref
    detail = q("GET", path)
    masked(json.dumps(detail).encode())
    assert "annotations" not in detail
    for method in ("POST", "DELETE"):
        q(method, "/oncology/annotations", {"ref": ref, "version": version(a)}, expected=410)
    if study == "ispy":
        for mod in ("MR", "SEG"):
            s = next(i for i in detail["series"] if i["modality"] == mod)
            for frame in (1, s["frames"]//2+1, s["frames"]):
                url = f"/oncology/frames/{s['seriesKey']}/{frame}"
                b = q("GET", url)
                with Image.open(io.BytesIO(b)) as img:
                    expected = s.get("frameSizes", {}).get(str(frame), (s["rows"], s["cols"]))
                    assert img.size == tuple(reversed(expected)) and img.format == "PNG"
                display = pydicom.dcmread(io.BytesIO(q("GET", url+".dcm")))
                assert list(display.pixel_array.shape[:2]) == list(expected)
                assert display.ImageType[0] == "DERIVED"
                assert not any(tag.is_private or tag.group == 0x0010 for tag in display.keys())
            for ext in ("", ".dcm"):
                q("GET", f"/oncology/frames/{s['seriesKey']}/0"+ext, expected=400)
    strict = save(a, study, ["repeat", "single"] if study == "msk" else ["matched"],
                  "肺癌 · 单癌种样本且两次以上明确评估" if study == "msk" else "乳腺癌 · 四期影像、长径及结局")
    dataset = save(a, study, [], dataset_name)
    assert dataset["stats"]["crossSplitPatientOverlap"] == 0 and dataset["stats"]["patientCount"] == ns
    assert strict["stats"]["patientCount"] == (5388 if study == "msk" else summary["stats"]["fourPhaseWithOutcome"])
    assert set(strict["splits"].items()) <= set(dataset["splits"].items())
    assert dataset["stats"]["sourceLabels"] == stats["labels"]
    assert dataset["stats"]["pacsEpisodes"] == (0 if study == "msk" else ns)
    assert not {"roiCount", "markedPatients"}.intersection(dataset["stats"])
    a.ok(study + " 全量与子队列同人同组", sharedPatients=len(strict["splits"]), conflicts=0)
    assert not q("GET", "/bootstrap", client=a.viewer)["datasets"]
    a.release()
    assert q("GET", "/release")["validRows"] == summary["stats"]["patients"]
    assert workspace_size(a.viewer) == summary["stats"]["patients"]
    assert len(q("GET", "/bootstrap", client=a.viewer)["datasets"]) == 2
    assert not q("GET", "/oncology/summary", client=a.viewer)["manifest"]
    if study == "ispy":
        q("GET", url, expected=403, client=a.viewer)
        q("GET", url+".dcm", expected=403, client=a.viewer)
    assert "annotations" not in q("GET", path, client=a.viewer)
    assert q("POST", "/oncology/search", {"filters": {}}, client=a.viewer)["stats"]["total"] == ns
    a.ok(study + " 接入、质控、病程关联、独立发布", patients=ns, events=stats["events"])
    files = {}
    for fmt in ("csv", "jsonl", "zip"):
        files[fmt] = a.download(dataset["datasetId"], fmt)
        if export_dir:
            export_dir.mkdir(parents=True, exist_ok=True)
            with (export_dir / f"{study}.{fmt}").open("xb") as f:
                f.write(files[fmt])
        a.ok(study + " " + fmt + " 双审下载", size=len(files[fmt]))
    checks = validate_files(files, dataset, study, stats)
    focused = a.download(strict["datasetId"], "zip")
    if export_dir:
        with (export_dir / f"{study}.strict.zip").open("xb") as f:
            f.write(focused)
    checks["strict"] = validate_strict(files, focused, strict)
    checks["downloads"]["strict.zip"] = {"bytes": len(focused), "sha256": hashlib.sha256(focused).hexdigest()}
    a.ok(study + " 严格队列双审与逐项重算", **checks["strict"])
    checks["reconciliation"] = reconcile(study, files["zip"])
    a.ok(study + " 公开原件与导出内容独立对账", **checks["reconciliation"])
    assert q("GET", "/audit/verify", client=a.review_a)["valid"]
    a.ok(study + " 三份文件逐患者回读", patients=ns, labels=checks["labels"])
    return dict(study=study, tenant=a.tid, id=dataset["datasetId"], strict=strict["datasetId"],
                strictCount=strict["stats"]["patientCount"], ref=ref, version=version(a),
                stats=stats, input=summary["stats"], sourceHash=summary["sourceHash"], checks=checks)


def recovery(audit, folder, result):
    spec = importlib.util.spec_from_file_location("recovery", ROOT / "scripts/data-backup.py")
    recovery_tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recovery_tools)
    audit.server.stop()
    backup, restored = folder / "backup.zip", folder / "restored"
    manifest = recovery_tools.backup(folder / "data", backup)
    assert recovery_tools.restore(backup, restored) == manifest
    if (folder / "exports").is_dir():
        from oncology_receipts import check
        for study, r in result.items():
            verified = check(restored / "research/research.sqlite3", folder / "exports", study)
            assert verified["checks"] == r["checks"]
            assert verified["version"] == r["version"] and verified["tenant"] == r["tenant"]
            audit.ok(study + " 恢复库逐文件核对下载摘要与两次审批", files=len(verified["receipts"]))
    audit.server.start(restored)
    audit.login()
    q = audit.query
    for study, r in result.items():
        audit.tid = r["tenant"]
        summary = q("GET", "/oncology/summary")
        assert summary["stats"] == r["input"] and summary["sourceHash"] == r["sourceHash"]
        assert version(audit) == r["version"]
        datasets = q("GET", "/bootstrap", client=audit.viewer)["datasets"]
        assert {d["datasetId"] for d in datasets} == {r["id"], r["strict"]}
        path = "/oncology/patients/" + r["ref"]
        person = q("GET", path)
        assert "annotations" not in person
        if study == "ispy":
            mr = next(s for s in person["series"] if s["modality"] == "MR")
            raw = q("GET", f'/oncology/frames/{mr["seriesKey"]}/{mr["frames"]//2+1}')
            Image.open(io.BytesIO(raw)).verify()
        for other in result.values():
            if r["tenant"] != other["tenant"]:
                q("GET", "/oncology/patients/" + other["ref"], expected=404)
        request = q("POST", "/exports", {"datasetId": r["strict"], "format": "csv", "purpose": "恢复及撤回测试",
                                         "expiresInHours": 1, "maxDownloads": 1}, client=audit.viewer)
        export = "/exports/" + request["id"]
        q("POST", export + "/review", pc.APPROVE, client=audit.review_a)
        q("POST", export + "/review", pc.APPROVE, client=audit.review_a, expected=403)
        q("POST", export + "/review", pc.APPROVE, client=audit.review_b)
        release = q("POST", "/release/revoke", {"version": r["version"], "comment": "恢复副本撤回验证"},
                    client=audit.review_b)
        assert release["status"] == "REVOKED"
        q("POST", export + "/download", {}, expected=409, client=audit.viewer)
        q("GET", path, expected=403, client=audit.viewer)
        assert q("GET", "/audit/verify", client=audit.review_a)["valid"]
        audit.ok(study + " 备份恢复、去重审核与撤回阻断", files=len(manifest["files"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", choices=["both", "msk", "ispy"], default="both")
    parser.add_argument("--browser", action="store_true", help="用独立的浏览器会话核对病程、发布、双审及下载")
    parser.add_argument("--jar", type=Path, default=pc.JAR, help="待验收的本地构建")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("验收时不能禁用断言")
    os.umask(0o077)
    REPORT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oncology-qa-") as tmp:
        folder = Path(tmp)
        server = pc.smoke.Server(shutil.which("java"), args.jar.resolve(), folder)
        try:
            server.start(folder / "data")
            audit = pc.Audit(server)
            result = {}
            for study in STUDIES if args.study == "both" else [args.study]:
                audit.new(STUDIES[study][0])
                if args.browser:
                    result[study] = {"tenant": audit.tid}
                else:
                    a = audit.query("POST", "/oncology/import", {"study": study})
                    audit.ok("固定来源校验通过", patients=a["patients"], events=a["events"])
                    result[study] = exercise(audit, study, folder / "exports")
            if args.browser:
                from oncology_browser import run
                base = server.base.removesuffix("/api/pilot/v1")
                def after_import(kind, item):
                    audit.tid = item["tenant"]
                    a = audit.query("GET", "/oncology/summary")["stats"]
                    item["input"] = a
                    audit.ok(kind + " 通过页面校验并导入", patients=a["patients"], events=a["events"])
                    if kind == "ispy":
                        candidates = audit.query("POST", "/oncology/search", {"filters": {"criteria": ["matched"]}})
                        item["testRef"] = imaging_case(audit, candidates)
                audit.results.extend(run(base, audit.password, result, REPORT / "browser", after_import=after_import))
            else:
                recovery(audit, folder, result)
            mode = "browser" if args.browser else "http"
            report = {"completed": dt.datetime.now().astimezone().isoformat(), "status": "PASS",
                      "scope": "isolated", "studies": result, "tests": audit.results, "mode": mode}
            (REPORT / f"{mode}-{args.study}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
        except BaseException:
            print((folder / "server.log").read_text(errors="replace")[-800:])
            raise
        finally:
            server.stop()


if __name__ == "__main__":
    main()
