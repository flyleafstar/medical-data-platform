"""Extract a PDF text layer, or produce a clearly marked local OCR draft for raster pages."""
from __future__ import annotations

from functools import lru_cache
import io
import math
import threading

from pypdf import PdfReader

# PDFium is not thread safe. Keep bitmap handles and the local OCR engine inside the lock.
_pdf_lock = threading.Lock()
MAX_SCAN_PAGES = 12


@lru_cache(maxsize=1)
def _ocr_engine():
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, use_cls=False)


def _render(raw, index):
    import pypdfium2
    with pypdfium2.PdfDocument(raw) as pdf:
        page = pdf[index]
        width, height = page.get_size()
        if not (0 < min(width, height) and math.isfinite(max(width, height))):
            raise ValueError("PDF 页面尺寸无效")
        # Bound memory even for a very large custom page size.
        scale = min(3.0, 2400 / max(width, height))
        bitmap = page.render(scale=scale)
        return bitmap.to_pil().convert("RGB")


def render_page(raw: bytes, number: int) -> bytes:
    with _pdf_lock:
        image = _render(raw, number - 1)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def extract_pdf(raw: bytes, limit: int):
    if not raw.startswith(b"%PDF-"):
        raise ValueError("PDF 文件头无效")
    try:
        pdf = PdfReader(io.BytesIO(raw), strict=False)
        if pdf.is_encrypted:
            raise ValueError("请先解除 PDF 密码保护")
        if not 1 <= len(pdf.pages) <= 250:
            raise ValueError("PDF 需包含 1 至 250 页")
        parts, scans, unreadable = [], [], []
        for number, page in enumerate(pdf.pages, 1):
            text = (page.extract_text() or "").strip()
            if not text and page.get("/Contents") is not None:
                if len(scans) + len(unreadable) >= MAX_SCAN_PAGES:
                    raise ValueError("每份 PDF 最多识别 12 页无文字层的页面，请拆分上传")
                with _pdf_lock:
                    image = _render(raw, number - 1)
                    lo, hi = image.convert("L").getextrema()
                    if lo != hi:
                        results, _ = _ocr_engine()(image)
                        text = "\n".join(row[1].strip() for row in results or [] if row[1].strip())
                        (scans if text else unreadable).append(number)
            if text:
                parts.append(text)
            if sum(map(len, parts)) + max(len(parts) - 1, 0) > limit:
                raise ValueError("PDF 文字内容过长，请拆分")
        text = "\n".join(parts)
        if "\0" in text:
            raise ValueError("PDF 文字层含无效字符，请核对原件")
        return text, len(pdf.pages), scans, unreadable
    except ValueError as exc:
        if str(exc).startswith(("PDF", "请先", "每份 PDF")):
            raise
        raise ValueError("PDF 文件格式或页面内容无效") from exc
    except Exception as exc:
        raise ValueError("PDF 解析或本地 OCR 失败，未保存本批数据") from exc
