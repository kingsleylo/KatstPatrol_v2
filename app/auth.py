"""账号、密码哈希与多设备会话。协同接口使用独立会话表，不依赖浏览器本地操作人。"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import hmac
import os
import secrets

from fastapi import HTTPException, Request

from .store import connect, now

COOKIE_NAME = "karst_session"
SESSION_DAYS = 7
PBKDF2_ITERATIONS = 120_000
DEFAULT_USERS = (
    ("admin", "admin123", "调度管理员", "admin"),
    ("admin2", "admin123", "复核管理员", "admin"),
    ("pilot", "pilot123", "飞手 01", "pilot"),
)
ROLE_LABELS = {"admin": "管理员", "pilot": "飞手"}


def _hash_password(password: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, iterations, salt_hex, digest_hex = encoded.split("$", 3)
        if scheme != "pbkdf2":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        ).hex()
        return hmac.compare_digest(candidate, digest_hex)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def public_user(row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "role_label": ROLE_LABELS.get(row["role"], row["role"]),
    }


def init_schema(db) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS collab_users(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          username TEXT NOT NULL UNIQUE,
          display_name TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('admin','pilot')),
          password_hash TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS collab_sessions(
          token_hash TEXT PRIMARY KEY,
          user_id INTEGER NOT NULL REFERENCES collab_users(id),
          device TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL,
          last_seen_at TEXT NOT NULL,
          expires_at TEXT NOT NULL,
          revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_collab_sessions_user ON collab_sessions(user_id);
        """
    )


def _env_password(username: str, fallback: str) -> str:
    key = f"KARST_{username.upper()}_PASSWORD"
    return os.getenv(key) or fallback


def seed_users(db) -> None:
    stamp = now()
    for username, fallback, display_name, role in DEFAULT_USERS:
        exists = db.execute("SELECT 1 FROM collab_users WHERE username=?", (username,)).fetchone()
        if exists:
            continue
        db.execute(
            "INSERT INTO collab_users(username,display_name,role,password_hash,active,created_at) "
            "VALUES(?,?,?,?,1,?)",
            (
                username,
                display_name,
                role,
                _hash_password(_env_password(username, fallback)),
                stamp,
            ),
        )


def authenticate(db, username: str, password: str):
    row = db.execute("SELECT * FROM collab_users WHERE username=?", (username.strip(),)).fetchone()
    if not row or not row["active"] or not verify_password(password, row["password_hash"]):
        return None
    return dict(row)


def create_session(db, user_id: int, device: str = "") -> tuple[str, str]:
    token = secrets.token_urlsafe(36)
    created = datetime.now().astimezone()
    expires = created + timedelta(days=SESSION_DAYS)
    db.execute(
        "INSERT INTO collab_sessions(token_hash,user_id,device,created_at,last_seen_at,expires_at,revoked_at) "
        "VALUES(?,?,?,?,?,?,NULL)",
        (
            _token_hash(token),
            user_id,
            (device or "")[:240],
            created.isoformat(timespec="seconds"),
            created.isoformat(timespec="seconds"),
            expires.isoformat(timespec="seconds"),
        ),
    )
    return token, expires.isoformat(timespec="seconds")


def _session_from_token(token: str | None):
    if not token:
        return None
    with connect() as db:
        row = db.execute(
            """SELECT u.*, s.expires_at, s.revoked_at
               FROM collab_sessions s JOIN collab_users u ON u.id=s.user_id
               WHERE s.token_hash=?""",
            (_token_hash(token),),
        ).fetchone()
    if not row or not row["active"] or row["revoked_at"]:
        return None
    try:
        expires = datetime.fromisoformat(row["expires_at"])
    except ValueError:
        return None
    if expires <= datetime.now().astimezone():
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "role_label": ROLE_LABELS.get(row["role"], row["role"]),
    }


def token_from_request(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.cookies.get(COOKIE_NAME)


def user_from_request(request: Request):
    return _session_from_token(token_from_request(request))


def user_from_token(token: str | None):
    return _session_from_token(token)


def revoke_token(token: str | None) -> None:
    if not token:
        return
    with connect(True) as db:
        db.execute(
            "UPDATE collab_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
            (now(), _token_hash(token)),
        )


def require_user(request: Request) -> dict:
    user = user_from_request(request)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="请先登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def demo_accounts() -> list[dict]:
    """仅用于本地演示的账号提示；设置 KARST_DEMO_HINTS=0 可关闭。"""
    if os.getenv("KARST_DEMO_HINTS", "1") == "0":
        return []
    hints = []
    for username, fallback, display_name, role in DEFAULT_USERS:
        if os.getenv(f"KARST_{username.upper()}_PASSWORD"):
            password = ""
        else:
            password = fallback
        hints.append(
            {
                "username": username,
                "display_name": display_name,
                "role": role,
                "role_label": ROLE_LABELS.get(role, role),
                "password_hint": password,
            }
        )
    return hints