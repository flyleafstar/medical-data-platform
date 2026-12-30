"""Review a scanned source against its original pages without changing original text."""
import re

from app.crypto_utils import deidentify_clinical_text, now_str
from app.file_inputs import MAX_TEXT
from app.fusion_service import compute_tenant_multimodal_state, known_identifiers
from app.governance import RequestError, required_text

PROTECTED = re.compile(r"\[[A-Z_]+REDACTED\]|(?<!\d)\d{4}[-/]\d{1,2}[-/]\d{1,2}(?!\d)")


def verify_ocr(ctl, body):
    if not ctl.actor.editor:
        raise RequestError(403, "需要科研库编辑权限")
    from app.project_access import require_media
    doc = required_text(body, "docId")
    require_media(ctl, "notes", doc)
    episode = required_text(body, "episodeId")
    revision = body.get("revision")
    if body.get("confirmed") is not True:
        raise ValueError("请对照原件核对识别结果并确认")
    text = required_text(body, "text", 1, MAX_TEXT)
    if "\0" in text:
        raise ValueError("校对正文包含二进制字符")
    state = compute_tenant_multimodal_state(ctl.conn, ctl.tid)
    note = next((n for ep in state["episodes"] if ep["episodeId"] == episode
                 for n in ep["emrNotes"] if n["noteChunkId"] == doc and n["noteDomain"] == "EMR_PDF_OCR"), None)
    if not note or not note["pdfPages"]:
        raise RequestError(404, "当前事件没有此扫描文书")
    if type(revision) is not int or revision != note["ocrRevision"] or not any(
        i["recordKey"] == doc and i["episodeId"] == episode and i["suggestedOperator"] == "REVIEW_OCR"
        for i in state["qcIssues"]
    ):
        raise RequestError(409, "文书已更新或已被复核，请刷新")
    # The original is stored in the encrypted upload store, never in the audit entry.
    from app.dicom_pathology_utils import resolve_uploaded_series_file
    source = ctl.conn.execute("SELECT batch_id,storage_rel_path FROM raw_emr_docs WHERE tenant_id=? AND doc_id=?",
                              (ctl.tid, doc)).fetchone()
    path = resolve_uploaded_series_file(ctl.db.upload_store, ctl.tid, source[0], source[1], 1)
    if not path or not path.is_file():
        raise RequestError(409, "文书原件缺失，请先核对来源")
    prior = note["deidCleanText"].strip()
    if PROTECTED.findall(text) != PROTECTED.findall(prior):
        raise ValueError("请保留脱敏占位符和已平移日期")
    stamp = now_str()
    if text != prior:
        visits = ctl.conn.execute("SELECT * FROM raw_visits WHERE tenant_id=?", (ctl.tid,)).fetchall()
        checked = deidentify_clinical_text(text, known_names=known_identifiers(visits), date_offset_days=0)
        if checked["deid_text"] != text:
            raise ValueError("校对内容触发去标识检查，请移除身份信息")
        revision += 1
        ctl.conn.execute("INSERT INTO emr_ocr_corrections(tenant_id,doc_id,revision,corrected_text,editor,created_at)"
                         " VALUES (?,?,?,?,?,?)", (ctl.tid, doc, revision, text, ctl.actor.name, stamp))
    ctl.conn.execute("INSERT INTO qc_ocr_reviews(tenant_id,doc_id,episode_id,revision,reviewer,reviewed_at)"
                     " VALUES (?,?,?,?,?,?)", (ctl.tid, doc, episode, revision, ctl.actor.id, stamp))
    ctl.audit("QC_VERIFY_OCR", doc, {"revision": revision, "episodeId": episode, "corrected": text != prior})
    return {"revision": revision, "verified": True}
