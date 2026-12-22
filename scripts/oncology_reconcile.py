"""Reconcile approved files with the public sources. Do not retain an ID crosswalk.

This verifier does not import the application or use its database. It compares multisets
of patient-level digests so a row assigned to the wrong patient also fails verification.
"""
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1] / "output/oncology"


def signature(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()).digest()


def table(filename):
    with (ROOT / "sources/msk" / filename).open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader((line for line in f if not line.startswith("#")), delimiter="\t", quoting=csv.QUOTE_NONE)


def check_course(patient):
    e = patient["events"]
    first = min((v[0] for v in e.get("diagnosis", [])), default=None)
    treated = [v for v in e.get("treatment", []) if v[3] and first is not None and first < v[0]]
    treatment = min((v[0] for v in treated), default=None)
    after = [v for v in e.get("progression", []) if treatment is not None and v[0] > treatment]
    days = sorted({v[0] for v in after if v[1] in ("Y", "N")})
    assert patient["path"] == bool(after) and patient["followups"] == len(days)
    course = patient["course"]
    assert course["diagnosisDay"] == first and course["drugDay"] == treatment
    assert course["drugsOnDay"] == sorted({v[3] for v in treated if v[0] == treatment})
    assert course["assessmentDay"] == (after[0][0] if after else None)
    assert course["firstDefiniteDay"] == (days[0] if days else None)
    assert course["lastDefiniteDay"] == (days[-1] if days else None)
    assert course["firstProgressionDay"] == next((v[0] for v in after if v[1] == "Y"), None)
    assert course["definiteDays"] == len(days)


def msk(archive, schema):
    samples = list(table("data_clinical_sample.txt"))
    patients = {s["PATIENT_ID"] for s in samples if s["CANCER_TYPE"] == "Non-Small Cell Lung Cancer"}
    assert len(patients) == 7809
    by_patient, by_sample, owner = defaultdict(list), {}, {}
    for s in samples:
        pid, sid = s["PATIENT_ID"], s["SAMPLE_ID"]
        if pid in patients:
            group = by_patient[pid]
            record = {"id": "S"+str(len(group)+1), "panel": s["GENE_PANEL"], "subtype": s["CANCER_TYPE_DETAILED"],
                      "oncotree": s["ONCOTREE_CODE"], "mutations": [], "structural": [], "copyNumber": None,
                      "segments": 0}
            assert sid not in by_sample
            owner[sid], by_sample[sid] = pid, record
            group.append(record)
    for row in table("data_mutations.txt"):
        sid = row["Tumor_Sample_Barcode"]
        if sid in by_sample:
            by_sample[sid]["mutations"].append([row["Hugo_Symbol"], row["HGVSp_Short"], row["Variant_Classification"]])
    for row in table("data_sv.txt"):
        sid = row["Sample_Id"]
        if sid in by_sample:
            by_sample[sid]["structural"].append([row["Site1_Hugo_Symbol"], row["Site2_Hugo_Symbol"], row["Class"]])
    with (ROOT / "sources/msk/data_cna.txt").open(encoding="utf-8-sig", newline="") as file:
        rows = csv.reader(file, delimiter="\t")
        selected = {i: by_sample[key] for i, key in enumerate(next(rows)) if key in by_sample}
        for s in selected.values():
            s["copyNumber"] = {"neutral": 0, "unavailable": 0, "changes": []}
        for row in rows:
            for i, s in selected.items():
                c = s["copyNumber"]
                if row[i] in ("NA", "0"):
                    c["unavailable" if row[i] == "NA" else "neutral"] += 1
                else:
                    c["changes"].append([row[0], row[i]])
    raw_segments = defaultdict(hashlib.sha256)
    for row in table("data_cna_hg19.seg"):
        key = row["ID"]
        if key in by_sample:
            by_sample[key]["segments"] += 1
            fields = [row[k] for k in ("chrom","loc.start","loc.end","num.mark","seg.mean")]
            raw_segments[key].update(("\t".join(fields)+"\n").encode())
    for sid, s in by_sample.items():
        s["segmentHash"] = raw_segments[sid].hexdigest()

    events = defaultdict(lambda: defaultdict(list))
    assert len(schema) == 18
    for name, description in schema.items():
        fields = description["fields"]
        assert fields[0] == "DAY"
        for row in table("data_timeline_" + name + ".txt"):
            pid = row["PATIENT_ID"]
            if pid not in patients:
                continue
            sequence = [int(row["START_DATE"])]
            for field in fields[1:]:
                value = row[field].strip() or None
                if field == "SAMPLE_ID":
                    assert owner[value] == pid
                    value = by_sample[value]["id"]
                elif field == "STOP_DATE" and value is not None:
                    value = int(value)
                sequence.append(value)
            events[pid][name].append(sequence)

    expected, observed = Counter(), Counter()
    for row in table("data_clinical_patient.txt"):
        pid = row["PATIENT_ID"]
        if pid in patients:
            e = events.pop(pid)
            for group in e.values():
                group.sort(key=lambda val: val[0])
            expected[signature(row["GENDER"], row["STAGE_HIGHEST_RECORDED"], row["OS_STATUS"].split(":")[-1],
                               float(row["OS_MONTHS"]) if row["OS_MONTHS"] else None, e, by_patient[pid])] += 1
    assert not events
    grouped = defaultdict(hashlib.sha256)
    with archive.open("segments.hg19.tsv") as stream:
        next(stream)
        for line in stream:
            person, sample, rest = line.split(b"\t", 2)
            grouped[person.decode(), sample.decode()].update(rest)
    with archive.open("patients.jsonl") as stream:
        for line in stream:
            p = json.loads(line)
            check_course(p)
            tested = []
            for s in p["samples"]:
                subset = {k: s[k] for k in ("id","panel","subtype","oncotree","mutations","structural","copyNumber","segments")}
                subset["segmentHash"] = grouped.pop((p["ref"], s["id"]), hashlib.sha256()).hexdigest()
                tested.append(subset)
            observed[signature(p["sex"], p["stage"], p["outcome"], p["profile"]["osMonths"], p["events"], tested)] += 1
    assert not grouped and observed == expected, "肺癌逐患者病程、样本、变异或基因区间回读不一致"
    return {"sourceMatched": sum(observed.values()), "timelines": len(schema), "sampleRecords": len(by_sample),
            "copyNumberSamples": len(selected), "segmentRows": sum(s["segments"] for s in by_sample.values())}


def workbook_rows(path, sheet):
    import openpyxl
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = iter(book[sheet].values)
        header = next(rows)
        for row in rows:
            if any(v is not None for v in row):
                yield dict(zip(header, row))
    finally:
        book.close()


def ispy(archive):
    base = ROOT / "sources/ispy"
    workbook = base / "I-SPY-1-All-Patient-Clinical-and-Outcome-Data.xlsx"
    clinical = {int(r["SUBJECTID"]): r for r in workbook_rows(workbook, "TCIA Patient Clinical Subset")}
    outcomes = {int(r["SUBJECTID"]): r for r in workbook_rows(workbook, "TCIA Outcomes Subset")}
    assert set(clinical) == set(outcomes) and len(outcomes) == 221
    with (base/"idc.csv").open(newline="") as f:
        index = {r["SeriesInstanceUID"]:r for r in csv.DictReader(f)}
    people = defaultdict(lambda: defaultdict(list))
    sexes = defaultdict(set)
    digest = base/"doiJNLP-ISPY1-full-09-26-2016-nbia-digest-1.xlsx"
    for row in workbook_rows(digest, "Metadata"):
        patient = int(row["Patient ID"].split("_")[1])
        r = index[row["Series Instance UID"]]
        key = r["crdc_series_uuid"]
        check = json.loads((ROOT/"ispy-series"/key[:2]/(key+".check")).read_text())
        assert row["Study Instance UID"] == r["StudyInstanceUID"] and row["Patient ID"] == r["PatientID"]
        assert int(row["Image Count"]) == check["instances"] and int(row["File Size"]) == check["rawBytes"]
        sexes[patient].update(check["sex"])
        people[patient][r["StudyInstanceUID"]].append((check["phase"], row["Modality"], check["instances"], check["frames"]))
    expected, observed = Counter(), Counter()
    for pid, studies in people.items():
        visits = []
        for series in studies.values():
            codes = {p.upper().strip() for group, *_ in series for p in group if p.upper().strip() in ("T1","T2","T3","T4")}
            assert len(codes) <= 1
            visits.append([next(iter(codes), "NA"), sorted([s[1:] for s in series])])
        c = clinical.get(pid, {})
        o = outcomes.get(pid, {})
        diameters = {phase:c[field] for phase,field in zip(("T1","T2","T3","T4"),
                     ("MRI LD Baseline","MRI LD 1-3dAC","MRI LD InterReg","MRI LD PreSurg")) if c.get(field) is not None}
        sex = {("F",): "Female", ("M",): "Male"}.get(tuple(sorted(sexes[pid])), "Unknown")
        expected[signature(sex, sorted(visits), diameters, c.get("HR_HER2_STATUS"), o.get("PCR"), o.get("RCBClass"),
                           o.get("RFS"), o.get("rfs_ind"), o.get("survDtD2 (tx)"))] += 1
    with archive.open("patients.jsonl") as stream:
        for line in stream:
            p = json.loads(line)
            visits = []
            for phase, key, *_ in p["events"]["mr"]:
                visits.append([phase,sorted((s["modality"],s["instances"],s["frames"])
                                            for s in p["series"] if s["exam"] == key)])
            profile = p["profile"]
            observed[signature(p["sex"], sorted(visits), dict(p["events"]["diameter"]), profile["receptor"], profile["pcr"],
                               profile["rcb"],profile["rfsDays"],profile["rfsEvent"],profile["survivalDays"])] += 1
    assert len(people) == 222 and observed == expected, "影像、测量与结局逐人回读不一致"
    return {"sourceMatched": sum(observed.values()), "clinical": len(clinical),
            "exams": sum(len(v) for v in people.values()), "series": sum(len(x) for v in people.values() for x in v.values())}


def reconcile(study, raw):
    if not __debug__:
        raise RuntimeError("核验必须启用断言")
    with ZipFile(io.BytesIO(raw)) as archive:
        doc = json.loads(archive.read("manifest.json"))
        assert doc["cohort"] == {"msk": "NSCLC", "ispy": "ISPY"}[study]
        return msk(archive, doc["eventSchema"]) if study == "msk" else ispy(archive)


if __name__ == "__main__":
    for study in ("msk", "ispy"):
        print(study, reconcile(study, (ROOT / "exports" / (study + ".zip")).read_bytes()))
