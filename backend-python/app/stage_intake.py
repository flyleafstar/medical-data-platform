"""接入阶段的当前来源。只核对已选项目批次，不把融合状态当作接入快照。"""
import json
import re
from functools import lru_cache

from app.crypto_utils import deidentify_clinical_text, patient_offset, shift_date_str, sm3_hex
from app.dataset_service import published_episode
from app.fusion_service import lab_record
from app.identity import episode_id
from app.intake_gate import NUMBER
from app.lab_revisions import project as apply_correction


def _pick(row, fields):
    return {k: row[k] for k in fields.split() if k in row}


def _labels(alias, fields):
    # 原表可能把患者键或就诊键拼进名称。只在库内比较，不取出身份列。
    def column(name):
        col = f"{alias}.{name}"
        hidden = " OR ".join(f"({col}=v.{key} OR (length(v.{key})>=5 AND instr({col},v.{key})>0))"
                             for key in ("id_card", "syxh"))
        return f"CASE WHEN {hidden} THEN '' ELSE {col} END AS {name}"
    return ",".join(column(name) for name in fields.split())


def _offset(ep):
    person = ep.get("personId") or ""
    if isinstance(person, str) and re.fullmatch(r"EMPI_[0-9A-Fa-f]{10}", person):
        return patient_offset(person[5:])


def _date(day, offset):
    # 缺少已脱敏的患者代号或有效日期时，不能退回来源日期。
    if offset is not None and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        try:
            value = shift_date_str(day, offset)
        except OverflowError:
            return ""
        if value != day:
            return value
    return ""


def _lab(row, hint, offset):
    # 只继承接入时的检测条件，原始结果取当前接纳行。
    attrs = _pick(hint, "specimen method labSource")
    lab = lab_record(row, offset, "", {}, {row["lab_id"]: attrs}, _date)
    lab["loincCode"] = row["loinc_code"]
    lab["loincStdName"] = row["loinc_std_name"]
    lab.pop("alignmentSource")
    lab.pop("refRange")
    # 自由文本与隐藏值沿用既有脱敏白名单。数字原文保留零值和小数位。
    value = row["val_text"]
    if len(value) >= 11 and deidentify_clinical_text(value)["redactions"]:
        lab.update(valueAsNumber=None, valueAsConcept=None, resultTextWithheld=True)
    elif row["val"] is None or not NUMBER.fullmatch(value) or float(value) != row["val"]:
        clean = published_episode(dict(lisDetails=[lab], emrNotes=[], pacsSeriesList=[]))["lisDetails"][0]
        lab["valueAsConcept"] = clean.get("valueAsConcept")
        if clean.get("resultTextWithheld"):
            lab["resultTextWithheld"] = True
    return lab


def _independent(db, tid, scoped, selected):
    # 复核挂接后临床视图会移除独立资料的容器。仅按系统生成的 ASSET 编号还原，
    # 仍须有输入内的可见明细、原批次和匹配的归属凭据，不借用目标就诊内容。
    by_id = {e["episodeId"]: e for e in scoped}
    targets = {asset: target if status == "APPROVED" else "" for asset, target, status in db.execute("""
        SELECT asset,target,status FROM asset_decisions WHERE tenant_id=?
        AND batch_id IN (SELECT value FROM json_each(?)) AND status IN ('APPROVED','RECHECK')
        ORDER BY id""", (tid, selected))}
    if not targets:
        return
    for alias, batch in db.execute("""SELECT id,batch_id FROM raw_visits
            WHERE tenant_id=? AND channel='ASSET' AND id=syxh AND batch_id IN (SELECT value FROM json_each(?))
              AND id GLOB 'ASSET_' || batch_id || '_[0-9]*'""", (tid, selected)):
        key = episode_id(tid, alias)
        owner = by_id.get(targets.get(key))
        if key not in by_id and owner:
            yield dict(episodeId=key, rawSyxh=alias, personId=owner["personId"], batchId=batch, _hasVisit=True,
                       visitOccurrenceId="VST_"+sm3_hex(f"V|{tid}|{alias}")[:8],
                       sourceImages=owner.get("sourceImages", ()))


def original(ctl, episodes, sources, *, pages=None):
    """返回全新的临床展示行，归属只认输入范围内的来源就诊，不使用人工挂接目标。"""
    if not sources or not episodes:
        return []
    tid, db = ctl.tid, ctl.conn
    scoped = [e for e in episodes if e.get("rawSyxh") and e.get("episodeId") == episode_id(tid, e["rawSyxh"])
              and _offset(e) is not None]
    if not scoped:
        return []
    selected = json.dumps(sorted(sources))
    supplied = len(scoped)
    scoped.extend(_independent(db, tid, scoped, selected))
    ids = json.dumps([e["rawSyxh"] for e in scoped])
    # SQL 内核对双键，仅以输入序号定位。不得把患者号、就诊号读回展示结构。
    anchor = """ FROM json_each(?) AS k CROSS JOIN raw_visits v
                 ON v.tenant_id=? AND v.syxh=k.value """
    result, offsets = {}, {}
    # 增量的身份键在接入时已单向转换。对标签内夹带的标识另做脱敏检查，仅本请求内复用。
    @lru_cache(maxsize=1024)
    def label(text):
        return "" if text and deidentify_clinical_text(text)["redactions"] else text

    visit_labels = _labels("v", "local_diag_code local_diag_name local_proc_code local_proc_name dept_name")
    for r in db.execute(f"""SELECT k.key AS pos,v.batch_id,{visit_labels},v.visit_type,v.admit_date,v.sex_name,
            CASE WHEN v.age<0 THEN '未提供' WHEN v.age>=90 THEN '90+'
                 ELSE printf('%d-%d岁',v.age/5*5,v.age/5*5+4) END AS age_band,
            v.batch_id IN (SELECT value FROM json_each(?)) AS chosen""" + anchor, (selected, ids, tid)):
        i = r["pos"]
        src = scoped[i]
        own = bool(r["chosen"] and src.get("batchId") == r["batch_id"]
                   and (src.get("_hasVisit") or r["visit_type"] == "独立资料"))
        offsets[i] = _offset(src)
        ep = _pick(src, "episodeId personId identityPending")
        ep.update(_hasVisit=own, batchId=r["batch_id"] if own else "", lisDetails=[], emrNotes=[],
                  pacsSeriesList=[], sourceImages=[], modalitiesBitmap=[], pipelineStage="STAGED")
        if own:
            if re.fullmatch(r"VST_[0-9A-Fa-f]{8}", src.get("visitOccurrenceId") or ""):
                ep["visitOccurrenceId"] = src["visitOccurrenceId"]
            ep.update(patientGender=r["sex_name"], patientAgeBand=r["age_band"],
                      anchorEventDate=_date(r["admit_date"],offsets[i]), deptName=label(r["dept_name"]),
                      visitTypeStd=r["visit_type"], localDiagCode=label(r["local_diag_code"]),
                      localDiagName=label(r["local_diag_name"]), localProcCode=label(r["local_proc_code"]),
                      localProcName=label(r["local_proc_name"]))
            ep.update(primaryIcd10Code=ep["localDiagCode"], primaryIcd10Name=ep["localDiagName"],
                      primaryProcIcd9=ep["localProcCode"], primaryProcName=ep["localProcName"])
            if r["visit_type"] != "独立资料":
                ep["modalitiesBitmap"].append("HIS")
        result[i] = ep

    def visible(field, key):
        return {(r["batchId"],r[key]): r for ep in scoped for r in ep.get(field, ())
                if r.get("batchId") in sources and r.get(key)}

    def details(table, cols):
        return db.execute(f"SELECT k.key AS pos,r.batch_id,{cols}" + anchor + f"""
            JOIN {table} r ON r.tenant_id=v.tenant_id AND r.syxh=v.syxh AND r.pat_id_card=v.id_card
            WHERE r.batch_id IN (SELECT value FROM json_each(?))""", (ids,tid,selected))

    labs = visible("lisDetails", "measurementId")
    # clinical_state 已验完整更正链。只取所选批次已生效的值和异常标志，不读原件或身份列。
    corrections = {r["lab_id"]: [r] for r in db.execute("""
        SELECT v.lab_id, json_extract(c.detail,'$.change.after') AS after,
               json_extract(c.detail,'$.change.field') AS field, json_extract(c.detail,'$.change.flag') AS flag
        FROM intake_lab_revisions v
        JOIN intake_decisions d ON d.tenant_id=v.tenant_id AND d.id=v.decision_id
        JOIN intake_lab_corrections c ON c.tenant_id=v.tenant_id AND c.decision_id=d.id AND c.change_id=v.change_id
        WHERE v.tenant_id=? AND d.kind='LAB_CORRECTION' AND d.status='APPLIED'
          AND d.batch_id IN (SELECT value FROM json_each(?)) ORDER BY v.revision""", (tid,selected))}
    # 接入待核行经人工补关联后也可能出现在 raw_labs，不能据此认定原表有就诊键。
    held = {r[0] for r in db.execute("""SELECT json_extract(payload,'$.lab_id') FROM intake_holds
        WHERE tenant_id=? AND batch_id IN (SELECT value FROM json_each(?))""", (tid,selected))}
    lab_labels = _labels("r", "loinc_std_name local_name local_code unit")
    for r in details("raw_labs", f"""r.lab_id,r.exam_date,r.loinc_code,{lab_labels},
            r.val,r.val_text,r.range_low,r.range_high,'' AS ref_range,r.abnormal_flag"""):
        # 索引已排除人工关联和归属冲突。仅对上面按双键和批次命中的原行取检测条件。
        hint = pages.context.get(r["lab_id"], {}) if pages else labs.get((r["batch_id"],r["lab_id"]))
        if r["lab_id"] in held or hint is None:
            continue
        i = r["pos"]
        lab = _lab(apply_correction(r, corrections), hint, offsets[i])
        for field in ("localItemName", "localCode", "unitStd", "loincStdName"):
            lab[field] = label(lab[field])
        result[i]["lisDetails"].append(lab)

    series = visible("pacsSeriesList","imageOccurrenceId")
    if series:
        image_labels = _labels("r", "std_protocol_code std_protocol_name modality raw_series_desc body_part")
        for r in details("raw_pacs_series", f"""r.pacs_id,r.study_date,{image_labels},
                r.radlex_code,r.laterality,r.slice_count"""):
            hint = series.get((r["batch_id"],r["pacs_id"]))
            if hint:
                i = r["pos"]
                item = _pick(hint,"imageOccurrenceId batchId contrastPhase sliceThicknessMm hasPixels")
                item.update(studyDateShifted=_date(r["study_date"],offsets[i]), modalityCode=label(r["modality"]),
                            bodyPartStdName=label(r["body_part"]), radlexBodyPartCode=r["radlex_code"],
                            lateralityStd=r["laterality"], instanceSliceCount=r["slice_count"],
                            stdProtocolCode=label(r["std_protocol_code"]), stdProtocolName=label(r["std_protocol_name"]),
                            rawSeriesDesc=label(r["raw_series_desc"]))
                result[i]["pacsSeriesList"].append(item)

    notes = visible("emrNotes","noteChunkId")
    if notes:
        for r in details("raw_emr_docs", "r.doc_id,r.doc_date"):
            hint = notes.get((r["batch_id"],r["doc_id"]))
            if hint:
                i = r["pos"]
                item = _pick(hint, "noteChunkId batchId noteDomain pdfPages")
                item["docDateShifted"] = _date(r["doc_date"],offsets[i])
                # 不从原文重做脱敏，也不把 OCR 修订当作原件。
                item["deidCleanText"] = "" if hint.get("ocrRevision") else hint.get("deidCleanText", "")
                result[i]["emrNotes"].append(item)

    if any(e.get("sourceImages") for e in scoped):
        slides = {(r[0], r[1]):r[2] for r in db.execute("""SELECT episode_id,slide_id,batch_id FROM pathology_slides
                  WHERE tenant_id=? AND batch_id IN (SELECT value FROM json_each(?))""", (tid,selected))}
        for i,ep in result.items():
            for slide in scoped[i].get("sourceImages", ()):
                batch = slides.get((ep["episodeId"],slide.get("slideId")))
                if batch:
                    item = _pick(slide,"slideId widthPx heightPx pageNumber pageCount tiled")
                    ep["sourceImages"].append(dict(item,batchId=batch))

    out = []
    for i, ep in result.items():
        ep["lisDetails"].sort(key=lambda r:r["measureTimeShifted"])
        ep.update(lisMetricCount=len(ep["lisDetails"]), emrDocumentCount=len(ep["emrNotes"]),
                  pathologySlideCount=len(ep["sourceImages"]))
        for field, domain in (("lisDetails","LIS"), ("emrNotes","EMR"), ("pacsSeriesList","PACS"), ("sourceImages","PATHOLOGY")):
            if ep[field]:
                ep["modalitiesBitmap"].append(domain)
        if ep["modalitiesBitmap"] or (i < supplied and ep["_hasVisit"]):
            out.append(ep)
    return out
