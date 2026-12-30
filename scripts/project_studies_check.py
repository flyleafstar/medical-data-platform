"""Optional full-project checks for public documents, images, slides and longitudinal studies."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from oncology_check import STUDIES, masked
from project_check import pc, pointer, workflow
from project_spaces_check import OUT, PURPOSE, action, authorize, receipt

MEDIA = {
    "notes": "personId episodeId noteDomain deidCleanText",
    "images": "episodeId modalityCode studyDateShifted instanceSliceCount pixelDeidVerified",
    "slides": "episodeId widthPx heightPx pageNumber pageCount",
}
STUDY = {"study": "personId sex age_band stage outcome event_count followups has_diagnosis "
                  "has_drug has_surgery has_radiation has_path"}


def exercise(a, folder, kind):
    q = a.query
    media = kind == "media"
    fields = {d: v.split() for d, v in (MEDIA if media else STUDY).items()}
    if media:
        title, cohort, name, n = "多模态公开样本", "", "多模态", 33
    else:
        title, cohort, name, n = STUDIES[kind]
    a.tid = q("POST", "/projects", dict(title=title, goal=PURPOSE, scope={"fields": fields}))["tenantId"]
    authorize(a, {"review_a":"REVIEW", "review_b":"REVIEW", "viewer":"READ"})
    if media:
        originals = workflow.upload_media(a, folder, pc.prepare(True))
    else:
        q("POST", "/oncology/import", {"study":kind})
    board = q("GET", "/projects")
    p = board["projects"][0]
    sources = [pointer(b) for b in board["assets"] if b["step"] == "ingest"]
    task = action(a, p, "bind", sources=sources, version=board["version"], cohort=cohort)["taskId"]
    for op in ("start", "govern", "submit", "approve"):
        if media and op == "govern":
            workflow.verify_sources(a, {"episodeIds":originals}, project=True)
            current = q("GET", "/projects")
            batch = next(b for b in current["assets"] if b["id"] == current["projects"][0]["governanceId"])
            assert batch["stale"]
            q("POST", "/batches/change", dict(pointer(batch), action="check"))
        if media and op == "submit":
            scan = q("GET", "/qc/scan")
            assert scan["events"] == n
            stats = {i["code"]: i["stats"] for i in scan["items"] if i["domain"] in ("EMR","PACS","PATH")}
            assert stats["EMR-TEXT"]["records"] == 9 and not stats["EMR-TEXT"]["hits"], stats
            assert stats["PACS-TYPE"]["records"] == stats["STD-PACS"]["records"] == 13, stats
            for code, records, hits in [("EMR-DATE",9,9), ("EMR-PAGES",2,0), ("PACS-BODY",13,8),
                                        ("PACS-REPORT",13,13), ("PACS-THICKNESS",3,1), ("PATH-SIZE",22,0),
                                        ("PATH-PAGE",22,0), ("PATH-SCALE",4,0)]:
                assert stats[code] == dict(records=records, hits=hits, events=hits, people=0), (code, stats[code])
            a.ok("项目文书、影像与切片质控试跑", checks=stats)
            assert len(q("POST", "/fusion/execute", {})) == n
        p = q("GET", "/projects")["projects"][0]
        action(a, p, "task", a.review_a if op == "approve" else None, taskId=task, action=op, comment=PURPOSE)
    p = q("GET", "/projects")["projects"][0]
    assert p["ready"] and p["passed"] == n
    if kind == "ispy":
        assert p["inventory"]["series"] == 9032
    a.ok(title, reviewed=n, series=p["inventory"].get("series", 0))
    for domain, names in fields.items():
        group = action(a, p, "cohort", name=name+domain, criteria={"domain":domain})
        sel = dict(fields=names, domain=domain, rows="hit", period="event", start="", end="")
        spec = dict(cohortId=group["id"], selection=sel)
        preview = action(a, p, "preview-extract", **spec)
        ds = action(a, p, "freeze", name=name+domain, versionTag="v1", preview=preview["proof"],
                    confirm=True, **spec)["datasetId"]
        req, rows = receipt(a, ds, preview, "zip", names)
        if domain == "study":
            masked(json.dumps(rows).encode())
            assert len(rows) == n == len({r["personId"] for r in rows})
            assert sum(r["event_count"] for r in rows) == {"msk":620354, "ispy":2128}[kind]
        if domain == "images":
            assert len(rows) == 13 and sum(r["instanceSliceCount"] for r in rows) == 195
            assert not any(r["pixelDeidVerified"] for r in rows)
        if domain == "notes":
            assert len(rows) == 9 and all(r["deidCleanText"] for r in rows)
        if domain == "slides":
            assert len(rows) == 22 and all(r["widthPx"] and r["heightPx"] for r in rows)
        a.ok(kind + " · " + domain, rows=len(rows), columns=len(names))
        yield a.tid, req["id"], req["fileHash"]


def main(kinds):
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="specialty-test-") as tmp:
        folder = Path(tmp)
        server = pc.smoke.Server(shutil.which("java"), os.getenv("PILOT_QA_JAR") or pc.JAR, folder)
        try:
            server.start(folder/"data")
            a = pc.Audit(server)
            files = [result for kind in kinds for result in exercise(a, folder, kind)]
            server.stop()
            server.start(folder/"data")
            a.login()
            for tid, key, digest in files:
                a.tid = tid
                raw = a.query("POST", "/exports/"+key+"/download", {}, client=a.viewer)
                assert hashlib.sha256(raw).hexdigest() == digest
                assert a.query("GET", "/audit/verify", client=a.review_b)["valid"]
            a.ok("重启后重新下载，文件与审计链复核通过", versions=len(files))
            (OUT/"project-studies.json").write_text(json.dumps(a.results, ensure_ascii=False, indent=2))
        finally:
            server.stop()


if __name__ == "__main__":
    main(sys.argv[1:] or ["media", *STUDIES])
