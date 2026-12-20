"""协同工单：账号鉴权、状态机、证据快照、幂等与 WebSocket 推送。

沿用项目原有 SQLite 与本机文件布局，不引入外部服务。所有写操作通过
BEGIN IMMEDIATE 串行化，再结合 expected_version 与幂等键处理双端并发。
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import uuid
import zipfile

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from . import auth
from .ingest import inspect_img, scan as scan_data
from .store import DATA, FOLDERS, PICTURES, WORK, connect, dump, hashfile, name as safe_name, now, uid, under
from .store import event as legacy_event

router = APIRouter()

UPLOAD_DIR = WORK / "collab_uploads"
MAX_UPLOAD = 30 * 1024 * 1024

STATUS_LABELS = {
    "PENDING_DISPATCH": "待派单",
    "ASSIGNED": "待接单",
    "IN_PROGRESS": "处理中",
    "PENDING_REVIEW": "待复核",
    "REJECTED": "退回整改",
    "CLOSED": "已销号",
}
ACTION_LABELS = {
    "CREATE": "确认建单",
    "ASSIGN": "派单",
    "ACCEPT": "接单",
    "DECLINE": "拒单",
    "REASSIGN": "改派",
    "UNASSIGN": "撤回指派",
    "SUBMIT": "提交复核",
    "WITHDRAW": "撤回提交",
    "APPROVE_CLOSE": "复核销号",
    "REJECT": "退回整改",
    "REOPEN": "异常重开",
    "DELETE": "删除工单",
}
ACTIVE_STATUSES = ("ASSIGNED", "IN_PROGRESS", "REJECTED")

SURVEY_STATUS_LABELS = {
    "PENDING_DISPATCH": "待派单",
    "ASSIGNED": "待接单",
    "IN_PROGRESS": "采集中",
    "PENDING_REVIEW": "待验收",
    "REJECTED": "退回补采",
    "COMPLETED": "已入库",
}
SURVEY_ACTION_LABELS = {
    "CREATE": "新建采集任务",
    "ASSIGN": "指派飞手",
    "REASSIGN": "改派飞手",
    "UNASSIGN": "撤回指派",
    "ACCEPT": "接单采集",
    "DECLINE": "拒单",
    "UPLOAD": "上传采集文件",
    "DELETE_FILE": "移除草稿文件",
    "SUBMIT": "提交采集数据",
    "APPROVE": "验收并入库",
    "REJECT": "退回补采",
}
SURVEY_ACTIVE_STATUSES = ("ASSIGNED", "IN_PROGRESS", "REJECTED")
SURVEY_FOLDER_LABELS = {
    "images": "原始照片",
    "models": "三维模型",
    "geometry": "点云 / 几何",
    "kml": "KML / KMZ",
    "AT": "空三 / AT",
}
SURVEY_FOLDERS = {k.lower(): k for k in FOLDERS}
SURVEY_MODEL_EXTS = {
    ".obj", ".mtl", ".gltf", ".glb", ".ply", ".b3dm", ".i3dm", ".cmpt",
    ".pnts", ".json", ".bin", ".ktx2", ".basis", ".webp", ".dds", ".wasm", ".subtree",
}
SURVEY_CLOUD_EXTS = {".las", ".laz", ".xyz", ".csv", ".txt", ".e57"}
SURVEY_IMAGE_EXTS = PICTURES | {".bmp", ".gif"}
SURVEY_MAX_ZIP_ENTRIES = 4000
SURVEY_MAX_ZIP_BYTES = 3 * 1024 * 1024 * 1024
SURVEY_MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024
SURVEY_UPLOAD_CHUNK = 1024 * 1024


class ServiceError(Exception):
    def __init__(self, message: str, code: str = "BAD_REQUEST", status: int = 400, extra: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra or {}


class StrictBody(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, str_max_length=1000, extra="forbid")


class LoginBody(StrictBody):
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=200)
    device: str = Field(default="", max_length=200)


class ActionBody(StrictBody):
    action: str = Field(min_length=2, max_length=30)
    expected_version: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=100)
    payload: dict = Field(default_factory=dict)


class CandidateConfirmBody(StrictBody):
    idempotency_key: str = Field(min_length=8, max_length=100)
    description: str = Field(default="", max_length=800)
    severity: str = Field(default="普通", max_length=20)


class CandidateDismissBody(StrictBody):
    idempotency_key: str = Field(min_length=8, max_length=100)
    reason: str = Field(default="", max_length=300)


class IssuePilotBody(StrictBody):
    pilot_id: int = Field(ge=1)
    note: str = Field(default="", max_length=300)
    scope: str = Field(default="single", pattern=r"^(single|category|all)$")
    category: str = Field(default="", max_length=60)


class SurveyCreateBody(StrictBody):
    idempotency_key: str = Field(min_length=8, max_length=100)
    pit_id: str = Field(min_length=1, max_length=64)
    pit_title: str = Field(default="", max_length=70)
    region: str = Field(default="", max_length=100)
    owner: str = Field(default="", max_length=100)
    batch: str = Field(min_length=1, max_length=64)
    location: str = Field(min_length=1, max_length=300)
    task_types: list[str] = Field(default_factory=list, max_length=8)
    requirements: str = Field(default="", max_length=1000)
    due: str = Field(default="", max_length=30)
    pilot_id: int | None = Field(default=None, ge=1)


class SurveyActionBody(StrictBody):
    action: str = Field(min_length=2, max_length=30)
    expected_version: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=100)
    payload: dict = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# 表结构与初始化
# ---------------------------------------------------------------------------


def _init_collab_schema(db) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS collab_work_orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          code TEXT NOT NULL UNIQUE,
          pit TEXT NOT NULL,
          pit_title TEXT NOT NULL DEFAULT '',
          title TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '',
          label TEXT NOT NULL DEFAULT '',
          severity TEXT NOT NULL DEFAULT '普通',
          location TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL,
          version INTEGER NOT NULL DEFAULT 1,
          assignee_id INTEGER REFERENCES collab_users(id),
          active_assignment_id INTEGER,
          source_image_id TEXT,
          source_box_id INTEGER,
          source_issue_id INTEGER,
          current_submission_id INTEGER,
          created_by INTEGER REFERENCES collab_users(id),
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          closed_at TEXT,
          closed_by INTEGER
        );
        CREATE TABLE IF NOT EXISTS collab_assignments(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id INTEGER NOT NULL REFERENCES collab_work_orders(id),
          pilot_id INTEGER NOT NULL REFERENCES collab_users(id),
          assigned_by INTEGER REFERENCES collab_users(id),
          assigned_at TEXT NOT NULL,
          accepted_at TEXT,
          revoked_at TEXT,
          revoke_reason TEXT NOT NULL DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_collab_active_assignment
          ON collab_assignments(order_id) WHERE revoked_at IS NULL;

        CREATE TABLE IF NOT EXISTS collab_submissions(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id INTEGER NOT NULL REFERENCES collab_work_orders(id),
          attempt_no INTEGER NOT NULL,
          assignment_id INTEGER NOT NULL,
          submitted_by INTEGER NOT NULL REFERENCES collab_users(id),
          note TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL,
          submitted_at TEXT NOT NULL,
          reviewed_by INTEGER,
          reviewed_at TEXT,
          review_comment TEXT NOT NULL DEFAULT '',
          UNIQUE(order_id, attempt_no)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_collab_pending_submission
          ON collab_submissions(order_id) WHERE status='PENDING_REVIEW';

        CREATE TABLE IF NOT EXISTS collab_evidence(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id INTEGER NOT NULL REFERENCES collab_work_orders(id),
          assignment_id INTEGER NOT NULL REFERENCES collab_assignments(id),
          submission_id INTEGER REFERENCES collab_submissions(id),
          phase TEXT NOT NULL DEFAULT 'AFTER',
          asset_id TEXT NOT NULL,
          stored_name TEXT NOT NULL,
          original_name TEXT NOT NULL DEFAULT '',
          mime TEXT NOT NULL DEFAULT 'image/jpeg',
          size INTEGER NOT NULL DEFAULT 0,
          sha256 TEXT NOT NULL,
          width INTEGER,
          height INTEGER,
          captured_at TEXT NOT NULL DEFAULT '',
          client_captured_at TEXT NOT NULL DEFAULT '',
          client_uuid TEXT,
          lat REAL,
          lng REAL,
          uploaded_by INTEGER NOT NULL REFERENCES collab_users(id),
          created_at TEXT NOT NULL,
          deleted_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_collab_evidence_client
          ON collab_evidence(client_uuid) WHERE client_uuid IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_collab_evidence_order ON collab_evidence(order_id);
        CREATE INDEX IF NOT EXISTS idx_collab_evidence_assignment ON collab_evidence(assignment_id);

        CREATE TABLE IF NOT EXISTS collab_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          order_id INTEGER NOT NULL REFERENCES collab_work_orders(id),
          version INTEGER NOT NULL,
          event_type TEXT NOT NULL,
          actor_id INTEGER REFERENCES collab_users(id),
          note TEXT NOT NULL DEFAULT '',
          payload TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_collab_events_order ON collab_events(order_id, id);

        CREATE TABLE IF NOT EXISTS collab_candidate_decisions(
          box_id INTEGER PRIMARY KEY,
          decision TEXT NOT NULL CHECK(decision IN ('CONFIRMED','DISMISSED')),
          order_id INTEGER,
          actor_id INTEGER,
          reason TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS collab_idempotency(
          user_id INTEGER NOT NULL,
          endpoint TEXT NOT NULL,
          key TEXT NOT NULL,
          request_hash TEXT NOT NULL,
          status INTEGER NOT NULL,
          response TEXT NOT NULL,
          created_at TEXT NOT NULL,
          PRIMARY KEY(user_id, endpoint, key)
        );

        CREATE TABLE IF NOT EXISTS collab_survey_tasks(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          code TEXT NOT NULL UNIQUE,
          pit TEXT NOT NULL,
          pit_title TEXT NOT NULL DEFAULT '',
          region TEXT NOT NULL DEFAULT '',
          batch TEXT NOT NULL,
          mission_id TEXT NOT NULL DEFAULT '',
          location TEXT NOT NULL DEFAULT '',
          task_types TEXT NOT NULL DEFAULT '[]',
          requirements TEXT NOT NULL DEFAULT '',
          due TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL,
          version INTEGER NOT NULL DEFAULT 1,
          assignee_id INTEGER REFERENCES collab_users(id),
          created_by INTEGER REFERENCES collab_users(id),
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          submitted_at TEXT,
          reviewed_at TEXT,
          reviewed_by INTEGER REFERENCES collab_users(id),
          review_comment TEXT NOT NULL DEFAULT '',
          closed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_collab_survey_assignee ON collab_survey_tasks(assignee_id, status);

        CREATE TABLE IF NOT EXISTS collab_survey_staging(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id INTEGER NOT NULL REFERENCES collab_survey_tasks(id),
          category TEXT NOT NULL,
          rel_path TEXT NOT NULL,
          original_name TEXT NOT NULL DEFAULT '',
          size INTEGER NOT NULL DEFAULT 0,
          sha256 TEXT NOT NULL DEFAULT '',
          uploaded_by INTEGER REFERENCES collab_users(id),
          created_at TEXT NOT NULL,
          UNIQUE(task_id, category, rel_path)
        );
        CREATE INDEX IF NOT EXISTS idx_collab_survey_staging_task ON collab_survey_staging(task_id);

        CREATE TABLE IF NOT EXISTS collab_survey_files(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id INTEGER NOT NULL REFERENCES collab_survey_tasks(id),
          submission_no INTEGER NOT NULL DEFAULT 1,
          category TEXT NOT NULL,
          rel_path TEXT NOT NULL,
          original_name TEXT NOT NULL DEFAULT '',
          size INTEGER NOT NULL DEFAULT 0,
          sha256 TEXT NOT NULL DEFAULT '',
          uploaded_by INTEGER REFERENCES collab_users(id),
          created_at TEXT NOT NULL,
          UNIQUE(task_id, submission_no, category, rel_path)
        );
        CREATE INDEX IF NOT EXISTS idx_collab_survey_files_task ON collab_survey_files(task_id, submission_no);

        CREATE TABLE IF NOT EXISTS collab_survey_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id INTEGER NOT NULL REFERENCES collab_survey_tasks(id),
          version INTEGER NOT NULL,
          event_type TEXT NOT NULL,
          actor_id INTEGER REFERENCES collab_users(id),
          note TEXT NOT NULL DEFAULT '',
          payload TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_collab_survey_events_task ON collab_survey_events(task_id, id);
        """
    )


def _next_code(db) -> str:
    from datetime import datetime

    prefix = "WO-" + datetime.now().strftime("%Y%m%d") + "-"
    codes = [r["code"] for r in db.execute("SELECT code FROM collab_work_orders WHERE code LIKE ?", (prefix + "%",))]
    numbers = [int(c.rsplit("-", 1)[-1]) for c in codes if c.rsplit("-", 1)[-1].isdigit()]
    return f"{prefix}{max(numbers, default=0) + 1:03d}"


def _location_text(raw: str | None, fallback: str) -> str:
    if not raw:
        return fallback
    try:
        data = json.loads(raw)
        xyz = data.get("xyz") if isinstance(data, dict) else None
        if isinstance(xyz, (list, tuple)) and len(xyz) == 3:
            return f"{fallback} · 模型点位 ({float(xyz[0]):.2f}, {float(xyz[1]):.2f}, {float(xyz[2]):.2f})"
    except (ValueError, TypeError):
        pass
    return fallback


def _cleanup_location(db, row: dict, before: dict | None) -> dict:
    """整理飞手到场需要的清理点位置：天坑/区域、模型坐标、初查影像与标注框。"""
    pit = db.execute("SELECT * FROM pits WHERE id=?", (row["pit"],)).fetchone()
    raw = None
    issue_id = row.get("source_issue_id")
    if issue_id:
        issue = db.execute("SELECT point FROM issues WHERE id=?", (issue_id,)).fetchone()
        raw = issue["point"] if issue else None
    if not raw and row.get("source_box_id"):
        box = db.execute("SELECT issue FROM boxes WHERE id=?", (row["source_box_id"],)).fetchone()
        if box and box["issue"]:
            issue = db.execute("SELECT point FROM issues WHERE id=?", (box["issue"],)).fetchone()
            raw = issue["point"] if issue else None
    coords = None
    model = ""
    kind = ""
    if raw:
        try:
            data = json.loads(raw)
            xyz = data.get("xyz") if isinstance(data, dict) else None
            if isinstance(xyz, (list, tuple)) and len(xyz) == 3:
                coords = {"x": round(float(xyz[0]), 2), "y": round(float(xyz[1]), 2), "z": round(float(xyz[2]), 2)}
                model = str(data.get("model") or "")
                kind = str(data.get("kind") or "")
        except (ValueError, TypeError):
            coords = None
    path = str((before or {}).get("path") or "")
    return {
        "pit": row["pit"],
        "pit_title": row["pit_title"],
        "region": (pit["region"] if pit else "") or "",
        "label": row["label"] or "疑似固废",
        "coordinates": coords,
        "coordinate_text": (
            f"X {coords['x']:+.2f} m · Y {coords['y']:+.2f} m · Z {coords['z']:+.2f} m" if coords else ""
        ),
        "model": model,
        "kind": kind,
        "batch": (before or {}).get("batch") or "",
        "image_name": os.path.basename(path) if path else "",
        "image_path": path,
        "image_url": (before or {}).get("url") or "",
        "has_point": bool(coords),
    }


def _create_order_for_issue(db, issue: dict, actor_id: int) -> dict:
    """为原有处置工单生成一张待派单的协同工单，供飞手端接手处理。"""
    box = db.execute("SELECT * FROM boxes WHERE issue=? ORDER BY id LIMIT 1", (issue["id"],)).fetchone()
    if not box:
        box = db.execute(
            """SELECT b.* FROM boxes b JOIN images i ON i.id=b.image JOIN missions m ON m.id=i.mid
               WHERE m.pit=? AND i.active=1 ORDER BY b.id LIMIT 1""",
            (issue["pit"],),
        ).fetchone()
    pit = db.execute("SELECT * FROM pits WHERE id=?", (issue["pit"],)).fetchone()
    pit_title = pit["title"] if pit else issue["pit"]
    stamp = now()
    code = _next_code(db)
    cur = db.execute(
        """INSERT INTO collab_work_orders(code,pit,pit_title,title,description,label,severity,location,status,version,
           assignee_id,active_assignment_id,source_image_id,source_box_id,source_issue_id,current_submission_id,
           created_by,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,'PENDING_DISPATCH',1,NULL,NULL,?,?,?,NULL,?,?,?)""",
        (
            code,
            issue["pit"],
            pit_title,
            f"{pit_title} · {issue['label'] or '疑似固废'}",
            "由处置工单派单生成的协同处置任务，请现场核实、清理并回传清理后照片。",
            issue["label"] or "疑似固废",
            "普通",
            _location_text(issue["point"], pit_title),
            box["image"] if box else None,
            box["id"] if box else None,
            issue["id"],
            actor_id,
            stamp,
            stamp,
        ),
    )
    oid = cur.lastrowid
    _add_event(
        db,
        oid,
        1,
        "CREATE",
        actor_id,
        "由管理员在处置工单中派单生成协同工单",
        {"source": "legacy_issue_dispatch", "issue_id": issue["id"], "box_id": box["id"] if box else None},
        stamp,
    )
    return _order_row(db, oid)


def _seed_demo_order(db) -> None:
    """首次启用协同时，从演示确认问题生成一张待派单，方便直接演示。"""
    if db.execute("SELECT 1 FROM collab_work_orders LIMIT 1").fetchone():
        return
    admin = db.execute("SELECT * FROM collab_users WHERE username='admin'").fetchone()
    if not admin:
        return
    issue = db.execute(
        "SELECT * FROM issues WHERE pit='DEMO' ORDER BY CASE WHEN state='待处置' THEN 0 ELSE 1 END, id LIMIT 1"
    ).fetchone()
    if not issue:
        return
    box = db.execute("SELECT * FROM boxes WHERE issue=? ORDER BY id LIMIT 1", (issue["id"],)).fetchone()
    if not box:
        box = db.execute(
            """SELECT b.* FROM boxes b JOIN images i ON i.id=b.image JOIN missions m ON m.id=i.mid
               WHERE m.pit=? AND i.active=1 ORDER BY b.id LIMIT 1""",
            (issue["pit"],),
        ).fetchone()
    pit = db.execute("SELECT * FROM pits WHERE id=?", (issue["pit"],)).fetchone()
    pit_title = pit["title"] if pit else issue["pit"]
    stamp = now()
    code = _next_code(db)
    cur = db.execute(
        """INSERT INTO collab_work_orders(code,pit,pit_title,title,description,label,severity,location,status,version,
           assignee_id,active_assignment_id,source_image_id,source_box_id,source_issue_id,current_submission_id,
           created_by,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?,'PENDING_DISPATCH',1,NULL,NULL,?,?,?,NULL,?,?,?)""",
        (
            code,
            issue["pit"],
            pit_title,
            f"{pit_title} · {issue['label']}",
            "人工复核确认的疑似固废点，等待管理员派单并完成现场清理。",
            issue["label"] or "疑似固废",
            "普通",
            _location_text(issue["point"], pit_title),
            box["image"] if box else None,
            box["id"] if box else None,
            issue["id"],
            admin["id"],
            stamp,
            stamp,
        ),
    )
    oid = cur.lastrowid
    _add_event(
        db,
        oid,
        1,
        "CREATE",
        admin["id"],
        "由已确认的演示问题生成协同工单",
        {"source": "legacy_issue", "issue_id": issue["id"], "box_id": box["id"] if box else None},
        stamp,
    )


def init_collab() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    with connect(True) as db:
        auth.init_schema(db)
        auth.seed_users(db)
        _init_collab_schema(db)
        _seed_demo_order(db)


# ---------------------------------------------------------------------------
# 通用读取模型
# ---------------------------------------------------------------------------


def _order_row(db, oid: int):
    row = db.execute("SELECT * FROM collab_work_orders WHERE id=?", (oid,)).fetchone()
    return dict(row) if row else None


def _user_by_id(db, uid):
    if not uid:
        return None
    row = db.execute("SELECT * FROM collab_users WHERE id=?", (uid,)).fetchone()
    return dict(row) if row else None


def _user_brief(row):
    if not row:
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "role_label": auth.ROLE_LABELS.get(row["role"], row["role"]),
    }


def _actor(user) -> dict:
    return {"id": user["id"], "display_name": user["display_name"], "role": user["role"]}


def _can_view(row, user) -> bool:
    return bool(row) and (user["role"] == "admin" or row["assignee_id"] == user["id"])


def _active_assignment(db, oid: int):
    row = db.execute(
        "SELECT * FROM collab_assignments WHERE order_id=? AND revoked_at IS NULL ORDER BY id DESC LIMIT 1",
        (oid,),
    ).fetchone()
    return dict(row) if row else None


def _before_payload(db, image_id, box_id=None, label="", reason=""):
    if not image_id:
        return None
    img = db.execute(
        """SELECT i.*, m.batch, m.pit, COALESCE(p.title,m.pit) AS pit_title
           FROM images i JOIN missions m ON m.id=i.mid LEFT JOIN pits p ON p.id=m.pit
           WHERE i.id=?""",
        (image_id,),
    ).fetchone()
    if not img:
        return None
    b = None
    if box_id:
        b = db.execute("SELECT * FROM boxes WHERE id=?", (box_id,)).fetchone()
    bbox = None
    if b and b["bbox"]:
        try:
            bbox = json.loads(b["bbox"])
        except (ValueError, TypeError):
            bbox = None
    return {
        "image_id": image_id,
        "url": f"/api/img/{image_id}?size=1200",
        "w": img["w"],
        "h": img["h"],
        "path": img["path"],
        "batch": img["batch"],
        "pit": img["pit"],
        "pit_title": img["pit_title"],
        "label": (b["label"] if b else label) or label or "",
        "reason": (b["reason"] if b else reason) or "",
        "bbox": bbox,
        "active": bool(img["active"]),
    }


def _draft_count(db, row) -> int:
    aid = row["active_assignment_id"]
    if not aid:
        return 0
    return db.execute(
        "SELECT COUNT(*) FROM collab_evidence WHERE order_id=? AND assignment_id=? AND submission_id IS NULL AND deleted_at IS NULL",
        (row["id"], aid),
    ).fetchone()[0]


def _latest_submission(db, oid: int):
    r = db.execute(
        "SELECT id,attempt_no,status,note,submitted_at,review_comment,reviewed_at FROM collab_submissions WHERE order_id=? ORDER BY attempt_no DESC LIMIT 1",
        (oid,),
    ).fetchone()
    if not r:
        return None
    return {
        "id": r["id"],
        "attempt_no": r["attempt_no"],
        "status": r["status"],
        "note": r["note"],
        "submitted_at": r["submitted_at"],
        "review_comment": r["review_comment"],
        "reviewed_at": r["reviewed_at"],
    }


def available_actions(row, user) -> list[str]:
    if not row or not user:
        return []
    st = row["status"]
    role = user["role"]
    assigned = row["assignee_id"] == user["id"] and bool(row["active_assignment_id"])
    acts: list[str] = []
    if role == "admin":
        if st == "PENDING_DISPATCH":
            acts = ["ASSIGN"]
        elif st == "ASSIGNED":
            acts = ["REASSIGN", "UNASSIGN"]
        elif st == "IN_PROGRESS":
            acts = ["REASSIGN"]
        elif st == "PENDING_REVIEW":
            acts = ["APPROVE_CLOSE", "REJECT"]
        elif st == "REJECTED":
            acts = ["REASSIGN"]
        elif st == "CLOSED":
            acts = ["REOPEN"]
    elif role == "pilot" and assigned:
        if st == "ASSIGNED":
            acts = ["ACCEPT", "DECLINE"]
        elif st in ("IN_PROGRESS", "REJECTED"):
            acts = ["SUBMIT"]
        elif st == "PENDING_REVIEW":
            acts = ["WITHDRAW"]
    return acts


def _order_summary(db, row, user) -> dict:
    assignee = _user_by_id(db, row["assignee_id"])
    creator = _user_by_id(db, row["created_by"])
    closer = _user_by_id(db, row["closed_by"])
    before = _before_payload(db, row["source_image_id"], row["source_box_id"], row["label"])
    return {
        "id": row["id"],
        "code": row["code"],
        "pit": row["pit"],
        "pit_title": row["pit_title"],
        "title": row["title"],
        "description": row["description"],
        "label": row["label"],
        "severity": row["severity"],
        "location": row["location"],
        "status": row["status"],
        "status_label": STATUS_LABELS.get(row["status"], row["status"]),
        "version": row["version"],
        "before": before,
        "assignee": _user_brief(assignee),
        "active_assignment_id": row["active_assignment_id"],
        "source_box_id": row["source_box_id"],
        "source_issue_id": row["source_issue_id"],
        "created_by": _user_brief(creator),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "closed_at": row["closed_at"],
        "closed_by": _user_brief(closer),
        "draft_count": _draft_count(db, row),
        "latest_submission": _latest_submission(db, row["id"]),
        "available_actions": available_actions(row, user),
    }


def _evidence_dto(e, uploaded_by_name: str = "") -> dict:
    return {
        "id": e["id"],
        "phase": e["phase"],
        "asset_id": e["asset_id"],
        "original_name": e["original_name"],
        "mime": e["mime"],
        "size": e["size"],
        "sha256": e["sha256"],
        "width": e["width"],
        "height": e["height"],
        "captured_at": e["captured_at"],
        "client_captured_at": e["client_captured_at"],
        "uploaded_by": e["uploaded_by"],
        "uploaded_by_name": uploaded_by_name,
        "created_at": e["created_at"],
        "lat": e["lat"],
        "lng": e["lng"],
        "url": f"/api/collab/evidence/{e['id']}/file",
    }


def _events(db, oid: int, after_id: int = 0) -> list[dict]:
    result = []
    for r in db.execute(
        """SELECT e.*, u.display_name AS actor_name, u.role AS actor_role
           FROM collab_events e LEFT JOIN collab_users u ON u.id=e.actor_id
           WHERE e.order_id=? AND e.id>? ORDER BY e.id""",
        (oid, after_id),
    ):
        try:
            payload = json.loads(r["payload"] or "{}")
        except (ValueError, TypeError):
            payload = {}
        result.append(
            {
                "id": r["id"],
                "version": r["version"],
                "event_type": r["event_type"],
                "action": r["event_type"],
                "action_label": ACTION_LABELS.get(r["event_type"], r["event_type"]),
                "actor": {
                    "id": r["actor_id"],
                    "display_name": r["actor_name"] or "系统",
                    "role": r["actor_role"] or "",
                },
                "note": r["note"],
                "payload": payload,
                "created_at": r["created_at"],
            }
        )
    return result


def _submission_dto(db, s) -> dict:
    submitter = _user_by_id(db, s["submitted_by"])
    reviewer = _user_by_id(db, s["reviewed_by"])
    evidence = []
    for r in db.execute(
        """SELECT e.*, u.display_name AS uploaded_by_name
           FROM collab_evidence e LEFT JOIN collab_users u ON u.id=e.uploaded_by
           WHERE e.submission_id=? AND e.deleted_at IS NULL ORDER BY e.id""",
        (s["id"],),
    ):
        evidence.append(_evidence_dto(dict(r), r["uploaded_by_name"] or ""))
    return {
        "id": s["id"],
        "attempt_no": s["attempt_no"],
        "assignment_id": s["assignment_id"],
        "status": s["status"],
        "note": s["note"],
        "submitted_by": _user_brief(submitter),
        "submitted_at": s["submitted_at"],
        "reviewed_by": _user_brief(reviewer),
        "reviewed_at": s["reviewed_at"],
        "review_comment": s["review_comment"],
        "evidence": evidence,
    }


def order_detail(db, oid: int, user, enforce_scope: bool = True) -> dict:
    row = _order_row(db, oid)
    if not row:
        raise ServiceError("工单不存在", "NOT_FOUND", 404)
    if enforce_scope and not _can_view(row, user):
        raise ServiceError("无权查看该工单", "FORBIDDEN", 403)
    detail = _order_summary(db, row, user)
    subs = [
        _submission_dto(db, dict(s))
        for s in db.execute("SELECT * FROM collab_submissions WHERE order_id=? ORDER BY attempt_no", (oid,))
    ]
    drafts = []
    if user["role"] == "pilot" and row["assignee_id"] == user["id"] and row["active_assignment_id"]:
        for r in db.execute(
            """SELECT e.*, u.display_name AS uploaded_by_name
               FROM collab_evidence e LEFT JOIN collab_users u ON u.id=e.uploaded_by
               WHERE e.order_id=? AND e.assignment_id=? AND e.submission_id IS NULL AND e.deleted_at IS NULL
               ORDER BY e.id""",
            (oid, row["active_assignment_id"]),
        ):
            drafts.append(_evidence_dto(dict(r), r["uploaded_by_name"] or ""))
    dispatch_event = db.execute(
        """SELECT e.note, e.created_at, u.display_name AS actor_name
           FROM collab_events e LEFT JOIN collab_users u ON u.id=e.actor_id
           WHERE e.order_id=? AND e.event_type IN ('ASSIGN','REASSIGN')
           ORDER BY e.id DESC LIMIT 1""",
        (oid,),
    ).fetchone()
    detail.update(
        {
            "submissions": subs,
            "draft_evidence": drafts,
            "events": _events(db, oid),
            "cleanup_location": _cleanup_location(db, row, detail.get("before")),
            "dispatch_note": (dispatch_event["note"] if dispatch_event else "") or "",
            "dispatched_by": (dispatch_event["actor_name"] if dispatch_event else "") or "",
            "dispatched_at": (dispatch_event["created_at"] if dispatch_event else "") or "",
        }
    )
    return detail


def _stale(db, row, user, message: str) -> ServiceError:
    current = None
    if _can_view(row, user):
        try:
            current = order_detail(db, row["id"], user)
        except ServiceError:
            current = None
    return ServiceError(message, "STALE_STATE", 409, {"current": current})


# ---------------------------------------------------------------------------
# 幂等
# ---------------------------------------------------------------------------


def _request_hash(obj) -> str:
    import hashlib

    return hashlib.sha256(dump(obj).encode("utf-8")).hexdigest()


def _idem_lookup(db, user_id: int, endpoint: str, key: str, request_hash: str | None = None):
    row = db.execute(
        "SELECT * FROM collab_idempotency WHERE user_id=? AND endpoint=? AND key=?",
        (user_id, endpoint, key),
    ).fetchone()
    if not row:
        return None
    if request_hash is not None and row["request_hash"] != request_hash:
        raise ServiceError("该幂等键已用于不同的请求内容", "IDEMPOTENCY_MISMATCH", 409)
    return json.loads(row["response"])


def _idem_store(db, user_id: int, endpoint: str, key: str, request_hash: str, status: int, response) -> None:
    db.execute(
        "INSERT INTO collab_idempotency(user_id,endpoint,key,request_hash,status,response,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (user_id, endpoint, key, request_hash, status, dump(response), now()),
    )


# ---------------------------------------------------------------------------
# 事件写入
# ---------------------------------------------------------------------------


def _add_event(db, oid: int, version: int, event_type: str, actor_id: int, note: str, payload: dict, stamp: str | None = None) -> int:
    stamp = stamp or now()
    cur = db.execute(
        "INSERT INTO collab_events(order_id,version,event_type,actor_id,note,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        (oid, version, event_type, actor_id, note or "", dump(payload or {}), stamp),
    )
    return cur.lastrowid


def _sync_issue_after_collab(
    db, row: dict, action: str, user, note: str = "", extra: dict | None = None, stamp: str | None = None
) -> None:
    """把协同工单的关键节点同步回原「处置工单」，让旧工作台也能看到飞手办理进度。"""
    iid = row.get("source_issue_id")
    if not iid:
        return
    issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
    if not issue:
        return
    stamp = stamp or now()
    payload = {"via": "collab", "order_id": row["id"], "order_code": row["code"], **(extra or {})}
    actor = user["display_name"]
    if action == "ASSIGN":
        updates: list[str] = []
        params: list = []
        if not issue["owner"]:
            pit = db.execute("SELECT owner FROM pits WHERE id=?", (issue["pit"],)).fetchone()
            owner = (pit["owner"] if pit and pit["owner"] else "未指定责任单位")
            updates.append("owner=?")
            params.append(owner)
            payload["owner"] = owner
        if not issue["due"]:
            from datetime import date, timedelta

            due = (date.today() + timedelta(days=7)).isoformat()
            updates.append("due=?")
            params.append(due)
            payload["due"] = due
        if updates:
            db.execute(
                f"UPDATE issues SET {', '.join(updates)}, updated=? WHERE id=?", (*params, stamp, iid)
            )
        legacy_event(db, iid, "派单飞手", actor, note, payload)
    elif action == "REASSIGN":
        legacy_event(db, iid, "改派飞手", actor, note, payload)
    elif action == "ACCEPT":
        legacy_event(db, iid, "飞手接单", actor, "", payload)
    elif action == "DECLINE":
        legacy_event(db, iid, "飞手拒单", actor, note, payload)
    elif action == "UNASSIGN":
        legacy_event(db, iid, "撤回指派", actor, note, payload)
    elif action == "SUBMIT":
        db.execute("UPDATE issues SET state='待复查', updated=? WHERE id=?", (stamp, iid))
        legacy_event(db, iid, "提交处置", actor, note or "飞手已上传清理后照片并提交复核", payload)
    elif action == "WITHDRAW":
        db.execute("UPDATE issues SET state='待处置', updated=? WHERE id=?", (stamp, iid))
        legacy_event(db, iid, "飞手撤回提交", actor, note, payload)
    elif action == "APPROVE_CLOSE":
        db.execute("UPDATE issues SET state='已销号', updated=? WHERE id=?", (stamp, iid))
        legacy_event(db, iid, "通过", actor, note, payload)
    elif action == "REJECT":
        db.execute("UPDATE issues SET state='待处置', updated=? WHERE id=?", (stamp, iid))
        legacy_event(db, iid, "退回", actor, note, payload)
    elif action == "REOPEN":
        db.execute("UPDATE issues SET state='待处置', updated=? WHERE id=?", (stamp, iid))
        legacy_event(db, iid, "工单重开", actor, note, payload)


# ---------------------------------------------------------------------------
# 认证接口
# ---------------------------------------------------------------------------


@router.post("/api/auth/login")
def login(body: LoginBody, response: Response):
    with connect(True) as db:
        user = auth.authenticate(db, body.username, body.password)
        if not user:
            raise ServiceError("账号或密码不正确", "BAD_CREDENTIALS", 401)
        token, _expires = auth.create_session(db, user["id"], body.device)
    response.set_cookie(
        auth.COOKIE_NAME,
        token,
        max_age=auth.SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"user": auth.public_user(user), "token": token}


@router.post("/api/auth/logout")
def logout(request: Request, response: Response):
    auth.revoke_token(auth.token_from_request(request))
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/api/auth/me")
def me(user=Depends(auth.require_user)):
    return {"user": auth.public_user(user)}


@router.get("/api/auth/demo-accounts")
def demo_accounts():
    return {"accounts": auth.demo_accounts()}


# ---------------------------------------------------------------------------
# 在线连接
# ---------------------------------------------------------------------------


class ConnectionManager:
    def __init__(self):
        self._connections: dict[int, set[WebSocket]] = {}
        self._lock = None

    def _get_lock(self):
        if self._lock is None:
            import asyncio

            self._lock = asyncio.Lock()
        return self._lock

    def online_user_ids(self) -> list[int]:
        return sorted(uid for uid, conns in self._connections.items() if conns)

    async def _broadcast_locked(self, message: dict) -> None:
        dead: list[tuple[int, WebSocket]] = []
        for uid, conns in list(self._connections.items()):
            for ws in list(conns):
                try:
                    await ws.send_json(message)
                except Exception:
                    dead.append((uid, ws))
        for uid, ws in dead:
            self._connections.get(uid, set()).discard(ws)

    async def broadcast(self, message: dict) -> None:
        async with self._get_lock():
            await self._broadcast_locked(message)

    async def connect(self, user, ws: WebSocket) -> None:
        await ws.accept()
        async with self._get_lock():
            self._connections.setdefault(user["id"], set()).add(ws)
            await self._broadcast_locked(
                {"type": "presence.changed", "online_user_ids": self.online_user_ids()}
            )

    async def disconnect(self, user, ws: WebSocket) -> None:
        async with self._get_lock():
            self._connections.get(user["id"], set()).discard(ws)
            if not self._connections.get(user["id"]):
                self._connections.pop(user["id"], None)
            await self._broadcast_locked(
                {"type": "presence.changed", "online_user_ids": self.online_user_ids()}
            )


manager = ConnectionManager()


@router.websocket("/ws/collab")
async def collab_socket(websocket: WebSocket):
    token = websocket.query_params.get("token") or websocket.cookies.get(auth.COOKIE_NAME)
    user = auth.user_from_token(token)
    if not user:
        await websocket.close(code=4401)
        return
    await manager.connect(user, websocket)
    try:
        await websocket.send_json(
            {
                "type": "ready",
                "user": auth.public_user(user),
                "online_user_ids": manager.online_user_ids(),
            }
        )
        while True:
            text = await websocket.receive_text()
            if text == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        await manager.disconnect(user, websocket)


# ---------------------------------------------------------------------------
# 概览、候选点与飞手
# ---------------------------------------------------------------------------


CANDIDATE_SQL = """
SELECT b.id AS box_id, b.image AS image_id, b.label, b.bbox, b.reason, b.source, b.created,
       i.path, i.w, i.h, m.id AS mid, m.batch, m.pit, COALESCE(p.title, m.pit) AS pit_title
FROM boxes b
JOIN images i ON i.id=b.image
JOIN missions m ON m.id=i.mid
LEFT JOIN pits p ON p.id=m.pit
WHERE b.state='待复核' AND b.issue IS NULL AND i.active=1 AND m.active=1
  AND NOT EXISTS (SELECT 1 FROM collab_candidate_decisions d WHERE d.box_id=b.id)
ORDER BY b.id DESC LIMIT ?
"""


def _candidate_dto(r) -> dict:
    try:
        bbox = json.loads(r["bbox"]) if r["bbox"] else None
    except (ValueError, TypeError):
        bbox = None
    return {
        "box_id": r["box_id"],
        "image_id": r["image_id"],
        "label": r["label"],
        "reason": r["reason"] or "",
        "source": r["source"] or "",
        "created": r["created"] or "",
        "before": {
            "image_id": r["image_id"],
            "url": f"/api/img/{r['image_id']}?size=1000",
            "w": r["w"],
            "h": r["h"],
            "path": r["path"],
            "batch": r["batch"],
            "pit": r["pit"],
            "pit_title": r["pit_title"],
            "label": r["label"],
            "reason": r["reason"] or "",
            "bbox": bbox,
            "active": True,
        },
    }


def linked_orders_by_issue(db, issue_ids: list[int]) -> dict[int, dict]:
    """按原处置工单编号返回其关联的协同工单与飞手状态。"""
    ids = [int(i) for i in issue_ids if i is not None]
    if not ids or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_work_orders'"
    ).fetchone():
        return {}
    marks = ",".join("?" for _ in ids)
    result: dict[int, dict] = {}
    for r in db.execute(
        f"""SELECT w.id,w.code,w.status,w.version,w.assignee_id,w.source_issue_id,w.current_submission_id,
                   u.display_name AS pilot_name
            FROM collab_work_orders w LEFT JOIN collab_users u ON u.id=w.assignee_id
            WHERE w.source_issue_id IN ({marks}) ORDER BY w.id""",
        ids,
    ):
        latest_submission = _latest_submission(db, r["id"])
        if latest_submission:
            sub_row = db.execute(
                "SELECT * FROM collab_submissions WHERE id=? AND order_id=?",
                (latest_submission["id"], r["id"]),
            ).fetchone()
            if sub_row:
                evidence = []
                for e in db.execute(
                    "SELECT * FROM collab_evidence WHERE submission_id=? AND deleted_at IS NULL ORDER BY id",
                    (sub_row["id"],),
                ):
                    evidence.append(_evidence_dto(dict(e), r["pilot_name"] or ""))
                latest_submission["evidence"] = evidence
            else:
                latest_submission["evidence"] = []
        result[r["source_issue_id"]] = {
            "id": r["id"],
            "code": r["code"],
            "status": r["status"],
            "status_label": STATUS_LABELS.get(r["status"], r["status"]),
            "version": r["version"],
            "pilot_id": r["assignee_id"],
            "pilot_name": r["pilot_name"] or "",
            "current_submission_id": r["current_submission_id"],
            "latest_submission": latest_submission,
        }
    return result


def list_pilots_for_dispatch() -> list[dict]:
    online = set(manager.online_user_ids())
    with connect() as db:
        return _pilots_view(db, online)


def _pilots_view(db, online: set[int]) -> list[dict]:
    result = []
    for u in db.execute("SELECT * FROM collab_users WHERE role='pilot' AND active=1 ORDER BY id"):
        active = [
            dict(r)
            for r in db.execute(
                "SELECT id,code,status,title FROM collab_work_orders WHERE assignee_id=? AND status IN ('ASSIGNED','IN_PROGRESS','REJECTED') ORDER BY updated_at DESC",
                (u["id"],),
            )
        ]
        result.append(
            {
                "id": u["id"],
                "username": u["username"],
                "display_name": u["display_name"],
                "online": u["id"] in online,
                "active_count": len(active),
                "active_orders": [
                    {"id": a["id"], "code": a["code"], "status": a["status"], "status_label": STATUS_LABELS.get(a["status"], a["status"]), "title": a["title"]}
                    for a in active
                ],
            }
        )
    return result


@router.get("/api/collab/overview")
def overview(user=Depends(auth.require_user)):
    online = set(manager.online_user_ids())
    with connect() as db:
        if user["role"] == "admin":
            order_rows = [dict(r) for r in db.execute("SELECT * FROM collab_work_orders ORDER BY updated_at DESC, id DESC")]
        else:
            order_rows = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM collab_work_orders WHERE assignee_id=? ORDER BY updated_at DESC, id DESC",
                    (user["id"],),
                )
            ]
        orders = [_order_summary(db, r, user) for r in order_rows]
        stats = {k: 0 for k in STATUS_LABELS}
        for o in orders:
            stats[o["status"]] = stats.get(o["status"], 0) + 1
        candidates: list[dict] = []
        candidate_total = 0
        pilots: list[dict] = []
        survey_pits: list[dict] = []
        if user["role"] == "admin":
            cand_rows = db.execute(CANDIDATE_SQL, (24,)).fetchall()
            candidates = [_candidate_dto(dict(r)) for r in cand_rows]
            candidate_total = db.execute(
                """SELECT COUNT(*) FROM boxes b JOIN images i ON i.id=b.image JOIN missions m ON m.id=i.mid
                   WHERE b.state='待复核' AND b.issue IS NULL AND i.active=1 AND m.active=1
                     AND NOT EXISTS (SELECT 1 FROM collab_candidate_decisions d WHERE d.box_id=b.id)"""
            ).fetchone()[0]
            pilots = _pilots_view(db, online)
            survey_pits = _survey_pits(db)
        if user["role"] == "admin":
            survey_rows = [
                dict(r)
                for r in db.execute("SELECT * FROM collab_survey_tasks ORDER BY updated_at DESC, id DESC")
            ]
        else:
            survey_rows = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM collab_survey_tasks WHERE assignee_id=? ORDER BY updated_at DESC, id DESC",
                    (user["id"],),
                )
            ]
        survey_tasks = [_survey_dto(db, r, user) for r in survey_rows]
        survey_stats = {k: 0 for k in SURVEY_STATUS_LABELS}
        for t in survey_tasks:
            survey_stats[t["status"]] = survey_stats.get(t["status"], 0) + 1
    return {
        "user": auth.public_user(user),
        "orders": orders,
        "stats": stats,
        "pilots": pilots,
        "candidates": candidates,
        "candidate_total": candidate_total,
        "survey_tasks": survey_tasks,
        "survey_stats": survey_stats,
        "survey_pits": survey_pits,
        "survey_status_labels": SURVEY_STATUS_LABELS,
        "survey_action_labels": SURVEY_ACTION_LABELS,
        "online_user_ids": sorted(online),
        "status_labels": STATUS_LABELS,
        "action_labels": ACTION_LABELS,
    }


@router.get("/api/collab/orders/{oid}")
def get_order(oid: int, user=Depends(auth.require_user)):
    with connect() as db:
        return order_detail(db, oid, user)


@router.get("/api/collab/orders/{oid}/events")
def get_order_events(oid: int, after_event_id: int = 0, user=Depends(auth.require_user)):
    with connect() as db:
        row = _order_row(db, oid)
        if not row:
            raise ServiceError("工单不存在", "NOT_FOUND", 404)
        if not _can_view(row, user):
            raise ServiceError("无权查看该工单", "FORBIDDEN", 403)
        return {"events": _events(db, oid, max(0, after_event_id)), "version": row["version"]}


def _require_admin(user):
    if user["role"] != "admin":
        raise ServiceError("仅管理员可执行该操作", "FORBIDDEN", 403)


def _target_pilot(db, payload) -> dict:
    pid = payload.get("pilot_id")
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        raise ServiceError("请选择有效的飞手", "INVALID_PILOT", 400)
    row = db.execute("SELECT * FROM collab_users WHERE id=? AND role='pilot' AND active=1", (pid,)).fetchone()
    if not row:
        raise ServiceError("所选飞手不存在或已停用", "INVALID_PILOT", 400)
    return dict(row)


@router.post("/api/collab/candidates/{box_id}/confirm")
async def confirm_candidate(box_id: int, body: CandidateConfirmBody, user=Depends(auth.require_user)):
    _require_admin(user)
    endpoint = f"POST:/api/collab/candidates/{box_id}/confirm"
    req_hash = _request_hash({"description": body.description, "severity": body.severity})
    bcast = None
    with connect(True) as db:
        cached = _idem_lookup(db, user["id"], endpoint, body.idempotency_key, req_hash)
        if cached is not None:
            return {"order": order_detail(db, cached["order_id"], user), "already": True}
        decision = db.execute("SELECT * FROM collab_candidate_decisions WHERE box_id=?", (box_id,)).fetchone()
        if decision:
            raise ServiceError("该疑似点已处理，请刷新候选列表", "ALREADY_HANDLED", 409)
        cand = db.execute(
            """SELECT b.id AS box_id, b.image AS image_id, b.label, b.bbox, b.reason, b.source, b.created,
                      i.path, i.w, i.h, m.id AS mid, m.batch, m.pit, COALESCE(p.title,m.pit) AS pit_title
               FROM boxes b JOIN images i ON i.id=b.image JOIN missions m ON m.id=i.mid LEFT JOIN pits p ON p.id=m.pit
               WHERE b.id=? AND b.state='待复核' AND b.issue IS NULL AND i.active=1 AND m.active=1""",
            (box_id,),
        ).fetchone()
        if not cand:
            raise ServiceError("候选点不存在或已失效", "NOT_FOUND", 404)
        pit_title = cand["pit_title"] or cand["pit"]
        title = f"{pit_title} · {cand['label'] or '疑似固废'}"
        description = body.description or (
            f"AI 复核确认的疑似固废点：{cand['reason'] or cand['source'] or '模型检测'}。请现场核实点位并完成清理。"
        )
        severity = body.severity or "普通"
        stamp = now()
        code = _next_code(db)
        cur = db.execute(
            """INSERT INTO collab_work_orders(code,pit,pit_title,title,description,label,severity,location,status,version,
               assignee_id,active_assignment_id,source_image_id,source_box_id,source_issue_id,current_submission_id,
               created_by,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,'PENDING_DISPATCH',1,NULL,NULL,?,?,NULL,NULL,?,?,?)""",
            (
                code,
                cand["pit"],
                pit_title,
                title,
                description,
                cand["label"] or "",
                severity,
                f"{pit_title}（{cand['batch']} 批次影像点位）",
                cand["image_id"],
                box_id,
                user["id"],
                stamp,
                stamp,
            ),
        )
        oid = cur.lastrowid
        _add_event(
            db,
            oid,
            1,
            "CREATE",
            user["id"],
            "管理员确认 AI 疑似点并建单",
            {"box_id": box_id, "label": cand["label"], "source": "ai_candidate"},
            stamp,
        )
        db.execute(
            "INSERT INTO collab_candidate_decisions(box_id,decision,order_id,actor_id,reason,created_at) VALUES(?,?,?,?,?,?)",
            (box_id, "CONFIRMED", oid, user["id"], "确认建单", stamp),
        )
        _idem_store(db, user["id"], endpoint, body.idempotency_key, req_hash, 200, {"order_id": oid})
        detail = order_detail(db, oid, user)
        bcast = {
            "type": "order.changed",
            "order_id": oid,
            "version": 1,
            "action": "CREATE",
            "action_label": ACTION_LABELS["CREATE"],
            "actor": _actor(user),
            "at": stamp,
            "code": code,
        }
    if bcast:
        await manager.broadcast(bcast)
    return {"order": detail}


@router.post("/api/collab/candidates/{box_id}/dismiss")
async def dismiss_candidate(box_id: int, body: CandidateDismissBody, user=Depends(auth.require_user)):
    _require_admin(user)
    endpoint = f"POST:/api/collab/candidates/{box_id}/dismiss"
    req_hash = _request_hash({"reason": body.reason})
    bcast = None
    with connect(True) as db:
        cached = _idem_lookup(db, user["id"], endpoint, body.idempotency_key, req_hash)
        if cached is not None:
            return {"ok": True}
        decision = db.execute("SELECT * FROM collab_candidate_decisions WHERE box_id=?", (box_id,)).fetchone()
        if decision:
            if decision["decision"] == "DISMISSED":
                return {"ok": True}
            raise ServiceError("该疑似点已确认建单，不能忽略", "ALREADY_HANDLED", 409)
        cand = db.execute(
            """SELECT b.id FROM boxes b JOIN images i ON i.id=b.image JOIN missions m ON m.id=i.mid
               WHERE b.id=? AND b.state='待复核' AND b.issue IS NULL AND i.active=1 AND m.active=1""",
            (box_id,),
        ).fetchone()
        if not cand:
            raise ServiceError("候选点不存在或已失效", "NOT_FOUND", 404)
        stamp = now()
        db.execute(
            "INSERT INTO collab_candidate_decisions(box_id,decision,order_id,actor_id,reason,created_at) VALUES(?,?,?,?,?,?)",
            (box_id, "DISMISSED", None, user["id"], body.reason or "人工判定为误报", stamp),
        )
        _idem_store(db, user["id"], endpoint, body.idempotency_key, req_hash, 200, {"ok": True})
        bcast = {
            "type": "candidates.changed",
            "candidate_id": box_id,
            "actor": _actor(user),
            "at": stamp,
        }
    if bcast:
        await manager.broadcast(bcast)
    return {"ok": True}


# ---------------------------------------------------------------------------
# 证据上传与草稿
# ---------------------------------------------------------------------------


def _parse_coord(value: str, low: float, high: float):
    try:
        f = float(value)
        if low <= f <= high:
            return f
    except (TypeError, ValueError):
        pass
    return None


def _evidence_path(ev) -> Path:
    return UPLOAD_DIR / str(ev["order_id"]) / ev["stored_name"]


@router.post("/api/collab/orders/{oid}/evidence")
async def upload_evidence(
    oid: int,
    file: UploadFile = File(...),
    captured_at: str = Form(""),
    client_captured_at: str = Form(""),
    lat: str = Form(""),
    lng: str = Form(""),
    client_uuid: str = Form(""),
    user=Depends(auth.require_user),
):
    if user["role"] != "pilot":
        raise ServiceError("仅飞手可上传清理后照片", "FORBIDDEN", 403)
    original = (file.filename or "photo").replace("\\", "/").split("/")[-1][:200]
    ext = Path(original).suffix.lower()
    if ext not in PICTURES:
        raise ServiceError("请选择 JPG、PNG、WEBP 或 TIFF 照片", "INVALID_FILE", 400)

    with connect() as db:
        row = _order_row(db, oid)
        if not row:
            raise ServiceError("工单不存在", "NOT_FOUND", 404)
        if row["assignee_id"] != user["id"]:
            raise ServiceError("工单已改派或收回，无法继续上传", "NOT_ASSIGNEE", 409)
        if row["status"] not in ("IN_PROGRESS", "REJECTED"):
            raise _stale(db, row, user, f"当前为「{STATUS_LABELS.get(row['status'], row['status'])}」，暂不能上传清理照片")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = WORK / f"collab_upload_{uuid.uuid4().hex}{ext}"
    total = 0
    try:
        with tmp.open("wb") as dst:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD:
                    raise ServiceError("照片不能超过 30 MB，请压缩后重试", "FILE_TOO_LARGE", 413)
                dst.write(chunk)
        if total == 0:
            raise ServiceError("照片内容为空", "INVALID_FILE", 400)
        try:
            width, height, _quality, _meta = inspect_img(tmp)
        except Exception:
            raise ServiceError("无法读取此照片，请确认文件完整", "INVALID_IMAGE", 400)
        sha = hashfile(tmp)
        client_uuid = (client_uuid or "").strip()[:80] or None
        move_target: Path | None = None
        with connect(True) as db:
            row = _order_row(db, oid)
            if not row:
                raise ServiceError("工单不存在", "NOT_FOUND", 404)
            if row["assignee_id"] != user["id"]:
                raise ServiceError("工单已改派或收回，无法继续上传", "NOT_ASSIGNEE", 409)
            if row["status"] not in ("IN_PROGRESS", "REJECTED"):
                raise _stale(db, row, user, f"当前为「{STATUS_LABELS.get(row['status'], row['status'])}」，暂不能上传清理照片")
            aid = row["active_assignment_id"]
            if not aid:
                raise ServiceError("工单当前没有有效指派", "NOT_ASSIGNEE", 409)
            if client_uuid:
                old = db.execute("SELECT * FROM collab_evidence WHERE client_uuid=?", (client_uuid,)).fetchone()
                if old:
                    if old["order_id"] != oid or old["assignment_id"] != aid or old["uploaded_by"] != user["id"]:
                        raise ServiceError("照片标识冲突，请刷新后重试", "CONFLICT", 409)
                    return _evidence_dto(dict(old), user["display_name"])
            old = db.execute(
                "SELECT * FROM collab_evidence WHERE order_id=? AND assignment_id=? AND submission_id IS NULL AND deleted_at IS NULL AND sha256=? ORDER BY id LIMIT 1",
                (oid, aid, sha),
            ).fetchone()
            if old:
                return _evidence_dto(dict(old), user["display_name"])
            prior = db.execute(
                "SELECT 1 FROM collab_evidence WHERE order_id=? AND submission_id IS NOT NULL AND deleted_at IS NULL AND sha256=? LIMIT 1",
                (oid, sha),
            ).fetchone()
            if prior:
                raise ServiceError("不能重复使用已提交或已退回的照片，请重新拍摄", "DUPLICATE_EVIDENCE", 400)
            asset_id = uuid.uuid4().hex
            stored_name = f"{asset_id}{ext}"
            target = UPLOAD_DIR / str(oid) / stored_name
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, target)
            move_target = target
            try:
                cur = db.execute(
                    """INSERT INTO collab_evidence(order_id,assignment_id,submission_id,phase,asset_id,stored_name,
                       original_name,mime,size,sha256,width,height,captured_at,client_captured_at,client_uuid,
                       lat,lng,uploaded_by,created_at,deleted_at)
                       VALUES(?,?,NULL,'AFTER',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)""",
                    (
                        oid,
                        aid,
                        asset_id,
                        stored_name,
                        original,
                        file.content_type or "image/jpeg",
                        total,
                        sha,
                        width,
                        height,
                        (captured_at or "").strip()[:64],
                        (client_captured_at or "").strip()[:64],
                        client_uuid,
                        _parse_coord(lat, -90, 90),
                        _parse_coord(lng, -180, 180),
                        user["id"],
                        now(),
                    ),
                )
            except Exception:
                target.unlink(missing_ok=True)
                raise
            ev = dict(db.execute("SELECT * FROM collab_evidence WHERE id=?", (cur.lastrowid,)).fetchone())
        return _evidence_dto(ev, user["display_name"])
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


@router.delete("/api/collab/orders/{oid}/evidence/{eid}")
def delete_draft_evidence(oid: int, eid: int, user=Depends(auth.require_user)):
    if user["role"] != "pilot":
        raise ServiceError("仅当前飞手可删除草稿照片", "FORBIDDEN", 403)
    with connect(True) as db:
        row = _order_row(db, oid)
        if not row:
            raise ServiceError("工单不存在", "NOT_FOUND", 404)
        if row["assignee_id"] != user["id"]:
            raise ServiceError("工单已改派或收回", "NOT_ASSIGNEE", 409)
        if row["status"] not in ("IN_PROGRESS", "REJECTED"):
            raise _stale(db, row, user, "当前状态不能删除草稿照片")
        ev = db.execute("SELECT * FROM collab_evidence WHERE id=? AND order_id=?", (eid, oid)).fetchone()
        if not ev or ev["deleted_at"]:
            raise ServiceError("草稿照片不存在", "NOT_FOUND", 404)
        if ev["assignment_id"] != row["active_assignment_id"] or ev["submission_id"] is not None:
            raise ServiceError("照片已提交或已归属其他指派，不能删除", "INVALID_TRANSITION", 409)
        db.execute("UPDATE collab_evidence SET deleted_at=? WHERE id=?", (now(), eid))
        try:
            _evidence_path(dict(ev)).unlink(missing_ok=True)
        except OSError:
            pass
    return {"ok": True}


@router.get("/api/collab/evidence/{eid}/file")
def evidence_file(eid: int, user=Depends(auth.require_user)):
    with connect() as db:
        ev = db.execute("SELECT * FROM collab_evidence WHERE id=?", (eid,)).fetchone()
        if not ev or ev["deleted_at"]:
            raise ServiceError("照片不存在", "NOT_FOUND", 404)
        row = _order_row(db, ev["order_id"])
        if not row or not _can_view(row, user):
            raise ServiceError("无权查看该照片", "FORBIDDEN", 403)
        if ev["submission_id"] is None and user["role"] != "pilot":
            raise ServiceError("草稿照片仅飞手可见", "FORBIDDEN", 403)
        ev = dict(ev)
    path = _evidence_path(ev)
    if not path.is_file():
        raise ServiceError("照片文件缺失", "NOT_FOUND", 404)
    return FileResponse(path, media_type=ev["mime"] or "application/octet-stream")


# ---------------------------------------------------------------------------
# 工单动作：状态机 + 版本号 + 幂等 + 行锁
# ---------------------------------------------------------------------------


def _require_status(row, allowed: tuple[str, ...], action: str):
    if row["status"] not in allowed:
        raise ServiceError(
            f"当前为「{STATUS_LABELS.get(row['status'], row['status'])}」，不能执行「{ACTION_LABELS.get(action, action)}」",
            "INVALID_TRANSITION",
            409,
        )


def _require_pilot_assignee(row, user):
    if row["assignee_id"] != user["id"] or not row["active_assignment_id"]:
        raise ServiceError("工单已改派或收回，无法继续操作", "NOT_ASSIGNEE", 409)


def _required_text(payload: dict, key: str, label: str, max_len: int = 800) -> str:
    value = payload.get(key, "")
    if not isinstance(value, str):
        raise ServiceError(f"{label}格式不正确", "BAD_REQUEST", 400)
    value = value.strip()
    if not value:
        raise ServiceError(f"请填写{label}", "BAD_REQUEST", 400)
    return value[:max_len]


def _optional_text(payload: dict, key: str, max_len: int = 800) -> str:
    value = payload.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ServiceError("提交内容格式不正确", "BAD_REQUEST", 400)
    return value.strip()[:max_len]


def _perform_action(oid: int, body: ActionBody, user):
    endpoint = f"POST:/api/collab/orders/{oid}/actions"
    req_hash = _request_hash(
        {"action": body.action, "expected_version": body.expected_version, "payload": body.payload}
    )
    with connect(True) as db:
        row = _order_row(db, oid)
        if not row:
            raise ServiceError("工单不存在", "NOT_FOUND", 404)
        if user["role"] == "pilot" and row["assignee_id"] != user["id"]:
            raise ServiceError("工单已改派或收回，无法继续操作", "NOT_ASSIGNEE", 409, {"current": None})
        if not _can_view(row, user):
            raise ServiceError("无权访问该工单", "FORBIDDEN", 403)
        cached = _idem_lookup(db, user["id"], endpoint, body.idempotency_key, req_hash)
        if cached is not None:
            return cached, None
        if row["version"] != body.expected_version:
            raise _stale(db, row, user, "工单已被其他操作更新，已为你刷新最新状态")
        action = body.action
        payload = body.payload or {}
        if action not in ACTION_LABELS or action in ("CREATE",):
            raise ServiceError("不支持的工单动作", "INVALID_ACTION", 400)
        stamp = now()
        newver = row["version"] + 1
        aid = row["active_assignment_id"]

        if action == "ASSIGN":
            _require_admin(user)
            _require_status(row, ("PENDING_DISPATCH",), action)
            target = _target_pilot(db, payload)
            if _active_assignment(db, oid):
                raise ServiceError("工单已存在有效指派，请刷新后重试", "INVALID_TRANSITION", 409, {"current": order_detail(db, oid, user)})
            cur = db.execute(
                "INSERT INTO collab_assignments(order_id,pilot_id,assigned_by,assigned_at) VALUES(?,?,?,?)",
                (oid, target["id"], user["id"], stamp),
            )
            aid = cur.lastrowid
            db.execute(
                "UPDATE collab_work_orders SET status='ASSIGNED',assignee_id=?,active_assignment_id=?,current_submission_id=NULL,version=?,updated_at=? WHERE id=?",
                (target["id"], aid, newver, stamp, oid),
            )
            assign_note = _optional_text(payload, "note")
            _add_event(
                db, oid, newver, "ASSIGN", user["id"], assign_note,
                {"pilot_id": target["id"], "pilot_name": target["display_name"], "assignment_id": aid}, stamp,
            )
            _sync_issue_after_collab(
                db, row, "ASSIGN", user, assign_note,
                {"pilot_id": target["id"], "pilot_name": target["display_name"], "assignment_id": aid}, stamp,
            )
            note = f"已派单给 {target['display_name']}"

        elif action == "ACCEPT":
            if user["role"] != "pilot":
                raise ServiceError("仅飞手可接单", "FORBIDDEN", 403)
            _require_pilot_assignee(row, user)
            _require_status(row, ("ASSIGNED",), action)
            db.execute("UPDATE collab_assignments SET accepted_at=? WHERE id=?", (stamp, aid))
            db.execute(
                "UPDATE collab_work_orders SET status='IN_PROGRESS',version=?,updated_at=? WHERE id=?",
                (newver, stamp, oid),
            )
            _add_event(db, oid, newver, "ACCEPT", user["id"], "", {}, stamp)
            _sync_issue_after_collab(
                db, row, "ACCEPT", user, "", {"pilot_id": user["id"], "pilot_name": user["display_name"]}, stamp
            )
            note = "飞手已接单，开始现场处理"

        elif action == "DECLINE":
            if user["role"] != "pilot":
                raise ServiceError("仅飞手可拒单", "FORBIDDEN", 403)
            _require_pilot_assignee(row, user)
            _require_status(row, ("ASSIGNED",), action)
            reason = _required_text(payload, "reason", "拒单原因", 300)
            db.execute(
                "UPDATE collab_assignments SET revoked_at=?,revoke_reason=? WHERE id=? AND revoked_at IS NULL",
                (stamp, f"飞手拒单：{reason}", aid),
            )
            db.execute(
                "UPDATE collab_work_orders SET status='PENDING_DISPATCH',assignee_id=NULL,active_assignment_id=NULL,current_submission_id=NULL,version=?,updated_at=? WHERE id=?",
                (newver, stamp, oid),
            )
            _add_event(
                db, oid, newver, "DECLINE", user["id"], reason,
                {"pilot_id": user["id"], "pilot_name": user["display_name"], "reason": reason}, stamp,
            )
            _sync_issue_after_collab(
                db, row, "DECLINE", user, reason,
                {"pilot_id": user["id"], "pilot_name": user["display_name"], "reason": reason}, stamp,
            )
            note = "飞手已拒单，工单回到待派单"

        elif action == "REASSIGN":
            _require_admin(user)
            _require_status(row, ("ASSIGNED", "IN_PROGRESS", "REJECTED"), action)
            reason = _required_text(payload, "reason", "改派原因", 300)
            target = _target_pilot(db, payload)
            if target["id"] == row["assignee_id"]:
                raise ServiceError("改派需选择其他飞手", "INVALID_PILOT", 400)
            old_pilot = _user_by_id(db, row["assignee_id"])
            old_asg = _active_assignment(db, oid)
            if old_asg:
                db.execute(
                    "UPDATE collab_assignments SET revoked_at=?,revoke_reason=? WHERE id=?",
                    (stamp, reason, old_asg["id"]),
                )
            cur = db.execute(
                "INSERT INTO collab_assignments(order_id,pilot_id,assigned_by,assigned_at) VALUES(?,?,?,?)",
                (oid, target["id"], user["id"], stamp),
            )
            new_aid = cur.lastrowid
            db.execute(
                "UPDATE collab_work_orders SET status='ASSIGNED',assignee_id=?,active_assignment_id=?,current_submission_id=NULL,version=?,updated_at=? WHERE id=?",
                (target["id"], new_aid, newver, stamp, oid),
            )
            _add_event(
                db, oid, newver, "REASSIGN", user["id"], reason,
                {
                    "from_pilot_id": old_pilot["id"] if old_pilot else None,
                    "from_pilot_name": old_pilot["display_name"] if old_pilot else "",
                    "to_pilot_id": target["id"],
                    "to_pilot_name": target["display_name"],
                    "reason": reason,
                    "previous_status": row["status"],
                },
                stamp,
            )
            _sync_issue_after_collab(
                db, row, "REASSIGN", user, reason,
                {
                    "from_pilot_id": old_pilot["id"] if old_pilot else None,
                    "from_pilot_name": old_pilot["display_name"] if old_pilot else "",
                    "pilot_id": target["id"],
                    "pilot_name": target["display_name"],
                    "reason": reason,
                    "previous_status": row["status"],
                },
                stamp,
            )
            note = f"工单已改派给 {target['display_name']}"

        elif action == "UNASSIGN":
            _require_admin(user)
            _require_status(row, ("ASSIGNED",), action)
            reason = _optional_text(payload, "reason", 300) or "管理员撤回指派"
            old_pilot = _user_by_id(db, row["assignee_id"])
            if aid:
                db.execute(
                    "UPDATE collab_assignments SET revoked_at=?,revoke_reason=? WHERE id=? AND revoked_at IS NULL",
                    (stamp, reason, aid),
                )
            db.execute(
                "UPDATE collab_work_orders SET status='PENDING_DISPATCH',assignee_id=NULL,active_assignment_id=NULL,current_submission_id=NULL,version=?,updated_at=? WHERE id=?",
                (newver, stamp, oid),
            )
            _add_event(
                db, oid, newver, "UNASSIGN", user["id"], reason,
                {"pilot_id": old_pilot["id"] if old_pilot else None, "pilot_name": old_pilot["display_name"] if old_pilot else ""}, stamp,
            )
            _sync_issue_after_collab(
                db, row, "UNASSIGN", user, reason,
                {"pilot_id": old_pilot["id"] if old_pilot else None, "pilot_name": old_pilot["display_name"] if old_pilot else ""}, stamp,
            )
            note = "已撤回指派，工单回到待派单"

        elif action == "SUBMIT":
            if user["role"] != "pilot":
                raise ServiceError("仅飞手可提交复核", "FORBIDDEN", 403)
            _require_pilot_assignee(row, user)
            _require_status(row, ("IN_PROGRESS", "REJECTED"), action)
            raw_ids = payload.get("evidence_ids")
            if not isinstance(raw_ids, list) or not raw_ids:
                raise ServiceError("请至少上传并选择一张清理后照片", "EVIDENCE_REQUIRED", 400)
            try:
                ids = list(dict.fromkeys(int(v) for v in raw_ids))
            except (TypeError, ValueError):
                raise ServiceError("照片编号格式不正确", "BAD_REQUEST", 400)
            placeholders = ",".join("?" for _ in ids)
            ev_rows = [
                dict(r)
                for r in db.execute(
                    f"""SELECT * FROM collab_evidence
                        WHERE order_id=? AND assignment_id=? AND submission_id IS NULL AND deleted_at IS NULL
                          AND id IN ({placeholders}) ORDER BY id""",
                    (oid, aid, *ids),
                )
            ]
            if len(ev_rows) != len(ids):
                raise ServiceError("所选照片已失效或不属于本次指派，请刷新后重试", "EVIDENCE_INVALID", 409)
            for ev in ev_rows:
                if not _evidence_path(ev).is_file():
                    raise ServiceError("草稿照片文件缺失，请删除后重新上传", "EVIDENCE_MISSING", 400)
            shas = [ev["sha256"] for ev in ev_rows]
            sha_marks = ",".join("?" for _ in shas)
            prior = db.execute(
                f"SELECT 1 FROM collab_evidence WHERE order_id=? AND submission_id IS NOT NULL AND deleted_at IS NULL AND sha256 IN ({sha_marks}) LIMIT 1",
                (oid, *shas),
            ).fetchone()
            if prior:
                raise ServiceError("不能重复使用之前提交过的照片，请重新拍摄", "DUPLICATE_EVIDENCE", 400)
            attempt_no = db.execute(
                "SELECT COALESCE(MAX(attempt_no),0)+1 FROM collab_submissions WHERE order_id=?", (oid,)
            ).fetchone()[0]
            sub_note = _optional_text(payload, "note", 600)
            cur = db.execute(
                """INSERT INTO collab_submissions(order_id,attempt_no,assignment_id,submitted_by,note,status,submitted_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (oid, attempt_no, aid, user["id"], sub_note, "PENDING_REVIEW", stamp),
            )
            sid = cur.lastrowid
            db.execute(
                f"UPDATE collab_evidence SET submission_id=? WHERE id IN ({','.join('?' for _ in ev_rows)})",
                (sid, *[ev["id"] for ev in ev_rows]),
            )
            db.execute(
                "UPDATE collab_work_orders SET status='PENDING_REVIEW',current_submission_id=?,version=?,updated_at=? WHERE id=?",
                (sid, newver, stamp, oid),
            )
            _add_event(
                db, oid, newver, "SUBMIT", user["id"], sub_note,
                {"submission_id": sid, "attempt_no": attempt_no, "evidence_count": len(ev_rows)}, stamp,
            )
            _sync_issue_after_collab(
                db, row, "SUBMIT", user, sub_note,
                {
                    "pilot_id": user["id"],
                    "pilot_name": user["display_name"],
                    "submission_id": sid,
                    "attempt_no": attempt_no,
                    "evidence_count": len(ev_rows),
                },
                stamp,
            )
            note = f"第 {attempt_no} 次提交已提交复核"

        elif action == "WITHDRAW":
            if user["role"] != "pilot":
                raise ServiceError("仅飞手可撤回提交", "FORBIDDEN", 403)
            _require_pilot_assignee(row, user)
            _require_status(row, ("PENDING_REVIEW",), action)
            sid = row["current_submission_id"]
            sub = db.execute("SELECT * FROM collab_submissions WHERE id=? AND order_id=?", (sid, oid)).fetchone()
            if not sub or sub["status"] != "PENDING_REVIEW":
                raise _stale(db, row, user, "该提交已被管理员处理，请刷新查看")
            reason = _optional_text(payload, "reason", 300) or "飞手撤回提交"
            db.execute(
                "UPDATE collab_submissions SET status='WITHDRAWN',reviewed_by=?,reviewed_at=?,review_comment=? WHERE id=?",
                (user["id"], stamp, reason, sid),
            )
            db.execute(
                "UPDATE collab_work_orders SET status='IN_PROGRESS',current_submission_id=NULL,version=?,updated_at=? WHERE id=?",
                (newver, stamp, oid),
            )
            _add_event(db, oid, newver, "WITHDRAW", user["id"], reason, {"submission_id": sid}, stamp)
            _sync_issue_after_collab(
                db, row, "WITHDRAW", user, reason,
                {"pilot_id": user["id"], "pilot_name": user["display_name"], "submission_id": sid}, stamp,
            )
            note = "飞手已撤回提交，可补充照片后重新提交"

        elif action == "APPROVE_CLOSE":
            _require_admin(user)
            _require_status(row, ("PENDING_REVIEW",), action)
            sid = row["current_submission_id"]
            sub = db.execute("SELECT * FROM collab_submissions WHERE id=? AND order_id=?", (sid, oid)).fetchone()
            if not sub or sub["status"] != "PENDING_REVIEW":
                raise _stale(db, row, user, "该提交已被处理，请刷新查看")
            ev_count = db.execute(
                "SELECT COUNT(*) FROM collab_evidence WHERE submission_id=? AND deleted_at IS NULL", (sid,)
            ).fetchone()[0]
            if ev_count < 1:
                raise ServiceError("该提交没有有效清理后照片，不能销号", "EVIDENCE_REQUIRED", 400)
            if payload.get("confirmed_clean") is not True:
                raise ServiceError("请先核对清理前后照片，并勾选确认整改完成", "CONFIRM_REQUIRED", 400)
            comment = _optional_text(payload, "comment", 600) or "复核通过，确认整改完成"
            db.execute(
                "UPDATE collab_submissions SET status='APPROVED',reviewed_by=?,reviewed_at=?,review_comment=? WHERE id=?",
                (user["id"], stamp, comment, sid),
            )
            db.execute(
                "UPDATE collab_work_orders SET status='CLOSED',closed_at=?,closed_by=?,current_submission_id=?,version=?,updated_at=? WHERE id=?",
                (stamp, user["id"], sid, newver, stamp, oid),
            )
            _add_event(
                db, oid, newver, "APPROVE_CLOSE", user["id"], comment,
                {"submission_id": sid, "attempt_no": sub["attempt_no"]}, stamp,
            )
            _sync_issue_after_collab(
                db, row, "APPROVE_CLOSE", user, comment,
                {"submission_id": sid, "attempt_no": sub["attempt_no"], "comment": comment}, stamp,
            )
            note = f"复核通过，第 {sub['attempt_no']} 次提交已销号"

        elif action == "REJECT":
            _require_admin(user)
            _require_status(row, ("PENDING_REVIEW",), action)
            sid = row["current_submission_id"]
            sub = db.execute("SELECT * FROM collab_submissions WHERE id=? AND order_id=?", (sid, oid)).fetchone()
            if not sub or sub["status"] != "PENDING_REVIEW":
                raise _stale(db, row, user, "该提交已被处理，请刷新查看")
            comment = _required_text(payload, "comment", "退回原因", 600)
            db.execute(
                "UPDATE collab_submissions SET status='REJECTED',reviewed_by=?,reviewed_at=?,review_comment=? WHERE id=?",
                (user["id"], stamp, comment, sid),
            )
            db.execute(
                "UPDATE collab_work_orders SET status='REJECTED',current_submission_id=NULL,version=?,updated_at=? WHERE id=?",
                (newver, stamp, oid),
            )
            _add_event(
                db, oid, newver, "REJECT", user["id"], comment,
                {"submission_id": sid, "attempt_no": sub["attempt_no"], "comment": comment}, stamp,
            )
            _sync_issue_after_collab(
                db, row, "REJECT", user, comment,
                {"submission_id": sid, "attempt_no": sub["attempt_no"], "comment": comment}, stamp,
            )
            note = "已退回整改"

        elif action == "REOPEN":
            _require_admin(user)
            _require_status(row, ("CLOSED",), action)
            reason = _required_text(payload, "reason", "重开原因", 400)
            if aid:
                db.execute(
                    "UPDATE collab_assignments SET revoked_at=?,revoke_reason=? WHERE id=? AND revoked_at IS NULL",
                    (stamp, f"工单重开：{reason}", aid),
                )
            db.execute(
                """UPDATE collab_work_orders
                   SET status='PENDING_DISPATCH',assignee_id=NULL,active_assignment_id=NULL,current_submission_id=NULL,
                       closed_at=NULL,closed_by=NULL,version=?,updated_at=? WHERE id=?""",
                (newver, stamp, oid),
            )
            _add_event(db, oid, newver, "REOPEN", user["id"], reason, {"reason": reason}, stamp)
            _sync_issue_after_collab(db, row, "REOPEN", user, reason, {"reason": reason}, stamp)
            note = "工单已重开并回到待派单"

        else:
            raise ServiceError("不支持的工单动作", "INVALID_ACTION", 400)

        # 拒单/撤回指派后操作人可能已不再是当前飞手，但本次动作已通过授权，
        # 应把动作后的最新详情返回给本次调用者，供前端立即刷新界面。
        detail = order_detail(db, oid, user, enforce_scope=False)
        _idem_store(db, user["id"], endpoint, body.idempotency_key, req_hash, 200, detail)
        bcast = {
            "type": "order.changed",
            "order_id": oid,
            "version": newver,
            "action": action,
            "action_label": ACTION_LABELS.get(action, action),
            "actor": _actor(user),
            "at": stamp,
            "code": row["code"],
            "note": note,
        }
    return detail, bcast


@router.post("/api/collab/orders/{oid}/actions")
async def order_action(oid: int, body: ActionBody, user=Depends(auth.require_user)):
    detail, bcast = _perform_action(oid, body, user)
    if bcast:
        await manager.broadcast(bcast)
    return detail


def _delete_collab_order_tree(db, oid: int) -> dict | None:
    """硬删除协同工单及其指派、提交、证据和事件，不删除来源处置工单。"""
    row = _order_row(db, oid)
    if not row:
        return None
    decision_boxes = [
        r["box_id"]
        for r in db.execute("SELECT box_id FROM collab_candidate_decisions WHERE order_id=?", (oid,)).fetchall()
    ]
    for box_id in decision_boxes:
        db.execute("DELETE FROM collab_candidate_decisions WHERE box_id=?", (box_id,))
        db.execute(
            "DELETE FROM collab_idempotency WHERE endpoint LIKE ?",
            (f"%/candidates/{box_id}/confirm",),
        )
    db.execute("DELETE FROM collab_evidence WHERE order_id=?", (oid,))
    db.execute("DELETE FROM collab_submissions WHERE order_id=?", (oid,))
    db.execute("DELETE FROM collab_assignments WHERE order_id=?", (oid,))
    db.execute("DELETE FROM collab_events WHERE order_id=?", (oid,))
    db.execute("DELETE FROM collab_idempotency WHERE endpoint LIKE ?", (f"%/orders/{oid}/%",))
    db.execute("DELETE FROM collab_work_orders WHERE id=?", (oid,))
    return {"order": row, "restored_boxes": decision_boxes}


def _remove_order_uploads(oid: int) -> None:
    shutil.rmtree(UPLOAD_DIR / str(oid), ignore_errors=True)


@router.delete("/api/collab/orders/{oid}")
async def delete_order(oid: int, user=Depends(auth.require_user)):
    """管理员删除协同工单；关联的来源处置工单保留，待复查的会回到待处置。"""
    _require_admin(user)
    stamp = now()
    restored_boxes: list[int] = []
    issue_id = None
    with connect(True) as db:
        row = _order_row(db, oid)
        if not row:
            raise ServiceError("工单不存在", "NOT_FOUND", 404)
        issue_id = row["source_issue_id"]
        result = _delete_collab_order_tree(db, oid)
        restored_boxes = result["restored_boxes"] if result else []
        if issue_id:
            issue = db.execute("SELECT * FROM issues WHERE id=?", (issue_id,)).fetchone()
            if issue:
                reset = issue["state"] == "待复查"
                if reset:
                    db.execute("UPDATE issues SET state='待处置', updated=? WHERE id=?", (stamp, issue_id))
                legacy_event(
                    db,
                    issue_id,
                    "删除协同工单",
                    user["display_name"],
                    f"删除协同工单 {row['code']}" + ("，工单回到待处置" if reset else ""),
                    {"order_id": oid, "order_code": row["code"], "restored_state": "待处置" if reset else issue["state"]},
                )
    _remove_order_uploads(oid)
    code = row["code"]
    await manager.broadcast(
        {
            "type": "order.changed",
            "order_id": oid,
            "code": code,
            "action": "DELETE",
            "action_label": ACTION_LABELS["DELETE"],
            "actor": _actor(user),
            "at": stamp,
            "restored_boxes": restored_boxes,
        }
    )
    return {
        "ok": True,
        "deleted_order_id": oid,
        "deleted_order_code": code,
        "source_issue_id": issue_id,
        "restored_candidates": len(restored_boxes),
        "message": f"已删除工单 {code}",
    }


def dispatch_pilot_from_issue(
    iid: int, pilot_id: int, note: str, user, scope: str = "single", category: str = ""
):
    """从旧「处置工单」派单/改派飞手：支持单个区域、单个类别或全部识别区域。"""
    _require_admin(user)
    note = (note or "").strip()[:300]
    scope = scope or "single"
    if scope not in ("single", "category", "all"):
        raise ServiceError("不支持的派单范围", "INVALID_SCOPE", 400)

    skipped: list[dict] = []
    with connect(True) as db:
        issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
        if not issue:
            raise ServiceError("工单不存在", "NOT_FOUND", 404)
        target = _target_pilot(db, {"pilot_id": pilot_id})
        if scope == "single":
            if issue["state"] in ("已销号", "已撤回"):
                raise ServiceError("该工单已归档，不能派单飞手", "INVALID_STATE", 409)
            raw_targets = [issue]
            scope_label = ""
        elif scope == "category":
            cat = (category or issue["label"] or "").strip()
            if not cat:
                raise ServiceError("请指定要派单的垃圾类别", "CATEGORY_REQUIRED", 400)
            raw_targets = db.execute(
                "SELECT * FROM issues WHERE pit=? AND label=? ORDER BY id", (issue["pit"], cat)
            ).fetchall()
            scope_label = f"类别：{cat}"
        else:
            raw_targets = db.execute(
                "SELECT * FROM issues WHERE pit=? ORDER BY id", (issue["pit"],)
            ).fetchall()
            scope_label = "全部垃圾识别区域"

        prepared: list[dict] = []
        for raw in raw_targets:
            item = dict(raw)
            existing = db.execute(
                "SELECT * FROM collab_work_orders WHERE source_issue_id=? ORDER BY id DESC LIMIT 1",
                (item["id"],),
            ).fetchone()
            reason = ""
            if item["state"] in ("已销号", "已撤回"):
                reason = "已归档"
            elif existing and existing["status"] in ("PENDING_REVIEW", "CLOSED"):
                reason = STATUS_LABELS.get(existing["status"], existing["status"])
            if reason:
                if scope == "single":
                    if item["state"] in ("已销号", "已撤回"):
                        raise ServiceError("该工单已归档，不能派单飞手", "INVALID_STATE", 409)
                    raise ServiceError(
                        f"关联协同工单 {existing['code']} 当前为{reason}，不能派单或改派飞手",
                        "INVALID_STATE",
                        409,
                    )
                skipped.append(
                    {
                        "issue_id": item["id"],
                        "issue_no": f"W-{item['id']:03d}",
                        "label": item["label"],
                        "reason": reason,
                    }
                )
                continue
            order_row = dict(existing) if existing else _create_order_for_issue(db, item, user["id"])
            prepared.append({"issue": item, "order": order_row})

    if not prepared:
        raise ServiceError("所选范围内没有可派单的清理点", "NO_DISPATCHABLE", 409)

    details: list[dict] = []
    bcasts: list[dict] = []
    results: list[dict] = []
    unchanged = 0
    for entry in prepared:
        issue_obj = entry["issue"]
        order_row = entry["order"]
        oid = order_row["id"]
        status = order_row["status"]
        assignee_id = order_row["assignee_id"]
        code = order_row["code"]
        if status == "PENDING_DISPATCH":
            action = "ASSIGN"
            payload = {"pilot_id": target["id"], "note": note}
        elif status in ACTIVE_STATUSES:
            if assignee_id == target["id"]:
                with connect() as db:
                    d = order_detail(db, oid, user)
                details.append(d)
                results.append(
                    {
                        "issue_id": issue_obj["id"],
                        "issue_no": f"W-{issue_obj['id']:03d}",
                        "order_id": oid,
                        "order_code": code,
                        "action": "NONE",
                        "message": f"{target['display_name']} 已是该工单飞手，无需重复派单",
                    }
                )
                unchanged += 1
                continue
            action = "REASSIGN"
            payload = {"pilot_id": target["id"], "reason": note or "管理员在处置工单中改派飞手"}
        else:
            reason = STATUS_LABELS.get(status, status)
            if scope == "single":
                raise ServiceError(
                    f"关联协同工单 {code} 当前为{reason}，不能派单或改派飞手",
                    "INVALID_STATE",
                    409,
                )
            skipped.append(
                {
                    "issue_id": issue_obj["id"],
                    "issue_no": f"W-{issue_obj['id']:03d}",
                    "label": issue_obj["label"],
                    "reason": reason,
                }
            )
            continue

        body = ActionBody(
            action=action,
            expected_version=order_row["version"],
            idempotency_key="legacy-" + uuid.uuid4().hex[:24],
            payload=payload,
        )
        try:
            detail, bcast = _perform_action(oid, body, user)
        except ServiceError as exc:
            if scope == "single":
                raise
            skipped.append(
                {
                    "issue_id": issue_obj["id"],
                    "issue_no": f"W-{issue_obj['id']:03d}",
                    "label": issue_obj["label"],
                    "reason": exc.message,
                }
            )
            continue
        details.append(detail)
        if bcast:
            bcasts.append(bcast)
        results.append(
            {
                "issue_id": issue_obj["id"],
                "issue_no": f"W-{issue_obj['id']:03d}",
                "order_id": oid,
                "order_code": detail["code"],
                "action": action,
                "message": (bcast or {}).get("note") or "",
            }
        )

    if not details:
        raise ServiceError("所选范围内没有可派单的清理点", "NO_DISPATCHABLE", 409)

    primary = next((d for d in details if d.get("source_issue_id") == issue["id"]), details[0])
    if scope == "single":
        message = results[0]["message"] or f"已派单给 {target['display_name']}"
    elif unchanged == len(details) and not bcasts:
        message = f"所选清理点均已派给 {target['display_name']}，无需重复派单"
    else:
        message = f"已派单给 {target['display_name']}：共 {len(details)} 个清理点（{scope_label}）"
        if skipped:
            message += f"，跳过 {len(skipped)} 个不可派单点"
    meta = {
        "orders": details,
        "results": results,
        "skipped": skipped,
        "count": len(details),
        "scope": scope,
        "scope_label": scope_label,
    }
    return primary, bcasts, message, meta


@router.post("/api/issue/{iid}/pilot")
async def issue_pilot(iid: int, body: IssuePilotBody, user=Depends(auth.require_user)):
    detail, bcasts, message, meta = dispatch_pilot_from_issue(
        iid, body.pilot_id, body.note, user, body.scope, body.category
    )
    for bcast in bcasts:
        await manager.broadcast(bcast)
    return {"ok": True, "message": message, "order_id": detail["id"], "order": detail, **meta}


@router.delete("/api/issue/{iid}")
async def delete_issue(iid: int, user=Depends(auth.require_user)):
    """管理员删除处置工单：一并删除关联协同工单与照片，标注框回到待复核。"""
    _require_admin(user)
    stamp = now()
    with connect(True) as db:
        issue = db.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
        if not issue:
            raise ServiceError("工单不存在", "NOT_FOUND", 404)
        issue = dict(issue)
        linked = [
            dict(r)
            for r in db.execute(
                "SELECT id,code FROM collab_work_orders WHERE source_issue_id=? ORDER BY id", (iid,)
            ).fetchall()
        ]
        for order in linked:
            _delete_collab_order_tree(db, order["id"])
        db.execute("DELETE FROM logs WHERE issue=?", (iid,))
        db.execute("UPDATE boxes SET issue=NULL, state='待复核' WHERE issue=?", (iid,))
        db.execute("DELETE FROM issues WHERE id=?", (iid,))
    for order in linked:
        _remove_order_uploads(order["id"])
    if linked:
        primary = linked[0]
        await manager.broadcast(
            {
                "type": "order.changed",
                "order_id": primary["id"],
                "code": primary["code"],
                "action": "DELETE",
                "action_label": ACTION_LABELS["DELETE"],
                "actor": _actor(user),
                "at": stamp,
            }
        )
    return {
        "ok": True,
        "deleted_issue_id": iid,
        "issue_no": f"W-{iid:03d}",
        "deleted_orders": linked,
        "message": f"已删除处置工单 W-{iid:03d}"
        + (
            f"，并同步删除关联协同工单 {len(linked)} 个（{'、'.join(x['code'] for x in linked)}）"
            if linked
            else ""
        ),
    }


# ---------------------------------------------------------------------------
# 建模采集任务：管理员指派 -> 飞手采集上传 -> 入库扫描 -> 后台固废识别
# ---------------------------------------------------------------------------


def _next_survey_code(db) -> str:
    from datetime import datetime

    prefix = "SC-" + datetime.now().strftime("%Y%m%d") + "-"
    codes = [r["code"] for r in db.execute("SELECT code FROM collab_survey_tasks WHERE code LIKE ?", (prefix + "%",))]
    numbers = [int(c.rsplit("-", 1)[-1]) for c in codes if c.rsplit("-", 1)[-1].isdigit()]
    return f"{prefix}{max(numbers, default=0) + 1:03d}"


def _survey_row(db, tid: int):
    row = db.execute("SELECT * FROM collab_survey_tasks WHERE id=?", (tid,)).fetchone()
    return dict(row) if row else None


def _survey_can_view(row, user) -> bool:
    return bool(row) and (user["role"] == "admin" or row["assignee_id"] == user["id"])


def _survey_available_actions(row, user) -> list[str]:
    if not row or not user or not _survey_can_view(row, user):
        return []
    st = row["status"]
    role = user["role"]
    acts: list[str] = []
    if role == "admin":
        if st == "PENDING_DISPATCH":
            acts = ["ASSIGN"]
        elif st == "ASSIGNED":
            acts = ["REASSIGN", "UNASSIGN"]
        elif st in ("IN_PROGRESS", "REJECTED"):
            acts = ["REASSIGN"]
        elif st == "PENDING_REVIEW":
            acts = ["APPROVE", "REJECT"]
    elif role == "pilot" and row["assignee_id"] == user["id"]:
        if st == "ASSIGNED":
            acts = ["ACCEPT", "DECLINE"]
        elif st in ("IN_PROGRESS", "REJECTED"):
            acts = ["SUBMIT"]
    return acts


def _survey_event(db, tid: int, version: int, event_type: str, actor_id, note: str, payload: dict, stamp: str) -> int:
    cur = db.execute(
        "INSERT INTO collab_survey_events(task_id,version,event_type,actor_id,note,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        (tid, version, event_type, actor_id, note or "", dump(payload or {}), stamp),
    )
    return cur.lastrowid


def _survey_staging_root(tid: int) -> Path:
    return WORK / "survey_staging" / f"task_{tid}"


def _survey_stage_path(root: Path, category: str, rel_path: str) -> Path:
    base = root.resolve()
    path = (root / category / rel_path).resolve()
    if not path.is_relative_to(base) or category not in FOLDERS:
        raise ServiceError("草稿文件路径不合法", "BAD_PATH", 400)
    return path


def _survey_data_path(task_row, category: str, rel_path: str) -> Path:
    if category not in FOLDERS:
        raise ServiceError("文件类型目录不合法", "BAD_PATH", 400)
    pit = safe_name(task_row["pit"])
    batch = safe_name(task_row["batch"])
    return under(DATA, f"{pit}/{batch}/{category}/{rel_path}")


def _survey_backup_root(tid: int, submission_no: int) -> Path:
    return WORK / "survey_submitted" / f"task_{tid}" / f"sub_{int(submission_no)}"


def _survey_backup_path(tid: int, submission_no: int, category: str, rel_path: str) -> Path:
    root = _survey_backup_root(tid, submission_no)
    base = root.resolve()
    path = (root / category / rel_path).resolve()
    if not path.is_relative_to(base) or category not in FOLDERS:
        raise ServiceError("采集备份路径不合法", "BAD_PATH", 400)
    return path


def _survey_ensure_ingested(db, row) -> dict:
    """验收时复核 data/<天坑>/<批次> 目录；缺失文件从提交备份恢复并校验。"""
    tid = row["id"]
    pit = safe_name(row["pit"])
    batch = safe_name(row["batch"])
    batch_dir = under(DATA, f"{pit}/{batch}")
    for folder_name in FOLDERS:
        (batch_dir / folder_name).mkdir(parents=True, exist_ok=True)
    file_rows = db.execute(
        "SELECT * FROM collab_survey_files WHERE task_id=? ORDER BY submission_no, category, id",
        (tid,),
    ).fetchall()
    if not file_rows:
        raise ServiceError("该采集任务没有可入库的文件", "NO_FILES", 400)
    restored: list[str] = []
    missing: list[str] = []
    for fr in file_rows:
        cat = fr["category"]
        rel = fr["rel_path"]
        dest = _survey_data_path(row, cat, rel)
        expected_size = int(fr["size"] or 0)
        if dest.is_file() and dest.stat().st_size == expected_size:
            continue
        backup = _survey_backup_path(tid, fr["submission_no"], cat, rel)
        if backup.is_file() and hashfile(backup) == fr["sha256"]:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, dest)
            restored.append(f"{cat}/{rel}")
        else:
            missing.append(fr["original_name"] or rel)
    if missing:
        raise ServiceError(
            "以下文件在 data 目录缺失且无法从提交备份恢复，请让飞手重新上传："
            + "、".join(missing[:6]),
            "INGEST_MISSING",
            409,
        )
    return {
        "relative": f"data/{pit}/{batch}",
        "absolute": str(batch_dir),
        "file_count": len(file_rows),
        "restored": restored,
    }


def _survey_clean_part(part: str) -> str:
    part = str(part).replace("\x00", "").strip()
    part = re.sub(r'[<>:"|?*]', "_", part).rstrip(" .")
    if len(part) > 160:
        stem, suffix = os.path.splitext(part)
        part = stem[:145] + suffix[:12]
    return part


def _survey_route(parts: list[str]):
    """按目录名优先、扩展名其次决定文件应落入的批次子目录。"""
    if not parts:
        return None
    for i, seg in enumerate(parts[:-1]):
        cat = SURVEY_FOLDERS.get(seg.lower())
        if cat:
            rest = parts[i + 1 :]
            if rest:
                return cat, tuple(rest)
    filename = parts[-1]
    ext = Path(filename).suffix.lower()
    low_name = filename.lower()
    if low_name in {"cameras.json", "camera.json"}:
        return "AT", (filename,)
    if ext in SURVEY_IMAGE_EXTS:
        return "images", tuple(parts)
    if ext in {".kml", ".kmz"}:
        return "kml", tuple(parts)
    if ext in SURVEY_CLOUD_EXTS:
        return "geometry", tuple(parts)
    if ext == ".ply":
        joined = "/".join(parts).lower()
        if any(k in joined for k in ("cloud", "point", "点云", "surface")):
            return "geometry", tuple(parts)
        return "models", tuple(parts)
    if ext in SURVEY_MODEL_EXTS:
        return "models", tuple(parts)
    return None


def _survey_unique_rel(base: Path, rel_parts: tuple[str, ...]) -> tuple[str, Path]:
    rel_parts = tuple(p for p in rel_parts if p)
    if not rel_parts:
        raise ServiceError("文件名为空", "BAD_NAME", 400)
    i = 1
    trial = rel_parts
    while True:
        rel_path = "/".join(trial)
        path = (base.joinpath(*trial)).resolve()
        if not path.is_relative_to(base.resolve()):
            raise ServiceError("文件路径不合法", "BAD_PATH", 400)
        if not path.exists():
            return rel_path, path
        stem = Path(rel_parts[-1]).stem
        suffix = Path(rel_parts[-1]).suffix
        trial = rel_parts[:-1] + (f"{stem}-{i + 1}{suffix}",)
        i += 1


def _survey_store_staged(db, tid: int, category: str, rel_parts: tuple[str, ...], original_name: str, src: Path, size: int, sha: str, user_id: int, stamp: str):
    root = _survey_staging_root(tid)
    base = root / category
    rel_path = "/".join(rel_parts)
    existing = db.execute(
        "SELECT * FROM collab_survey_staging WHERE task_id=? AND category=? AND rel_path=?",
        (tid, category, rel_path),
    ).fetchone()
    existing_path = _survey_stage_path(root, category, rel_path)
    if existing and existing_path.is_file():
        if existing["sha256"] == sha:
            return None, "duplicate"
    if existing_path.exists() or existing:
        rel_path, dest = _survey_unique_rel(base, rel_parts)
    else:
        dest = (base.joinpath(*rel_parts)).resolve()
        if not dest.is_relative_to(root.resolve()):
            raise ServiceError("文件路径不合法", "BAD_PATH", 400)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    cur = db.execute(
        """INSERT INTO collab_survey_staging(task_id,category,rel_path,original_name,size,sha256,uploaded_by,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (tid, category, rel_path, original_name[:220], int(size), sha, user_id, stamp),
    )
    return {
        "id": cur.lastrowid,
        "category": category,
        "category_label": SURVEY_FOLDER_LABELS.get(category, category),
        "rel_path": rel_path,
        "original_name": original_name,
        "size": int(size),
        "sha256": sha,
    }, ""


def _survey_ingest_zip(db, tid: int, temp_path: Path, filename: str, user_id: int, stamp: str):
    saved: list[dict] = []
    skipped: list[dict] = []
    incoming_dir = _survey_staging_root(tid) / ".incoming"
    incoming_dir.mkdir(parents=True, exist_ok=True)
    seen = 0
    total = 0
    try:
        with zipfile.ZipFile(temp_path) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > SURVEY_MAX_ZIP_ENTRIES:
                raise ServiceError(f"ZIP 内文件数量超过 {SURVEY_MAX_ZIP_ENTRIES} 个，请只打包所需数据", "ZIP_TOO_MANY", 400)
            for info in infos:
                raw_name = info.filename.replace("\\", "/")
                if info.flag_bits & 0x1:
                    skipped.append({"name": raw_name, "reason": "加密文件已跳过"})
                    continue
                p = PurePosixPath(raw_name)
                if p.is_absolute() or any(seg == ".." for seg in p.parts):
                    skipped.append({"name": raw_name, "reason": "路径不合法"})
                    continue
                parts: list[str] = []
                for seg in p.parts:
                    if seg in ("", ".") or seg == "__MACOSX" or seg.startswith("."):
                        continue
                    clean = _survey_clean_part(seg)
                    if clean:
                        parts.append(clean)
                if not parts:
                    continue
                routed = _survey_route(parts)
                if not routed:
                    skipped.append({"name": raw_name, "reason": "不支持的文件类型"})
                    continue
                category, rel_parts = routed
                total += max(0, int(info.file_size or 0))
                if total > SURVEY_MAX_ZIP_BYTES:
                    raise ServiceError("ZIP 解压后总大小超过 3GB 限制", "ZIP_TOO_LARGE", 413)
                seen += 1
                tmp_file = incoming_dir / f"{uuid.uuid4().hex}.part"
                h = hashlib.sha256()
                size = 0
                try:
                    with zf.open(info, "r") as src, tmp_file.open("wb") as dst:
                        while True:
                            chunk = src.read(SURVEY_UPLOAD_CHUNK)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > SURVEY_MAX_FILE_BYTES:
                                raise ServiceError(f"ZIP 内文件 {raw_name} 超过单文件 2GB 限制", "FILE_TOO_LARGE", 413)
                            h.update(chunk)
                            dst.write(chunk)
                    entry, reason = _survey_store_staged(
                        db, tid, category, rel_parts, parts[-1], tmp_file, size, h.hexdigest(), user_id, stamp
                    )
                    if entry:
                        saved.append(entry)
                    elif reason == "duplicate":
                        skipped.append({"name": raw_name, "reason": "与已上传草稿重复"})
                finally:
                    tmp_file.unlink(missing_ok=True)
    except zipfile.BadZipFile:
        raise ServiceError(f"ZIP 文件 {filename} 损坏或无法读取", "BAD_ZIP", 400)
    finally:
        shutil.rmtree(incoming_dir, ignore_errors=True)
    return saved, skipped


def _survey_ingest_temp(db, tid: int, temp_path: Path, filename: str, user_id: int, stamp: str):
    raw = (filename or "").replace("\\", "/").split("/")[-1]
    clean = _survey_clean_part(raw)
    if not clean:
        return [], [{"name": raw or "未命名文件", "reason": "文件名为空"}]
    ext = Path(clean).suffix.lower()
    if ext == ".zip":
        return _survey_ingest_zip(db, tid, temp_path, clean, user_id, stamp)
    parts = [clean]
    routed = _survey_route(parts)
    if not routed:
        return [], [{"name": clean, "reason": "不支持的文件类型"}]
    category, rel_parts = routed
    size = temp_path.stat().st_size
    sha = hashfile(temp_path)
    entry, reason = _survey_store_staged(db, tid, category, rel_parts, clean, temp_path, size, sha, user_id, stamp)
    if entry:
        return [entry], []
    return [], [{"name": clean, "reason": "与已上传草稿重复" if reason == "duplicate" else "已跳过"}]


def _survey_staging_rows(db, tid: int) -> list[dict]:
    return [
        dict(r)
        for r in db.execute("SELECT * FROM collab_survey_staging WHERE task_id=? ORDER BY id", (tid,))
    ]


def _survey_dto(db, row, user) -> dict:
    tid = row["id"]
    assignee = _user_by_id(db, row["assignee_id"])
    creator = _user_by_id(db, row["created_by"])
    reviewer = _user_by_id(db, row["reviewed_by"])
    latest_no = db.execute(
        "SELECT COALESCE(MAX(submission_no),0) FROM collab_survey_files WHERE task_id=?", (tid,)
    ).fetchone()[0]
    file_rows = (
        db.execute(
            "SELECT * FROM collab_survey_files WHERE task_id=? ORDER BY submission_no, category, id",
            (tid,),
        ).fetchall()
        if latest_no
        else []
    )
    files = []
    counts = {k: 0 for k in SURVEY_FOLDER_LABELS}
    for r in file_rows:
        cat = r["category"]
        counts[cat] = counts.get(cat, 0) + 1
        files.append(
            {
                "id": r["id"],
                "submission_no": r["submission_no"],
                "category": cat,
                "category_label": SURVEY_FOLDER_LABELS.get(cat, cat),
                "rel_path": r["rel_path"],
                "original_name": r["original_name"] or Path(r["rel_path"]).name,
                "size": r["size"],
                "sha256": r["sha256"],
                "created_at": r["created_at"],
                "url": f"/api/collab/survey-files/{r['id']}/raw",
                "preview": cat == "images",
            }
        )
    staging = []
    if user["role"] == "pilot" and row["assignee_id"] == user["id"] and row["status"] in ("IN_PROGRESS", "REJECTED"):
        for r in _survey_staging_rows(db, tid):
            cat = r["category"]
            staging.append(
                {
                    "id": r["id"],
                    "category": cat,
                    "category_label": SURVEY_FOLDER_LABELS.get(cat, cat),
                    "rel_path": r["rel_path"],
                    "original_name": r["original_name"],
                    "size": r["size"],
                    "created_at": r["created_at"],
                    "url": f"/api/collab/survey-staging/{r['id']}/raw",
                    "preview": cat == "images",
                }
            )
    mission = None
    mid = row["mission_id"] or ""
    if mid:
        m = db.execute("SELECT id,pit,batch,active,warnings FROM missions WHERE id=?", (mid,)).fetchone()
        if m:
            try:
                warnings = json.loads(m["warnings"] or "[]")
            except (ValueError, TypeError):
                warnings = []
            img_count = db.execute("SELECT COUNT(*) FROM images WHERE mid=? AND active=1", (mid,)).fetchone()[0]
            mission = {
                "id": m["id"],
                "pit": m["pit"],
                "batch": m["batch"],
                "active": bool(m["active"]),
                "warnings": warnings,
                "image_count": img_count,
            }
    events = []
    for e in db.execute(
        "SELECT * FROM collab_survey_events WHERE task_id=? ORDER BY id DESC LIMIT 20", (tid,)
    ).fetchall():
        actor = _user_by_id(db, e["actor_id"])
        events.append(
            {
                "id": e["id"],
                "version": e["version"],
                "event_type": e["event_type"],
                "action_label": SURVEY_ACTION_LABELS.get(e["event_type"], e["event_type"]),
                "actor": _actor(actor) if actor else None,
                "note": e["note"] or "",
                "payload": _json_or(e["payload"], {}),
                "created_at": e["created_at"],
            }
        )
    events.reverse()
    submit_note = ""
    for e in reversed(events):
        if e["event_type"] == "SUBMIT":
            submit_note = e["note"] or ""
            break
    try:
        task_types = json.loads(row["task_types"] or "[]")
    except (ValueError, TypeError):
        task_types = []
    pit_clean = safe_name(row["pit"])
    batch_clean = safe_name(row["batch"])
    batch_dir = under(DATA, f"{pit_clean}/{batch_clean}")
    stored_count = sum(
        1
        for r in file_rows
        if _survey_data_path(row, r["category"], r["rel_path"]).is_file()
    )
    return {
        "id": tid,
        "code": row["code"],
        "pit": row["pit"],
        "pit_title": row["pit_title"] or row["pit"],
        "region": row["region"] or "",
        "batch": row["batch"],
        "mission_id": mid,
        "location": row["location"] or "",
        "task_types": task_types,
        "requirements": row["requirements"] or "",
        "due": row["due"] or "",
        "status": row["status"],
        "status_label": SURVEY_STATUS_LABELS.get(row["status"], row["status"]),
        "version": row["version"],
        "assignee": _user_brief(assignee) if assignee else None,
        "assignee_online": bool(assignee and assignee["id"] in set(manager.online_user_ids())),
        "created_by_name": creator["display_name"] if creator else "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "submitted_at": row["submitted_at"],
        "reviewed_at": row["reviewed_at"],
        "reviewed_by_name": reviewer["display_name"] if reviewer else "",
        "review_comment": row["review_comment"] or "",
        "closed_at": row["closed_at"],
        "submission_no": latest_no,
        "files": files,
        "file_counts": counts,
        "draft_files": staging,
        "draft_count": len(staging),
        "submit_note": submit_note,
        "mission": mission,
        "events": events,
        "available_actions": _survey_available_actions(row, user),
        "storage_hint": f"data/{row['pit']}/{row['batch']}/",
        "storage": {
            "relative": f"data/{pit_clean}/{batch_clean}",
            "absolute": str(batch_dir),
            "exists": batch_dir.is_dir(),
            "stored_count": stored_count,
        },
        "studio_url": f"/studio?pit={row['pit']}&batch={row['batch']}&review=1",
    }


def _json_or(raw, fallback):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(fallback)) else fallback
    except (ValueError, TypeError):
        return fallback


def _survey_bcast(row, action: str, user, note: str = "") -> dict:
    return {
        "type": "survey.changed",
        "task_id": row["id"],
        "code": row["code"],
        "version": row["version"],
        "action": action,
        "action_label": SURVEY_ACTION_LABELS.get(action, action),
        "actor": _actor(user),
        "assignee_id": row["assignee_id"],
        "status": row["status"],
        "note": note,
    }


def _survey_pits(db) -> list[dict]:
    pits = []
    for p in db.execute("SELECT id,title,region,owner,note FROM pits ORDER BY CASE WHEN id='DEMO' THEN 1 ELSE 0 END, id"):
        missions = [
            {"id": m["id"], "batch": m["batch"], "active": bool(m["active"])}
            for m in db.execute("SELECT id,batch,active FROM missions WHERE pit=? ORDER BY batch DESC", (p["id"],))
        ]
        pits.append(
            {
                "id": p["id"],
                "title": p["title"] or p["id"],
                "region": p["region"] or "",
                "owner": p["owner"] or "",
                "note": p["note"] or "",
                "missions": missions,
            }
        )
    return pits


def _survey_require_status(row, allowed: tuple[str, ...], action: str):
    if row["status"] not in allowed:
        raise ServiceError(
            f"当前任务状态为「{SURVEY_STATUS_LABELS.get(row['status'], row['status'])}」，不能执行该操作",
            "INVALID_STATE",
            409,
        )


@router.post("/api/collab/survey-tasks")
async def survey_create(body: SurveyCreateBody, user=Depends(auth.require_user)):
    _require_admin(user)
    pit_clean = safe_name(body.pit_id)
    batch_clean = safe_name(body.batch)
    if pit_clean.upper() == "DEMO":
        raise ServiceError("DEMO 为教学演示目录，请选择其他天坑或新建天坑", "RESERVED_PIT", 400)
    types: list[str] = []
    for raw in body.task_types:
        t = str(raw or "").strip()[:30]
        if t and t not in types:
            types.append(t)
    endpoint = "POST:/api/collab/survey-tasks"
    req_hash = _request_hash(
        {
            "pit_id": pit_clean,
            "batch": batch_clean,
            "location": body.location,
            "task_types": types,
            "requirements": body.requirements,
            "due": body.due,
            "pilot_id": body.pilot_id,
            "pit_title": body.pit_title,
            "region": body.region,
            "owner": body.owner,
        }
    )
    with connect(True) as db:
        cached = _idem_lookup(db, user["id"], endpoint, body.idempotency_key, req_hash)
        if cached is not None:
            tid = cached["task_id"]
        else:
            busy = db.execute(
                """SELECT code FROM collab_survey_tasks
                   WHERE pit=? AND batch=? AND status IN ('PENDING_DISPATCH','ASSIGNED','IN_PROGRESS','PENDING_REVIEW','REJECTED')
                   ORDER BY id DESC LIMIT 1""",
                (pit_clean, batch_clean),
            ).fetchone()
            if busy:
                raise ServiceError(
                    f"该天坑批次已有进行中的采集任务 {busy['code']}，请更换批次或等待其完成",
                    "BATCH_BUSY",
                    409,
                )
            pit_dir = under(DATA, pit_clean)
            pit_dir.mkdir(parents=True, exist_ok=True)
            pit_json = pit_dir / "pit.json"
            pit_row = db.execute("SELECT * FROM pits WHERE id=?", (pit_clean,)).fetchone()
            if pit_row:
                title = pit_row["title"] or pit_clean
                region = pit_row["region"] or ""
                owner = pit_row["owner"] or ""
            else:
                attrs = {}
                if pit_json.is_file():
                    attrs = _json_or(pit_json.read_text(encoding="utf-8-sig"), {})
                title = str(attrs.get("title") or body.pit_title or "").strip()[:70]
                if not title:
                    raise ServiceError("新建天坑需填写天坑名称", "TITLE_REQUIRED", 400)
                region = str(attrs.get("region") or body.region or "").strip()[:100]
                owner = str(attrs.get("owner") or body.owner or "").strip()[:100]
                if not pit_json.is_file():
                    pit_json.write_text(
                        dump({"title": title, "region": region, "owner": owner, "note": ""}), encoding="utf8"
                    )
                db.execute(
                    "INSERT OR IGNORE INTO pits VALUES(?,?,?,?,?)",
                    (pit_clean, title, region, owner, str(attrs.get("note") or "")),
                )
            batch_dir = under(DATA, f"{pit_clean}/{batch_clean}")
            for folder_name in FOLDERS:
                (batch_dir / folder_name).mkdir(parents=True, exist_ok=True)
            mission_json = batch_dir / "mission.json"
            code = _next_survey_code(db)
            if not mission_json.exists():
                mission_json.write_text(
                    dump({"note": f"采集任务 {code}：{body.location[:180]}"}), encoding="utf8"
                )
            pilot = _target_pilot(db, {"pilot_id": body.pilot_id}) if body.pilot_id else None
            stamp = now()
            status = "ASSIGNED" if pilot else "PENDING_DISPATCH"
            mission_id = uid(pit_clean, batch_clean)
            cur = db.execute(
                """INSERT INTO collab_survey_tasks(code,pit,pit_title,region,batch,mission_id,location,task_types,
                   requirements,due,status,version,assignee_id,created_by,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)""",
                (
                    code,
                    pit_clean,
                    title,
                    region,
                    batch_clean,
                    mission_id,
                    body.location,
                    dump(types),
                    body.requirements,
                    body.due,
                    status,
                    pilot["id"] if pilot else None,
                    user["id"],
                    stamp,
                    stamp,
                ),
            )
            tid = cur.lastrowid
            _survey_event(
                db,
                tid,
                1,
                "CREATE",
                user["id"],
                f"指定位置：{body.location}",
                {
                    "pit": pit_clean,
                    "batch": batch_clean,
                    "task_types": types,
                    "pilot_id": pilot["id"] if pilot else None,
                    "pilot_name": pilot["display_name"] if pilot else "",
                },
                stamp,
            )
            if pilot:
                _survey_event(
                    db,
                    tid,
                    1,
                    "ASSIGN",
                    user["id"],
                    "创建任务时指派飞手",
                    {"pilot_id": pilot["id"], "pilot_name": pilot["display_name"]},
                    stamp,
                )
            _idem_store(db, user["id"], endpoint, body.idempotency_key, req_hash, 200, {"task_id": tid})
    with connect() as db:
        row = _survey_row(db, tid)
        detail = _survey_dto(db, row, user)
    await manager.broadcast(
        {
            "type": "survey.changed",
            "task_id": tid,
            "code": detail["code"],
            "version": detail["version"],
            "action": "CREATE",
            "action_label": SURVEY_ACTION_LABELS["CREATE"],
            "actor": _actor(user),
            "assignee_id": detail["assignee"]["id"] if detail["assignee"] else None,
            "status": detail["status"],
        }
    )
    return detail


@router.get("/api/collab/survey-tasks/{tid}")
def survey_get(tid: int, user=Depends(auth.require_user)):
    with connect() as db:
        row = _survey_row(db, tid)
        if not row:
            raise ServiceError("采集任务不存在", "NOT_FOUND", 404)
        if not _survey_can_view(row, user):
            raise ServiceError("无权查看该采集任务", "FORBIDDEN", 403)
        return _survey_dto(db, row, user)


def _survey_perform_action(tid: int, body: SurveyActionBody, user):
    endpoint = f"POST:/api/collab/survey-tasks/{tid}/actions"
    req_hash = _request_hash({"action": body.action, "expected_version": body.expected_version, "payload": body.payload})
    cleanup_roots: list[Path] = []
    scan_after = False
    bcast = None
    with connect(True) as db:
        row = _survey_row(db, tid)
        if not row:
            raise ServiceError("采集任务不存在", "NOT_FOUND", 404)
        if not _survey_can_view(row, user):
            raise ServiceError("无权操作该采集任务", "FORBIDDEN", 403)
        cached = _idem_lookup(db, user["id"], endpoint, body.idempotency_key, req_hash)
        if cached is not None:
            return cached, None
        if body.expected_version != row["version"]:
            raise ServiceError(
                "该采集任务已被其他操作更新，请刷新后重试",
                "STALE_STATE",
                409,
                {"current": _survey_dto(db, row, user)},
            )
        action = body.action
        allowed = _survey_available_actions(row, user)
        if action not in allowed:
            raise ServiceError(
                f"当前状态不能执行「{SURVEY_ACTION_LABELS.get(action, action)}」，请刷新查看最新状态",
                "INVALID_ACTION",
                409,
                {"current": _survey_dto(db, row, user)},
            )
        payload = body.payload or {}
        stamp = now()
        newver = row["version"] + 1
        note = ""
        assignee_id = row["assignee_id"]
        if action == "ASSIGN":
            _require_admin(user)
            _survey_require_status(row, ("PENDING_DISPATCH",), action)
            pilot = _target_pilot(db, payload)
            reason = _optional_text(payload, "note", 300)
            db.execute(
                "UPDATE collab_survey_tasks SET status='ASSIGNED',assignee_id=?,version=?,updated_at=? WHERE id=?",
                (pilot["id"], newver, stamp, tid),
            )
            assignee_id = pilot["id"]
            _survey_event(
                db, tid, newver, "ASSIGN", user["id"], reason,
                {"pilot_id": pilot["id"], "pilot_name": pilot["display_name"]}, stamp,
            )
            note = f"已指派飞手 {pilot['display_name']}"
        elif action == "REASSIGN":
            _require_admin(user)
            _survey_require_status(row, ("ASSIGNED", "IN_PROGRESS", "REJECTED"), action)
            pilot = _target_pilot(db, payload)
            if pilot["id"] == row["assignee_id"]:
                raise ServiceError("改派需选择其他飞手", "INVALID_PILOT", 400)
            reason = _required_text(payload, "reason", "改派原因", 300)
            old_pilot = _user_by_id(db, row["assignee_id"])
            db.execute("DELETE FROM collab_survey_staging WHERE task_id=?", (tid,))
            cleanup_roots.append(_survey_staging_root(tid))
            db.execute(
                """UPDATE collab_survey_tasks
                   SET status='ASSIGNED',assignee_id=?,review_comment='',version=?,updated_at=? WHERE id=?""",
                (pilot["id"], newver, stamp, tid),
            )
            assignee_id = pilot["id"]
            _survey_event(
                db, tid, newver, "REASSIGN", user["id"], reason,
                {
                    "from_pilot_id": row["assignee_id"],
                    "from_pilot_name": old_pilot["display_name"] if old_pilot else "",
                    "to_pilot_id": pilot["id"],
                    "to_pilot_name": pilot["display_name"],
                    "reason": reason,
                },
                stamp,
            )
            note = f"已改派给 {pilot['display_name']}"
        elif action == "UNASSIGN":
            _require_admin(user)
            _survey_require_status(row, ("ASSIGNED",), action)
            reason = _optional_text(payload, "reason", 300) or "管理员撤回指派"
            old_pilot = _user_by_id(db, row["assignee_id"])
            db.execute("DELETE FROM collab_survey_staging WHERE task_id=?", (tid,))
            cleanup_roots.append(_survey_staging_root(tid))
            db.execute(
                "UPDATE collab_survey_tasks SET status='PENDING_DISPATCH',assignee_id=NULL,version=?,updated_at=? WHERE id=?",
                (newver, stamp, tid),
            )
            assignee_id = None
            _survey_event(
                db, tid, newver, "UNASSIGN", user["id"], reason,
                {"pilot_id": row["assignee_id"], "pilot_name": old_pilot["display_name"] if old_pilot else ""}, stamp,
            )
            note = "已撤回指派，任务回到待派单"
        elif action == "ACCEPT":
            if user["role"] != "pilot":
                raise ServiceError("仅指派的飞手可接单", "FORBIDDEN", 403)
            _survey_require_status(row, ("ASSIGNED",), action)
            db.execute(
                "UPDATE collab_survey_tasks SET status='IN_PROGRESS',version=?,updated_at=? WHERE id=?",
                (newver, stamp, tid),
            )
            _survey_event(db, tid, newver, "ACCEPT", user["id"], "", {}, stamp)
            note = "飞手已接单，开始现场建模与拍照"
        elif action == "DECLINE":
            if user["role"] != "pilot":
                raise ServiceError("仅指派的飞手可拒单", "FORBIDDEN", 403)
            _survey_require_status(row, ("ASSIGNED",), action)
            reason = _required_text(payload, "reason", "拒单原因", 300)
            db.execute("DELETE FROM collab_survey_staging WHERE task_id=?", (tid,))
            cleanup_roots.append(_survey_staging_root(tid))
            db.execute(
                "UPDATE collab_survey_tasks SET status='PENDING_DISPATCH',assignee_id=NULL,version=?,updated_at=? WHERE id=?",
                (newver, stamp, tid),
            )
            assignee_id = None
            _survey_event(
                db, tid, newver, "DECLINE", user["id"], reason,
                {"pilot_id": user["id"], "pilot_name": user["display_name"], "reason": reason}, stamp,
            )
            note = "飞手已拒单，任务回到待派单"
        elif action == "SUBMIT":
            if user["role"] != "pilot":
                raise ServiceError("仅指派的飞手可提交采集数据", "FORBIDDEN", 403)
            _survey_require_status(row, ("IN_PROGRESS", "REJECTED"), action)
            staged = _survey_staging_rows(db, tid)
            if not staged:
                raise ServiceError("请先上传至少一张照片或建模文件再提交", "NO_FILES", 400)
            staging_root = _survey_staging_root(tid)
            pit_clean = safe_name(row["pit"])
            batch_clean = safe_name(row["batch"])
            batch_dir = under(DATA, f"{pit_clean}/{batch_clean}")
            sub_no = (
                db.execute("SELECT COALESCE(MAX(submission_no),0) FROM collab_survey_files WHERE task_id=?", (tid,)).fetchone()[0]
                + 1
            )
            saved = []
            for sr in staged:
                src = _survey_stage_path(staging_root, sr["category"], sr["rel_path"])
                if not src.is_file():
                    raise ServiceError(f"草稿文件缺失：{sr['original_name']}，请移除后重新上传", "FILE_MISSING", 409)
                category = sr["category"]
                rel_parts = tuple(p for p in sr["rel_path"].split("/") if p)
                base = batch_dir / category
                rel_path, dest = _survey_unique_rel(base, rel_parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                backup = _survey_backup_path(tid, sub_no, category, rel_path)
                backup.parent.mkdir(parents=True, exist_ok=True)
                if backup.exists():
                    backup.unlink()
                try:
                    os.link(src, backup)
                except OSError:
                    shutil.copy2(src, backup)
                db.execute(
                    """INSERT INTO collab_survey_files(task_id,submission_no,category,rel_path,original_name,size,sha256,uploaded_by,created_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        tid, sub_no, category, rel_path, sr["original_name"], sr["size"], sr["sha256"],
                        sr["uploaded_by"] or user["id"], stamp,
                    ),
                )
                saved.append({"category": category, "rel_path": rel_path, "original_name": sr["original_name"], "size": sr["size"]})
            db.execute("DELETE FROM collab_survey_staging WHERE task_id=?", (tid,))
            cleanup_roots.append(staging_root)
            mission_id = uid(pit_clean, batch_clean)
            submit_note = _optional_text(payload, "note", 600)
            db.execute(
                """UPDATE collab_survey_tasks
                   SET status='PENDING_REVIEW',mission_id=?,submitted_at=?,review_comment='',version=?,updated_at=? WHERE id=?""",
                (mission_id, stamp, newver, stamp, tid),
            )
            _survey_event(
                db, tid, newver, "SUBMIT", user["id"], submit_note,
                {"submission_no": sub_no, "files": saved, "note": submit_note}, stamp,
            )
            assignee_id = user["id"]
            note = f"已提交 {len(saved)} 个采集文件，等待管理员验收"
            scan_after = True
        elif action == "APPROVE":
            _require_admin(user)
            _survey_require_status(row, ("PENDING_REVIEW",), action)
            comment = _optional_text(payload, "comment", 600)
            ingested = _survey_ensure_ingested(db, row)
            db.execute(
                """UPDATE collab_survey_tasks
                   SET status='COMPLETED',reviewed_by=?,reviewed_at=?,closed_at=?,review_comment=?,version=?,updated_at=? WHERE id=?""",
                (user["id"], stamp, stamp, comment, newver, stamp, tid),
            )
            cleanup_roots.append(WORK / "survey_submitted" / f"task_{tid}")
            _survey_event(
                db, tid, newver, "APPROVE", user["id"], comment,
                {"comment": comment, "ingested": ingested}, stamp,
            )
            scan_after = True
            note = f"管理员验收通过，{ingested['file_count']} 个文件已入库 {ingested['relative']}"
        elif action == "REJECT":
            _require_admin(user)
            _survey_require_status(row, ("PENDING_REVIEW",), action)
            comment = _required_text(payload, "comment", "退回补采原因", 600)
            db.execute(
                """UPDATE collab_survey_tasks
                   SET status='REJECTED',reviewed_by=?,reviewed_at=?,review_comment=?,version=?,updated_at=? WHERE id=?""",
                (user["id"], stamp, comment, newver, stamp, tid),
            )
            _survey_event(db, tid, newver, "REJECT", user["id"], comment, {"comment": comment}, stamp)
            note = "已退回补采"
        else:
            raise ServiceError("不支持的采集任务动作", "INVALID_ACTION", 400)
        updated = _survey_row(db, tid)
        detail = _survey_dto(db, updated, user)
        _idem_store(db, user["id"], endpoint, body.idempotency_key, req_hash, 200, detail)
        bcast = _survey_bcast(updated, action, user, note)
    for root in cleanup_roots:
        shutil.rmtree(root, ignore_errors=True)
    if scan_after:
        try:
            scan_data()
        except Exception:
            pass
        with connect() as db:
            refreshed = _survey_row(db, tid)
            if refreshed:
                detail = _survey_dto(db, refreshed, user)
    return detail, bcast


@router.post("/api/collab/survey-tasks/{tid}/actions")
async def survey_action(tid: int, body: SurveyActionBody, user=Depends(auth.require_user)):
    detail, bcast = _survey_perform_action(tid, body, user)
    if bcast:
        await manager.broadcast(bcast)
    return detail


@router.post("/api/collab/survey-tasks/{tid}/files")
async def survey_upload(tid: int, files: list[UploadFile] = File(...), user=Depends(auth.require_user)):
    if user["role"] != "pilot":
        raise ServiceError("仅指派的飞手可上传采集文件", "FORBIDDEN", 403)
    with connect() as db:
        row = _survey_row(db, tid)
        if not row:
            raise ServiceError("采集任务不存在", "NOT_FOUND", 404)
        if row["assignee_id"] != user["id"]:
            raise ServiceError("该采集任务未指派给你", "FORBIDDEN", 403)
        if row["status"] not in ("IN_PROGRESS", "REJECTED"):
            raise ServiceError(
                f"当前任务状态为「{SURVEY_STATUS_LABELS.get(row['status'], row['status'])}」，请先接单后再上传",
                "INVALID_STATE",
                409,
            )
    incoming_root = WORK / "survey_incoming"
    incoming_root.mkdir(parents=True, exist_ok=True)
    temp_paths: list[tuple[Path, str]] = []
    try:
        for item in files:
            fn = (item.filename or "").replace("\\", "/").split("/")[-1] or "upload.bin"
            tmp = incoming_root / (uuid.uuid4().hex + Path(fn).suffix.lower()[:16])
            total = 0
            with tmp.open("wb") as dst:
                while True:
                    chunk = await item.read(SURVEY_UPLOAD_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > SURVEY_MAX_FILE_BYTES:
                        raise ServiceError(f"文件 {fn} 超过单文件 2GB 限制", "FILE_TOO_LARGE", 413)
                    dst.write(chunk)
            temp_paths.append((tmp, fn))
        saved: list[dict] = []
        skipped: list[dict] = []
        with connect(True) as db:
            row = _survey_row(db, tid)
            if not row:
                raise ServiceError("采集任务不存在", "NOT_FOUND", 404)
            if row["assignee_id"] != user["id"]:
                raise ServiceError("该采集任务未指派给你", "FORBIDDEN", 403)
            if row["status"] not in ("IN_PROGRESS", "REJECTED"):
                raise ServiceError("当前任务状态不能上传文件，请刷新查看", "INVALID_STATE", 409)
            stamp = now()
            newver = row["version"] + 1
            for tmp, fn in temp_paths:
                s, sk = _survey_ingest_temp(db, tid, tmp, fn, user["id"], stamp)
                saved += s
                skipped += sk
            if saved:
                db.execute(
                    "UPDATE collab_survey_tasks SET version=?,updated_at=? WHERE id=?", (newver, stamp, tid)
                )
                _survey_event(
                    db,
                    tid,
                    newver,
                    "UPLOAD",
                    user["id"],
                    f"上传 {len(saved)} 个采集文件",
                    {
                        "saved": len(saved),
                        "skipped": len(skipped),
                        "files": [
                            {"category": x["category"], "rel_path": x["rel_path"], "original_name": x["original_name"], "size": x["size"]}
                            for x in saved
                        ],
                    },
                    stamp,
                )
            updated = _survey_row(db, tid)
            detail = _survey_dto(db, updated, user)
        if saved:
            await manager.broadcast(_survey_bcast(updated, "UPLOAD", user, f"上传 {len(saved)} 个文件"))
        return {"ok": True, "saved": saved, "skipped": skipped, "task": detail}
    finally:
        for tmp, _fn in temp_paths:
            tmp.unlink(missing_ok=True)


@router.delete("/api/collab/survey-tasks/{tid}/drafts/{fid}")
async def survey_delete_draft(tid: int, fid: int, user=Depends(auth.require_user)):
    if user["role"] != "pilot":
        raise ServiceError("仅指派的飞手可移除草稿文件", "FORBIDDEN", 403)
    file_path = None
    with connect(True) as db:
        row = _survey_row(db, tid)
        if not row:
            raise ServiceError("采集任务不存在", "NOT_FOUND", 404)
        if row["assignee_id"] != user["id"]:
            raise ServiceError("该采集任务未指派给你", "FORBIDDEN", 403)
        _survey_require_status(row, ("IN_PROGRESS", "REJECTED"), "DELETE_FILE")
        fr = db.execute("SELECT * FROM collab_survey_staging WHERE id=? AND task_id=?", (fid, tid)).fetchone()
        if not fr:
            raise ServiceError("草稿文件不存在或已提交", "NOT_FOUND", 404)
        file_path = _survey_stage_path(_survey_staging_root(tid), fr["category"], fr["rel_path"])
        db.execute("DELETE FROM collab_survey_staging WHERE id=?", (fid,))
        newver = row["version"] + 1
        stamp = now()
        db.execute("UPDATE collab_survey_tasks SET version=?,updated_at=? WHERE id=?", (newver, stamp, tid))
        _survey_event(
            db, tid, newver, "DELETE_FILE", user["id"], fr["original_name"],
            {"id": fid, "category": fr["category"], "rel_path": fr["rel_path"]}, stamp,
        )
        updated = _survey_row(db, tid)
        detail = _survey_dto(db, updated, user)
    if file_path:
        file_path.unlink(missing_ok=True)
    await manager.broadcast(_survey_bcast(updated, "DELETE_FILE", user, "移除草稿文件"))
    return detail


@router.get("/api/collab/survey-files/{fid}/raw")
def survey_file_raw(fid: int, user=Depends(auth.require_user)):
    with connect() as db:
        fr = db.execute("SELECT * FROM collab_survey_files WHERE id=?", (fid,)).fetchone()
        if not fr:
            raise ServiceError("文件不存在", "NOT_FOUND", 404)
        task = _survey_row(db, fr["task_id"])
        if not task or not _survey_can_view(task, user):
            raise ServiceError("无权查看该文件", "FORBIDDEN", 403)
        path = _survey_data_path(task, fr["category"], fr["rel_path"])
    if not path.is_file():
        raise ServiceError("文件已不在数据目录中", "NOT_FOUND", 404)
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")


@router.get("/api/collab/survey-staging/{fid}/raw")
def survey_staging_raw(fid: int, user=Depends(auth.require_user)):
    with connect() as db:
        fr = db.execute("SELECT * FROM collab_survey_staging WHERE id=?", (fid,)).fetchone()
        if not fr:
            raise ServiceError("草稿文件不存在", "NOT_FOUND", 404)
        task = _survey_row(db, fr["task_id"])
        if not task or not _survey_can_view(task, user):
            raise ServiceError("无权查看该文件", "FORBIDDEN", 403)
        if user["role"] == "pilot" and task["assignee_id"] != user["id"]:
            raise ServiceError("无权查看该文件", "FORBIDDEN", 403)
        path = _survey_stage_path(_survey_staging_root(task["id"]), fr["category"], fr["rel_path"])
    if not path.is_file():
        raise ServiceError("草稿文件不存在", "NOT_FOUND", 404)
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")