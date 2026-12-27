"""Local, display-only derivatives. Never write to the DICOM or copy any source metadata."""
import base64
import hashlib
import io
import math

import numpy as np
from PIL import Image

from app.batch_index import fingerprint
from app.dicom_input import _first, _read, _pixels, indexed_frame
from app.governance import RequestError, required_text


def sha(data):
    return hashlib.sha256(data).hexdigest()


def render(raw):
    ds = _read(raw)
    if ds.Rows * ds.Columns > 24 * 1024**2:
        raise ValueError("单帧超过 24 兆像素，请另行复核")
    pixels = _pixels(ds,0)
    photo = ds.PhotometricInterpretation
    if pixels.ndim == 3 and pixels.dtype == np.uint8 and photo in ("RGB","YBR_FULL","YBR_FULL_422"):
        return Image.fromarray(pixels)
    if pixels.ndim != 2 or photo not in ("MONOCHROME1","MONOCHROME2"):
        raise ValueError("仅支持灰阶或 8 位 RGB 影像副本")
    values = pixels.astype("float32")
    values *= _first(ds.get("RescaleSlope"),1)
    values += _first(ds.get("RescaleIntercept"),0)
    center,width = _first(ds.get("WindowCenter")), _first(ds.get("WindowWidth"),0)
    if center is not None and width>1:
        low,span = center-width/2, width-1
    else:
        low,span = values.min(), max(1, float(values.max())-values.min())
    values -= low
    values *= 255/span
    np.clip(values,0,255,out=values)
    if photo=="MONOCHROME1":
        values = 255-values
    return Image.fromarray(values.astype("uint8"))


def detect(image):
    # A detector alone often mistakes anatomy for text. Recognize locally and discard the strings.
    from app.pdf_documents import _ocr_engine, _pdf_lock
    w,h = image.size
    small = image.copy()
    small.thumbnail((1280,1280))
    try:
        with _pdf_lock:
            hits,_ = _ocr_engine()(np.asarray(small.convert("RGB")),use_rec=True,use_cls=False)
    except Exception as exc:
        raise RequestError(503,"本地文字检测不可用，未标记此帧完成") from exc
    sx,sy = w/small.width,h/small.height
    result = []
    for quad,_,_ in hits or []:
        x,y = zip(*quad)
        l,t = max(0,math.floor((min(x)-4)*sx)),max(0,math.floor((min(y)-4)*sy))
        r,b = min(w,math.ceil((max(x)+4)*sx)),min(h,math.ceil((max(y)+4)*sy))
        if r>l and b>t:
            result.append([l,t,r-l,b-t])
    return result


def edit(plan, body):
    manual,skip = body.get("manual"),body.get("skip",[])
    if not isinstance(manual,list) or len(manual)>128:
        raise ValueError("请提供最多 128 个手工遮盖框")
    w,h = plan["size"]
    for box in manual:
        if not isinstance(box,list) or len(box)!=4 or any(type(n)!=int for n in box):
            raise ValueError("遮盖框须为四个整数")
        x,y,a,b = box
        if min(x,y)<0 or min(a,b)<1 or x+a>w or y+b>h:
            raise ValueError("请在影像内画出有效遮盖框")
    if not isinstance(skip,list) or any(type(i)!=int or not 0<=i<len(plan["auto"]) for i in skip):
        raise ValueError("误检框序号不正确")
    plan.update(manual=manual,skip=sorted(set(skip)))
    plan["reason"] = required_text(body,"reason",4,200) if skip or large(plan) else ""


def png(image):
    f = io.BytesIO()
    image.save(f,format="PNG",compress_level=2)
    return f.getvalue()


def active(plan):
    return [b for i,b in enumerate(plan["auto"]) if i not in plan["skip"]]+plan["manual"]


def large(plan):
    # A workflow guard, not a clinical cutoff. Count overlaps conservatively.
    w,h = plan["size"]
    boxes = active(plan)
    return any(a*8>w and b*8>h for _,_,a,b in boxes) or sum(a*b for _,_,a,b in boxes)>w*h*.08


def redact(image,plan):
    for x,y,w,h in active(plan):
        image.paste(0,(x,y,x+w,y+h))
    return png(image)


def generate(db,task,body):
    """Called outside of the SQLite transaction. Rechecked before storing or returning the result."""
    series,n,plan = task["series"],task["frame"],task["plan"]
    raw = indexed_frame(db,series["tenant_id"],series,n)
    image = render(raw)
    if plan is None:
        plan = dict(source=sha(raw),size=list(image.size),auto=detect(image),manual=[],skip=[],reason="")
    elif plan["source"]!=sha(raw) or plan["size"]!=list(image.size):
        raise RequestError(409,"影像来源已变化，请重新核验")
    else:
        plan = plan.copy()
    view = body.get("action")!="scan"
    display = {"original":base64.b64encode(png(image)).decode()} if view else {}
    if body.get("action")=="edit":
        edit(plan,body)
    clean = redact(image,plan)
    digest = sha(clean)
    if body.get("action")!="edit" and plan.get("result",digest)!=digest:
        raise RequestError(409,"副本重建结果已变化，请重新核验")
    plan["result"] = digest
    if view:
        display["clean"] = base64.b64encode(clean).decode()
    return plan,display


def copy_id(job,frames):
    return fingerprint([job["tenant_id"],job["id"],job["pacs_id"],[row["stamp"] for row in frames]])
