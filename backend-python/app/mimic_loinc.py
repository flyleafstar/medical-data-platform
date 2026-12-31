"""Reviewed MIMIC-IV Demo 2.2 pairs. This small extract is not a hospital dictionary."""
import csv
import hashlib
import io
from pathlib import Path

from app.governance import RequestError

EDITION = "LOINC@2.83-MIMIC-IV-2.2"
TERMS = "3d2055a4c559bf2325b0d6e7050fb479fb9e3926aa3b9e618180fe4455dd9205"
DECISIONS = "6d05a2cd6d70f334bdb2dd461b63ab86bcaa46173e41b3ea05afd800b9aaaf18"
ORIGINALS = {
    "d_labitems.csv.gz": "72ea5f020469fd24543bd98ab3bd0a4f645a5a4b7802d9d52af20d736f9d76db",
    "labevents.csv.gz": "d51a4cf1ea63245abe7d544b0d50a928e9ee2ec5eb9a5ce85500aed0bd6c6dfc",
}


def read(name, digest):
    raw = Path(__file__).with_name(name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("高频核对文件校验失败")
    return csv.DictReader(io.StringIO(raw.decode("utf-8")))


def original(store, tid, batch):
    folder = store.root / tid / batch
    if folder.is_symlink() or not folder.resolve().is_relative_to(store.root / tid):
        return False
    for name, digest in ORIGINALS.items():
        matches = list(folder.rglob(name))
        # Both pinned files fit in 2 MiB, including encrypted storage overhead.
        if len(matches) != 1 or matches[0].is_symlink() or matches[0].stat().st_size > 2 * 1024 * 1024:
            return False
        if hashlib.sha256(store.read(matches[0])).hexdigest() != digest:
            return False
    return True


def isolated(conn, tid, batch):
    # The pinned review counts include rows with a stay but no result. Never map those rows.
    return {(code, name, unit): n for code, name, unit, n in conn.execute("""
        SELECT json_extract(h.payload,'$.local_code'),json_extract(h.payload,'$.local_name'),
               json_extract(h.payload,'$.unit'),count(*)
        FROM intake_holds h JOIN raw_visits v ON v.tenant_id=h.tenant_id
          AND v.syxh=json_extract(h.payload,'$.syxh') AND v.id_card=h.patient AND v.channel='MIMIC_IV'
        WHERE h.tenant_id=? AND h.batch_id=? AND h.origin='RESULT' AND h.record_id GLOB 'MIMIC_IV:*'
          AND json_extract(h.payload,'$.val') IS NULL AND json_extract(h.payload,'$.val_text')=''
        GROUP BY 1,2,3""", (tid, batch))}


def annotate(ctl, batches):
    """Attach the decision only to the exact, authenticated source. Never promote an old hint."""
    if not batches:
        return ""
    try:
        refs = {r["LOINC_NUM"]: r for r in read("loinc_2_83.csv", TERMS)}
        plan = list(read("mimic_loinc.csv", DECISIONS))
    except (OSError, ValueError):
        return " · 高频核对表校验失败，已停用"
    for batch, items in batches.items():
        try:
            if not original(ctl.db.upload_store, ctl.tid, batch):
                continue
        except (OSError, ValueError):
            continue
        held = isolated(ctl.conn, ctl.tid, batch)
        for rank, r in enumerate(plan, 1):
            key = r["itemid"], r["label"], r["unit"]
            t = items.get(key)
            if not t or t["count"] + held.get(key, 0) != int(r["count"]) or t.get("native"):
                continue
            ref, code = r["reference"], r["target"]
            prior = refs.get(ref, {})
            t.pop("candidate", None)
            t["assessment"] = dict(rank=rank, category=r["category"], reason=r["reason"], reference=ref,
                                   refName=prior.get("LONG_COMMON_NAME", ""), refStatus=prior.get("STATUS", ""))
            if key in held:
                t["assessment"]["isolated"] = held[key]
            if code and (row := refs[code])["STATUS"] == "ACTIVE":
                t["candidate"] = dict(editionId=EDITION, sha256=TERMS, reviewHash=DECISIONS, issuer="Regenstrief · NLM 选编",
                                      system="LOINC", version="2.83", stdCode=code, stdName=row["LONG_COMMON_NAME"],
                                      specimen=row["SYSTEM"], method=row["METHOD_TYP"], standardUnit=row["EXAMPLE_UCUM_UNITS"],
                                      basis=f"MIMIC-IV Demo 2.2 · MIT-LCP ce13daa4 · {r['reason']}")
    return ""


def lookup(term, entry):
    value = term.get("candidate", {})
    if (not term.get("assessment") or value.get("editionId") != EDITION
            or entry.get("sha256") != TERMS or entry.get("reviewHash") != DECISIONS
            or entry.get("stdCode") != value["stdCode"] or entry.get("stdName") not in (None, "", value["stdName"])
            or entry.get("version") not in (None, EDITION, value["version"])):
        raise RequestError(409, "核对表、原件或检验项目不匹配，请重新核实")
    return {k: v for k, v in value.items() if k != "basis"}
