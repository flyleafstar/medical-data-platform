"""Freeze only publishable clinical data. Preserve the same query/export code for oncology."""
from contextlib import closing, contextmanager
import hashlib
import json
import sqlite3
import zlib

from app.oncology_schema import SCHEMA

TABLES = ("patients", "members", "facets", "segments", "series")


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def study_image(conn, tid, splits, hashes):
    # Each cohort is self-contained, including the columns used by filters and the segment files.
    with closing(sqlite3.connect(":memory:")) as copy:
        copy.executescript(SCHEMA)
        members = json.dumps(list(splits))
        for table in TABLES:
            rows = conn.execute(f"""SELECT * FROM oncology_{table} WHERE tenant_id=?
                AND ref IN (SELECT value FROM json_each(?)) ORDER BY ref,rowid""", (tid, members))
            insert = f"INSERT INTO oncology_{table} VALUES ({','.join('?' for _ in rows.description)})"
            for row in rows:
                copy.execute(insert, row)
                h = hashes[row["ref"]]
                h.update(table.encode())
                h.update(encoded([digest(v) if isinstance(v, bytes) else v for v in row]))
        if copy.execute("SELECT count(*) FROM oncology_patients").fetchone()[0] != len(splits):
            raise ValueError("专题成员已变化，未保存快照")
        copy.commit()
        return copy.serialize()


def basis(conn, tid, selected, study, criteria):
    evidence = {"criteria": digest(encoded(criteria))}
    if study:
        source = conn.execute("SELECT batch_id,evidence_hash FROM oncology_sources WHERE tenant_id=?", (tid,)).fetchone()
        return {**evidence, "batches": [source[0]], "sourceHash": source[1]}
    batches, revisions = set(), set()
    for ep in selected:
        batches.add(ep.get("batchId"))
        revisions.update(ep.get("_mappingRevisions", ()))
        revisions.update([ep.get("diagnosisRevision"), ep.get("procedureRevision")])
        for group in ("lisDetails", "emrNotes", "pacsSeriesList"):
            for row in ep.get(group, []):
                batches.add(row.get("batchId"))
                revisions.add(row.get("mappingRevision"))
    mappings = []
    for revision, raw in conn.execute("SELECT id,proposal FROM standard_changes WHERE tenant_id=? ORDER BY id", (tid,)):
        if revision in revisions:
            item = json.loads(raw)
            mappings.append({"id": revision, **{k: item.get(k) for k in ("system", "version", "editionId", "sha256", "stdCode")},
                             **({"reviewHash": item["reviewHash"]} if "reviewHash" in item else {})})
    rules = [dict(row) for row in conn.execute(
        "SELECT * FROM qc_rules WHERE tenant_id=? AND enabled=1 ORDER BY rule_code", (tid,))]
    policies = [dict(row) for row in conn.execute(
        "SELECT * FROM fusion_policies WHERE tenant_id=? ORDER BY policy_id", (tid,))]
    return {**evidence, "batches": sorted(filter(None, batches)), "mappings": mappings, "rules": rules, "policies": policies}


def freeze(conn, tid, key, selected, splits, study, now, criteria):
    from app.dataset_service import published_episode

    version = conn.execute("SELECT version FROM workspace_releases WHERE tenant_id=?", (tid,)).fetchone()
    kind = "study" if study else "clinical"
    if selected and "_selected" in selected[0]:
        kind = "projection"
        hashes = {ep["episodeId"]: digest(encoded(ep)) for ep in selected}
        raw = zlib.compress(encoded(selected), 2)
    elif study:
        hashes = {ref: hashlib.sha256() for ref in splits}
        raw = study_image(conn, tid, splits, hashes)
        hashes = {ref: h.hexdigest() for ref, h in hashes.items()}
    else:
        rows = [published_episode(ep) for ep in selected]
        contents = [encoded(row) for row in rows]
        raw = zlib.compress(b"[" + b",".join(contents) + b"]", 2)
        hashes = {r["episodeId"]: digest(data) for r, data in zip(rows, contents)}
    proof = basis(conn, tid, selected, study, criteria)
    if kind == "projection":
        proof["batches"] = criteria["sources"]
    manifest = {"kind": kind, "splits": splits, "rows": hashes, "basis": proof}
    position = conn.execute("SELECT coalesce(max(position),0) FROM feed_events WHERE tenant_id=?", (tid,)).fetchone()[0]
    meta = {"batches": len(proof["batches"]), "rules": len(proof.get("rules", [])), "mappings": len(proof.get("mappings", [])),
            "basisHash": digest(encoded(proof)), "feedPosition": position, "kind": kind, "sha256": digest(encoded(manifest)), "payloadHash": digest(raw),
            "version": version[0] if version else 1, "createdAt": now, "bytes": len(raw)}
    if kind == "projection":
        meta["records"] = sum(len(r["_selected"]) for r in selected)
    if study:
        meta["sourceHash"] = proof["sourceHash"]
    conn.execute("INSERT INTO dataset_snapshots VALUES (?,?,?,?,?)",
                 (tid, key, encoded(meta), encoded(manifest), raw))
    return meta


def read(conn, tid, ds, *, metadata=False):
    from app.governance import RequestError

    meta = ds["stats"].get("snapshot")
    if not meta:
        if conn.execute("SELECT 1 FROM dataset_snapshots WHERE tenant_id=? AND dataset_id=?",
                        (tid, ds["datasetId"])).fetchone():
            raise RequestError(409, "快照标记丢失，已停止读取")
        return None
    fields = "meta,manifest" if metadata else "meta,manifest,content"
    row = conn.execute(f"SELECT {fields} FROM dataset_snapshots WHERE tenant_id=? AND dataset_id=?",
                       (tid, ds["datasetId"])).fetchone()
    if (not row or encoded(meta) != row["meta"] or digest(row["manifest"]) != meta["sha256"]
            or not metadata and digest(row["content"]) != meta["payloadHash"]):
        raise RequestError(409, "快照缺失或摘要不一致，已停止读取，请核对备份")
    manifest = json.loads(row["manifest"])
    if manifest["splits"] != ds["splits"] or set(manifest["rows"]) != set(ds["episodeIds"]):
        raise RequestError(409, "快照与保存时的成员或分组不一致")
    return manifest if metadata else row["content"]


def clinical(conn, tid, ds, current):
    from app.governance import RequestError

    if ds["stats"].get("snapshot", {}).get("kind") == "projection":
        raise RequestError(403, "项目快照只可按已核准的取数清单访问")
    live = {e["episodeId"]: e for e in current}
    payload = read(conn, tid, ds)
    if payload is None:
        rows = [live[key] for key in ds["episodeIds"] if key in live]
    else:
        rows = json.loads(zlib.decompress(payload))
        # A later add-and-withdraw in the same visit cannot revoke a lab absent from this snapshot.
        removed = {r[0] for r in conn.execute("""SELECT record_key FROM feed_events
                  WHERE tenant_id=? AND withdrawn=1 AND position>?""", (tid, ds["stats"]["snapshot"]["feedPosition"]))}
        if removed and any(lab["measurementId"] in removed for row in rows for lab in row["lisDetails"]):
            raise RequestError(409, "快照包含已撤回的院内数据，请核对来源后另存新版本")
        for row in rows:
            ep = live.get(row["episodeId"])
            if not ep or ep["personId"] != row["personId"] or ep["crossModalQcStatus"] != "PASS":
                raise RequestError(409, "快照成员已撤回、归属变更或未通过现行质控，请核对后另存新版本")
    seen = {}
    for ep in rows:
        split = ds["splits"][ep["episodeId"]]
        if seen.setdefault(ep["personId"], split) != split:
            raise RequestError(409, "主索引纠错后同一患者跨组，请重新划分科研集")
    return [{**ep, "split": ds["splits"][ep["episodeId"]]} for ep in rows]


@contextmanager
def study_connection(ctl, dataset):
    payload = read(ctl.conn, ctl.tid, dataset) if dataset else None
    if payload is None:
        yield ctl.conn
        return
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(payload)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        yield db


def handle(ctl, route, body):
    from app.dataset_service import list_research_datasets, save_selected_dataset
    from app.fusion_service import compute_tenant_multimodal_state
    from app.governance import RequestError, required_text

    if ctl.actor.role == "VIEWER":
        raise RequestError(403, "仅治理人员可管理快照")
    tid, conn = ctl.tid, ctl.conn
    datasets = {d["datasetId"]: d for d in list_research_datasets(ctl.db, tid)}
    ds = datasets.get(required_text(body, "datasetId"))
    if not ds:
        raise RequestError(404, "本库无此科研集")
    if route == "POST /snapshots/evidence":
        manifest = read(conn, tid, ds, metadata=True)
        if not manifest:
            raise RequestError(409, "此版本未保存内容快照")
        proof = manifest["basis"]
        from app.quality_drafts import hidden_rules
        codes = [r["rule_code"] for r in proof.get("rules", [])]
        hidden = set()
        if ctl.space and any("@" in code for code in codes):
            members = (e for e in ctl.clinical_state()["episodes"] if e["episodeId"] in manifest["rows"])
            hidden = hidden_rules(ctl, codes, members, batches=set(proof["batches"]))
        ctl.audit("SNAPSHOT_EVIDENCE", ds["datasetId"], {"sha256": ds["stats"]["snapshot"]["sha256"]})
        return {"batches": proof["batches"], "criteria": proof["criteria"], "mappings": proof.get("mappings", []),
                "sourceHash": proof.get("sourceHash"), "rules": [code for code in codes if code not in hidden],
                "policies": [r["policy_id"] for r in proof.get("policies", [])]}
    if route == "POST /snapshots/compare":
        target = datasets.get(required_text(body, "targetId"))
        if not target:
            raise RequestError(404, "本库无此对照版本")
        if target["datasetId"] == ds["datasetId"]:
            raise RequestError(400, "请选择另一个内容快照")
        a, b = (read(conn, tid, d, metadata=True) for d in (ds, target))
        if not a or not b:
            raise RequestError(409, "仅固定成员的旧版没有当时的内容可比对")
        before, after = a["rows"], b["rows"]
        same = before.keys() & after.keys()
        diff = dict(added=len(after.keys() - before.keys()), removed=len(before.keys() - after.keys()),
                    shared=len(same), changed=sum(before[k] != after[k] for k in same),
                    splitChanged=sum(a["splits"][k] != b["splits"][k] for k in same))
        ctl.audit("SNAPSHOT_COMPARE", ds["datasetId"], {"target": target["datasetId"], **diff})
        return {**diff, "basisChanged": a["basis"] != b["basis"],
                "examples": sorted(k for k in same if before[k] != after[k])[:10]}
    if route != "POST /snapshots/freeze":
        raise RequestError(404, "未知快照操作")
    if not ctl.actor.editor:
        raise RequestError(403, "需要编辑权限")
    if ds.get("projectId") or ds["archived"]:
        raise RequestError(409, "请先恢复版本或通过项目重新核对并冻结")
    if type(body.get("version")) is not int or body.get("version") != ctl.release["version"]:
        raise RequestError(409, "科研库已变化，请刷新后重试")
    tag = required_text(body, "versionTag", 1, 32)
    if not tag.isprintable():
        raise RequestError(400, "版本号不能包含控制字符")
    if ctl.oncology:
        ctl.check_dataset(ds["datasetId"])
        rows = conn.execute("""SELECT p.ref,p.labels,(SELECT count(*) FROM oncology_series s
            WHERE s.tenant_id=p.tenant_id AND s.ref=p.ref) FROM oncology_patients p
            WHERE tenant_id=? AND ref IN (SELECT value FROM json_each(?))""", (tid, json.dumps(ds["episodeIds"])))
        selected = [dict(episodeId=k, personId=k, sourceLabels=labels, series=n) for k, labels, n in rows]
    else:
        current = compute_tenant_multimodal_state(conn, tid)["episodes"]
        selected = [e for e in current if e["episodeId"] in ds["splits"] and e["crossModalQcStatus"] == "PASS"]
    if len(selected) != len(ds["episodeIds"]) or not selected:
        raise RequestError(409, "部分成员已撤回或未通过质控，不能静默缩小范围")
    fixed = {}
    for ep in selected:
        split = ds["splits"][ep["episodeId"]]
        if fixed.setdefault(ep["personId"], split) != split:
            raise RequestError(409, "主索引纠错后同一患者跨组，请重新划分科研集")
    cfg = ds["splitConfig"]
    result = save_selected_dataset(ctl.db, conn, tid, ds["name"], tag, "以当前内容另存，原版本不变",
        {**ds["filterCriteria"], "basedOn": ds["datasetId"]}, ctl.actor.name, selected,
        cfg["trainRatio"], cfg["valRatio"], cfg["seed"], fixed_splits=fixed, study=bool(ctl.oncology))
    ctl.changed("/snapshots/freeze")
    return result
