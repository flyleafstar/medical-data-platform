"""Read-only audit of locally approved *public test* exports. Never access pilot authentication data."""
from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
from zipfile import ZipFile

from oncology_check import ROOT, REPORT, STUDIES, validate_files, validate_strict
from oncology_reconcile import reconcile

FORMATS = ("csv", "jsonl", "zip", "strict.zip")


def check_source_storage(db, source):
    """Match the batch to pinned inputs and the external image cache, including on a restored copy."""
    tid, study = source["tenant_id"], source["study"]
    batch, = db.execute("""SELECT manifest_json FROM import_batches
        WHERE tenant_id=? AND batch_id=? AND source_type='PUBLIC_ONCOLOGY'""", (tid, source["batch_id"]))
    manifest = json.loads(batch["manifest_json"])
    pinned = json.loads((ROOT / "tests/fixtures/oncology/sources.json").read_text())
    expected = {r["file"].split("/", 1)[1]: (r["size"], r["sha256"]) for r in pinned
                if r["file"].startswith(study + "/")}
    assert len(manifest) == len(expected) == (58 if study == "msk" else 3)
    assert {r["relativePath"]: (r["size"], r["sha256"]) for r in manifest} == expected
    for name, (size, sha) in expected.items():
        path = REPORT.parent / "sources" / study / name
        assert path.stat().st_size == size
        with path.open("rb") as f:
            assert hashlib.file_digest(f, "sha256").hexdigest() == sha
    fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode())
    keys = set()
    instances = frames = 0
    for row in db.execute("""SELECT archive,checksum,frame_hashes,instances,frames FROM oncology_series
                            WHERE tenant_id=? ORDER BY archive""", (tid,)):
        key, digest, hashes, count, depth = row
        assert re.fullmatch(r"[a-f0-9-]{36}", key) and key not in keys
        keys.add(key)
        archive = REPORT.parent / "ispy-series" / key[:2] / (key + ".zip")
        pixels = json.loads(archive.with_suffix(".check").read_text())
        assert count == pixels["instances"] and depth == pixels["frames"]
        assert len(hashes) == count * 32 and hashlib.sha256(hashes).hexdigest() == digest == pixels["content"]
        with archive.open("rb") as f:
            assert hashlib.file_digest(f, "sha256").hexdigest() == pixels["zip"], "影像缓存与像素核验结果不符"
        fingerprint.update(digest.encode())
        instances += count
        frames += depth
    assert fingerprint.hexdigest() == source["evidence_hash"], "接入原件和登记的影像摘要不一致"
    if study == "ispy":
        assert (len(keys), instances, frames) == (9032, 387680, json.loads(source["stats"])["frames"])
    else:
        assert not keys
    return {"files": len(manifest), "series": len(keys), "instances": instances, "frames": frames}


def audit_chain(db, tid):
    previous = "0" * 64
    counts = Counter()
    refs = {}
    for r in db.execute("SELECT * FROM audit_chain WHERE tenant_id=? ORDER BY audit_id", (tid,)):
        assert r["prev_sm3_hash"] == previous, "审计记录前序摘要不一致"
        text = "|".join(r[k] for k in ("prev_sm3_hash", "tenant_id", "module_name", "action_code",
                                        "target_biz_id", "diff_summary_json", "created_at"))
        previous = hashlib.new("sm3", text.encode()).hexdigest().upper()
        assert r["curr_sm3_hash"] == previous, "审计摘要不一致"
        counts[r["action_code"]] += 1
        if r["action_code"].startswith("EXPORT_"):
            refs.setdefault(r["target_biz_id"], []).append((r["action_code"], json.loads(r["diff_summary_json"])))
    assert counts["ONCOLOGY_IMPORT"] == 1 and counts["WORKSPACE_PUBLISHED"] >= 1
    return counts, refs, previous


def receipt(db, tid, ds_id, version, fmt, digest, log):
    rows = list(db.execute("""SELECT id,requested_by,first_reviewer,second_reviewer,download_count,max_downloads,
        status,artifact IS NULL AS released FROM controlled_exports WHERE tenant_id=? AND dataset_id=? AND version=?
        AND format=? AND file_hash=? AND status IN ('APPROVED','EXPIRED') AND download_count>=1 ORDER BY created_at DESC""",
        (tid, ds_id, version, fmt, digest)))
    assert rows, f"本机找不到这个 {fmt} 文件对应的已审批下载"
    r = rows[0]
    actors = {r["requested_by"], r["first_reviewer"], r["second_reviewer"]}
    assert len(actors) == 3 and all(actors)
    assert 1 <= r["download_count"] <= r["max_downloads"]
    assert r["download_count"] != r["max_downloads"] or r["released"]
    events = log[r["id"]]
    assert [event[0] for event in events] == [
        "EXPORT_REQUEST", "EXPORT_PENDING_SECOND", "EXPORT_APPROVED", *(["EXPORT_DOWNLOAD"] * r["download_count"])]
    assert all(event[1]["fileHash"] == digest for event in events)
    assert events[0][1]["datasetId"] == ds_id and events[0][1]["version"] == version
    return {"id": r["id"], "format": fmt, "sha256": digest, "approvals": 2, "downloads": r["download_count"],
            "limit": r["max_downloads"], "artifactReleased": bool(r["released"])}


def linkage(db, name, files):
    """Match delivered bytes with the exact version, approvals, membership and audited download."""
    snapshots, receipts = {}, {}
    with ZipFile(io.BytesIO(files["zip"])) as z:
        manifest = json.loads(z.read("manifest.json"))
    source, = db.execute("""SELECT s.* FROM oncology_sources s JOIN research_datasets d USING(tenant_id)
        WHERE d.dataset_id=? AND s.study=?""", (manifest["datasetId"], name))
    tid = source["tenant_id"]
    release, = db.execute("SELECT status,version FROM workspace_releases WHERE tenant_id=?", (tid,))
    assert release["status"] == "PUBLISHED" and release["version"] == manifest["version"]
    assert manifest["sourceHash"] == source["evidence_hash"]
    counts, log, audit_head = audit_chain(db, tid)
    for k in ("zip", "strict.zip"):
        with ZipFile(io.BytesIO(files[k])) as z:
            meta = json.loads(z.read("manifest.json"))
        r, = db.execute("SELECT * FROM research_datasets WHERE tenant_id=? AND dataset_id=?",
                        (tid, meta["datasetId"]))
        assert r["version_tag"] == meta["versionTag"]
        assert meta["sourceHash"] == source["evidence_hash"] and meta["version"] == release["version"]
        assert meta["cohort"] == STUDIES[name][1]
        stats = json.loads(r["stats_json"])
        detail = {"datasetId": r["dataset_id"], "episodeIds": json.loads(r["episode_ids_json"]),
                  "splits": json.loads(r["splits_json"])}
        assert stats["patientCount"] == meta["patients"] and stats["crossSplitPatientOverlap"] == 0
        assert Counter(detail["splits"].values()) == Counter(meta["splitCounts"])
        snapshots[k] = detail
    assert snapshots["zip"]["datasetId"] != snapshots["strict.zip"]["datasetId"]
    for k in FORMATS:
        ds_id = snapshots["strict.zip" if k == "strict.zip" else "zip"]["datasetId"]
        sha = hashlib.sha256(files[k]).hexdigest()
        receipts[k] = {**receipt(db, tid, ds_id, release["version"], k.split(".")[-1], sha, log),
                       "bytes": len(files[k])}
    labels, events, total = db.execute("""SELECT sum(p.labels),sum(p.event_count),count(*) FROM oncology_patients p
        JOIN oncology_members m USING(tenant_id,ref) WHERE tenant_id=? AND m.cohort=?""",
        (tid, manifest["cohort"])).fetchone()
    assert total == STUDIES[name][3]
    inputs = json.loads(source["stats"])
    inputs.pop("files", None)
    return snapshots, {"tenant": tid, "version": release["version"], "status": release["status"],
                       "sourceHash": source["evidence_hash"], "input": inputs, "storage": check_source_storage(db, source),
                       "labels": labels, "events": events, "auditEntries": sum(counts.values()), "auditValid": True,
                       "auditHead": audit_head,
                       "format": manifest.get("format"),
                       "receipts": receipts}


def check(db_path: Path, folder: Path, name: str):
    files = {k: (folder / (name + "." + k)).read_bytes() for k in FORMATS}
    conn = sqlite3.connect(db_path.resolve().as_uri()+"?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        snapshots, result = linkage(conn, name, files)
    finally:
        conn.close()
    # Only a previously approved, downloaded file with a matching hash can use the v1 reader.
    historical = result["format"] == "lingshu-oncology-v1"
    checks = validate_files(files, snapshots["zip"], name, result, historical=historical)
    checks["strict"] = validate_strict(files, files["strict.zip"], snapshots["strict.zip"], historical=historical)
    checks["reconciliation"] = reconcile(name, files["zip"])
    assert checks["reconciliation"]["sourceMatched"] == checks["patients"]
    return dict(result, checks=checks, id=snapshots["zip"]["datasetId"], strict=snapshots["strict.zip"]["datasetId"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--study", choices=["both", *STUDIES], default="both")
    p.add_argument("--data-dir", type=Path, default=ROOT/".data")
    p.add_argument("--compare-restored", type=Path, help="同时核对离线恢复到另一目录的副本")
    p.add_argument("--exports", type=Path, default=REPORT.parent/"exports")
    p.add_argument("--report", type=Path)
    args = p.parse_args()
    if not __debug__:
        raise SystemExit("请勿使用 -O 跳过断言")
    os.umask(0o077)
    results = {}
    original = args.data_dir / "research/research.sqlite3"
    restored = args.compare_restored / "research/research.sqlite3" if args.compare_restored else None
    if restored and (not restored.is_file() or restored.samefile(original)):
        raise SystemExit("请选择恢复到其他目录的科研数据库副本")
    for name in STUDIES if args.study == "both" else [args.study]:
        missing = [name + "." + k for k in FORMATS if not (args.exports / (name + "." + k)).is_file()]
        if missing:
            raise SystemExit("请先将本机已审批的测试文件放到 " + str(args.exports) + "，缺少 " + "、".join(missing))
        results[name] = check(original, args.exports, name)
        print(name, "已核对四份文件、两次审核、发布版本和审计链", results[name]["checks"]["patients"], "人")
        if restored:
            other = check(restored, args.exports, name)
            changed = sorted(k for k in results[name] if results[name][k] != other.get(k))
            if changed:
                raise SystemExit(f"{name} 恢复副本与当前库存在差异，请核对备份时点和审计记录 " + "、".join(changed))
            print(name, "恢复副本与原库一致，已比对来源、成员、分组、审批、文件摘要和完整审计链")
    target = args.report or REPORT / ("receipts-" + args.study + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    report = {"status": "PASS", "completed": dt.datetime.now().astimezone().isoformat(),
              "scope": "approved_public_downloads", "studies": results}
    if restored:
        report["restoredMatch"] = True
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
