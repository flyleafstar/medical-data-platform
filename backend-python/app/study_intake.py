"""Match a clinical sheet to the DICOM studies actually supplied, never by row order."""
from collections import defaultdict
from datetime import date, datetime, timedelta
import re

from app.crypto_utils import sm3_hex

AR = ("PATIENT_ID", "AGE", "SEX")
FINDINGS = ("patient_id", "Diag to img study (days)", "Image Study Description", "study modality",
            "Radiologist KEY FINDINGS")
NY = ("to_patient_id", "visit_start_datetime", "visit_concept_name", "gender_concept_name")


def unique(rows):
    if len(rows) != 1:
        raise ValueError("临床表与影像不能唯一对应，请按同一患者提供完整检查并核对标识、日期及模态")
    return rows[0]


def _arkansas(tables, studies):
    people, notes = tables
    by_patient = defaultdict(list)
    for study, frames in studies.items():
        by_patient[frames[0]["patient"]].append(study)
    for patient, keys in by_patient.items():
        person = unique([r for r in people if r[AR[0]] == patient])
        selected = [(i,r) for i,r in enumerate(notes, 3) if r[FINDINGS[0]] == patient]
        if len(keys) != len(selected):
            raise ValueError("缺少同一患者的配套检查或所见，请将该患者全部检查放在同一批")
        # Only relative days are known. Align the two complete timelines at their earliest study.
        first = min(date.fromisoformat(studies[k][0]["studyDate"]) for k in keys)
        days = [int(r[FINDINGS[1]]) for _,r in selected]
        if max(days)-min(days) > (date.max-first).days:
            raise ValueError("影像相对天数超出范围")
        for (i,row),day in zip(selected,days):
            when = (first + timedelta(days=day-min(days))).isoformat()
            desc = " ".join(row[FINDINGS[2]].upper().split())
            modalities = {m.strip().upper() for m in row[FINDINGS[3]].split(",")}
            key = unique([k for k in keys if studies[k][0]["studyDate"] == when
                          and all(" ".join(f["studyDescription"].upper().split()) == desc for f in studies[k])
                          and {f["hdr"]["modality"] for f in studies[k]} == modalities])
            yield key, i, person["SEX"], person["AGE"], row


def _stony_brook(tables, studies):
    by_visit = defaultdict(list)
    for i,row in enumerate(tables[0],2):
        if row[NY[2]].upper() == "INPATIENT VISIT":
            when = datetime.strptime(row[NY[1]], "%m/%d/%Y").date().isoformat()
            by_visit[row[NY[0]],when].append((i,row))
    used = set()
    for key,frames in studies.items():
        f = frames[0]
        i,row = unique(by_visit[f["patient"],f["studyDate"]])
        if i in used or any(t["hdr"]["modality"] not in ("CR","DX") or "CHEST" not in t["anatomy"].upper()
                            for t in frames):
            raise ValueError("每次入院仅可匹配一次同日胸片检查，请单独复核其他检查")
        used.add(i)
        yield key, i, {"MALE":"M","FEMALE":"F"}.get(row[NY[3]].upper()), "", row


def attach(profile, sheets, images, tid, batch, existing, visits, documents, holds, manifest):
    specs = [AR,FINDINGS] if profile == "ar" else [NY]
    if len(sheets) != len(specs) or not images:
        raise ValueError("请同时选择配套临床原表与 DICOM 原片")
    tables = []
    for fields in specs:
        item,headers,rows = unique([s for s in sheets if set(fields) <= set(s[1])])
        tables.append(rows)
        manifest.append(dict(relativePath=item["relative_path"], ext=".xlsx" if profile=="ar" else ".csv",
            size=item["size"], modality="EMR" if fields==FINDINGS else "HIS", headers=headers,
            mappingStatus="PARTIAL_MAPPED", unmappedColumns=[c for c in headers if c not in fields],
            rowCount=len(rows), detail="仅接入与所选影像对应的事件，保留原表", sheet=item.get("sheet","住院汇总")))
    studies = defaultdict(list)
    issuers = {}
    for frame in images:
        if not frame["patient"] or not frame["hasStudyDate"] or not frame["studyDate"]:
            raise ValueError("配对需原片提供患者编号和检查日期")
        if issuers.setdefault(frame["patient"],frame["issuer"])!=frame["issuer"]:
            raise ValueError("同一编号来自多个发号机构，请按来源分别核对")
        studies[frame["study"]].append(frame)
    pairs = _arkansas if profile=="ar" else _stony_brook
    linked = {}
    for key,line,sex,age,row in pairs(tables, studies):
        frames = studies[key]
        if key in linked or sex not in ("F","M") or any(f["sex"] and sex != f["sex"] for f in frames):
            raise ValueError("同一检查被重复使用或患者性别不一致")
        patient,when = frames[0]["patient"],frames[0]["studyDate"]
        visit = "IMG_" + sm3_hex(f"{tid}|{key}")[:32]
        if visit in existing:
            raise ValueError("本项目已经接入该检查，请核对原有批次")
        existing[visit] = patient
        entry = dict(id=f"{batch}_V{line}",syxh=visit,id_card=patient,channel="TCIA_"+profile.upper(),
            source_table=f"{profile} / {line}",visit_type="IMAGING" if profile=="ar" else "INPATIENT",
            zyhm="",pat_name="",sex_name="女" if sex=="F" else "男",birth_date="",age=int(age) if age.isdigit() else -1,
            phone="",address="",dept_name="未提供",admit_date=when,discharge_date=when,local_diag_code="",
            local_diag_name="",diag_laterality="UNPAIRED",local_proc_code="",local_proc_name="")
        visits.append(entry)
        linked[key] = entry
        if profile=="ar":
            text = row[FINDINGS[-1]]
            if text and text.upper() not in ("NONE","NULL","NA","N/A"):
                documents.append(dict(doc_id=f"{batch}_E{line}",syxh=visit,pat_id_card=patient,doc_date=when,
                    doc_type="EMR_NOTE",section_code="FINDINGS",raw_text=text,rel="",pages=0))
        else:
            # Wide summaries include vital signs. Never infer a specimen, sample time or unit.
            for name,value in row.items():
                if value.upper() not in ("","NA","N/A","NULL") and re.match(r"^\d{1,6}-\d_",name):
                    reason = "DUPLICATE" if name.endswith(".1") and row.get(name[:-2])==value else "SUMMARY"
                    payload = dict(local_code=name.split("_")[0],syxh=visit)
                    if re.fullmatch(r"[+-]?\d{1,12}(?:\.\d{1,12})?",value):
                        payload["val"] = float(value)
                    holds.append((f"{visit}:{name}",reason,line,patient,"",payload))
    if len(linked) != len(studies):
        raise ValueError("部分所选检查没有唯一匹配的来源记录")
    return linked
