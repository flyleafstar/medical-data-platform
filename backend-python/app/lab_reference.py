"""离线 MIMIC-IV 检验对照表。仅显式执行 make standard-data 时联网。"""
import csv
import hashlib
import io
import re
from functools import lru_cache
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[2] / "output" / "standards"
COMMIT = "ce13daa43868abe47202168072c609c1c93960e7"
TABLE = "mimic-iv/mapping/lab_itemid_to_loinc.csv"
OMOP = "mimic-iv/mapping/d_labitems_to_loinc.csv"
OMOP_DIGEST = "0c7741d7a1808ec3eb77c9bebe8ebc9494cc5934bbee5f50a3c0d988d0ad4d0f"
DIGEST = "2e4994fa858b55cae48286728fb6ba8dde019716080e34759fbde3d604d8ce64"


def missing_unit(unit):
    return (unit or "").strip().casefold() in {"", "-", "--", "—", "–", "n/a", "null", "unknown", "未提供", "未知"}


@lru_cache(maxsize=4096)
def valid_loinc(code):
    """LOINC Users' Guide Appendix C.1, numeric codes only. Does not prove membership."""
    if not re.fullmatch(r"[0-9]{1,7}-[0-9]", code):
        return False
    digits = [int(c) for c in reversed(code.replace("-", ""))]
    for i in range(1, len(digits), 2):
        value = digits[i] * 2
        digits[i] = value if value < 10 else value - 9
    return sum(digits) % 10 == 0


def omop():
    """Historical crosswalk only. A newer LOINC decision may use a different code."""
    try:
        raw = (FOLDER / Path(OMOP).name).read_bytes()
    except OSError:
        return {}
    if hashlib.sha256(raw).hexdigest() != OMOP_DIGEST:
        return {}
    result = {}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
        if (row["omop_vocabulary_id"] != "LOINC" or row["omop_standard_concept"] != "S"
                or not row["omop_concept_id"].isdigit() or not valid_loinc(row["omop_concept_code"])):
            continue
        key = row["itemid (omop_source_code)"], row["label"], row["valueuom"]
        result[key] = None if key in result else {
            "id": row["omop_concept_id"], "loinc": row["omop_concept_code"],
            "version": row["common_vocabulary_version"], "source": row["sssom_subject_source_version"],
        }
    return {k: v for k, v in result.items() if v}


def references():
    try:
        raw = (FOLDER / Path(TABLE).name).read_bytes()
    except OSError:
        return {}, "未安装 MIMIC 检验参考表"
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        return {}, "参考表校验失败，候选已停用"
    result = {}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
        if not valid_loinc(row["loinc"]):
            continue
        key = row["itemid"], row["label"], row["valueuom"]
        if key in result:
            result[key] = {"warning": "参考表存在多条记录，需人工核实"}
        elif "corrected loinc code is deprecated" in row["notes"].lower():
            result[key] = {"warning": "参考表注明修正后的编码已废弃，未采用"}
        else:
            result[key] = {"candidate": {
                "stdCode": row["loinc"], "stdName": row["label"], "version": row["loinc_version"],
                "basis": f"MIT-LCP/mimic-code@{COMMIT[:8]} · {row['fluid']} / {row['category']} · {row['itemid']}",
                "notes": row["notes"],
            }}
    return result, f"MIT-LCP/mimic-code · {COMMIT[:8]}"


if __name__ == "__main__":
    import subprocess

    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, digest in [("LICENSE", "fa5b4187cc5da20dc4f27d76d59c8507d1389a76559b5f56ab48a222d1eb3bb5"),
                         (TABLE, DIGEST), (OMOP, OMOP_DIGEST)]:
        dest = FOLDER / Path(name).name
        if not dest.is_file() or hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
            temp = dest.with_suffix(".tmp")
            try:
                subprocess.run(["curl", "--disable", "--fail", "--silent", "--show-error", "--proto", "=https",
                                "--retry", "3", "--retry-all-errors", "--max-time", "45", "--max-filesize", "1000000",
                                "-o", str(temp), f"https://raw.githubusercontent.com/MIT-LCP/mimic-code/{COMMIT}/{name}"],
                               check=True)
                if hashlib.sha256(temp.read_bytes()).hexdigest() != digest:
                    raise SystemExit(f"{name} 校验失败，未更新")
                temp.replace(dest)
            finally:
                temp.unlink(missing_ok=True)
        print(dest, digest)
