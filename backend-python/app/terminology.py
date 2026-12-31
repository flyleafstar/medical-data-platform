"""只读离线医学词典。映射按指定版本精确取值，跨体系和停用项仅供查阅。"""
from contextlib import contextmanager
import datetime as dt
import sqlite3

from app.governance import RequestError, required_text
from app.lab_reference import FOLDER, valid_loinc

DATABASE = FOLDER / "terminology.sqlite3"


def normalized(code):
    return code.upper().replace(".", "").replace("†", "").replace("*", "")


@contextmanager
def catalog():
    try:
        db = sqlite3.connect(DATABASE.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            db.row_factory = sqlite3.Row
            yield db
        finally:
            db.close()
    except sqlite3.Error as exc:
        raise RequestError(503, "离线词典不可用，请核验词库文件") from exc


def describe(row):
    today = dt.date.today().isoformat()
    active = row["validFrom"] <= today <= (row["validUntil"] or "9999-12-31")
    return {**row, "available": bool(row["domain"]) and active}


def editions():
    if not DATABASE.is_file():
        return []
    with catalog() as db:
        return [describe(r) for r in db.execute("SELECT * FROM editions ORDER BY source='院方核验文件' DESC, system LIKE '%-CN' DESC, system,validFrom DESC,id DESC")]


def edition(db, key):
    row = db.execute("SELECT * FROM editions WHERE id=?", (key,)).fetchone()
    if not row:
        raise RequestError(409, "此词库版本未安装，请重新选择")
    return describe(row)


def search(body):
    key = required_text(body, "editionId", 1, 96)
    query = required_text(body, "query", 1, 80)
    page = body.get("page", 1)
    if type(page) is not int or not 1 <= page <= 100000:
        raise RequestError(400, "页码无效")
    with catalog() as db:
        meta = edition(db, key)
        code = normalized(query) or query
        clause = """ FROM terms WHERE edition=? AND
                    (instr(normalized,?)=1 OR instr(lower(name),lower(?)) OR instr(lower(english),lower(?))
                    OR instr(replace(upper(additional),'.',''),?))"""
        params = (key, code, query, query, code)
        total = db.execute("SELECT count(*)" + clause, params).fetchone()[0]
        rows = db.execute("SELECT code,name,english,status,specimen,unit,method,replacedBy,additional,note" + clause +
                          " ORDER BY normalized=? DESC, instr(normalized,?)=1 DESC,code LIMIT 20 OFFSET ?",
                          (*params, code, code, (page - 1) * 20))
        return {"edition": meta, "items": [dict(r) for r in rows], "total": total}


def lookup(domain, entry):
    key = required_text(entry, "editionId", 1, 96)
    raw = required_text(entry, "stdCode", 1, 64)
    if "*" in raw or "†" in raw:
        raise RequestError(400, "组合编码和附加编码只能查阅")
    code = normalized(raw)
    with catalog() as db:
        meta = edition(db, key)
        if not meta["available"] or meta["domain"] != domain or not domain:
            raise RequestError(400, "该版仅供查阅、已超出有效期或与源类型不符")
        if meta["system"] == "LOINC" and not valid_loinc(raw):
            raise RequestError(400, "LOINC 编码格式或校验位错误，请核对原码")
        row = db.execute("SELECT * FROM terms WHERE edition=? AND normalized=?", (key, code)).fetchone()
        if not row or row["status"] != "ACTIVE":
            raise RequestError(400, "编码不存在、已停用或仅供查阅，不能作为单码提交")
        if entry.get("sha256") != meta["sha256"]:
            raise RequestError(409, "词库指纹已变化，请重新核对")
        return dict(editionId=key, sha256=meta["sha256"], issuer=meta["issuer"], system=meta["system"],
                    version=meta["version"], stdCode=row["code"], stdName=row["name"],
                    specimen=row["specimen"], standardUnit=row["unit"], method=row["method"])


def verify(item):
    if item.get("editionId"):
        term = lookup(item["domain"], item)
        if any(item.get(k) != v for k, v in term.items()):
            raise RequestError(409, "标准词条已变化，请退回后重新提交")
