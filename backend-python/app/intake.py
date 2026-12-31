"""Use one parser for preflight and commit. A preview cannot create a batch or retain files."""
import base64
import hashlib
import hmac
import io
import json
import secrets
import shutil
import zipfile

import pydicom

from app.batch_index import fingerprint
from app.governance import RequestError, required_text
from app.intake_gate import replay_limited
from app.ingestion_service import ingest_uploaded_files, MAX_UPLOAD_BYTES

_PREVIEW_KEY = secrets.token_bytes(32)


def token(parts):
    return hmac.digest(_PREVIEW_KEY, fingerprint(parts).encode(), "sha256").hex()


def group(ctl, item):
    """A project-local opaque packing hint. The importer checks every instance again."""
    raw = item["bytes"]
    size = len(raw)
    try:
        if item["name"].lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                files = [f for f in z.infolist() if not f.is_dir()]
                size = sum(f.file_size for f in files)
                if not files or size > MAX_UPLOAD_BYTES:
                    raise ValueError("单包为空或展开超过 128 MiB，请按完整序列拆分")
                raw = z.read(files[0])
        ds = pydicom.dcmread(io.BytesIO(raw), stop_before_pixels=True, specific_tags=["PatientID"])
        patient = str(ds.get("PatientID") or "").strip()
    except Exception as exc:
        raise ValueError("请每包提供同一患者的 DICOM 原片，单包展开不超过 128 MiB") from exc
    if not patient:
        raise ValueError("影像缺少患者标识，无法自动分组")
    return {"group":token([ctl.tid,patient]),"size":max(size,len(item["bytes"]))}


def prepare(ctl, files, meta):
    if not isinstance(meta,dict) or not files or not isinstance(files,list) or len(files)>4096:
        raise ValueError("请选择有效文件并检查适配参数")
    if meta.get("projectId",ctl.space["project_id"]) != ctl.space["project_id"]:
        raise RequestError(403, "当前项目不匹配")
    for f in files:
        if not isinstance(f,dict) or not isinstance(f.get("name"),str):
            raise ValueError("文件信息无效")
        if "bytes" not in f:
            source = f.get("content","")
            if not isinstance(source,str) or f.get("encoding","base64") not in ("utf-8","base64"):
                raise ValueError("文件编码无效")
            f["bytes"] = source.encode() if f.get("encoding")=="utf-8" else base64.b64decode(source,validate=True)
        if not isinstance(f["bytes"],bytes):
            raise ValueError("文件内容无效")
    mode = meta.get("mode")
    if mode == "group" and len(files)==1:
        return group(ctl, files[0])
    name = required_text(meta,"packageName",1,100)
    profile = meta.get("profile","general")
    header = 2 if profile=="ar" else 1 if profile=="ny" else meta.get("headerRow",1)
    correction = mode in ("correctionPreview","correctionPropose") and profile in ("general","lis")
    if profile not in ("general","lis","ar","ny") or not (mode in ("preview","commit") or correction) or type(header)!=int or not 1<=header<=20:
        raise ValueError("请核对适配方式、表头行和操作")
    sources = [(f.get("relative_path") or f["name"],hashlib.sha256(f["bytes"]).hexdigest()) for f in files]
    digest = fingerprint(sorted(h for _,h in sources))
    c = ctl.conn
    receipt = c.execute("SELECT summary FROM intake_receipts WHERE tenant_id=? AND digest=?", (ctl.tid,digest)).fetchone()
    if receipt:
        prior = json.loads(receipt[0])
        if not prior.get("labReplay") or any(t["type"] != "LIS" for t in prior["tables"]):
            raise RequestError(409, "该组文件已在本项目接入，新增 0 条。请查看原批次。")
    dept = required_text(meta,"sourceDept",1,100) if "sourceDept" in meta else "项目适配接入"
    apply_no = meta.get("hasForeignApplyNo") is True
    c.execute("SAVEPOINT preflight")
    conflicts = {} if correction else None
    result = ingest_uploaded_files(ctl.db,ctl.tid,files,name,source_type="PROJECT_FILES",source_dept=dept,has_foreign_apply_no=apply_no,
        template_id=meta.get("templateId"),operator=ctl.actor.name,profile=profile,header=header,preflight=True,conflicts=conflicts,
        gate_mode=meta.get("gateMode","isolate"))
    batch = result["batchId"]

    def discard():
        c.execute("ROLLBACK TO preflight")
        c.execute("RELEASE preflight")
        shutil.rmtree(ctl.db.uploads_root / ctl.tid / batch)

    if correction:
        from app.lab_corrections import propose
        discard()
        return propose(ctl, meta, conflicts, sources)
    tables = [{"name":s.get("name",f["relativePath"]),"rows":s["rowCount"],"type":s["modality"],
               "mapping":s.get("fieldMapping",{})} for f in result["manifest"] if f.get("headers")
               for s in f.get("sheets",[f])]
    replay = result["labReplay"]
    total = result["parsedRecordCnt"] + result["held"]
    duplicate = bool(replay and replay["duplicates"] and not total)
    review = bool(replay and replay["suspected"])
    if receipt and not duplicate:
        raise RequestError(409, "该组文件已接入，新增 0 条。请核对原批次和映射。")
    stats = {"profile":profile,"headerRow":header,"counts":result["ingestedCounts"],"held":result["held"],
             "records":result["parsedRecordCnt"],"tables":tables,"mimic":result["mimic"],"labReplay":replay,"gate":result["gate"]}
    proof = token([ctl.tid,ctl.actor.id,name,dept,apply_no,sources,meta.get("templateId"),stats,
                   ctl.release["version"], result["review"] if review else None])
    if mode == "commit" and not hmac.compare_digest(proof.encode(), required_text(meta,"proof").encode()):
        raise RequestError(409, "文件、表头或匹配结果已变化，请重新预览")
    if mode == "preview" or duplicate:
        discard()
        ctl.audit("INTAKE_PREVIEW" if mode=="preview" else "INTAKE_REPLAY",profile,
                  {"records":stats["records"],"held":stats["held"],"labReplay":replay,"gate":stats["gate"]})
        if mode=="preview" and review:
            stats["labReplay"] = {**replay, **result["review"]}
        return {**stats,"proof":proof} if mode=="preview" else {**stats,"batchId":None}
    if stats["gate"]["blocked"]:
        raise RequestError(409,"整批拒绝，存在未通过接入检查的记录，请核对原表后重新预览")
    if not total:
        raise RequestError(409, "没有可接入记录，请核对表头或字段映射")
    if review and replay_limited(ctl):
        raise RequestError(409, "当前授权无法核实疑似重传，请由可查看完整检验来源的人员复核")
    if review and meta.get("confirmIndependent") is not True:
        raise RequestError(409, "检验疑似重传，请核对原件并确认是独立记录后再接入。")
    c.execute("RELEASE preflight")
    if not receipt:
        c.execute("INSERT INTO intake_receipts VALUES (?,?,?,?)",(ctl.tid,digest,batch,json.dumps(stats)))
    if review:
        ctl.audit("INTAKE_CONFIRMED_INDEPENDENT",batch,replay)
    ctl.changed("INTAKE_COMMIT")
    from app.stage_views import capture
    capture(ctl, "intake", batch)
    return {**stats,"batchId":batch}
