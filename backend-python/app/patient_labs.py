"""独立复核后只保留患者归属。原行和历史凭据留在接入层，不生成就诊或检验投影。"""
from collections import Counter, defaultdict
import json
import math
import re

from app import identity, intake_gate, unlinked_labs
from app.batch_index import fingerprint
from app.batch_service import page_of
from app.clinical_labels import MIMIC, CBC
from app.crypto_utils import patient_offset, shift_date_str
from app.dataset_service import published_episode
from app.governance import RequestError, required_text
from app.lab_units import ucum

ACTION = "PATIENT_ONLY"
KINDS = {"OUTSIDE", "MULTIPLE", "PRECISION", "MISSING"}


def fields(ctl):
    if ctl.space:
        try:
            allowed = unlinked_labs.permitted(ctl)
            if "personId" in allowed:
                return allowed
        except RequestError:
            pass
    return set()


def candidates(tid, groups, owners, records, blocked, archived):
    people = {}
    for digest, visits in groups.items():
        if identity.person(digest) in blocked:
            continue
        for visit in visits:
            key = visit["id_card"]
            if visit["syxh"] in records and len(owners[key])==1 and not intake_gate.is_missing(key):
                people[key,visit["channel"]=="MIMIC_IV"] = digest

    def attach(row, kind):
        if kind not in KINDS or row["origin"]!="WINDOW":
            return
        digest = people.get((row["patient"],row["record_id"].startswith("MIMIC_IV:")))
        if not digest or row["batch_id"] in archived:
            row["patient_issue"] = "未核实唯一患者或来源已暂停"
            return
        lab = json.loads(row["payload"])
        if (lab["syxh"] or lab["pat_id_card"]!=row["patient"] or intake_gate.lab_issue(lab)
                or lab.get("source_row")!=row["source_row"] or lab.get("observed")!=row["observed"].strip()
                or intake_gate.date_value(lab["observed"])!=lab["exam_date"]):
            row["patient_issue"] = "原表行、归属或时间证据不足"
            return
        if lab["val"] is None:
            # 按既有交付白名单核对定性结果，不把遮蔽值、任意文本当作合格结果。
            value = dict(valueAsNumber=None, valueAsConcept=lab["val_text"].strip())
            text = published_episode(dict(lisDetails=[value], emrNotes=[], pacsSeriesList=[]))["lisDetails"][0]
            if not text.get("valueAsConcept"):
                row["patient_issue"] = "文本结果不在可展示的定性结果范围"
                return
            row["concept"] = text["valueAsConcept"]
        elif not math.isfinite(lab["val"]):
            row["patient_issue"] = "结果数值无效"
            return
        row["person"] = identity.person(digest)
        row["offset"] = patient_offset(digest)
        row["patient_proof"] = fingerprint([tid, row["batch_id"], row["record_id"], row["source_row"],
            row["patient"], row["observed"], row["payload"], digest, kind, row.get("candidate_proof")])
    return attach


def digest(items):
    return fingerprint([row.get("patient_proof") for row,_,_ in items])


def checked(conn, tid):
    from app.intake_review import matcher
    if not conn.execute("SELECT 1 FROM intake_decisions WHERE tenant_id=? AND status='PATIENT_ONLY'",(tid,)).fetchone():
        return
    match = None
    for r in conn.execute("""SELECT h.*,d.status,d.action,d.author,d.reviewer,d.reviewed,d.kind AS old_kind,d.batch_id AS old_batch,
            p.person_id AS previous_person,p.proof AS receipt,h.decision AS prior_patient
        FROM intake_holds h JOIN intake_decisions d ON d.tenant_id=h.tenant_id AND d.id=h.decision
        LEFT JOIN intake_patient_proofs p ON p.tenant_id=h.tenant_id AND p.record_id=h.record_id AND p.decision=h.decision
        WHERE h.tenant_id=? AND d.status='PATIENT_ONLY' ORDER BY h.batch_id,h.source_row,h.record_id""", (tid,)):
        if match is None:
            match,_ = matcher(conn,tid,patients=True)
        row = dict(r)
        kind,target = match(row)
        valid = (row["reviewer"] and row["reviewer"]!=row["author"] and row["action"]==ACTION
                 and row["reviewed"] and row["batch_id"]==row["old_batch"]
                 and row["receipt"] and row["receipt"]==row.get("patient_proof")
                 and kind==row["old_kind"] and row["previous_person"]==row.get("person"))
        yield row,kind,target,valid


def failures(conn, tid):
    return {r["record_id"]:(r,k,t) for r,k,t,valid in checked(conn,tid) if not valid}


def reopen(ctl, failed):
    from app.intake_review import record_ref
    changed = defaultdict(list)
    for row,kind,_ in failed.values():
        ctl.conn.execute("UPDATE intake_holds SET decision=NULL WHERE tenant_id=? AND record_id=? AND decision=?",
                         (ctl.tid,row["record_id"],row["decision"]))
        changed[row["decision"],kind].append(record_ref(row))
    for (key,kind),refs in changed.items():
        ctl.audit("INTAKE_PATIENT_RECHECK",str(key),dict(kind=kind,count=len(refs),proof=fingerprint(sorted(refs))))


def safe_code(code, *identifiers):
    if (isinstance(code,str) and code not in identifiers and re.fullmatch(r"[A-Za-z0-9._+/-]{1,32}",code)
            and not re.search(r"\d{7}",code)):
        return code


def detail(row, allowed):
    lab = json.loads(row["payload"])
    result = dict(personId=row["person"])
    if "measureTimeShifted" in allowed:
        result["date"] = shift_date_str(lab["exam_date"], row["offset"])
    code = lab["local_code"]
    if "localCode" in allowed and safe_code(code,row["patient"],lab.get("syxh")):
        result["code"] = code
    if "localItemName" in allowed:
        pair = MIMIC.get(code) if row["record_id"].startswith("MIMIC_IV:") else CBC.get(lab["loinc_code"])
        if pair and lab["local_name"]==pair[0]:
            result["name"] = pair[1]
        elif lab["local_name"] in ("血糖", "空腹血糖", "葡萄糖", "糖化血红蛋白", "肌酐", "尿素"):
            result["name"] = lab["local_name"]
    if "valueAsNumber" in allowed and lab["val"] is not None:
        result["value"] = lab["val"]
    if "valueAsConcept" in allowed and row.get("concept"):
        result["concept"] = row["concept"]
    if "unitStd" in allowed and ucum(lab["unit"]):
        result["unit"] = lab["unit"]
    if type(lab.get("source_table")) is int:
        result["table"] = lab["source_table"]
    return result


def current(conn, tid, allowed=None):
    from app.intake_review import REASONS, record_ref
    if allowed is None:
        allowed = {"localCode", "localItemName", "measureTimeShifted", "valueAsNumber", "valueAsConcept", "unitStd"}
    return {r["record_id"]:dict(detail(r,allowed), ref=record_ref(r), batchId=r["batch_id"], line=r["source_row"],
        decisionId=r["decision"], reviewed=r["reviewed"], kind=r["old_kind"], label=REASONS[r["old_kind"]])
        for r,_,_,valid in checked(conn,tid) if valid}


def visible(ctl, allowed):
    if ctl.stage:
        return ctl.clinical_state()["patientLabs"]
    view = ctl.view
    scope = frozenset(allowed)
    if view.get("patientLabScope")!=scope:
        rows = list(current(ctl.conn,ctl.tid,allowed).values())
        rows.sort(key=lambda r:r.get("date",""),reverse=True)
        view.update(patientLabScope=scope,patientLabRows=rows)
    return view["patientLabRows"]


def counts(ctl, batch=""):
    allowed = fields(ctl)
    if not allowed:
        return {}
    return Counter(r["personId"] for r in visible(ctl,allowed) if not batch or r["batchId"]==batch)


def listing(ctl, body):
    allowed = fields(ctl)
    if not allowed:
        raise RequestError(403,"当前项目范围或岗位未获准查看患者级检验")
    sources = None
    if "governanceId" in body:
        from app.stage_views import catalog
        gov = None if ctl.stage else catalog(ctl)["gov"]
        if not gov or body["governanceId"]!=gov["id"]:
            raise RequestError(409,"治理批次已变化，请重新打开独立资料")
        sources = set(gov["sources"])
    filters = {k:required_text(body,k,0,128) for k in ("batchId","personId","ref") if k in body}
    query = required_text(body,"query",0,100).casefold() if "query" in body else ""
    rows = [r for r in visible(ctl,allowed)
            if (sources is None or r["batchId"] in sources)
            and all(not v or r[k]==v for k,v in filters.items())
            and (not query or any(query in str(r[k]).casefold() for k in
                ("ref","personId","date","code","name","value","concept","unit") if k in r))]
    page = page_of(rows,body)
    ctl.audit("INTAKE_PATIENT_READ",ctl.tid,dict(count=len(page["rows"]),
              proof=fingerprint([r["ref"] for r in page["rows"]])))
    return dict(page,patients=len({r["personId"] for r in rows}))
