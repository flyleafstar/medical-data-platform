"""Read real slide geometry and serve bounded Deep Zoom tiles or browser-safe images."""
from __future__ import annotations

import contextlib
import io
import math
import os
from pathlib import Path
import re
import tempfile

from defusedxml import ElementTree
import openslide
from openslide.deepzoom import DeepZoomGenerator
from PIL import Image, ImageOps

TILE_SIZE = 512
SLIDE_EXTENSIONS = {".svs", ".ndpi", ".tif", ".tiff", ".png", ".jpg", ".jpeg", ".svg"}
MAX_RASTER_PIXELS = 50_000_000
TIFF_SIGNATURES = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


@contextlib.contextmanager
def _open_wsi(raw, ext):
    # OpenSlide needs a path and can reopen it when reading a different level.
    # Never use the original filename. Keep the temporary file only inside this context.
    if not raw.startswith(TIFF_SIGNATURES):
        raise ValueError("切片文件头与 TIFF 系列格式不符")
    with tempfile.TemporaryDirectory(prefix="research-slide-") as private:
        path = Path(private) / ("source" + ext)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(raw)
        try:
            with openslide.OpenSlide(path) as slide:
                vendor = slide.properties.get(openslide.PROPERTY_NAME_VENDOR)
                expected = {".svs": "aperio", ".ndpi": "hamamatsu"}.get(ext)
                if expected and vendor != expected:
                    raise ValueError("原件的实际切片格式与扩展名不符")
                yield slide
        except openslide.OpenSlideUnsupportedFormatError:
            if ext not in (".tif", ".tiff"):
                raise ValueError("当前文件不是可读取的 SVS 或 NDPI 切片") from None
            raise
        except openslide.OpenSlideError as exc:
            raise ValueError("切片图层读取失败，请核对文件是否完整") from exc


def _svg_dimensions(raw):
    if len(raw) > 8 * 1024**2:
        raise ValueError("矢量图超过 8 MiB，请使用位图或切片格式")
    try:
        root = ElementTree.fromstring(raw, forbid_dtd=True)
        if root.tag.split("}")[-1] != "svg":
            raise ValueError
        for el in root.iter():
            if el.tag.split("}")[-1].lower() in ("script", "foreignobject", "iframe", "object", "image", "style", "audio", "video"):
                raise ValueError
            for key, value in el.attrib.items():
                name = key.split("}")[-1].lower()
                if name.startswith("on") or (name == "href" and not value.startswith("#")):
                    raise ValueError
                if re.search(r"javascript:|@import|url\s*\(\s*[^#]", value, re.I):
                    raise ValueError
        dims = root.get("viewBox", "").replace(",", " ").split()
        def dimension(attr, n):
            val = root.get(attr, "").removesuffix("px")
            return int(float(dims[n] if len(dims) == 4 and (not val or val.endswith("%")) else val))
        width, height = dimension("width", 2), dimension("height", 3)
        if min(width, height) < 1 or width * height > MAX_RASTER_PIXELS:
            raise ValueError
        return width, height
    except Exception as exc:
        raise ValueError("SVG 需包含有效尺寸且不能包含脚本或外部资源") from exc


def _raster(raw, ext, page=0):
    try:
        with Image.open(io.BytesIO(raw)) as original:
            original.seek(page)
            expected = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".tiff": "TIFF", ".tif": "TIFF"}
            if original.format != expected.get(ext) or original.width * original.height > MAX_RASTER_PIXELS:
                raise ValueError("普通图像格式不符或超过 5000 万像素，请使用金字塔切片")
            image = ImageOps.exif_transpose(original)
            image.load()
            return image
    except (EOFError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取图像像素，请检查编码和文件完整性") from exc


def _tiff_pages(raw, ext, index=None):
    """Validate the whole stack on import, then decode only the requested page for viewing."""
    import numpy as np
    import tifffile
    try:
        with tifffile.TiffFile(io.BytesIO(raw)) as image:
            size, found = 0, False
            for n, page in enumerate(image.pages):
                if n >= 512:
                    raise ValueError("普通 TIFF 超过 512 页，请分批上传")
                if index is not None and index != n:
                    continue
                size += math.prod(page.shape) * page.dtype.itemsize
                if (size > 512 * 1024**2 or page.imagewidth * page.imagelength > MAX_RASTER_PIXELS
                        or page.imagedepth != 1):
                    raise ValueError("普通 TIFF 解码体积或尺寸超过限制，请分拆或使用金字塔切片")
                if page.dtype.kind == "f":
                    # Planar and interleaved floating point RGB, stored in the [0, 1] range.
                    if (page.photometric != 2 or page.samplesperpixel != 3
                            or page.tags.valueof("Orientation", 1) != 1):
                        raise ValueError("普通 TIFF 浮点图像仅支持标准方向的 RGB 数据")
                    values = page.asarray(maxworkers=1)
                    if page.planarconfig == 2:
                        values = np.moveaxis(values, 0, -1)
                    if not (values.min() >= 0 and values.max() <= 1):
                        raise ValueError("普通 TIFF 浮点 RGB 分量应在 0 到 1 之间")
                    preview = Image.fromarray(np.rint(values * 255).astype("uint8"))
                else:
                    preview = _raster(raw, ext, n)
                found = True
                yield preview
                if index is not None:
                    break
            if not found:
                raise ValueError("普通 TIFF 没有对应的页面")
    except Exception as exc:
        if type(exc) is ValueError and str(exc).startswith("普通 TIFF"):
            raise
        raise ValueError("普通 TIFF 页面读取失败，请检查编码与完整性") from exc


def inspect_slide(raw: bytes, rel: str) -> dict:
    ext = Path(rel).suffix.lower()
    mpp, mpp_y, objective, tiled = 0.0, 0.0, "", False
    pages = []
    if ext == ".svg":
        width, height = _svg_dimensions(raw)
    elif ext in (".svs", ".ndpi", ".tif", ".tiff"):
        try:
            with _open_wsi(raw, ext) as slide:
                width, height = slide.dimensions
                slide.get_thumbnail((256, 256)).load()
                slide.read_region((width // 2, height // 2), 0, (64, 64)).load()
                mpp = float(slide.properties.get(openslide.PROPERTY_NAME_MPP_X, "0"))
                mpp_y = float(slide.properties.get(openslide.PROPERTY_NAME_MPP_Y, "0"))
                if not math.isfinite(mpp_y) or mpp_y < 0:
                    mpp_y = 0.0
                if not math.isfinite(mpp) or mpp < 0:
                    mpp = 0.0
                objective = slide.properties.get(openslide.PROPERTY_NAME_OBJECTIVE_POWER, "")
                tiled = True
        except openslide.OpenSlideUnsupportedFormatError:
            pages = [image.size for image in _tiff_pages(raw, ext)]
            width, height = pages[0]
    else:
        width, height = _raster(raw, ext).size
    return dict(rel=rel, width=width, height=height, pages=pages or [(width, height)],
                mpp=mpp, mpp_y=mpp_y, tiled=tiled,
                objective=(objective + "x") if objective else "未提供")


def _png(image):
    data = io.BytesIO()
    # Converting unsigned 16-bit grayscale directly to RGB clips values above 255.
    if image.mode.startswith("I;16"):
        import numpy as np
        converted = Image.fromarray(np.asarray(image, dtype="uint16"))
    else:
        converted = image.convert("RGBA" if "A" in image.getbands() else "RGB")
    converted.info.clear()
    converted.save(data, "PNG")
    return data.getvalue(), "image/png"


def render_slide(raw, rel, tiled, tile=None, page_number=1):
    ext = Path(rel).suffix.lower()
    if tiled:
        with _open_wsi(raw, ext) as slide:
            if tile is None:
                return _png(slide.get_thumbnail((1600, 1600)))
            level, x, y = tile
            pyramid = DeepZoomGenerator(slide, tile_size=TILE_SIZE, overlap=0)
            if not 0 <= level < pyramid.level_count:
                raise ValueError("切片层级越界")
            nx, ny = pyramid.level_tiles[level]
            if not (0 <= x < nx and 0 <= y < ny):
                raise ValueError("切片坐标越界")
            return _png(pyramid.get_tile(level, (x, y)))
    if tile is not None:
        raise ValueError("当前图像没有独立图块")
    if ext == ".svg":
        _svg_dimensions(raw)
        return raw, "image/svg+xml"
    if ext in (".tif", ".tiff"):
        return _png(next(_tiff_pages(raw, ext, page_number - 1)))
    return _png(_raster(raw, ext))
