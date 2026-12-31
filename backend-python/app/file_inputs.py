"""Bounded decoding of research tables and clinical documents. No remote fetches or macros."""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import json
import math
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from defusedxml import ElementTree
from app.pdf_documents import extract_pdf

MAX_BYTES = 128 * 1024 * 1024
MAX_CELLS = 2_500_000
MAX_TEXT = 1_000_000


def decode_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise ValueError("无法识别文本编码，请转为 UTF-8 后再上传")


def expand_tables(staged):
    """Unpack .csv.gz in memory. Keep original paths for the encrypted file manifest."""
    total = 0
    for item in staged:
        name = Path(item["relative_path"]).name.lower()
        if name.endswith((".csv.gz", ".tsv.gz")):
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(item["bytes"])) as stream:
                    item["bytes"] = stream.read(MAX_BYTES - total + 1)
            except (OSError, EOFError) as exc:
                raise ValueError("压缩表损坏，未导入") from exc
            item["table_ext"] = Path(name[:-3]).suffix
            total += len(item["bytes"])
        else:
            total += item["size"]
        if total > MAX_BYTES:
            raise ValueError("解压后的文件总量超过 128 MiB 限制")
    return total


def parse_csv(raw: bytes, ext=".csv", header=1, line_numbers=None):
    stream = io.StringIO(decode_text(raw), newline="")
    delimiter = "\t" if ext == ".tsv" else ","
    reader = csv.reader(stream, delimiter=delimiter, strict=True)
    try:
        for _ in range(header - 1):
            next(reader, None)
        headers = [h.strip() for h in next(reader, [])]
        if not headers or not all(headers) or len(headers) != len(set(headers)):
            raise ValueError("表头为空或列名重复，请核对后上传")
        rows = []
        start = reader.line_num + 1
        for row in reader:
            line, start = start, reader.line_num + 1
            if not row:
                continue
            if len(row) != len(headers):
                raise ValueError(f"第 {reader.line_num} 行的列数和表头不一致")
            if (len(rows) + 1) * len(headers) > MAX_CELLS:
                raise ValueError("单表过大，请拆分后导入")
            cleaned = {k: v.strip() for k, v in zip(headers, row)}
            if any(cleaned.values()):
                rows.append(cleaned)
                if line_numbers is not None:
                    line_numbers.append(line)
        return headers, rows
    except csv.Error as exc:
        raise ValueError(f"第 {reader.line_num} 行的引号或分隔符无效") from exc


def _cell(value, number_format=""):
    if value is None:
        return ""
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise ValueError("表内存在非有限数值")
        if float(value).is_integer():
            text = str(int(value))
            if re.fullmatch(r"0{2,32}", number_format):
                return text.zfill(len(number_format))
            return text
    return str(value).strip()


def _sheet_data(sheet_title, rows, remaining, header=1, line_numbers=None):
    headers = None
    data = []
    for line_number, row in enumerate(rows, 1):
        if len(row) > 2048 or line_number * len(row) > remaining:
            raise ValueError("工作簿过大，请分表导入")
        if line_number < header or not any(row):
            continue
        if headers is None:
            while row and not row[-1]:
                row.pop()
            if not all(row) or len(set(row)) != len(row):
                raise ValueError("工作表含空表头或重名列")
            headers = row
        else:
            if any(row[len(headers):]):
                raise ValueError(f"工作表第 {line_number} 行有无表头的值")
            data.append(dict(zip(headers, row + [""] * max(0, len(headers)-len(row)))))
            if line_numbers is not None:
                line_numbers.setdefault(sheet_title, []).append(line_number)
    return sheet_title, headers or [], data


def read_workbook(raw, ext, expanded_budget=MAX_BYTES, header=1, line_numbers=None):
    """Yield each sheet separately. Never guess a missing formula result."""
    remaining = MAX_CELLS
    try:
        if ext == ".xlsx":
            import openpyxl
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                if len(z.infolist()) > 2500 or sum(i.file_size for i in z.infolist()) > expanded_budget:
                    raise ValueError("Excel 展开体积超过限制")
            book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
            try:
                for sheet in book.worksheets:
                    if (sheet.max_row or 0) * (sheet.max_column or 0) > remaining:
                        raise ValueError("Excel 工作簿超出单元格上限")
                    sheet.reset_dimensions()
                    def lines():
                        for row in sheet.iter_rows():
                            if any(c.data_type in ("f", "e") for c in row):
                                raise ValueError("Excel 含公式或错误值，请转为静态数值后上传")
                            yield [_cell(c.value, c.number_format or "") for c in row]
                    title, headers, rows = _sheet_data(sheet.title, lines(), remaining, header, line_numbers)
                    remaining -= len(headers) * (len(rows) + 1)
                    if headers:
                        yield title, headers, rows
            finally:
                book.close()
        else:
            import xlrd
            book = xlrd.open_workbook(file_contents=raw, on_demand=True, formatting_info=True)
            try:
                for sheet in book.sheets():
                    if sheet.nrows * sheet.ncols > remaining:
                        raise ValueError("Excel 工作簿超出单元格上限")
                    def lines():
                        for i in range(sheet.nrows):
                            row = []
                            for c in sheet.row(i):
                                if c.ctype == xlrd.XL_CELL_ERROR:
                                    raise ValueError("Excel 含错误值，请核对后上传")
                                v = xlrd.xldate_as_datetime(c.value, book.datemode) if c.ctype == xlrd.XL_CELL_DATE else c.value
                                fmt = book.format_map[book.xf_list[c.xf_index].format_key].format_str
                                row.append(_cell(v, fmt))
                            yield row
                    result = _sheet_data(sheet.name, lines(), remaining, header, line_numbers)
                    remaining -= sheet.nrows * sheet.ncols
                    if result[1]:
                        yield result
            finally:
                book.release_resources()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Excel 工作簿无法解析，请检查文件、密码或格式") from exc


class _Narrative(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        if data.strip():
            self.parts.append(data.strip())


def _json_narrative(data):
    if not isinstance(data, dict):
        raise ValueError("文书 JSON 必须为对象")
    if data.get("resourceType") == "Bundle":
        # A bundle may contain many patients. Only a single report is a document.
        reports = [e.get("resource", {}) for e in data.get("entry", []) if isinstance(e, dict)
                   and e.get("resource", {}).get("resourceType") in ("DiagnosticReport", "Composition")]
        if len(reports) != 1:
            raise ValueError("FHIR Bundle 需含一份 DiagnosticReport 或 Composition，请按报告拆分")
        return _json_narrative(reports[0])
    parts = []
    candidates = [data] + [s for s in data.get("section", []) if isinstance(s, dict)]
    for section in candidates:
        for key in ("text", "content", "raw_text", "rawText", "note", "conclusion", "report", "正文", "病历"):
            value = section.get(key)
            if isinstance(value, dict) and isinstance(value.get("div"), str):
                parser = _Narrative()
                parser.feed(value["div"])
                parts.append(" ".join(parser.parts))
            elif isinstance(value, str) and value.strip():
                parts.append(value.strip())
    return "\n".join(dict.fromkeys(parts))


def _xml_narrative(raw):
    root = ElementTree.fromstring(raw, forbid_dtd=True)
    def local(node):
        return node.tag.split("}")[-1].lower()
    # Prefer the narrative in a CDA body. Do not index headers or structured identifiers.
    body = next((el for el in root.iter() if local(el) in ("body", "structuredbody")), root)
    nodes = [e for e in body.iter() if local(e) == "section"]
    if not nodes:
        nodes = [e for e in body.iter() if local(e) in ("text", "note", "content", "report")]
    def text(node):
        return " ".join(v.strip() for v in node.itertext() if v.strip())
    parts = []
    for node in nodes:
        visible = [child for child in node if local(child) in ("title", "text")]
        parts.append(" ".join(text(el) for el in visible) if visible else text(node))
    narrative = "\n".join(dict.fromkeys(parts)) if parts else (text(body) if body is not root or not len(root) else "")
    # CDA names can be repeated verbatim in free text. Use only complete names
    # in the header. Never append the header or a list of identifiers to the task.
    if body is not root:
        names = set()
        for el in root.iter():
            if el is body:
                break
            if local(el) != "name":
                continue
            given = [text(part) for part in el if local(part) == "given" and text(part)]
            family = [text(part) for part in el if local(part) == "family" and text(part)]
            if given and family:
                names.add(" ".join(given + family))
                names.add(" ".join([given[0], *family]))
            if len(names) > 256:
                raise ValueError("文书头包含过多人员姓名，请按报告拆分")
        for name in sorted(names, key=len, reverse=True):
            narrative = re.sub(re.escape(name), "[NAME_REDACTED]", narrative, flags=re.IGNORECASE)
    return narrative


def extract_document(raw: bytes, ext: str) -> str:
    """Return text without substituting a placeholder for an empty document."""
    try:
        if ext == ".pdf":
            return extract_pdf(raw, MAX_TEXT)[0]
        elif ext == ".xml":
            text = _xml_narrative(raw)
        elif ext == ".json":
            text = _json_narrative(json.loads(decode_text(raw)))
        else:
            text = decode_text(raw)
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        if type(exc) is ValueError and str(exc).startswith(("请", "工作", "PDF", "FHIR", "文书")):
            raise
        raise ValueError(f"{ext} 文书格式无法识别，未导入") from exc
    except Exception as exc:
        raise ValueError(f"{ext} 文书损坏或无法解析") from exc
    text = text.strip()
    if not text and ext != ".pdf":
        raise ValueError("未找到可读取的文书正文")
    if "\0" in text or len(text) > MAX_TEXT:
        raise ValueError("文书过长或含二进制数据，请检查并拆分")
    return text


def logical_files(staged, expanded, header=1):
    """Give each sheet a separate mapping pass but keep the source file intact."""
    for item in staged:
        ext = Path(item["relative_path"]).suffix.lower()
        if ext not in (".xlsx", ".xls"):
            yield item
            continue
        budget = MAX_BYTES - expanded + len(item["bytes"])
        if ext == ".xlsx":
            try:
                with zipfile.ZipFile(io.BytesIO(item["bytes"])) as archive:
                    expanded += sum(member.file_size for member in archive.infolist()) - len(item["bytes"])
            except zipfile.BadZipFile as exc:
                raise ValueError("Excel 工作簿格式无效") from exc
        sheets = 0
        lines = {}
        for title, headers, rows in read_workbook(item["bytes"], ext, budget, header, lines):
            sheets += 1
            yield {**item, "sheet": title, "table": (headers, rows), "lines": lines.pop(title, [])}
        if not sheets:
            raise ValueError("工作簿没有可用工作表")


def group_manifest(entries):
    """One manifest row per physical file, even for multi-sheet workbooks."""
    result = {}
    for entry in entries:
        key = entry["relativePath"]
        if "sheet" not in entry:
            result[key] = entry
            continue
        if key not in result:
            result[key] = {**entry, "rowCount": 0, "headers": [], "unmappedColumns": [], "sheets": [], "detail": ""}
            for field in ("sheet", "fieldMapping", "templateId", "tableIndex", "headerRow"):
                result[key].pop(field, None)
        record = result[key]
        record["sheets"].append({"name": entry["sheet"], "modality": entry["modality"], "rowCount": entry["rowCount"],
                                 **{k: entry[k] for k in ("fieldMapping", "templateId", "tableIndex", "headerRow") if k in entry}})
        record["rowCount"] += entry["rowCount"]
        if record["modality"] != entry["modality"]:
            record["modality"] = "MULTI"
        if entry["mappingStatus"] != "MAPPED":
            record["mappingStatus"] = "PARTIAL_MAPPED"
        for field in ("headers", "unmappedColumns"):
            record[field] = list(dict.fromkeys(record[field] + entry[field]))
        record["detail"] += f"【{entry['sheet']}】{entry['detail']} "
    return list(result.values())
