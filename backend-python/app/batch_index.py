"""Build a tenant-local index of real imported assets, without duplicating multimodal visits."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json

from app.dicom_pathology_utils import resolve_uploaded_series_file
from app.fusion_service import compute_tenant_multimodal_state

KINDS = {"text": "文本", "image": "影像", "pathology": "病理"}


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def material_id(kind, ref, tool, ids):
    return fingerprint([kind, ref, tool, ids])[:32]


class Index:
    def __init__(self, ctl):
        self.ctl = ctl
        self.conn, self.tid = ctl.conn, ctl.tid
        self.imports = {r["batch_id"]: r for r in self.rows(
            "SELECT batch_id,package_name,source_type,source_dept,file_count,parsed_record_cnt,parse_status,"
            "created_by,created_at FROM import_batches WHERE tenant_id=? ORDER BY created_at DESC,rowid DESC")}
        self.refs = defaultdict(set)
        self.sources = defaultdict(set)
        self.cohorts = defaultdict(set)
        self.valid, self.flagged = set(), set()
        self.orphans = defaultdict(list)
        self.units = {}
        self.by_source = defaultdict(list)
        self.cases = {}
        self.metrics = defaultdict(Counter)
        self.series = {}
        self.state = None
        if ctl.oncology:
            self.study(ctl.oncology["batch_id"])
        else:
            self.clinical()

    def rows(self, sql):
        return self.conn.execute(sql, (self.tid,))

    def link(self, source, ref):
        self.refs[source].add(ref)
        self.sources[ref].add(source)

    def add(self, source, ref, kind, tool, ids):
        # Stable IDs keep existing governance checksums valid across the upgrade.
        key = material_id(kind, ref, tool, ids)
        self.units[key] = {"ref": ref, "kind": kind}
        self.by_source[source].append(key)
        self.metrics[source][kind] += 1

    def study(self, source):
        self.series = series = dict(self.rows(
            "SELECT ref,count(*) FROM oncology_series WHERE tenant_id=? AND checksum<>'' GROUP BY ref"))
        for ref, cohort in self.rows("SELECT ref,cohort FROM oncology_members WHERE tenant_id=?"):
            self.cohorts[cohort].add(ref)
        for r in self.rows(
            "SELECT ref,event_count,labels,partition,issues,sex,age_band,stage,outcome,followups,"
            "has_diagnosis,has_drug,has_surgery,has_radiation,has_path "
            "FROM oncology_patients WHERE tenant_id=? ORDER BY ref"
        ):
            ref = r["ref"]
            self.cases[ref] = r
            self.link(source, ref)
            if "IMAGE_PENDING" not in r["issues"]:
                self.valid.add(ref)
            if r["issues"]:
                self.flagged.add(ref)
            if r["event_count"]:
                self.add(source, ref, "text", "timeline", [])
            if ref in series:
                self.add(source, ref, "image", "study", [])
        self.metrics[source].update({"series": sum(series.values()), "aliases": len(self.cases)})
        if series:
            self.metrics[source]["pixelReview"] = json.loads(self.ctl.oncology["stats"]).get("pixelReview", 0)

    def clinical(self):
        self.state = compute_tenant_multimodal_state(self.conn, self.tid)
        visits = dict(self.rows("SELECT syxh,batch_id FROM raw_visits WHERE tenant_id=?"))
        by_id = {
            "EMR": dict(self.rows("SELECT doc_id,batch_id FROM raw_emr_docs WHERE tenant_id=?")),
            "PACS": dict(self.rows("SELECT pacs_id,batch_id FROM raw_pacs_series WHERE tenant_id=?")),
            "LIS": dict(self.rows("SELECT lab_id,batch_id FROM raw_labs WHERE tenant_id=?")),
        }
        for o in self.state["orphanRecords"]:
            source = by_id[o["modality"]].get(o["recordId"])
            self.orphans[source].append(o["recordId"])
        self.flagged.update(q["episodeId"] for q in self.state["qcIssues"] if q["status"] in ("OPEN", "QUARANTINED"))
        for ep in self.state["episodes"]:
            ref = ep["episodeId"]
            self.cases[ref] = ep
            if ep["crossModalQcStatus"] == "PASS":
                self.valid.add(ref)
            source = visits[ep["rawSyxh"]]
            self.link(source, ref)
            self.metrics[source]["aliases"] += 1
            for lab in ep["lisDetails"]:
                self.link(by_id["LIS"][lab["measurementId"]], ref)
            for doc in ep["emrNotes"]:
                doc_id = doc["noteChunkId"]
                src = by_id["EMR"][doc_id]
                self.link(src, ref)
                if not doc["deidCleanText"]:
                    continue
                self.add(src, ref, "text", "document", [doc_id])
                self.metrics[src]["deidDocs"] += 1
            for series in ep["pacsSeriesList"]:
                key = series["imageOccurrenceId"]
                src = by_id["PACS"][key]
                self.link(src, ref)
                if not series["hasPixels"]:
                    self.metrics[src]["indexOnly"] += 1
                    continue
                self.add(src, ref, "image", "dicom", [key])
                self.metrics[src]["pixelReview"] += int(not series["pixelDeidVerified"])
        # Count a multipage file once in the material inventory.
        self.slide_sources = {}
        books = defaultdict(list)
        for s in self.rows("SELECT * FROM pathology_slides WHERE tenant_id=? ORDER BY rowid"):
            ref, src = s["episode_id"], s["batch_id"]
            if ref not in self.cases:
                self.orphans[src].append(s["slide_id"])
                continue
            self.link(src, ref)
            file = s["storage_rel_path"]
            sample = self.ctl.sample and not file
            if not sample and not resolve_uploaded_series_file(self.ctl.db.upload_store, self.tid, src, file, 1):
                self.metrics[src]["missing"] += 1
                continue
            self.slide_sources[s["slide_id"]] = src
            kind = "pathology" if s["tiled"] or sample else "image"
            books[src, ref, kind, file or s["slide_id"]].append(s["slide_id"])
        for (src, ref, kind, path), ids in books.items():
            self.add(src, ref, kind, "slide", ids)

    def coverage(self, refs=None, sources=None):
        """Count source records and unique members separately. Use the actual fused members."""
        refs = set(self.cases) if refs is None else set(refs)
        sources = self.imports.keys() if sources is None else sources
        rows = [self.cases[r] for r in refs if r in self.cases]
        counts = dict(members=len(refs), passed=len(refs & self.valid), flagged=len(refs & self.flagged),
                      blocked=len(refs - self.valid), sources=len(sources),
                      pending=sum(self.imports[k]["parse_status"] == "PENDING_MAPPING"
                                  for k in sources if k in self.imports),
                      unlinked=sum(len(self.orphans[k]) for k in sources))
        if self.ctl.oncology:
            counts.update(events=sum(r["event_count"] for r in rows), linked=sum(r["has_path"] for r in rows),
                          series=sum(self.series.get(r, 0) for r in refs))
        else:
            counts.update(documents=sum(len(r["emrNotes"]) for r in rows),
                          labs=sum(len(r["lisDetails"]) for r in rows),
                          series=sum(len(r["pacsSeriesList"]) for r in rows),
                          slides=sum(r["pathologySlideCount"] for r in rows),
                          linked=sum(r["alignmentMethod"] not in ("STANDALONE", "VISIT_ONLY") for r in rows),
                          manual=sum(r["alignmentMethod"] == "MANUAL_LINK" for r in rows),
                          standalone=sum(r["alignmentMethod"] == "STANDALONE" for r in rows),
                          ocr=sum(i["episodeId"] in refs and i["suggestedOperator"] == "REVIEW_OCR"
                                  for i in self.state["qcIssues"]))
        return counts

    def scope(self, sources, cohort=""):
        refs = set().union(*(self.refs[i] for i in sources))
        if cohort:
            refs &= self.cohorts[cohort]
        units = [key for s in sources for key in self.by_source[s] if self.units[key]["ref"] in refs]
        return refs, units
