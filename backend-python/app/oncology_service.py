"""Access-controlled oncology workspaces use one patient per dataset member and a paged timeline."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import uuid
import zlib

from app.crypto_utils import now_str
from app.dataset_service import save_selected_dataset
from app.db import has_legacy_tasks
from app.oncology_ispy import digest, import_ispy, preparation, render_frame
from app.oncology_msk import import_msk
from app.oncology_schema import COHORTS, STUDIES, schema_for

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "output/oncology"
MANIFEST = ROOT / "tests/fixtures/oncology/sources.json"
ISSUES = {
    "NO_DIAGNOSIS": "缺诊断日期", "NO_ASSESSMENT": "缺进展评估", "MULTIPLE_PRIMARIES": "多癌种样本",
    "INDETERMINATE": "含不确定评估", "NO_CLINICAL": "仅有影像", "UNCONFIRMED_PHASE": "检查阶段不明",
    "IMAGE_PENDING": "影像未齐", "REPEATED_PHASE": "同阶段多次检查", "MISSING_LD": "四期长径未齐",
    "MISSING_PCR": "缺病理缓解结果", "LD_WITHOUT_PHASE": "测量无对应阶段原片",
    "MISSING_RFS": "无复发生存随访信息不全",
    "VARIABLE_SIZES": "同序列帧尺寸不同", "RGB_CAPTURE": "含彩色二次采集",
    "DICOM_CHARSET": "源文件字符集声明异常",
    "UNCONFIRMED_SEX": "性别信息未确认",
}
FILTERS = {
    "path": "p.has_path=1", "repeat": "p.followups>=2", "allPhases": "p.has_all_phases=1",
    "matched": "p.has_all_phases=1 AND p.has_path=1", "hasSourceData": "p.labels>0",
    "single": "p.issues NOT LIKE '%MULTIPLE_PRIMARIES%'", "surgery": "p.has_surgery=1",
    "radiation": "p.has_radiation=1", "medicated": "p.has_drug=1", "assessed": "p.has_assessment=1",
    "progressed": ("EXISTS(SELECT 1 FROM oncology_facets x WHERE x.tenant_id=p.tenant_id AND x.ref=p.ref "
                   "AND x.field='progressed' AND x.value='Y')"),
}
FACETS = {"msk": {"agent", "site"}, "ispy": {"pcr", "rfsEvent"}}


def source_for(conn, tid):
    return conn.execute("SELECT * FROM oncology_sources WHERE tenant_id=?", (tid,)).fetchone()


def assert_editor(ctl):
    from app.governance import RequestError
    if not ctl.actor.editor:
        raise RequestError(403, "此操作需要科研编辑权限")


def check_empty(ctl, study):
    from app.governance import RequestError
    assert_editor(ctl)
    conn, tid = ctl.conn, ctl.tid
    if not isinstance(study, str) or study not in STUDIES:
        raise ValueError("未知公开研究")
    tables = ["import_batches", "raw_visits", "raw_labs", "raw_pacs_series", "raw_emr_docs",
              "research_datasets", "pathology_slides"]
    if has_legacy_tasks(conn):
        tables.append("annotation_tasks")
    if (ctl.sample or ctl.published or source_for(conn, tid) or any(
            conn.execute(f"SELECT 1 FROM {table} WHERE tenant_id=? LIMIT 1", (tid,)).fetchone()
            for table in tables)):
        raise RequestError(409, "专题数据只支持接入空白科研库，不能重复导入或混入其他来源")
    files = [item for item in json.loads(MANIFEST.read_text()) if item["file"].startswith(study + "/")]
    if not files:
        raise ValueError("研究来源清单尚未准备")
    return files


def preparation_status(ctl, study):
    files = check_empty(ctl, study)
    root = CACHE / "sources"
    present = sum(not p.is_symlink() and p.is_file() and p.stat().st_size == item["size"]
                  for item in files for p in [root / item["file"]])
    status = {"study": study, "files": present, "total": len(files), "ready": present == len(files)}
    if study == "ispy":
        status.update(preparation(root / study, CACHE / "ispy-series"))
        status["ready"] = status["ready"] and status["index"] and status["checked"] == status["expected"]
    return status


def import_study(ctl, study):
    files = check_empty(ctl, study)
    conn, tid, db = ctl.conn, ctl.tid, ctl.db
    raw_root = CACHE / "sources"
    for f in files:
        p = raw_root / f["file"]
        if p.is_symlink() or not p.is_file() or p.stat().st_size != f["size"] or digest(p) != f["sha256"]:
            raise ValueError("请先准备并校验公开文件，缺失或变更的文件为 " + p.name)
    if study == "ispy" and not (raw_root / "ispy/idc.csv").is_file():
        raise ValueError("请先生成 I-SPY 1 影像索引")
    batch = "ONC_BATCH_" + uuid.uuid4().hex
    dest = db.uploads_root / tid / batch
    dest.mkdir(mode=0o700, parents=True)
    db.track_upload(dest)
    # Preserve the exact source bytes. Never accept a server file path from the browser.
    manifest = []
    for f in files:
        relative = f["file"].split("/", 1)[1]
        target = dest / relative
        target.parent.mkdir(mode=0o700, exist_ok=True)
        raw = (raw_root / f["file"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != f["sha256"]:
            raise ValueError("公开原件在接入过程中发生变化")
        db.upload_store.write(target, raw)
        manifest.append({"relativePath": relative, "size": len(raw), "sha256": f["sha256"],
                         "modality": "ONCOLOGY", "mappingStatus": "MAPPED"})
    def make_ref():
        return "ONC_" + uuid.uuid4().hex[:16].upper()
    if study == "msk":
        stats = import_msk(raw_root / study, conn, tid, make_ref)
    else:
        stats = import_ispy(raw_root / study, CACHE / "ispy-series", conn, tid, make_ref)
    for item in manifest:
        name = item["relativePath"]
        item["rowCount"] = stats["files"].get(name, 0)
        item["detail"] = "已关联" if name in stats["files"] else "来源说明、许可或辅助清单"
    if conn.execute("SELECT count(*),sum(event_count) FROM oncology_patients WHERE tenant_id=?", (tid,)).fetchone()[:] != (
            stats["patients"], stats["events"]):
        raise ValueError("入库前后数量不符")
    fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode())
    for s in conn.execute("SELECT checksum FROM oncology_series WHERE tenant_id=? ORDER BY archive", (tid,)):
        fingerprint.update(s[0].encode())
    conn.execute("""INSERT INTO import_batches
        (batch_id,tenant_id,package_name,source_type,source_dept,storage_path,modalities_json,file_count,
         parsed_record_cnt,manifest_json,created_by,created_at)
        VALUES(?,?,?,'PUBLIC_ONCOLOGY','公开研究',?,'["ONCOLOGY"]',?,?,?,?,?)""",
        (batch, tid, STUDIES[study]["name"], batch, len(manifest), stats["events"], json.dumps(manifest),
         ctl.actor.name, now_str()))
    conn.execute("INSERT INTO oncology_sources VALUES(?,?,?,?,?)",
                 (tid, study, batch, json.dumps(stats), fingerprint.hexdigest()))
    ctl.audit("ONCOLOGY_IMPORT", batch, {"study": study, "patients": stats["patients"], "events": stats["events"],
                                         "sourceHash": fingerprint.hexdigest()})
    ctl.changed("/oncology/import")
    return stats


def summary(conn, source, editor):
    tid, study = source["tenant_id"], source["study"]
    stats = json.loads(source["stats"])
    stats.pop("files", None)
    manifest = []
    if editor:
        row = conn.execute("SELECT manifest_json FROM import_batches WHERE tenant_id=? AND batch_id=?",
                           (tid, source["batch_id"])).fetchone()
        manifest = json.loads(row[0])
    result = {**STUDIES[study], "study": study, "stats": stats, "cohorts": COHORTS,
              "schema": schema_for(study), "issues": ISSUES, "manifest": manifest,
              "sourceHash": source["evidence_hash"], "batch": source["batch_id"]}
    return result


def where_clause(study, tid, filters):
    if not isinstance(filters, dict) or filters.keys() - FACETS[study] - {"cohort", "subtype", "sex", "stage", "outcome", "gene",
                                                          "ref", "criteria", "issue"}:
        raise ValueError("不支持的筛选条件")
    if any(not isinstance(v, str) or len(v) > 130 for k, v in filters.items() if k != "criteria"):
        raise ValueError("筛选字段无效")
    cohort = filters.get("cohort") or STUDIES[study]["cohort"]
    if cohort not in COHORTS or (cohort == "ISPY") != (study == "ispy"):
        raise ValueError("请选择本库的病种")
    args = [tid, cohort]
    clauses = ["p.tenant_id=?", "m.cohort=?"]
    for key, field in (("sex","p.sex"), ("subtype","m.subtype"), ("stage","p.stage"), ("outcome","p.outcome")):
        if filters.get(key):
            clauses.append(field + "=?")
            args.append(filters[key])
    for key in sorted(FACETS[study]):
        if filters.get(key):
            clauses.append("""EXISTS(SELECT 1 FROM oncology_facets f WHERE f.tenant_id=p.tenant_id AND
                           f.ref=p.ref AND f.field=? AND f.value=?)""")
            args.extend((key, filters[key]))
    ref = filters.get("ref", "").strip().upper()
    if ref:
        if not re.fullmatch(r"(?:ONC_)?[A-F0-9]{1,16}", ref):
            raise ValueError("请输入平台患者编号或编号片段")
        clauses.append("instr(p.ref,?)>0")
        args.append(ref)
    gene = filters.get("gene", "").strip().upper()
    if gene:
        if study != "msk" or not re.fullmatch(r"[A-Z0-9.-]{1,24}", gene):
            raise ValueError("请输入有效的基因符号")
        clauses.append("instr(m.genes,?)>0")
        args.append("|" + gene + "|")
    if filters.get("issue"):
        if filters["issue"] not in ISSUES:
            raise ValueError("请选择已定义的质控标签")
        clauses.append("instr(p.issues,?)>0")
        args.append(filters["issue"])
    criteria = filters.get("criteria", [])
    if not isinstance(criteria, list) or len(criteria) > len(FILTERS):
        raise ValueError("无效的组合筛选")
    for key in criteria:
        if not isinstance(key, str) or key not in FILTERS:
            raise ValueError("未知筛选规则")
        if ((study == "msk" and key in {"allPhases", "matched"}) or
                (study == "ispy" and key not in {"allPhases", "matched", "path", "hasSourceData"})):
            raise ValueError("该筛选条件不属于当前研究")
        clauses.append(FILTERS[key])
    return (" FROM oncology_patients p JOIN oncology_members m USING(tenant_id,ref) WHERE " +
            " AND ".join(clauses)), args


def overview(conn, source, body, scope=None):
    filters = body.get("filters", {})
    sql, args = where_clause(source["study"], source["tenant_id"], filters)
    facet_args = args[:2]
    facet_scope = ""
    if scope:
        title, cohort, members = scope
        if args[1] != cohort:
            raise ValueError("所选病种与项目治理范围不一致")
        if members is not None:
            sql += " AND p.ref IN (SELECT value FROM json_each(?))"
            args.append(members)
            facet_scope = " AND m.ref IN (SELECT value FROM json_each(?))"
            facet_args.append(members)
    page, size = body.get("page", 1), body.get("pageSize", 15)
    if type(page) is not int or not 1 <= page <= 100000 or type(size) is not int or not 1 <= size <= 100:
        raise ValueError("页码或每页数量无效")
    metrics = {
        "total": "COUNT(*)", "events": "SUM(event_count)", "diagnosis": "SUM(has_diagnosis)",
        "drug": "SUM(has_drug)", "surgery": "SUM(has_surgery)", "radiation": "SUM(has_radiation)",
        "assessment": "SUM(has_assessment)", "path": "SUM(has_path)", "repeat": "SUM(followups>=2)",
        "phases": "SUM(has_all_phases)", "matched": "SUM(has_all_phases AND has_path)",
        "labels": "SUM(labels)", "labeledPatients": "SUM(labels>0)",
    }
    for code in ISSUES:
        metrics[code] = f"SUM(instr(p.issues,'{code}')>0)"
    row = conn.execute("SELECT " + ",".join(metrics.values()) + sql, args).fetchone()
    stats = {k: v or 0 for k, v in zip(metrics, row)}
    columns = ("p.ref,sex,age_band AS ageBand,stage,outcome,event_count AS eventCount,m.subtype,has_path AS path,"
               "has_all_phases AS phases,labels,followups,issues")
    order = (" ORDER BY p.has_path DESC, p.has_all_phases DESC, p.issues LIKE '%MULTIPLE_PRIMARIES%',"
             " p.event_count DESC, p.ref")
    items = conn.execute("SELECT " + columns + sql + order + " LIMIT ? OFFSET ?", (*args, size, (page-1)*size))
    subtypes = conn.execute("""SELECT subtype,COUNT(*) n FROM oncology_members m
                WHERE tenant_id=? AND cohort=?""" + facet_scope + " GROUP BY subtype ORDER BY n DESC,subtype", facet_args)
    facets = {key: [] for key in FACETS[source["study"]]}
    for field, value, n in conn.execute("""SELECT f.field,f.value,count(*) FROM oncology_facets f
              JOIN oncology_members m USING(tenant_id,ref) WHERE m.tenant_id=? AND m.cohort=?
              """ + facet_scope + " GROUP BY f.field,f.value ORDER BY count(*) DESC,f.value", facet_args):
        if field in facets:
            facets[field].append({"value": value, "n": n})
    preview = {}
    if body.get("layout")=="preview":
        from app.imaging import gallery, study_groups
        refs = {v[0] for v in conn.execute("SELECT p.ref"+sql,args)}
        exams = study_groups(conn,source["tenant_id"],refs)
        preview["gallery"] = gallery(exams,dict(page=page,size=size,modality=body.get("modality","")))
    return {**preview, "stats": stats, "patients": [dict(x) for x in items], "page": page, "pageSize": size,
            "subtypes": [dict(x) for x in subtypes], "cohort": args[1], "facets": facets,
            **({"projectTitle": title} if scope else {})}


def imaging_series(conn, tid, ref=None):
    scope, args = (" AND ref=?", (tid, ref)) if ref is not None else ("", (tid,))
    for r in conn.execute("""SELECT ref,series_key AS seriesKey,exam,phase,modality,sequence,instances,
           frames,rows,cols,checksum!='' AS available,layout FROM oncology_series WHERE tenant_id=?""" + scope +
           " ORDER BY ref,phase='NA',phase,exam,modality,frames DESC,series_key", args):
        item = dict(r)
        if ref is not None:
            del item["ref"]
        layout = json.loads(item.pop("layout"))
        for key in ("frameSizes", "rgbFrames"):
            if key in layout:
                item[key] = layout[key]
        yield item


def series_list(conn, tid, ref):
    return list(imaging_series(conn, tid, ref))


def patient(conn, tid, ref):
    from app.governance import RequestError
    row = conn.execute("SELECT * FROM oncology_patients WHERE tenant_id=? AND ref=?", (tid, ref)).fetchone()
    if row is None:
        raise RequestError(404, "当前专题库没有这名患者")
    return row


def patient_info(conn, tid, r):
    ref = r["ref"]
    return {"ref": ref, "sex": r["sex"], "ageBand": r["age_band"], "stage": r["stage"],
            "outcome": r["outcome"], "eventCount": r["event_count"], "followups": r["followups"],
            "path": bool(r["has_path"]), "labels": r["labels"], "issues": list(filter(None, r["issues"].split(","))),
            **json.loads(zlib.decompress(r["payload"])),
            "series": series_list(conn, tid, ref)}


def save_cohort(ctl, source, body):
    from app.governance import required_text
    assert_editor(ctl)
    name = required_text(body, "name", 1, 80)
    version = required_text(body, "versionTag", 1, 32)
    filters = body.get("filters", {})
    sql, args = where_clause(source["study"], ctl.tid, filters)
    rows = ctl.conn.execute("""SELECT p.ref,p.labels,p.partition,
        (SELECT COUNT(*) FROM oncology_series s WHERE s.tenant_id=p.tenant_id AND s.ref=p.ref)""" + sql + " ORDER BY p.ref", args)
    members, splits = [], {}
    for ref, labels, partition, series in rows:
        members.append({"episodeId": ref, "personId": ref, "sourceLabels": labels, "series": series})
        splits[ref] = partition
    if not members:
        raise ValueError("没有符合条件的患者，不能保存空队列")
    dataset = save_selected_dataset(ctl.db, ctl.conn, ctl.tid, name, version, COHORTS[args[1]] + " · 患者级纵向队列",
                                    {**filters, "cohort": args[1]}, ctl.actor.name, members, fixed_splits=splits)
    return dataset


def route(handler, route, source):
    from app.governance import RequestError
    ctl, tid, conn = handler.control, handler.tid, handler.conn
    viewer = ctl.actor.role == "VIEWER"
    prepare = re.fullmatch(r"GET /oncology/preparation/(msk|ispy)", route)
    if prepare:
        handler._send_envelope(preparation_status(ctl, prepare[1]))
        return
    if route == "POST /oncology/import":
        values = handler._read_json()
        if values.keys() - {"study"}:
            raise ValueError("只接受固定的研究名称")
        handler._send_envelope(import_study(ctl, values.get("study")))
        return
    if source is None:
        raise RequestError(404, "此科研库尚未接入纵向专题数据")
    if viewer and not ctl.published:
        raise RequestError(403, "该专题库尚未发布或已经撤回")
    m_patient = re.fullmatch(r"GET /oncology/patients/(ONC_[A-F0-9]{16})", route)
    m_image = re.fullmatch(r"GET /oncology/frames/(SR_[A-F0-9]{16})/(\d{1,7})(\.dcm)?", route)
    if route == "GET /oncology/summary":
        result = summary(conn, source, not viewer)
    elif route in ("POST /oncology/search", "POST /oncology/record"):
        from app.project_scope import study_scope
        from app.snapshots import study_connection
        ds = None
        body = handler._read_json()
        if body.get("layout")=="preview":
            if viewer:
                raise RequestError(403,"当前岗位不能核对原片")
            if source["study"]!="ispy" or route.endswith("/record"):
                raise RequestError(400,"当前范围没有可预览的影像")
        scope = study_scope(ctl, body) if "projectId" in body else None
        if "datasetId" in body:
            if scope or body.get("split", "") not in ("", "TRAIN", "VAL", "TEST"):
                raise ValueError("请选择一个数据集及有效的分组")
            ds = ctl.check_dataset(body["datasetId"])
            cohort = ds["filterCriteria"]["cohort"]
            filters = body.setdefault("filters", {})
            if not isinstance(filters, dict) or filters.setdefault("cohort", cohort) != cohort:
                raise ValueError("数据集病种已固定")
            ids = [ref for ref, split in ds["splits"].items() if not body.get("split") or body["split"] == split]
            scope = (ds["name"], cohort, json.dumps(ids))
        elif "split" in body or route.endswith("/record"):
            raise ValueError("请指定科研数据集")
        with study_connection(ctl, ds) as records:
            if route.endswith("/record"):
                ref = body.get("ref")
                if ref not in ids:
                    raise RequestError(404, "此条记录不属于所选数据集或分组")
                result = patient_info(records, tid, patient(records, tid, ref))
                ctl.audit("ONCOLOGY_READ", ref, {"datasetId": ds["datasetId"], "version": ctl.release["version"]})
            else:
                result = overview(records, source, body, scope)
                if "datasetId" in body:
                    result["datasetName"] = result.pop("projectTitle")
                    for item in result["patients"]:
                        item["split"] = ds["splits"][item["ref"]]
                    for exam in result.get("gallery",{}).get("table",{}).get("rows",[]):
                        exam["split"] = ds["splits"][exam["person"]]
                ctl.audit("ONCOLOGY_SEARCH", tid, {"total": result["stats"]["total"], "cohort": result["cohort"],
                                                   **{k: body[k] for k in ("projectId","datasetId") if k in body}})
    elif m_patient:
        result = patient_info(conn, tid, patient(conn, tid, m_patient[1]))
        ctl.audit("ONCOLOGY_READ", m_patient[1], {"version": ctl.release["version"]})
    elif m_image:
        if viewer:
            raise RequestError(403, "未核验的原片像素不在发布范围")
        row = conn.execute("SELECT * FROM oncology_series WHERE tenant_id=? AND series_key=?",
                           (tid, m_image[1])).fetchone()
        if not row:
            raise RequestError(404, "当前专题库没有此影像")
        frame, dicom = int(m_image[2]), bool(m_image[3])
        data = render_frame(CACHE / "ispy-series", row, frame, dicom=dicom)
        ctl.audit("ONCOLOGY_FRAME", m_image[1], {"frame": frame, "format": "dicom" if dicom else "png"})
        handler._send_binary_inline(data, "application/dicom" if dicom else "image/png")
        return
    elif route == "POST /oncology/datasets":
        assert_editor(ctl)
        body = handler._read_json()
        if body.get("version") != ctl.release["version"]:
            raise RequestError(409, "专题库已更新，请刷新后重试")
        result = save_cohort(ctl, source, body)
        ctl.changed(handler.endpoint)
    else:
        raise RequestError(404, "未找到专题库接口")
    handler._send_envelope(result)
