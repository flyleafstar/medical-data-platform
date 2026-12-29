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
    if profile not in ("general","lis","ar","ny") or mode not in ("preview","commit") or type(header)!=int or not 1<=header<=20:
        raise ValueError("请核对适配方式、表头行和操作")
    sources = [(f.get("relative_path") or f["name"],hashlib.sha256(f["bytes"]).hexdigest()) for f in files]
    digest = fingerprint(sorted(h for _,h in sources))
    c = ctl.conn
    if c.execute("SELECT 1 FROM intake_receipts WHERE tenant_id=? AND digest=?", (ctl.tid,digest)).fetchone():
        raise RequestError(409, "该组文件已在本项目接入，请查看原批次")
    c.execute("SAVEPOINT preflight")
    result = ingest_uploaded_files(ctl.db,ctl.tid,files,name,source_type="PROJECT_FILES",source_dept="项目适配接入",
        template_id=meta.get("templateId"),operator=ctl.actor.name,profile=profile,header=header)
    tables = [{"name":s.get("name",f["relativePath"]),"rows":s["rowCount"],"type":s["modality"],
               "mapping":s.get("fieldMapping",{})} for f in result["manifest"] if f.get("headers")
               for s in f.get("sheets",[f])]
    stats = {"profile":profile,"headerRow":header,"counts":result["ingestedCounts"],"held":result["held"],
             "records":result["parsedRecordCnt"],"tables":tables,"mimic":result["mimic"]}
    proof = token([ctl.tid,ctl.actor.id,name,sources,meta.get("templateId"),stats])
    batch = result["batchId"]
    if mode == "preview":
        c.execute("ROLLBACK TO preflight")
        c.execute("RELEASE preflight")
        shutil.rmtree(ctl.db.uploads_root / ctl.tid / batch)
        ctl.audit("INTAKE_PREVIEW",profile,{"records":stats["records"],"held":stats["held"]})
        return {**stats,"proof":proof}
    if not stats["records"] and not stats["held"]:
        raise RequestError(409, "没有可接入记录，请核对表头或字段映射")
    if not hmac.compare_digest(proof.encode(), required_text(meta,"proof").encode()):
        raise RequestError(409, "文件、表头或匹配结果已变化，请重新预览")
    c.execute("RELEASE preflight")
    c.execute("INSERT INTO intake_receipts VALUES (?,?,?,?)",(ctl.tid,digest,batch,json.dumps(stats)))
    ctl.changed("INTAKE_COMMIT")
    return {**stats,"batchId":batch}
