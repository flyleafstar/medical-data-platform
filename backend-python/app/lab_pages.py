"""按页读取有明确就诊号的检验。关联或质控依赖单行内容时走完整融合。"""
from collections import Counter, defaultdict
from functools import lru_cache
import json

from app.crypto_utils import shift_date_str
from app.fusion_service import compute_tenant_multimodal_state, lab_record
from app.incremental import lab_context
from app.lab_reference import valid_loinc
from app.lab_revisions import history, project
from app.standards import approved


MIN_LABS = 1000


def overview(ctl):
    view = ctl.view
    if "clinical" in view or ctl.oncology:
        return None
    if "lab_pages" not in view:
        view["lab_pages"] = build(ctl.conn, ctl.tid)
    return view["lab_pages"]


def build(conn, tid):
    visits = dict(conn.execute("SELECT syxh,count(*) FROM raw_labs WHERE tenant_id=? GROUP BY syxh", (tid,)))
    if "" in visits or sum(visits.values()) < MIN_LABS:
        return None
    known = [r[0] for r in conn.execute("SELECT syxh FROM raw_visits WHERE tenant_id=?", (tid,))]
    if len(known) != len(set(known)) or visits.keys() - set(known):
        return None
    if conn.execute("""SELECT 1 FROM fusion_links WHERE tenant_id=? AND modality='LIS'
        UNION ALL SELECT 1 FROM qc_rules WHERE tenant_id=? AND enabled AND engine_expr_type='LOCAL'
        UNION ALL SELECT 1 FROM intake_decisions WHERE tenant_id=? AND status='LINKED'
        UNION ALL SELECT 1 FROM raw_labs l JOIN raw_visits v USING(tenant_id,syxh)
            WHERE l.tenant_id=? AND (l.pat_id_card IS NOT v.id_card OR v.channel='ASSET') LIMIT 1""",
        (tid,tid,tid,tid)).fetchone():
        return None
    counts, top, local = Counter(), Counter(), set()
    mappings = approved(conn, tid)
    for code,name,unit,batch,source,n,mimic in conn.execute("""
            SELECT local_code,local_name,unit,batch_id,loinc_code,count(*),min(coalesce(source_record_id,'') GLOB 'MIMIC_IV:*')
            FROM raw_labs WHERE tenant_id=? GROUP BY local_code,local_name,unit,batch_id,loinc_code""",(tid,)):
        if code in ("JY_FPG", "JY_HBA1C"):
            return None
        change = mappings.get(("MEASUREMENT_LIS",batch,code,name,unit))
        current = (change or {}).get("stdCode") or source
        counts["labs"] += n
        counts["before"] += n if valid_loinc(source) else 0
        counts["mapped" if valid_loinc(current) else "unmapped"] += n
        if change:
            counts["changed"] += n
        top[code,name,unit] += n
        if not mimic:
            local.add((code,name,unit))
    # Ties in the original top five follow the fully fused event order.
    ranked = top.most_common(6)
    if any(a[1] == b[1] for a,b in zip(ranked, ranked[1:])):
        return None
    return LabPages(conn, tid, visits, counts, top, mappings, local)


class LabPages:
    def __init__(self, conn, tid, visits, counts, top, mappings, local):
        self.tid, self.counts, self.top, self.mappings = tid, counts, top, mappings
        self.local = local
        self.state = compute_tenant_multimodal_state(conn, tid, lab_counts=visits)
        self.offsets = {p["personId"]:p["dateShiftDays"] for p in self.state["empiRecords"]}
        self.context = lab_context(conn, tid)
        self.versions = history(conn, tid)
        self.shift = lru_cache(4096)(shift_date_str)
        self.last_person, self.last_visits = None, None

    def patient(self, conn, visits):
        person = visits[0]["personId"]
        if self.last_person == person:
            return self.last_visits
        result = [{**e, "lisDetails": self.details(conn, e)} for e in visits]
        if sum(e["lisMetricCount"] for e in visits) <= 20000:
            self.last_person, self.last_visits = person, result
        return result

    def record(self, ep, row, source=None):
        if source is not None:
            source[row["lab_id"]] = row["loinc_code"]
        return lab_record(project(row, self.versions), self.offsets[ep["personId"]], "EXACT_APPLY_NO", self.mappings, self.context, self.shift)

    def details(self, conn, ep, skip=0, size=-1, source=None):
        rows = conn.execute("""SELECT * FROM raw_labs WHERE tenant_id=? AND syxh=?
            ORDER BY exam_date,pat_id_card,rowid LIMIT ? OFFSET ?""",(self.tid,ep["rawSyxh"],size,skip))
        return [self.record(ep, r, source) for r in rows]

    def selected(self, conn, keep=None, *, item=None, source=None):
        """同项取数须重查原入组条件。仅命中记录可直接按冻结 ID 复核。"""
        if item:
            rows = conn.execute("""SELECT * FROM raw_labs WHERE tenant_id=? AND local_code=? AND unit=?
                ORDER BY exam_date,pat_id_card,rowid""", (self.tid,*item))
        else:
            ids = sorted(key for group in keep.values() for key in group)
            rows = conn.execute("""SELECT r.* FROM json_each(?) ids CROSS JOIN raw_labs r
                ON r.lab_id=ids.value WHERE r.tenant_id=?""", (json.dumps(ids),self.tid))
        by_visit = defaultdict(list)
        for row in rows:
            by_visit[row["syxh"]].append(row)
        episodes = []
        for ep in self.state["episodes"]:
            labs = [self.record(ep, r, source) for r in by_visit.get(ep["rawSyxh"], ())]
            episodes.append({**ep, "lisDetails": labs})
        return {**self.state, "episodes": episodes}

    def search_text(self, conn, render):
        visits = {e["rawSyxh"]:e for e in self.state["episodes"]}
        entries = defaultdict(list)
        for r in conn.execute("SELECT * FROM raw_labs WHERE tenant_id=? ORDER BY pat_id_card,rowid", (self.tid,)):
            e = visits[r["syxh"]]
            entries[r["syxh"]].append((r["exam_date"],render(e,self.record(e,r),r["loinc_code"])))
        for key,e in visits.items():
            entries[key].sort(key=lambda x:x[0])
            for i,(_,text) in enumerate(entries[key]):
                yield e,i,text

    def page(self, conn, start, stop, source):
        for ep in self.state["episodes"]:
            if stop <= 0:
                break
            n = ep["lisMetricCount"]
            if n and start < n:
                for lab in self.details(conn, ep, start, stop-start, source):
                    yield ep, lab
            start = max(0,start-n)
            stop -= n
