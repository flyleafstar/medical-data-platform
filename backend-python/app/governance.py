"""账号来自同源网关。科研库每次编辑都要重新审核，导出审批绑定申请时的实际文件。"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from functools import cached_property

from app.dataset_service import export_dataset_artifact, get_research_dataset_detail
from app.db import ResearchDatabase
from app.oncology_service import source_for
from app import oncology_export
from app.fusion_service import compute_tenant_multimodal_state


class RequestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Actor:
    id: str
    role: str
    name: str

    @property
    def reviewer(self) -> bool:
        return self.role in {"ADMIN", "REVIEWER"}

    @property
    def editor(self) -> bool:
        return self.role in {"ADMIN", "OPERATOR"}


def required_text(body, key, minimum=1, maximum=500):
    value = body.get(key)
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        raise RequestError(400, f"请填写 {minimum} 至 {maximum} 字的有效内容")
    return value.strip()


def positive_int(body, key, maximum):
    value = body.get(key)
    if type(value) is not int or not 1 <= value <= maximum:
        raise RequestError(400, f"{key} 必须是 1 到 {maximum} 之间的整数")
    return value


def utc_now():
    return dt.datetime.now(dt.timezone.utc)


EXPORT_SCHEMA = "governed-v2"


def active(row):
    return row["status"] in ("PENDING_FIRST", "PENDING_SECOND", "APPROVED")


class Controls:
    stage = None
    def __init__(self, db: ResearchDatabase, conn: sqlite3.Connection, tid: str, actor: Actor):
        self.db, self.conn, self.tid, self.actor = db, conn, tid, actor
        workspace = conn.execute("SELECT is_sample FROM workspaces WHERE tenant_id=?", (tid,)).fetchone()
        if workspace is None:
            raise RequestError(404, "科研工作空间不存在，请重新选择")
        from app.project_access import membership
        self.space = membership(conn, tid, actor)
        if self.space:
            # A project appointment narrows a hospital role, including administrators.
            role = {"REVIEW": "REVIEWER", "READ": "VIEWER"}.get(self.space["duty"], "OPERATOR")
            self.actor = Actor(actor.id, role, actor.name)
        self.sample = bool(workspace[0])
        self.oncology = source_for(conn, tid)
        conn.execute("INSERT OR IGNORE INTO workspace_releases(tenant_id) VALUES (?)", (tid,))
        self.release = self._release()

    def _release(self):
        return self.conn.execute(
            "SELECT * FROM workspace_releases WHERE tenant_id=?", (self.tid,)
        ).fetchone()

    def audit(self, action, target, summary):
        return self.db.append_audit(self.conn, self.tid, "RESEARCH", action, target, self.actor.name, summary)

    @property
    def published(self):
        return self.release["status"] == "PUBLISHED"

    @property
    def view(self):
        if self.stage:
            return self.stage_view
        scope = (self.tid, self.actor.id, self.actor.role, self.space["duty"] if self.space else None,
                 self.release["version"], self.release["status"])
        return self.db.projection(self.conn, scope)

    def clinical_state(self):
        view = self.view
        if "clinical" not in view:
            view["clinical"] = compute_tenant_multimodal_state(self.conn, self.tid)
        return view["clinical"]

    @cached_property
    def unlinked_events(self):
        from app.asset_events import historical
        from app.identity import episode_id
        from app.intake_gate import is_missing
        result = {episode_id(self.tid, key) for key,card in self.conn.execute(
            "SELECT syxh,id_card FROM raw_visits WHERE tenant_id=? AND channel='ASSET'",(self.tid,))
            if is_missing(card)}
        if self.space:
            result.update(episode_id(self.tid,r["syxh"]) for r in historical(self.conn,self.tid).values()
                          if is_missing(r["id_card"]))
        return result

    def _revoke_exports(self):
        self.conn.execute(
            """UPDATE controlled_exports SET status='REVOKED', artifact=NULL
               WHERE tenant_id=? AND status IN ('APPROVED','PENDING_FIRST','PENDING_SECOND')""",
            (self.tid,),
        )

    def changed(self, path: str):
        if not self.space:
            self._revoke_exports()
        self.conn.execute(
            """UPDATE workspace_releases SET version=version+1,status='DRAFT',reviewer_name=NULL,comment=NULL
               WHERE tenant_id=?""", (self.tid,)
        )
        self.conn.execute("INSERT OR IGNORE INTO workspace_editors VALUES (?,?)", (self.tid, self.actor.id))
        self.release = self._release()
        if self.space:
            from app.version_release import recheck
            recheck(self)
        self.audit("WORKSPACE_CHANGED", self.tid, {"version": self.release["version"], "action": path})

    def summary(self, *, computed_state=None):
        release = self.release
        if self.space:
            return {"status": "VERSIONED", "version": release["version"], "canPublish": False, "canRevoke": False,
                    "isSample": False, "validRows": 0, "blockedRows": 0, "openBlockers": 0}
        public = self.actor.role == "VIEWER"
        counts = {"validRows": 0, "blockedRows": 0, "openBlockers": 0}
        if self.oncology and (self.published or not public):
            counts["validRows"] = self.conn.execute(
                "SELECT count(*) FROM oncology_patients WHERE tenant_id=?", (self.tid,)
            ).fetchone()[0]
        elif self.published or not public:
            state = computed_state if computed_state is not None else self.clinical_state()
            episodes = state["episodes"]
            if not public:
                counts["openBlockers"] = sum(
                    q["severity"] in ("BLOCKER", "CRITICAL") and q["status"] == "OPEN" for q in state["qcIssues"]
                )
            counts["validRows"] = sum(ep["crossModalQcStatus"] == "PASS" for ep in episodes)
            if not public:
                counts["blockedRows"] = len(episodes) - counts["validRows"]
        edited = self.conn.execute(
            "SELECT 1 FROM workspace_editors WHERE tenant_id=? AND user_id=?", (self.tid, self.actor.id)
        ).fetchone()
        return {
            "version": release["version"], "status": release["status"], "isSample": self.sample,
            "reviewerName": release["reviewer_name"] if not public else None,
            "comment": release["comment"] if not public else None,
            "canPublish": self.actor.reviewer and not self.published and not edited and counts["validRows"] > 0
                          and (self.sample or not counts["openBlockers"]),
            "canRevoke": self.actor.reviewer and self.published, **counts,
        }

    def review_release(self, publish: bool, body: dict):
        if not self.actor.reviewer:
            raise RequestError(403, "需要审核权限")
        if positive_int(body, "version", 2**63 - 1) != self.release["version"]:
            raise RequestError(409, "工作空间已更新，请刷新后重新核对")
        comment = required_text(body, "comment")
        if self.published == publish:
            raise RequestError(409, "当前版本的发布状态已经改变")
        if publish:
            if not self.summary()["canPublish"]:
                raise RequestError(403, "请确认未处理的阻断项已清零、存在通过质控的记录，并由未参与编辑的其他账号审核")
            self.conn.execute("DELETE FROM workspace_editors WHERE tenant_id=?", (self.tid,))
        else:
            self._revoke_exports()
        status = "PUBLISHED" if publish else "REVOKED"
        self.conn.execute(
            "UPDATE workspace_releases SET status=?, reviewer_name=?, comment=? WHERE tenant_id=?",
            (status, self.actor.name, comment, self.tid),
        )
        self.release = self._release()
        self.audit("WORKSPACE_" + status, self.tid, {"version": self.release["version"], "comment": comment})
        return self.summary()

    def check_dataset(self, dataset_id):
        from app.project_service import check_delivery
        check_delivery(self, dataset_id)
        if self.oncology:
            return oncology_export.checked_dataset(self, dataset_id)
        detail = get_research_dataset_detail(self.db, self.tid, dataset_id)
        samples = detail["samples"]
        if (not samples or len(samples) != len(detail["episodeIds"]) or
                any(ep["crossModalQcStatus"] != "PASS" for ep in samples)):
            raise RequestError(409, "部分事件不可用或质控未通过，请核对后重建科研集")
        return detail

    def dataset_visible(self, dataset, valid_ids):
        ids = dataset["episodeIds"]
        return bool(ids) and set(ids) <= valid_ids

    def published_revision(self, key):
        if self.space:
            from app.version_release import state
            release = state(self, key)
            return release["revision"] if release and release["status"] == "PUBLISHED" else None
        return self.release["version"] if self.published else None

    def verify_export(self, key):
        if self.space:
            from app.version_release import load
            load(self,key)
        else:
            from app.project_service import check_delivery
            check_delivery(self,key)

    def create(self, body):
        if not self.space and not self.published:
            raise RequestError(409, "请先发布当前科研库版本")
        fmt = required_text(body, "format")
        if fmt not in {"csv", "jsonl", "zip"}:
            raise RequestError(400, "仅支持 CSV、JSONL 和 ZIP")
        ds_id = required_text(body, "datasetId")
        if self.conn.execute("""SELECT 1 FROM work_batches
                WHERE tenant_id=? AND item_id=? AND step='dataset' AND archived=1""", (self.tid, ds_id)).fetchone():
            raise RequestError(409, "该科研数据集已归档，恢复后方可申请新的导出")
        purpose = required_text(body, "purpose", 4)
        hours = positive_int(body, "expiresInHours", 72)
        maximum = positive_int(body, "maxDownloads", 5)
        version = self.published_revision(ds_id)
        if not version or self.space and body.get("revision") != version:
            raise RequestError(409, "申请与当前发布版本不符，请刷新")
        if self.space:
            from app.version_release import artifact, load
            raw = artifact(*load(self,ds_id), fmt, self)
            ds = self.conn.execute("SELECT name,version_tag AS versionTag FROM research_datasets WHERE tenant_id=? AND dataset_id=?",
                                   (self.tid,ds_id)).fetchone()
        else:
            ds = self.check_dataset(ds_id)
            if self.oncology:
                raw = oncology_export.artifact(self, ds, fmt)
            else:
                raw, _, _ = export_dataset_artifact(self.db, self.tid, ds_id, fmt, detail=ds)
        if len(raw) > 128 * 1024 * 1024:
            raise RequestError(413, "单份导出文件上限 128 MiB，请缩小数据范围")
        file_hash = hashlib.sha256(raw).hexdigest()
        now = utc_now()
        eid = uuid.uuid4().hex
        self.conn.execute(
            """INSERT INTO controlled_exports (id,tenant_id,version,dataset_id,dataset_name,version_tag,
               format,purpose,requested_by,requested_by_name,status,created_at,expires_at,max_downloads,file_hash,artifact)
               VALUES (?,?,?,?,?,?,?,?,?,?,'PENDING_FIRST',?,?,?,?,?)""",
            (eid, self.tid, version, ds_id, ds["name"], ds["versionTag"], fmt, purpose,
             self.actor.id, self.actor.name, now.isoformat(), (now + dt.timedelta(hours=hours)).isoformat(),
             maximum, file_hash, raw),
        )
        self.audit("EXPORT_REQUEST", eid, {"datasetId": ds_id, "version": version,
                                          "format": fmt, "fileHash": file_hash, "schema": EXPORT_SCHEMA})
        return self._dto(self._find(eid))

    def expire(self):
        self.conn.execute(
            """UPDATE controlled_exports SET status='EXPIRED', artifact=NULL
               WHERE tenant_id=? AND expires_at<=? AND status IN ('PENDING_FIRST','PENDING_SECOND','APPROVED')""",
            (self.tid, utc_now().isoformat()),
        )

    def _find(self, eid):
        row = self.conn.execute("SELECT * FROM controlled_exports WHERE tenant_id=? AND id=?", (self.tid, eid)).fetchone()
        if not row:
            raise RequestError(404, "未找到导出申请")
        return row

    def current_export_ids(self):
        # Old approvals refer to immutable bytes, not to an equivalent re-rendered dataset.
        # Retain history and revocation, but never serve a pre-upgrade artifact.
        return {eid for eid, data in self.conn.execute(
            "SELECT target_biz_id,diff_summary_json FROM audit_chain "
            "WHERE tenant_id=? AND action_code='EXPORT_REQUEST'", (self.tid,))
            if json.loads(data).get("schema") == EXPORT_SCHEMA}

    def _dto(self, row, current=None):
        mine = self.actor.id == row["requested_by"]
        authorized = active(row) and self.published_revision(row["dataset_id"]) == row["version"]
        legacy = row["id"] not in (self.current_export_ids() if current is None else current)
        return {
            "id": row["id"], "datasetId": row["dataset_id"], "datasetName": row["dataset_name"],
            "versionTag": row["version_tag"], "version": row["version"], "format": row["format"],
            "purpose": row["purpose"], "requestedBy": row["requested_by"], "requestedByName": row["requested_by_name"],
            "status": row["status"], "firstReviewer": row["first_reviewer"], "secondReviewer": row["second_reviewer"],
            "reviewComments": json.loads(row["review_comments"]), "createdAt": row["created_at"],
            "expiresAt": row["expires_at"], "maxDownloads": row["max_downloads"],
            "downloadCount": row["download_count"], "fileHash": row["file_hash"],
            "legacyFormat": legacy,
            "canReview": authorized and not legacy and self.actor.reviewer and not mine
                         and self.actor.id != row["first_reviewer"] and row["status"].startswith("PENDING_"),
            "canDownload": authorized and not legacy and mine and row["status"] == "APPROVED"
                           and row["download_count"] < row["max_downloads"],
            "canRevoke": authorized and (mine or self.actor.reviewer),
        }

    def list_exports(self):
        self.expire()
        # 不把可能很大的二进制快照读进审批列表。
        rows = self.conn.execute(
            """SELECT id,version,dataset_id,dataset_name,version_tag,format,purpose,requested_by,requested_by_name,
               status,created_at,expires_at,max_downloads,download_count,file_hash,first_reviewer,second_reviewer,
               review_comments FROM controlled_exports WHERE tenant_id=? AND (? OR requested_by=?) ORDER BY created_at DESC""",
            (self.tid, self.actor.reviewer or bool(self.space and self.space["duty"] == "OWNER"), self.actor.id),
        )
        current = self.current_export_ids()
        return [self._dto(row, current) for row in rows]

    def act(self, eid, operation, body):
        self.expire()
        row = self._find(eid)
        dto = self._dto(row)
        if not active(row) or row["version"] != self.published_revision(row["dataset_id"]):
            raise RequestError(409, "授权已失效，请重新申请")
        if operation != "revoke" and dto["legacyFormat"]:
            raise RequestError(409, "旧版文件仅保留历史记录，请重新申请治理版导出")
        if operation == "download":
            if not dto["canDownload"]:
                raise RequestError(403, "仅申请人可在双人审批通过后、有效期与下载额度内下载")
            self.verify_export(row["dataset_id"])
            artifact = row["artifact"]
            if not artifact or hashlib.sha256(artifact).hexdigest() != row["file_hash"]:
                raise RequestError(409, "申请时的文件校验失败，请重新申请")
            # 同一个 BEGIN IMMEDIATE 内验证、扣除额度并审计，最后一次下载后释放文件。
            self.conn.execute(
                """UPDATE controlled_exports SET download_count=download_count+1,
                   artifact=CASE WHEN download_count+1>=max_downloads THEN NULL ELSE artifact END WHERE id=?""", (eid,)
            )
            self.audit("EXPORT_DOWNLOAD", eid, {"count": row["download_count"] + 1, "fileHash": row["file_hash"]})
            fmt = row["format"]
            mime = {"csv": "text/csv; charset=utf-8", "jsonl": "application/x-ndjson; charset=utf-8", "zip": "application/zip"}
            return artifact, f"research_{eid}.{fmt}", mime[fmt]
        if operation == "revoke":
            if not dto["canRevoke"]:
                raise RequestError(403, "需要申请人或审核权限")
            comment = required_text(body, "reason")
            status = "REVOKED"
        else:
            if not dto["canReview"]:
                raise RequestError(403, "仅允许两名不同的审核人员独立审核，申请人不能自审")
            comment = required_text(body, "comment")
            decision = body.get("decision")
            if decision not in ("APPROVE", "REJECT"):
                raise RequestError(400, "请选择批准或驳回")
            if decision == "APPROVE":
                self.verify_export(row["dataset_id"])
            first = row["status"] == "PENDING_FIRST"
            status = "REJECTED" if decision == "REJECT" else ("PENDING_SECOND" if first else "APPROVED")
            col = "first_reviewer" if first else "second_reviewer"
            self.conn.execute(f"UPDATE controlled_exports SET {col}=? WHERE id=?", (self.actor.id, eid))
        comments = dto["reviewComments"] + [f"{self.actor.name} · {comment}"]
        self.conn.execute(
            """UPDATE controlled_exports SET status=?,review_comments=?,
               artifact=CASE WHEN ? IN ('REVOKED','REJECTED') THEN NULL ELSE artifact END WHERE id=?""",
            (status, json.dumps(comments, ensure_ascii=False), status, eid),
        )
        self.audit("EXPORT_" + status, eid, {"comment": comment, "fileHash": row["file_hash"]})
        return self._dto(self._find(eid))
