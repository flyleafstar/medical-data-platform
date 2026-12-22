"""Read the fixed MSK-CHORD release without turning patient-level events into cancer-specific facts."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import json
from operator import itemgetter
from pathlib import Path
import sys
import zlib

from app.oncology_schema import CANCER_TYPES, EVENTS, partitions


def packed(obj):
    return zlib.compress(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(), 3)


def band(value):
    if value in (None, ""):
        return "未提供"
    age = int(float(value))
    if not 0 <= age <= 120:
        raise ValueError("年龄越界")
    return "80+" if age >= 80 else f"{age // 10 * 10}–{age // 10 * 10 + 9}"


def read_rows(root: Path, name, counts, columns=None):
    filename = f"data_{name}.txt" if name != "cna_hg19" else "data_cna_hg19.seg"
    with (root / filename).open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.reader((line for line in handle if not line.startswith("#")), delimiter="\t", quoting=csv.QUOTE_NONE)
        header = next(rows)
        if len(set(header)) != len(header):
            raise ValueError(f"{filename} 列名重复")
        select = itemgetter(*(header.index(field) for field in columns)) if columns else None
        n = 0
        for n, row in enumerate(rows, start=1):
            if len(row) != len(header):
                raise ValueError(f"{filename} 第 {n} 条记录列数不符")
            yield select(row) if select else dict(zip(header, row))
        counts[filename] = n


def read_samples(root, patients, counts):
    samples = {}
    patient_samples = defaultdict(list)
    for r in read_rows(root, "clinical_sample", counts):
        pid, sid = r["PATIENT_ID"], r["SAMPLE_ID"]
        if pid not in patients or not sid or sid in samples:
            raise ValueError("样本归属缺失或重复")
        item = {
            "id": f"S{len(patient_samples[pid]) + 1}", "cohort": CANCER_TYPES[r["CANCER_TYPE"]],
            "subtype": r["CANCER_TYPE_DETAILED"], "type": r["SAMPLE_TYPE"], "panel": r["GENE_PANEL"],
            "primarySite": r["PRIMARY_SITE"], "oncotree": r["ONCOTREE_CODE"],
            "tmb": r["TMB_NONSYNONYMOUS"] or None, "msi": r["MSI_TYPE"] or None,
            "pdL1": r["PDL1_POSITIVE"] or None, "purity": r["TUMOR_PURITY"] or None,
            "mutations": [], "structural": [], "copyNumber": None, "segments": 0,
        }
        patient_samples[pid].append(item)
        samples[sid] = pid, item
    if set(patient_samples) != set(patients):
        raise ValueError("存在未关联样本的患者")

    panels = set()
    for sid, *types in read_rows(root, "gene_panel_matrix", counts,
                                 ["SAMPLE_ID", "mutations", "cna", "structural_variants"]):
        if sid in panels or sid not in samples or set(types) != {samples[sid][1]["panel"]}:
            raise ValueError("测序面板与样本不符")
        panels.add(sid)
    if panels != samples.keys():
        raise ValueError("样本缺少面板记录")
    for name, column, fields in (
        ("mutations", "mutations", ["Tumor_Sample_Barcode", "Hugo_Symbol", "HGVSp_Short", "Variant_Classification"]),
        ("sv", "structural", ["Sample_Id", "Site1_Hugo_Symbol", "Site2_Hugo_Symbol", "Class"]),
    ):
        for sid, gene, value, kind in read_rows(root, name, counts, fields):
            if sid not in samples:
                raise ValueError("变异记录没有对应测序样本")
            samples[sid][1][column].append([gene, value, kind])

    # Preserve the distinction between a neutral call, unassayed gene and absent sample.
    with (root / "data_cna.txt").open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE)
        header, *ids = next(rows)
        if header != "Hugo_Symbol" or not set(ids) <= samples.keys() or len(ids) != len(set(ids)):
            raise ValueError("拷贝数矩阵样本不符")
        calls = [{"neutral": 0, "unavailable": 0, "changes": []} for _ in ids]
        for n, row in enumerate(rows, 1):
            if len(row) != len(ids) + 1:
                raise ValueError("拷贝数矩阵行宽错误")
            for cell, val in zip(calls, row[1:]):
                if val == "NA":
                    cell["unavailable"] += 1
                elif val == "0":
                    cell["neutral"] += 1
                else:
                    cell["changes"].append([row[0], val])
        for sid, cell in zip(ids, calls):
            samples[sid][1]["copyNumber"] = cell
        counts["data_cna.txt"] = n
    return samples, patient_samples


def load_segments(root, db, tid, samples, refs, counts):
    # Kept outside the timeline to avoid expanding >1M segment rows on each patient read.
    segments = defaultdict(bytearray)
    for sid, chrom, start, stop, markers, mean in read_rows(
            root, "cna_hg19", counts, ["ID", "chrom", "loc.start", "loc.end", "num.mark", "seg.mean"]):
        if sid not in samples or int(start) > int(stop):
            raise ValueError("基因区间或样本归属异常")
        samples[sid][1]["segments"] += 1
        segments[sid].extend(f"{chrom}\t{start}\t{stop}\t{markers}\t{mean}\n".encode())
    db.executemany("INSERT INTO oncology_segments VALUES (?,?,?,?)", (
        (tid, refs[samples[sid][0]], samples[sid][1]["id"], zlib.compress(content, 3))
        for sid, content in segments.items()
    ))


def timeline(root, patients, samples, counts):
    data = defaultdict(lambda: defaultdict(list))
    for name, (_, fields) in EVENTS.items():
        columns = ["PATIENT_ID", "START_DATE", *fields.split()]
        for pid, day, *values in read_rows(root, "timeline_" + name, counts, columns):
            if pid not in patients:
                raise ValueError(f"{name} 患者归属异常")
            day = int(day)
            values = [sys.intern(x.strip()) if x.strip() else None for x in values]
            if name == "treatment" and values[0] is not None:
                values[0] = int(values[0])
                if values[0] < day:
                    raise ValueError("用药结束早于开始")
            if name in ("specimen", "specimen_surgery"):
                sid = values[0]
                if sid not in samples or samples[sid][0] != pid:
                    raise ValueError("测序事件和样本的患者编号不一致")
                values[0] = samples[sid][1]["id"]
            data[pid][name].append([day, *values])
    return data


def milestones(events):
    """Dates of recorded events only. Never infer PFS, response, causality or a therapy line."""
    diagnoses = [r[0] for r in events.get("diagnosis", [])]
    diagnosis = min(diagnoses, default=None)
    drugs = [r for r in events.get("treatment", []) if r[3] and diagnosis is not None and r[0] > diagnosis]
    first = min((r[0] for r in drugs), default=None)
    later = [r for r in events.get("progression", []) if first is not None and r[0] > first]
    determinate = {r[0] for r in later if r[1] in ("Y", "N")}
    return {"diagnosisDay": diagnosis, "drugDay": first,
            "drugsOnDay": sorted({r[3] for r in drugs if r[0] == first}),
            "assessmentDay": min((r[0] for r in later), default=None),
            "firstDefiniteDay": min(determinate, default=None), "lastDefiniteDay": max(determinate, default=None),
            "firstProgressionDay": min((r[0] for r in later if r[1] == "Y"), default=None),
            "definiteDays": len(determinate)}


def flags_for(events, course=None):
    c = course or milestones(events)
    return (bool(events.get("diagnosis")), any(r[3] for r in events.get("treatment", [])),
            bool(events.get("surgery")), bool(events.get("radiation")), bool(events.get("progression")),
            c["assessmentDay"] is not None, c["definiteDays"], False)


def import_msk(root, conn, tid, make_ref):
    counts = {}
    patients, refs = {}, {}
    for r in read_rows(root, "clinical_patient", counts):
        pid = r["PATIENT_ID"]
        if not pid or pid in patients:
            raise ValueError("患者编号为空或重复")
        patients[pid], refs[pid] = r, make_ref()
    samples, patient_samples = read_samples(root, patients, counts)
    splits = partitions({pid: {s["cohort"] for s in patient_samples[pid]} for pid in patients})
    load_segments(root, conn, tid, samples, refs, counts)
    events = timeline(root, patients, samples, counts)
    cohorts = Counter()
    multiple = 0
    for pid, p in patients.items():
        ref = refs[pid]
        groups = events.pop(pid, {})
        for items in groups.values():
            items.sort(key=itemgetter(0))
        specimen = patient_samples[pid]
        if len({s["cohort"] for s in specimen}) != len(specimen):
            raise ValueError("同一癌种有多份样本，请先核对队列定义")
        if len(specimen) > 1:
            multiple += 1
        course = milestones(groups)
        flags = flags_for(groups, course)
        issues = []
        if not flags[0]:
            issues.append("NO_DIAGNOSIS")
        if len(specimen) > 1:
            issues.append("MULTIPLE_PRIMARIES")
        if not flags[4]:
            issues.append("NO_ASSESSMENT")
        if any(r[1] == "Indeterminate" for r in groups.get("progression", [])):
            issues.append("INDETERMINATE")
        profile = {"smoking": p["SMOKING_PREDICTIONS_3_CLASSES"], "pdL1": p["HISTORY_OF_PDL1"] or None,
                   "osMonths": float(p["OS_MONTHS"]) if p["OS_MONTHS"] else None}
        labels = sum(r[1] in ("Y", "N") for r in groups.get("progression", []))
        row = (tid, ref, p["GENDER"], band(p["CURRENT_AGE_DEID"]), p["STAGE_HIGHEST_RECORDED"],
               p["OS_STATUS"].split(":")[-1], sum(map(len, groups.values())), labels, *flags,
               ",".join(issues), packed({"profile": profile, "events": groups, "samples": specimen, "course": course}))
        conn.execute("INSERT INTO oncology_patients VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*row, splits[pid]))
        facets = {("agent", r[3]) for r in groups.get("treatment", []) if r[3]}
        facets.update(("site", r[1]) for r in groups.get("tumor_sites", []) if r[1])
        if course["firstProgressionDay"] is not None:
            facets.add(("progressed", "Y"))
        conn.executemany("INSERT INTO oncology_facets VALUES (?,?,?,?)", (
            (tid, ref, field, value) for field, value in facets))
        for sample in specimen:
            cohort = sample["cohort"]
            cohorts[cohort] += 1
            genes = {v[0].upper() for v in sample["mutations"] if v[0]}
            conn.execute("INSERT INTO oncology_members VALUES (?,?,?,?,?)",
                         (tid, ref, cohort, sample["subtype"], "|" + "|".join(sorted(genes)) + "|"))
    return {"patients": len(patients), "cohorts": dict(cohorts), "multiplePrimaries": multiple,
            "samples": len(samples), "files": counts, "timelines": len(EVENTS),
            "events": sum(v for k, v in counts.items() if k.startswith("data_timeline_")),
            "mutations": counts["data_mutations.txt"], "structural": counts["data_sv.txt"],
            "segments": counts["data_cna_hg19.seg"]}
