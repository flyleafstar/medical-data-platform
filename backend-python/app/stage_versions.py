"""Append-only snapshots of project-authorized, de-identified stage projections."""
import json
import sqlite3
import zlib

from app.crypto_utils import now_str
from app.governance import RequestError
from app.snapshots import digest, encoded

LABELS = {"intake": "接入", "govern": "治理后", "fusion": "融合后"}


def _key(value, label):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or not value.isprintable():
        raise RequestError(400, f"请核对{label}")
    return value


def _context(ctl, stage):
    from app.project_access import live

    if not isinstance(stage, str) or stage not in LABELS:
        raise RequestError(400, "请核对数据阶段")
    space = ctl.space
    if (not space or ctl.oncology or space["tenant_id"] != ctl.tid
            or space["duty"] not in ("OWNER", "GOVERN", "REVIEW") or not live(space)):
        raise RequestError(403, "当前项目或岗位不能查看数据阶段版本")
    # 同一事务内也可能刚发生授权或项目变更，不能用旧的请求上下文读写。
    current = ctl.conn.execute("""SELECT s.scope,s.status,p.state,p.due,m.duty FROM project_spaces s
        JOIN research_projects p USING (tenant_id,project_id)
        JOIN project_members m ON m.tenant_id=s.tenant_id AND m.user_id=?
        WHERE s.tenant_id=? AND s.project_id=?""", (ctl.actor.id, ctl.tid, space["project_id"])).fetchone()
    if (not current or not live(current) or current["duty"] != space["duty"]
            or current["scope"] != space["scope"]):
        raise RequestError(403, "项目或授权已变化，请刷新后重试")
    scope = json.loads(space["scope"])
    if "study" in scope["fields"]:
        raise RequestError(403, "专题项目不支持临床数据阶段版本")
    return (ctl.tid, space["project_id"], stage), digest(encoded(scope))


def _version_id(key, revision, name, created, scope_hash, payload_hash):
    # 版本号同时绑定项目、阶段、批次、授权和内容，不能交换两行的负载及摘要。
    return "SV_" + digest(encoded([*key, revision, name, created, scope_hash, payload_hash]))[:32]


def save(ctl, stage, batch, name, payload):
    """The caller supplies the final projection and owns the request transaction."""
    context, scope_hash = _context(ctl, stage)
    key = (*context, _key(batch, "批次编号"))
    if not isinstance(name, str) or not name.strip() or not isinstance(payload, dict):
        raise RequestError(400, "缺少批次名称或阶段数据")
    try:
        raw = encoded(payload)
    except (ValueError, TypeError, RecursionError) as exc:
        raise RequestError(400, "阶段数据无法保存，请核对字段和值") from exc
    packed = zlib.compress(raw, 2)
    payload_hash = digest(packed)
    previous = ctl.conn.execute("""SELECT version_id,revision,batch_name,created_at,scope_hash,payload_hash
        FROM stage_versions WHERE tenant_id=? AND project_id=? AND stage=? AND batch_id=?
        ORDER BY revision DESC LIMIT 1""", key).fetchone()
    # Only consecutive repeats are retries. A correction back to an earlier value is a new version.
    if (previous and previous["scope_hash"] == scope_hash and previous["batch_name"] == name
            and previous["payload_hash"] == payload_hash):
        version = _version_id(key, previous["revision"], name, previous["created_at"], scope_hash, payload_hash)
        if version != previous["version_id"] or not ctl.conn.execute(
                "SELECT 1 FROM stage_versions WHERE version_id=? AND payload=?", (version, packed)).fetchone():
            raise RequestError(409, "阶段版本内容与保存依据不符")
        return version
    revision = previous["revision"] + 1 if previous else 1
    created = now_str()
    version = _version_id(key, revision, name, created, scope_hash, payload_hash)
    try:
        ctl.conn.execute("""INSERT INTO stage_versions
            (tenant_id,project_id,stage,batch_id,revision,batch_name,created_at,scope_hash,payload_hash,version_id,payload)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (*key, revision, name, created, scope_hash, payload_hash, version, packed))
    except sqlite3.IntegrityError as exc:
        raise RequestError(409, "阶段版本编号冲突，未覆盖历史内容") from exc
    return version


def versions(ctl, stage, batch):
    context, scope_hash = _context(ctl, stage)
    rows = ctl.conn.execute("""SELECT version_id,revision,batch_name,created_at FROM stage_versions
        WHERE tenant_id=? AND project_id=? AND stage=? AND scope_hash=? AND batch_id=?
        ORDER BY revision DESC""", (*context, scope_hash, _key(batch, "批次编号")))
    return [dict(id=version, name=f"V{revision} · {LABELS[stage]} · {name}", created=created)
            for version, revision, name, created in rows]


def batches(ctl, stage):
    context, scope_hash = _context(ctl, stage)
    rows = ctl.conn.execute("""SELECT batch_id,batch_name FROM stage_versions WHERE seq IN (
        SELECT max(seq) FROM stage_versions WHERE tenant_id=? AND project_id=? AND stage=? AND scope_hash=?
        GROUP BY batch_id) ORDER BY seq DESC""", (*context, scope_hash))
    return [dict(id=batch, name=name) for batch, name in rows]


def load(ctl, stage, batch, version):
    context, scope_hash = _context(ctl, stage)
    key = (*context, _key(batch, "批次编号"))
    row = ctl.conn.execute("""SELECT revision,batch_name,created_at,scope_hash,payload_hash,payload
        FROM stage_versions WHERE tenant_id=? AND project_id=? AND stage=? AND batch_id=? AND version_id=?""",
        (*key, _key(version, "阶段版本编号"))).fetchone()
    if not row:
        raise RequestError(404, "当前项目、阶段和批次下未找到该版本")
    if row["scope_hash"] != scope_hash:
        raise RequestError(403, "当前授权范围与留存版本不一致")
    packed = row["payload"]
    if (not isinstance(packed, bytes) or digest(packed) != row["payload_hash"] or
            _version_id(key, row["revision"], row["batch_name"], row["created_at"],
                        scope_hash, row["payload_hash"]) != version):
        raise RequestError(409, "阶段版本摘要不一致，已停止读取")
    try:
        payload = json.loads(zlib.decompress(packed))
    except (zlib.error, ValueError, RecursionError) as exc:
        raise RequestError(409, "阶段版本内容损坏，已停止读取") from exc
    if not isinstance(payload, dict):
        raise RequestError(409, "阶段版本内容无效，已停止读取")
    return payload
