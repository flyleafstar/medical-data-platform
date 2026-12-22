"""Recreate public study versions in an isolated lab, then re-use them via actual project APIs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile

import oncology_check as studies
from project_check import OUT, ProjectRun, pc


def replay(a, study, baseline):
    q = a.query
    title, cohort, _, n = studies.STUDIES[study]
    strict_count = baseline["strictCount"]
    old = {d["datasetId"]: d for d in q("GET", "/datasets")}
    full = old[baseline["id"]]
    strict = old[baseline["strict"]]
    whole = ProjectRun(a, title + " · 全队列")
    scope = whole.begin(full, n)
    assert scope["inventory"]["events"] == baseline["stats"]["events"]
    assert scope["inventory"]["series"] == (9032 if study == "ispy" else 0)
    current = whole.freeze(full)
    focused = ProjectRun(a, title + " · 严格队列")
    small = focused.begin(strict, strict_count)
    assert small["inventory"]["events"] == baseline["checks"]["strict"]["events"]
    scoped = q("POST", "/oncology/search", {"projectId": focused.pid, "filters": {"cohort": cohort}})
    assert scoped["stats"]["total"] == strict_count
    assert sum(r["n"] for r in scoped["subtypes"]) == strict_count
    assert {r["ref"] for r in scoped["patients"]} <= set(strict["episodeIds"])
    smaller = focused.freeze(strict)
    assert all(run.refresh().project["stage"] == "PUBLISH" for run in (whole, focused))
    a.release()
    files = {fmt: a.download(current["datasetId"], fmt) for fmt in ("csv", "jsonl", "zip")}
    checks = studies.validate_files(files, current, study, baseline["stats"])
    narrow = studies.validate_strict(files, a.download(smaller["datasetId"], "zip"), smaller)
    match = studies.reconcile(study, files["zip"])
    a.ok(study + " 原始资料与项目交付逐人对账", **match)
    return {"full": whole.completed(current), "strict": focused.completed(smaller, 1),
            "reconciliation": match,
            "strictCheck": narrow, "events": baseline["stats"]["events"], "series": checks["series"],
            "instances": checks["instances"], "labels": checks["labels"]}


def main():
    if not __debug__:
        raise RuntimeError("验收时不能禁用断言")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", choices=["both", "msk", "ispy"], default="both")
    choice = parser.parse_args().study
    os.umask(0o077)
    OUT.mkdir(parents=True, exist_ok=True)
    results = {}
    with tempfile.TemporaryDirectory(prefix="project-oncology-") as tmp:
        folder = Path(tmp)
        server = pc.smoke.Server(shutil.which("java"), pc.JAR, folder)
        tenants = {}
        try:
            server.start(folder / "data")
            audit = pc.Audit(server)
            for study in studies.STUDIES if choice == "both" else [choice]:
                audit.new(studies.STUDIES[study][0])
                tenants[study] = audit.tid
                audit.query("POST", "/oncology/import", {"study": study})
                initial = studies.exercise(audit, study)
                results[study] = replay(audit, study, initial)
            server.stop()
            server.start(folder / "data")
            audit.login()
            for study, tid in tenants.items():
                audit.tid = tid
                board = audit.query("GET", "/projects")
                assert len(board["projects"]) == 2
                assert all(p["ready"] and p["stage"] == "DELIVERED" for p in board["projects"])
                assert audit.query("GET", "/audit/verify", client=audit.review_b)["valid"]
        finally:
            server.stop()
    (OUT / f"oncology-projects-{choice}.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print("专题库项目全流程与重启验证通过")


if __name__ == "__main__":
    main()
