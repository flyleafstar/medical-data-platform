"""通用检验按来源键核对。无键或历史记录只提示，不合并。"""
import json

from app.batch_index import fingerprint
from app.governance import RequestError
from app.lab_revisions import history


def valid_identifier(value):
    return (value.isprintable() and any(c.isalnum() and c != "0" for c in value)
            and value.casefold() not in {"-1", "null", "none", "n/a", "na", "nan", "unknown", "未知", "无", "未提供"})


def source_key(tid, fields):
    source, key = fields.get("source_system"), fields.get("source_record_id", "")
    if not valid_identifier(key) or source is not None and not valid_identifier(source):
        return ""
    # 缺来源系统列时使用项目默认来源，不能与显式命名的来源混淆。
    return "LIS:" + fingerprint([tid, source, key])


def replay_row(tid, row, mapping, unmapped=None):
    """接入、原件核验和更正按同一列映射拆分来源键和结果内容。"""
    fields = {k: row[col] for k, col in mapping.items()}
    key = source_key(tid, fields)
    context = {k: fields[k] for k in ("source_system", "specimen_type", "method") if k in fields}
    fields.pop("source_system", None)
    fields.pop("source_record_id", None)
    if unmapped is None:
        unmapped = row.keys() - mapping.values()
    extra = {k: row[k] for k in unmapped}
    if "source_org" in mapping:  # 旧版未映射机构列，沿用原列名及原值参与摘要。
        extra[mapping["source_org"]] = fields.pop("source_org")
    return key, context, fields, extra, fingerprint([tid, fields, extra])


def _legacy(conn, tid):
    """旧库没有逐行指纹，只找可能相同的行供人工核实，不回填历史键。"""
    rows = conn.execute("""SELECT batch_id,pat_id_card,syxh,exam_date,local_code,local_name,val_text,unit
        FROM raw_labs l WHERE tenant_id=? AND source_record_id='' AND lab_id GLOB 'BATCH_*_L[0-9]*_*'
        AND NOT EXISTS (SELECT 1 FROM intake_lab_rows r WHERE r.tenant_id=l.tenant_id AND r.lab_id=l.lab_id)""", (tid,))
    for row in rows:
        yield row["batch_id"], row
    for batch, payload in conn.execute("""SELECT batch_id,payload FROM intake_holds h
        WHERE tenant_id=? AND record_id GLOB 'BATCH_*_L[0-9]*_*'
        AND NOT EXISTS (SELECT 1 FROM intake_lab_rows r WHERE r.tenant_id=h.tenant_id AND r.lab_id=h.record_id)""", (tid,)):
        yield batch, json.loads(payload)


def _hints(lab):
    for field in ("pat_id_card", "syxh"):
        if lab[field]:
            yield (field, lab[field], lab["exam_date"], lab["local_code"] or lab["local_name"], lab["val_text"], lab["unit"])


class LabReplay:
    def __init__(self, conn, tid, batch, conflicts=None):
        self.conn, self.tid, self.batch = conn, tid, batch
        self.conflicts = conflicts
        project = conn.execute("SELECT scope FROM project_spaces WHERE tenant_id=?", (tid,)).fetchone()
        scope = json.loads(project[0]) if project else {}
        self.restricted = bool(project and (not scope.get("fields",{}).get("labs")
                                or any(scope.get(k) for k in ("department","start","end"))))
        self.versions = history(conn, tid)
        self.seen = {}
        self.legacy = {hint: b for b, r in _legacy(conn, tid) for hint in _hints(r)}
        self.positions, self.batches = [], {}
        self.stats = dict(duplicates=0, unkeyed=0, suspected=0, legacy=0, defaultSource=0, examples=[])

    def accept(self, lab, row, mapping, unmapped, table):
        key, context, fields, extra, digest = replay_row(self.tid, row, mapping, unmapped)
        if not key:
            self.stats["unkeyed"] += 1
        elif "source_system" not in mapping:
            self.stats["defaultSource"] += 1
        line = lab["source_row"]
        if key:
            old = self.conn.execute("""SELECT * FROM intake_lab_rows
                WHERE tenant_id=? AND source_key=?""", (self.tid, key)).fetchone()
            if old:
                if self.conflicts is not None and self.seen.setdefault(key, digest) != digest:
                    raise RequestError(409, "同一文件包内相同来源编号出现不同结果，请先核对来源。")
                if versions := self.versions.get(old["lab_id"]):
                    if digest == old["digest"] or any(v["digest"] == digest for v in versions[:-1]):
                        self.stats["duplicates"] += 1
                        self.stats["historical"] = self.stats.get("historical", 0) + 1
                        return False
                current = versions[-1]["digest"] if versions else old["digest"]
                if current != digest:
                    if self.restricted and (old["batch_id"] == self.batch or self.conflicts is None):
                        raise RequestError(409, "检验来源记录编号相同、内容不同，整批未接入，原记录未修改。请在项目接入页核对差异。")
                    if old["batch_id"] == self.batch:
                        raise RequestError(409, f"第 {table} 张表第 {line} 行与本批其他行同号异值，整批未接入，请来源核对编号。")
                    if self.conflicts is not None:
                        change = fingerprint([self.tid, old["lab_id"], current, digest])
                        self.conflicts.setdefault(change, (old, fields, extra, table, line, lab["invalid"]))
                        return False
                    raise RequestError(409, f"第 {table} 张表第 {line} 行与原批次第 {old['source_row']} 行来源记录编号相同、内容不同。"
                                       "整批未接入，原记录未修改。请在项目接入页核对差异并申请更正复核。")
                self.stats["duplicates"] += 1
                return False
            lab["source_record_id"] = key
        sql = "SELECT batch_id,source_row,source_table FROM intake_lab_rows WHERE tenant_id=? AND digest=?"
        if key:
            sql += " AND source_key IS NULL"
        old = self.conn.execute(sql + " LIMIT 1", (self.tid, digest)).fetchone()
        legacy = next((self.legacy[h] for h in _hints(lab) if h in self.legacy), None)
        if old or legacy:
            self.stats["suspected"] += 1
            self.stats["legacy"] += int(bool(legacy))
            prior = old["batch_id"] if old else legacy
            label = "本批" if prior == self.batch else prior
            index = self.batches.setdefault(label, len(self.batches))
            self.positions.append((table, line, index, old["source_table"] if old else None, old["source_row"] if old else None))
            if len(self.stats["examples"]) < 5:
                self.stats["examples"].append(dict(table=table, line=line, batch=label,
                                                   priorLine=old["source_row"] if old else None))
        self.conn.execute("INSERT INTO intake_lab_rows VALUES (?,?,?,?,?,?,?,?)",
                          (self.tid, lab["lab_id"], self.batch, line, key or None, digest, json.dumps(context), table))
        return True
