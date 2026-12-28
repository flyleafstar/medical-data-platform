"""Independent SQL reference over the public MIMIC-IV originals, never an application read model."""
import csv
import gzip
import io
import json
import sqlite3
import sys
import zlib
from collections import Counter
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile


def reference(package, tid, code):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend-python"))
    from app.identity import episode_id
    with ZipFile(package) as z, closing(sqlite3.connect(":memory:")) as db:
        def rows(table):
            return csv.DictReader(io.StringIO(gzip.decompress(z.read("hosp/" + table + ".csv.gz")).decode()))
        db.execute("CREATE TABLE a(patient,stay,start,stop,episode)")
        db.executemany("INSERT INTO a VALUES(?,?,unixepoch(?),unixepoch(?),?)",
            ((r["subject_id"], r["hadm_id"], r["admittime"], r["dischtime"], episode_id(tid,"MIMIC_H_"+r["hadm_id"]))
             for r in rows("admissions")))
        db.execute("CREATE TABLE l(patient,stay,seq,t,x)")
        db.executemany("INSERT INTO l VALUES(?,?,?,unixepoch(?),?)",
            ((r["subject_id"],r["hadm_id"],i,r["charttime"],float(r["valuenum"]))
             for i,r in enumerate(rows("labevents")) if r["itemid"]==code and r["valueuom"]=="mg/dL" and r["valuenum"]))
        people = dict(db.execute("SELECT episode,patient FROM a"))
        queries = {"linked":"1", "stay":"t BETWEEN start AND stop", "hours":"t BETWEEN start AND stop AND t < start+86400"}
        cases = {}
        for window, clause in queries.items():
            for pick, order in (("any",""), ("first","t"), ("last","t DESC"), ("min","x"), ("max","x DESC")):
                if pick != "any" and window != "hours":
                    continue
                sql = f"""SELECT episode,seq,x,t-start,rank() OVER(PARTITION BY episode ORDER BY {order or 't'})
                          FROM a JOIN l USING(patient,stay) WHERE {clause}"""
                result = {k:[] for k in people}
                for ep, seq, x, seconds, rank in db.execute(sql):
                    if pick=="any" or rank==1:
                        result[ep].append((seq,x,seconds))
                cases[window,pick] = result
        return people, cases


def compare(preview, package, tid, code, threshold):
    people, cases = reference(package, tid, code)
    checks, methods = [], {}
    for (window, pick), values in cases.items():
        spec = dict(window=window, pick=pick)
        if window=="hours":
            spec.update(fromHour=0, toHour=24)
        criteria = dict(domain="labs", code=code, unit="mg/dL", minimum=threshold, encounter=spec)
        selected, groups = {}, {}
        for ep, rows in values.items():
            if not rows or pick!="any" and len(rows)>1:
                groups[ep] = "unknown"
            elif hits := [r for r in rows if r[1]>=threshold]:
                selected[ep], groups[ep] = hits, "included"
            else:
                groups[ep] = "excluded"
        args = dict(criteria=criteria, size=100)
        trial = preview(**args)
        found = trial["page"]["rows"]
        for page in range(2, (len(people)+99)//100+1):
            found.extend(preview(**args, page=page, preview=trial["preview"])["page"]["rows"])
        assert len(found)==len(people) and {r["episodeId"]:r["group"] for r in found}==groups
        for r in found:
            ep = r["episodeId"]
            if pick!="any" and groups[ep]!="unknown":
                assert (r["chosen"]["value"],r["chosen"]["seconds"])==values[ep][0][1:]
        counts = len({people[k] for k in selected}),len(selected),sum(map(len,selected.values()))
        assert counts==(trial["patients"],trial["events"],trial["hits"])
        checks.append(dict(**spec, patients=counts[0], events=counts[1], hits=counts[2], groups=Counter(groups.values())))
        if window=="hours":
            methods[pick] = groups
        if (window,pick)==("hours","first"):
            first = dict(criteria=criteria, preview=trial["preview"]), selected
            if code=="50931":
                assert trial["screening"]["reasons"]["otherMet"]==17
    current = set(first[1])
    for pick, groups in methods.items():
        if pick=="first":
            continue
        other = {k for k,v in groups.items() if v=="included"}
        by_side = dict(current=current-other, other=other-current, both=current&other, neither=set(people)-current-other)
        args = dict(**first[0], compare=pick, size=100)
        trial = preview(**args)
        assert trial["preview"]==first[0]["preview"]
        assert trial["comparison"]==dict(pick=pick, **{k:len(v) for k,v in by_side.items()})
        seen = set()
        for page in range(1, (len(people)+99)//100+1):
            response = trial if page==1 else preview(**args, page=page)
            for row in response["page"]["rows"]:
                ep = row["episodeId"]
                assert ep in by_side[row["side"]] and row["alternative"]["group"]==groups[ep]
                seen.add(ep)
        assert seen==set(people)
    return first[0], first[1], checks


def frozen(dbfile, tid, key, expected, rows):
    with closing(sqlite3.connect(dbfile.as_uri()+"?mode=ro",uri=True)) as db:
        data, = db.execute("SELECT content FROM dataset_snapshots WHERE tenant_id=? AND dataset_id=?", (tid,key)).fetchone()
    entries = json.loads(zlib.decompress(data))
    recorded = {v["episodeId"]:list(v["_selected"]) for v in entries}
    assert all(len(ids)==1 for ids in recorded.values())
    assert {k:int(ids[0].split("_ML")[-1]) for k,ids in recorded.items()}=={k:v[0][0] for k,v in expected.items()}
    assert len(rows)==len(expected)
    assert {r["episodeId"]:r["valueAsNumber"] for r in rows}=={k:v[0][1] for k,v in expected.items()}
