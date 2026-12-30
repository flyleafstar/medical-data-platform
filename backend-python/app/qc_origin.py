"""当前质控行的来源核对。仅返回获批的结构化字段，不复制原文、原始标识或日期。"""
from hashlib import sha256
from itertools import islice
import json
import math
from pathlib import Path
import re
import zlib

from app import clinical_labels, file_inputs, lab_reports, lab_revisions, lab_timing, mapping_library, mimic_import
from app.batch_index import fingerprint
from app.crypto_utils import normalize_date_str
from app.extraction import DETAIL, SCHEMA, limits
from app.governance import RequestError
from app.identity import episode_id
from app.lab_reference import missing_unit, valid_loinc
from app.lab_replay import source_key
from app.oncology_schema import PHASES, STUDIES
from app.project_access import live
from app.stay_cohort import in_window

DOMAIN = {"LIS": "labs", "HIS": "visits", "PACS": "images", "EMR": "notes", "PATH": "slides", "STUDY": "study"}
EMPTY = "未提供"
HIDDEN = "已提供，内容受保护"
DENIED = "当前岗位或项目获批范围不允许核对该记录。"
MISSING = "未能核实当前批次、记录及来源的对应关系，请刷新后核对。"
SIDES = {"LEFT": "左", "RIGHT": "右", "BILATERAL": "双侧", "UNPAIRED": "未标明单侧"}


def unavailable(note):
    return dict(status="unavailable", note=note, fields=[])


def scope_for(ctl):
    if not (ctl.actor.editor or ctl.actor.reviewer):
        return {}
    if not ctl.space:
        return dict(fields=SCHEMA, department="", start="", end="")
    if ctl.space["duty"] not in ("OWNER", "GOVERN", "REVIEW") or not live(ctl.space):
        return {}
    try:
        return limits(json.loads(ctl.space["scope"]))
    except (ValueError, TypeError, RequestError):
        return {}


def clinical(ctl, row, key, scope):
    # Only reuse the authorized current projection. Never rebuild the whole workspace for a click.
    state = ctl.view.get("clinical", {})
    ep = next((e for e in state.get("episodes", ()) if e["episodeId"] == row["ref"]), None)
    if not ep or episode_id(ctl.tid, ep["rawSyxh"]) != row["ref"]:
        return
    if scope["department"] and scope["department"] != ep["deptName"]:
        return
    domain = DOMAIN[row["domain"]]
    if domain == "visits":
        item = ep if key == row["ref"] else None
    elif domain == "slides":
        item = next((s for s in state["qcContext"][row["ref"]]["slides"] if s["slideId"] == key), None)
    else:
        group, ident = DETAIL[domain]
        item = next((r for r in ep[group] if r[ident] == key), None)
    if not item or item["batchId"] != row["batch"]:
        return
    date = item.get("measureTimeShifted") or item.get("studyDateShifted") or ep["anchorEventDate"]
    if in_window(date, scope) and (domain != "notes" or in_window(item.get("docDateShifted"), scope)):
        return ep, item, state["qcContext"][row["ref"]]


def table_row(ctl, batch, manifest, table, index, position):
    """Read only the selected authenticated file. CSV positions exclude blank lines, locators do not."""
    mimic = index is None
    if mimic:
        meta, = (f for f in manifest if lab_timing.table_for(f, ("diagnoses_icd",)) == table)
        if meta["modality"] != ("LIS" if table == "labevents" else "HIS") or not mimic_import.COLUMNS[table] <= set(meta["headers"]):
            raise ValueError
        sheet = meta
    else:
        (meta, sheet), = ((f, s) for f in manifest for s in f.get("sheets", [f])
                          if s.get("tableIndex") == index and s["modality"] == table)
    if not 1 <= sheet.get("headerRow", 1) <= 20:
        raise ValueError
    store = ctl.db.upload_store
    folder = store.root / ctl.tid / batch
    rel = Path(meta["relativePath"])
    if folder.parts != (*store.root.parts, ctl.tid, batch) or rel.is_absolute() or ".." in rel.parts:
        raise ValueError
    path = folder / rel
    stamp = lab_reports.signature(path)
    raw = store.read(path)
    if len(raw) != meta["size"] or lab_reports.signature(path) != stamp:
        raise ValueError
    if "sheets" in meta:
        lines = {}
        book = file_inputs.read_workbook(raw, meta["ext"], header=sheet["headerRow"], line_numbers=lines)
        records, = [rows for name, _, rows in book if name == sheet["name"] and len(rows) == sheet["rowCount"]]
        rows = zip(lines[sheet["name"]], records, strict=True)
    else:
        data = dict(relative_path=str(rel), bytes=raw, size=len(raw))
        file_inputs.expand_tables([data])
        rows = lab_reports.source_rows(data["bytes"], meta, mimic)
    if callable(position):
        (line, record), = ((n, r) for n, r in rows if position(r))
    else:
        if not 0 <= position < sheet["rowCount"]:
            raise ValueError
        line, record = next(islice(rows, position, None), (None, None))
        if not record:
            raise ValueError
    if mimic:
        return line, record, {}
    mapping = sheet["fieldMapping"]
    return line, {k: record[v] for k, v in mapping.items()}, {k: v for k, v in record.items() if k not in mapping.values()}


def change(ctl, row, key):
    seq, data = ctl.conn.execute("""SELECT seq,payload FROM feed_events
        WHERE tenant_id=? AND run_id=? AND episode_id=? AND record_key=? AND withdrawn=0
        ORDER BY position DESC LIMIT 1""", (ctl.tid, row["batch"], row["ref"], key)).fetchone()
    data = json.loads(data)
    if data["domain"] != row["domain"] or data["operation"] != "UPSERT" or data["record_key"] != key:
        raise ValueError
    return f"变更序号 {seq}", data


def lab_source(ctl, row, key, meta, raw):
    batch = row["batch"]
    if meta["source_type"] == "INCREMENTAL":
        locator, r = change(ctl, row, key)
        if (r["visit_key"], r["patient_key"], r["event_date"]) != (raw["syxh"], raw["pat_id_card"], raw["exam_date"]):
            raise ValueError
        text = "___" if r.get("result_kind") == "WITHHELD" else r.get("result_text", "")
        return locator, dict(local_code=r["item_code"], local_name=r["item_name"], unit=r["unit"], loinc_code="",
                             val=mimic_import._numeric(r["result_value"]), val_text=text,
                             range_low=mimic_import._numeric(r.get("ref_low", "")),
                             range_high=mimic_import._numeric(r.get("ref_high", "")))
    manifest = json.loads(meta["manifest_json"])
    if clinical_labels.mimic_id(key) and key.startswith(batch + "_ML"):
        line, r, _ = table_row(ctl, batch, manifest, "labevents", None, int(key.split("_ML")[-1]))
        if (raw["source_record_id"] != "MIMIC_IV:" + r["labevent_id"].strip()
                or raw["pat_id_card"] != "MIMIC_P_" + r["subject_id"].strip()
                or raw["local_code"] != r["itemid"].strip() or raw["exam_date"] != mimic_import._date(r["charttime"])
                or r["hadm_id"].strip() and raw["syxh"] != "MIMIC_H_" + r["hadm_id"].strip()):
            raise ValueError
        return f"labevents 第 {line} 行", dict(local_code=r["itemid"].strip(), unit=r["valueuom"], loinc_code="",
            val=mimic_import._numeric(r["valuenum"]), val_text=r["value"],
            range_low=mimic_import._numeric(r.get("ref_range_lower", "")),
            range_high=mimic_import._numeric(r.get("ref_range_upper", "")))
    match = re.fullmatch(re.escape(batch) + r"_L([0-9]+)_([0-9]+)", key)
    if not match:
        return "", raw
    table, position = map(int, match.groups())
    line, r, extra = table_row(ctl, batch, manifest, "LIS", table, position - 1)
    stored = ctl.conn.execute("""SELECT source_table,source_row,source_key,digest FROM intake_lab_rows
        WHERE tenant_id=? AND batch_id=? AND lab_id=?""", (ctl.tid, batch, key)).fetchone()
    identifier = source_key(ctl.tid, r)
    r.pop("source_system", None)
    r.pop("source_record_id", None)
    if (identifier != raw["source_record_id"] or normalize_date_str(r["exam_date"], "") != raw["exam_date"]
            or r.get("local_code", "") != raw["local_code"]
            or r.get("pat_id_card") and r["pat_id_card"] != raw["pat_id_card"]
            or r.get("syxh") and r["syxh"] != raw["syxh"]
            or not (r.get("pat_id_card") or r.get("syxh"))
            or stored and (stored[1:] != (line, identifier or None, fingerprint([ctl.tid, r, extra])))):
        raise ValueError
    text = r.get("val", "")
    number = float(text) if lab_reports._NUMBER.fullmatch(text) else None
    lo, hi, _ = lab_reports.reference_bounds(number, r.get("ref_range", ""), r.get("range_low"), r.get("range_high"))
    locator = f"第 {stored[0]} 张表 · " if stored else ""
    return locator + f"第 {line} 行", dict(local_code=r.get("local_code", ""), local_name=r.get("local_name", ""),
        loinc_code=r.get("loinc_code", ""), val=number, val_text=text, unit=r.get("unit", ""), range_low=lo, range_high=hi)


def number(value):
    if value is None:
        return EMPTY
    if type(value) not in (float, int) or not math.isfinite(value):
        return "无法核实"
    return str(value).removesuffix(".0")


def code(value, pattern):
    if not value or not value.strip():
        return EMPTY
    return value if re.fullmatch(pattern, value) and not re.search(r"[0-9]{7}", value) else HIDDEN


def loinc(value):
    if not value or value == "LOINC-UNMAPPED":
        return EMPTY
    return value if valid_loinc(value) else "格式或校验位不符"


def unit(value):
    if missing_unit(value):
        return "占位符" if value.strip() else EMPTY
    return value if mapping_library.ucum(value) else "有单位，未收录于本地对照"


def presence(value):
    return HIDDEN if value and value.strip() else EMPTY


def lab_name(value, item):
    if not value:
        return EMPTY
    if clinical_labels.mimic_id(item["measurementId"]):
        pair = clinical_labels.MIMIC.get(item["localCode"])
    else:
        pair = clinical_labels.CBC.get(item["loincCode"])
    if pair and pair[0] == value:
        return value
    return value if value in ("血糖", "空腹血糖", "葡萄糖", "糖化血红蛋白", "肌酐", "尿素") else HIDDEN


def labs(ctl, row, key, meta, item, add):
    raw = ctl.conn.execute("""SELECT source_record_id,syxh,pat_id_card,exam_date,local_code,local_name,
        loinc_code,val,val_text,unit,range_low,range_high FROM raw_labs
        WHERE tenant_id=? AND batch_id=? AND lab_id=?""", (ctl.tid, row["batch"], key)).fetchone()
    if not raw:
        raise ValueError
    locator, source = lab_source(ctl, row, key, meta, raw)
    pattern = r"[0-9]{1,6}" if clinical_labels.mimic_id(key) else r"JY_(?:FPG|HBA1C|CEA|CYFRA)|[A-Z]{1,3}[0-9]{1,4}"
    add("localCode", "检验原码", code(source["local_code"], pattern), code(item["localCode"], pattern))
    name = lab_name(source["local_name"], item) if "local_name" in source.keys() else "需另核项目字典"
    add("localItemName", "检验名称", name, lab_name(item["localItemName"], item))
    add("loincCode", "LOINC 编码", loinc(source["loinc_code"]), loinc(item["loincCode"]))
    add("valueAsNumber", "数值结果", number(source["val"]), number(item["valueAsNumber"]))
    text = source["val_text"].strip()
    add("valueAsConcept", "结果文本", "来源已遮蔽" if text == "___" else presence(text),
        "来源已遮蔽" if text == "___" or item.get("resultTextWithheld") else presence(item["valueAsConcept"]))
    add("unitStd", "单位", unit(source["unit"]), unit(item["unitStd"]))
    add("rangeLow", "参考下限", number(source["range_low"]), number(item["rangeLow"]))
    add("rangeHigh", "参考上限", number(source["range_high"]), number(item["rangeHigh"]))
    if raw["source_record_id"].startswith("LIS:"):
        for rev in lab_revisions.history(ctl.conn, ctl.tid).get(key, ()):
            add(rev["field"], f"第 {rev['revision']} 次更正 · 单号 #{rev['decision']}", rev["before"], rev["after"])
    if not locator:
        return "partial", "入库检验", "", "仅核对入库检验字段，未核实上传原表。"
    kind = "增量记录" if meta["source_type"] == "INCREMENTAL" else "检验原表"
    return "verified", kind, locator, f"已按批次和记录核对{kind}，仅显示允许核对的字段。"


def visits(ctl, row, meta, ep, context, add):
    batch = row["batch"]
    raw = ctl.conn.execute("""SELECT id,channel,id_card,sex_name,local_diag_code,local_diag_name,admit_date,discharge_date
        FROM raw_visits WHERE tenant_id=? AND batch_id=? AND syxh=?""", (ctl.tid, batch, ep["rawSyxh"])).fetchone()
    start, end = raw["admit_date"], raw["discharge_date"]
    name, local = raw["local_diag_name"], raw["local_diag_code"]
    source = "入库就诊"
    locator = ""
    if raw["channel"] == "INCREMENTAL":
        locator, r = change(ctl, row, raw["id"])
        if (r["visit_key"], r["patient_key"]) != (ep["rawSyxh"], raw["id_card"]):
            raise ValueError
        start, end, name, local = r["event_date"], "", r["item_name"], r["item_code"]
        source = "增量记录"
    elif raw["channel"] == "MIMIC_IV":
        def matches(r):
            return ("MIMIC_H_" + r["hadm_id"].strip() == ep["rawSyxh"]
                    and "MIMIC_P_" + r["subject_id"].strip() == raw["id_card"])
        manifest = json.loads(meta["manifest_json"])
        line, adm, _ = table_row(ctl, batch, manifest, "admissions", None, matches)
        start, end = mimic_import._date(adm["admittime"]), mimic_import._date(adm["dischtime"])
        locator = f"admissions 第 {line} 行"
        if row.get("sourceIcd"):
            line, diag, _ = table_row(ctl, batch, manifest, "diagnoses_icd", None,
                                      lambda r: r["seq_num"] == "1" and matches(r))
            version, local = diag["icd_version"], diag["icd_code"].strip()
            if (version, local) != tuple(row["sourceIcd"]) or version not in ("9", "10"):
                raise ValueError
            locator += f" · diagnoses_icd 第 {line} 行"
        source = "MIMIC-IV 住院原表"
    elif match := re.fullmatch(r"V_" + re.escape(batch) + r"_([0-9]+)_([0-9]+)", raw["id"]):
        table, index = map(int, match.groups())
        line, r, _ = table_row(ctl, batch, json.loads(meta["manifest_json"]), "HIS", table, index - 1)
        if (r.get("syxh") and r["syxh"] != ep["rawSyxh"] or r.get("id_card") and r["id_card"] != raw["id_card"]
                or not (r.get("id_card") or r.get("syxh"))):
            raise ValueError
        start, end = (normalize_date_str(r.get(k, ""), "") for k in ("admit_date", "discharge_date"))
        name, local = r.get("local_diag_name", ""), r.get("local_diag_code", "")
        source, locator = "就诊原表", f"第 {line} 行"
    icd = r"[A-Z][0-9][A-Z0-9](?:\.?[A-Z0-9x]{1,8})?"
    before = code(local, icd + r"|WN_[A-Z]{2}_[0-9]{3}")
    if raw["channel"] == "MIMIC_IV":
        if row.get("sourceIcd"):
            before = f"ICD-{version} " + code(local, icd if version == "10" else r"[VE]?[0-9]{2,5}")
        else:
            before = "未核实首位原码"
    add("primaryIcd10Code", "诊断编码（目标 ICD-10）", before, code(ep["primaryIcd10Code"], icd))
    order = "缺少入院或出院日期" if not (start and end) else "出院早于入院" if end < start else "出院不早于入院"
    add("anchorEventDate", "入出院顺序", order, {True: "出院早于入院", False: "出院不早于入院",
        None: "日期不全"}[context["WS445-TIME-001"]])
    add("patientGender", "登记性别", raw["sex_name"] if raw["sex_name"] in ("男", "女") else "未确认",
        ep["patientGender"] if ep["patientGender"] in ("男", "女") else "未确认")

    def keyword(value):
        return EMPTY if value in ("", "未知", "未提供诊断") else "含妊娠" if "妊娠" in value else "不含妊娠"

    add("primaryIcd10Name", "诊断名称关键词", keyword(name), keyword(ep["primaryIcd10Name"]))
    add("personId", "患者归属", "有来源键" if raw["id_card"] and not raw["id_card"].startswith("UNLINKED_")
        else "未留有效来源键", "待核实" if ep.get("identityPending") else "未触发归属冲突")
    note = "仅显示入库就诊的结构化字段，未核实原表。"
    if locator:
        note = "已核对就诊来源。日期仅比先后，登记性别和患者归属以入库记录为准。"
    return "verified" if locator else "partial", source, locator, note


def images(ctl, row, key, ep, item, context, add):
    mod, protocol, side, count, verified = ctl.conn.execute("""SELECT modality,std_protocol_code,laterality,
        slice_count,pixel_deid_verified FROM raw_pacs_series WHERE tenant_id=? AND batch_id=? AND pacs_id=?""",
        (ctl.tid, row["batch"], key)).fetchone()
    def device(m):
        return m if m in clinical_labels.DEVICES or m == "OT" else "本地未收录" if m else EMPTY
    def standard(p):
        return code(p, r"(?:CT|MR|XA)_(?:CHEST_PLAIN_(?:THIN(?:_1MM)?|STD)|BRAIN_(?:T2_FLAIR|DWI|SWI|ROUTINE)|CORONARY_ANGIO)"
                       r"|[A-Z]{2,4}_RID[0-9]{1,6}_(?:NON_CONTRAST|ARTERIAL|VENOUS|DELAYED|CONTRAST_UNSPECIFIED)")
    add("modalityCode", "设备类型", device(mod), device(item["modalityCode"]))
    add("stdProtocolCode", "检查协议编码", standard(protocol), standard(item["stdProtocolCode"]))
    add("lateralityStd", "影像侧别", SIDES.get(side, EMPTY), SIDES.get(item["lateralityStd"], EMPTY))
    if row["batch"] == ep["batchId"] and not ctl.space:
        diagnosis, = ctl.conn.execute("""SELECT diag_laterality FROM raw_visits
            WHERE tenant_id=? AND batch_id=? AND syxh=?""", (ctl.tid, row["batch"], ep["rawSyxh"])).fetchone()
        add("lateralityStd", "同批诊断侧别", SIDES.get(diagnosis, EMPTY), SIDES.get(context["side"], EMPTY))
    add("instanceSliceCount", "序列帧数", number(count), number(item["instanceSliceCount"]))
    add("pixelDeidVerified", "原片像素核验", "已核验" if verified else "未核验",
        "已核验" if item["pixelDeidVerified"] else "未核验")
    return "partial", "入库影像索引", "", "协议和侧别可能已在接入时规范化。未读取原片、影像报告或标识。"


def notes(ctl, row, key, item, add):
    kind, present = ctl.conn.execute("""SELECT doc_type,length(trim(raw_text,?))>0 FROM raw_emr_docs
        WHERE tenant_id=? AND batch_id=? AND doc_id=?""", (" \t\r\n", ctl.tid, row["batch"], key)).fetchone()
    add("noteDomain", "文书类型", clinical_labels.DOCUMENTS.get(kind, "其他文书"),
        clinical_labels.DOCUMENTS.get(item["noteDomain"], "其他文书"))
    add("deidCleanText", "正文状态", "入库有正文" if present else "入库无正文",
        "去标识后有正文" if item["deidCleanText"].strip() else "去标识后为空")
    if kind == "EMR_PDF_OCR":
        status = "待核对" if "EMR-OCR-REVIEW" in row["hits"] else "已核对"
        add("noteDomain", "扫描识别", "扫描件识别稿", f"修订 {item['ocrRevision']} 版 · {status}")
    return "partial", "入库文书", "", "仅核对文书状态，不展示原文、识别稿或原页。"


def slide(ctl, row, key, item, add):
    raw = ctl.conn.execute("""SELECT width_px,height_px,page_number,page_count FROM pathology_slides
        WHERE tenant_id=? AND batch_id=? AND episode_id=? AND slide_id=?""",
        (ctl.tid, row["batch"], row["ref"], key)).fetchone()
    if not raw:
        raise ValueError
    for field, label, value in zip(("widthPx", "heightPx", "pageNumber", "pageCount"),
                                   ("宽度（像素）", "高度（像素）", "页码", "总页数"), raw):
        add(field, label, number(value), number(item[field]))
    return "partial", "入库图像", "", "仅核对已授权的入库几何字段，未重新解码原件。"


def study(ctl, row, add):
    from app.oncology_service import ISSUES
    study, total, issues, payload = ctl.conn.execute("""SELECT s.study,p.event_count,p.issues,p.payload
        FROM oncology_patients p JOIN oncology_sources s USING(tenant_id)
        WHERE p.tenant_id=? AND s.batch_id=? AND p.ref=?""", (ctl.tid, row["batch"], row["ref"])).fetchone()
    data = json.loads(zlib.decompress(payload))
    events = data["events"]
    flagged = set(issues.split(","))

    def evidence(rule, value):
        add("status", ISSUES[rule], value, "已标记" if rule in flagged else "未标记")

    add("event_count", "病程记录数", number(sum(map(len, events.values()))), number(total))
    if study == "msk":
        progress = events.get("progression", [])
        evidence("NO_DIAGNOSIS", f"诊断登记 {len(events.get('diagnosis', []))} 条")
        evidence("NO_ASSESSMENT", f"进展评估 {len(progress)} 条")
        evidence("INDETERMINATE", f"不确定评估 {sum(r[1] == 'Indeterminate' for r in progress)} 条")
        evidence("MULTIPLE_PRIMARIES", f"样本所属癌种 {len({s['cohort'] for s in data['samples']})} 个")
    else:
        series = list(ctl.conn.execute("""SELECT phase,modality,checksum<>'',layout FROM oncology_series
            WHERE tenant_id=? AND ref=?""", (ctl.tid, row["ref"])))
        layouts = [json.loads(r[3]) for r in series]
        phases = [r[0] for r in events.get("mr", [])]
        measured = {r[0] for r in events.get("diameter", [])}
        scans = {p for p, mod, verified, _ in series if mod == "MR" and verified}
        profile = data["profile"]
        evidence("NO_CLINICAL", "有结局记录，临床表需另核" if events.get("pathology") else "未见结局记录")
        evidence("UNCONFIRMED_PHASE", f"阶段不明 {phases.count('NA')} 次")
        evidence("IMAGE_PENDING", f"留有校验记录的序列 {sum(r[2] for r in series)} / {len(series)}")
        evidence("REPEATED_PHASE", f"重复阶段 {sum(phases.count(p) > 1 for p in PHASES)} 个")
        evidence("MISSING_LD", f"已记录长径 {len(measured)} / 4 期")
        evidence("MISSING_PCR", "已有记录" if profile.get("pcr") in (0, 1) else "缺少有效记录")
        evidence("LD_WITHOUT_PHASE", f"无对应核验影像的测量阶段 {len(measured - scans)} 个")
        complete = profile.get("rfsDays") is not None and profile.get("rfsEvent") in (0, 1)
        evidence("MISSING_RFS", "时长与事件齐全" if complete else "时长或事件不全")
        for key, field in (("VARIABLE_SIZES", "frameSizes"), ("RGB_CAPTURE", "rgbFrames"), ("DICOM_CHARSET", "charsetWarning")):
            evidence(key, f"有此标记的序列 {sum(bool(r.get(field)) for r in layouts)} 个")
        sex = {v for r in layouts for v in r.get("sex", [])}
        evidence("UNCONFIRMED_SEX", "原片登记一致" if sex in ({"F"}, {"M"}) else "登记缺失或不一致")
    return "partial", STUDIES[study]["name"], "", "按专题入库的病程与索引核对导入标记，未重读研究原件。"


def original(ctl, row, current):
    domain, batch, ref = row["domain"], row["batch"], row["ref"]
    if domain not in DOMAIN:
        return unavailable("该记录类型暂未提供原始记录对比。")
    scope = scope_for(ctl)
    if not scope or DOMAIN[domain] not in scope["fields"]:
        return unavailable(DENIED)
    key = ref if domain == "STUDY" else (current or {}).get("recordId")
    if not key or sha256(f"{ctl.tid}|{domain}|{batch}|{key}".encode()).hexdigest()[:24] != row["id"]:
        return unavailable(MISSING)
    meta = ctl.conn.execute("""SELECT i.source_type,i.manifest_json FROM import_batches i
        LEFT JOIN work_batches w ON w.tenant_id=i.tenant_id AND w.item_id=i.batch_id
        WHERE i.tenant_id=? AND i.batch_id=? AND NOT coalesce(w.archived,0)""", (ctl.tid, batch)).fetchone()
    if not meta:
        return unavailable("来源批次不可用或已暂停，请先核对批次。")
    fields = []
    # Batch evidence already identifies the source term, its unit and the mapped target.
    allowed = set(scope["fields"][DOMAIN[domain]]) | {"localCode", "loincCode", "unitStd", "primaryIcd10Code",
        "stdProtocolCode", "modalityCode", "noteDomain", "status"}

    def add(field, label, source, current):
        if field in allowed:
            fields.append(dict(label=label, source=source, current=current))

    try:
        if domain == "STUDY":
            result = study(ctl, row, add)
        else:
            match = clinical(ctl, row, key, scope)
            if not match:
                return unavailable("记录不在当前授权范围内，或就诊关联已变化。")
            ep, item, context = match
            if domain == "LIS":
                result = labs(ctl, row, key, meta, item, add)
            elif domain == "HIS":
                result = visits(ctl, row, meta, ep, context, add)
            elif domain == "PACS":
                result = images(ctl, row, key, ep, item, context, add)
            elif domain == "PATH":
                result = slide(ctl, row, key, item, add)
            else:
                result = notes(ctl, row, key, item, add)
    except lab_reports._INVALID + (IndexError, OverflowError):
        return unavailable("原件不可读或与当前批次记录不符，已停止展示。请核对接入清单和来源。")
    status, kind, locator, note = result
    if meta["source_type"] == "PRESET_DEMO" and domain != "STUDY":
        note = "教学样例仅保留当前入库字段，无法还原曾经改写的值。"
        base = "QC_" + (ep["rawSyxh"] if domain == "HIS" else key) + "_"
        if domain in ("HIS", "LIS") and ctl.conn.execute("""SELECT 1 FROM qc_issue_resolutions
                WHERE tenant_id=? AND status IN ('AUTO_CLEANED','MANUAL_FIXED')
                AND issue_id IN (?||'DATE',?||'SEX_DIAG',?||'LATERALITY',?||'UNIT',?||'EXTREME')""",
                (ctl.tid, base, base, base, base, base)).fetchone():
            for field in fields:
                field["source"] = "改写前未留存"
    return dict(status=status, sourceType=kind, locator=locator, note=note, fields=fields)
