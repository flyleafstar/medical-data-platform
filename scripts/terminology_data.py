"""管理员离线建库。只接受固定发布包或院方已核验的单版文件。"""
import argparse
import csv
import datetime as dt
import hashlib
import io
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend-python"))
from app.terminology import DATABASE, normalized
from app.lab_reference import valid_loinc

PACKAGES = {
    "cn2.xlsx": ("https://www.byfy.cn/Resource/File/Upload/File/20221125/1669355572287189.xlsx",
                 "f2162bdbdd34dca39bd84a51f507962f9b5bad58bdc89a1e8ac41edd495de226"),
    "cn3.xlsx": ("https://www.byfy.cn/Resource/File/Upload/File/20221125/1669355626561748.xlsx",
                 "427c1e89445e13743840e489f03d0d608b8a27bc405a77974275c36c54c21b57"),
    "us27.zip": ("https://ftp.cdc.gov/pub/health_statistics/nchs/Publications/ICD10CM/2027/icd10cm-code-descriptions-2027.zip",
                 "93e3ad6004badf470c55bfe679b748ae88fd9b2b421851e409eec382c7713b9a"),
    "us.zip": ("https://ftp.cdc.gov/pub/health_statistics/nchs/Publications/ICD10CM/2026/icd10cm-Code%20Descriptions-2026.zip",
               "a852eb91b3344ae38476e63816976ee1eeb94dcced7151118324f060e8499f88"),
    "us9.zip": ("https://www.cms.gov/medicare/coding/icd9providerdiagnosticcodes/downloads/icd-9-cm-v32-master-descriptions.zip",
                "45a7d05ddcadf124af88375b64cdf068bb1e3f999ce7fdacb91f65f4e6d55f08"),
    "who.zip": ("https://icdcdn.who.int/static/releasefiles/2026-01/SimpleTabulation-ICD-11-MMS-zh.zip",
                "8cb750a5c6feaabe9f1d6cf705aa5727b5867990ca48c1c85b20444ff0e370da"),
}
SOURCES = (
    ("us27.zip", "icd10cm-code-descriptions-2027/icd10cm-codes-2027.txt",
     "ICD-10-CM", "FY2027", "CDC/NCHS", "CONDITION", 74879),
    ("us.zip", "icd10cm-codes-2026.txt", "ICD-10-CM", "FY2026-首版", "CDC/NCHS", "", 74719),
    ("us9.zip", "CMS32_DESC_LONG_DX.txt", "ICD-9-CM", "v32", "CMS", "", 14567),
    ("us9.zip", "CMS32_DESC_LONG_SG.txt", "ICD-9-CM-3", "v32", "CMS", "PROCEDURE", 3882),
    ("who.zip", "SimpleTabulation-ICD-11-MMS-zh.txt", "ICD-11-MMS-zh", "2026-01", "WHO", "", 35664),
)
CLINICAL = (("cn2.xlsx", "2.0", "ICD-10-CN", 37289 + 218),
            ("cn3.xlsx", "3.0", "ICD-9-CM-3-CN", 13653 + 38 + 72))
HOSPITAL = "山东医药大学附属医院（公开参考）"
PERIOD = {"us27.zip": ("2026-10-01", "2027-09-30"), "us.zip": ("2025-10-01", "2026-03-31")}
LOCAL = {"ICD-10-CN": "CONDITION", "ICD-9-CM-3-CN": "PROCEDURE", "LOINC": "MEASUREMENT_LIS"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS editions(
 id TEXT PRIMARY KEY, system TEXT, version TEXT, issuer TEXT, domain TEXT, source TEXT, sha256 TEXT, count INTEGER,
 validFrom TEXT, validUntil TEXT);
CREATE TABLE IF NOT EXISTS terms(
 edition TEXT, normalized TEXT, code TEXT, name TEXT, english TEXT, status TEXT, specimen TEXT, unit TEXT, method TEXT, replacedBy TEXT,
 additional TEXT DEFAULT '', note TEXT DEFAULT '', PRIMARY KEY(edition, normalized)) WITHOUT ROWID;
"""


def verified(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest.lower():
        raise ValueError(f"{path.name} 校验不通过")
    return raw


def package(directory, filename, offline):
    url, digest = PACKAGES[filename]
    path = directory / filename
    if not path.exists() and not offline:
        with tempfile.NamedTemporaryFile(dir=directory) as tmp:
            subprocess.run(["curl", "--disable", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                            "--retry", "4", "--retry-all-errors", "--max-time", "90", "-o", tmp.name, url], check=True)
            path.write_bytes(verified(Path(tmp.name), digest))
    return verified(path, digest)


def official(raw, system):
    if system == "ICD-11-MMS-zh":
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter="\t"):
            if row["ClassKind"] == "category" and row["Code"]:
                yield row["Code"], row["Title"], row["TitleEN"], "REFERENCE", "", "", ""
        return
    for line in raw.decode("cp1252").splitlines():
        code, title = line.split(maxsplit=1)
        point = 2 if system.endswith("-3") else 4 if system == "ICD-9-CM" and code.startswith("E") else 3
        if len(code) > point:
            code = code[:point] + "." + code[point:]
        yield code, title, "", "ACTIVE", "", "", ""


def clinical(raw, version):
    """Read the published worksheet, not the earlier versions or duplicate patch sheets."""
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
    try:
        for main, extra, name, category, rule in book[version].iter_rows(min_row=2, max_col=5, values_only=True):
            if not (main or extra or name):
                continue
            status = "PAIRED" if main and extra else "ACTIVE" if main else "SUPPLEMENT"
            note = " · ".join(filter(None, (category, rule)))
            yield (main or extra).strip(), name, "", status, "", "", "", "", (extra or "").strip() if main else "", note
        for row in book["停用"].iter_rows(min_row=2, values_only=True):
            if version == "2.0":
                code, extra, name, reason, target = row[:5]
            else:
                code, name, reason, target = row[:4]
                extra = ""
            yield code.strip(), name, "", "RETIRED", "", "", "", (target or "").strip(), extra or "", reason
        if version == "3.0":
            # Only the first block changes codes. Later blocks change titles or types.
            for code, name, target, _ in book["修改"].iter_rows(min_row=3, max_row=74, max_col=4, values_only=True):
                yield code, name, "", "RETIRED", "", "", "", target, "", "改编码"
    finally:
        book.close()


def approved_file(raw, system):
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
        if system == "LOINC":
            code = row["LOINC_NUM"]
            if not valid_loinc(code):
                raise ValueError("LOINC 编码校验失败，请使用官方 Loinc.csv")
            yield (code, row["LONG_COMMON_NAME"], "", row["STATUS"], row["SYSTEM"],
                   row["EXAMPLE_UCUM_UNITS"], row["METHOD_TYP"])
        else:
            yield (row["code"], row["name"], "", row["status"], "", "", "", row.get("replaced_by", ""))


def install(db, system, version, issuer, domain, source, digest, rows, expected=None, period=("", "")):
    key = system + "@" + version
    if period[0] and period[1] and period[0] > period[1]:
        raise ValueError("词表有效期有误")
    existing = db.execute("SELECT sha256,issuer,source,validFrom,validUntil FROM editions WHERE id=?", (key,)).fetchone()
    if existing and existing != (digest, issuer, source, *period):
        raise ValueError(f"{key} 已安装，禁止同版替换")

    def values():
        for code, name, en, status, specimen, unit, method, *fields in rows:
            next_code, extra, note = (fields + [""] * 3)[:3]
            pattern = r"[A-Za-z0-9./†*-]{1,64}" if status in ("PAIRED", "SUPPLEMENT") else r"[A-Za-z0-9.-]{1,64}"
            if next_code and (status == "ACTIVE" or not re.fullmatch(r"[A-Za-z0-9.-]{1,64}", next_code)):
                raise ValueError("替代码仅适用于停用项")
            if (not (name or en) or not status or not re.fullmatch(pattern, code)
                    or not (name or en).strip() or not status.strip()):
                raise ValueError(f"{system} 词条不完整")
            yield key, normalized(code), code, name, en, status, specimen, unit, method, next_code, extra, note

    db.execute("DELETE FROM terms WHERE edition=?", (key,))
    count = db.executemany("INSERT INTO terms VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", values()).rowcount
    if not count or (expected and count != expected):
        raise ValueError(f"{key} 行数与预期不符")
    missing = db.execute("""SELECT 1 FROM terms t WHERE edition=? AND replacedBy<>'' AND NOT EXISTS
        (SELECT 1 FROM terms r WHERE r.edition=t.edition AND r.normalized=replace(upper(t.replacedBy),'.','')
         AND r.status IN ('ACTIVE','PAIRED')) LIMIT 1""", (key,)).fetchone()
    if missing:
        raise ValueError("替代项不是同版有效代码")
    db.execute("INSERT OR REPLACE INTO editions VALUES (?,?,?,?,?,?,?,?,?,?)",
               (key, system, version, issuer, domain, source, digest, count, *period))
    print(key, count, digest)


def build(args, target=DATABASE):
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(target)
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {r[1] for r in db.execute("PRAGMA table_info(terms)")}
            for field in ("additional", "note"):
                if field not in columns:
                    db.execute(f"ALTER TABLE terms ADD COLUMN {field} TEXT DEFAULT ''")
            if args.clinical:
                for filename, sheet, system, count in CLINICAL:
                    raw = package(target.parent, filename, args.offline)
                    install(db, system, "国家临床版" + sheet + "-20221125", HOSPITAL, LOCAL[system],
                            *PACKAGES[filename], clinical(raw, sheet), count)
            elif args.file:
                data = verified(args.file, args.sha256)
                install(db, args.system, args.version, args.issuer, LOCAL[args.system], "院方核验文件",
                        args.sha256.lower(), approved_file(data, args.system),
                        period=tuple(x.isoformat() if x else "" for x in (args.valid_from, args.valid_until)))
            else:
                for filename, entry, system, version, issuer, domain, count in SOURCES:
                    with zipfile.ZipFile(io.BytesIO(package(target.parent, filename, args.offline))) as archive:
                        install(db, system, version, issuer, domain, *PACKAGES[filename],
                                official(archive.read(entry), system), count, PERIOD.get(filename, ("", "")))
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("索引校验失败")
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--clinical", action="store_true", help="核对公开的国家临床版历史文件")
    mode.add_argument("--file", type=Path)
    parser.add_argument("--system", choices=LOCAL)
    parser.add_argument("--issuer")
    parser.add_argument("--version")
    parser.add_argument("--sha256")
    parser.add_argument("--valid-from", type=dt.date.fromisoformat)
    parser.add_argument("--valid-until", type=dt.date.fromisoformat)
    args = parser.parse_args()
    if any((args.file, args.system, args.issuer, args.version, args.sha256, args.valid_from, args.valid_until)):
        if (not all((args.file, args.system, args.issuer, args.version, args.sha256))
                or not 1 <= len(args.version.strip()) <= 48 or not 1 <= len(args.issuer.strip()) <= 96
                or not args.version.isprintable() or not args.issuer.isprintable()):
            parser.error("院内词表请同时指定 --file --system --issuer --version --sha256")
    build(args)
