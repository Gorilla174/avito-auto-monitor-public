"""Development foundation for TaskPilot customer identities and workspaces.

Customer automation configuration is stored separately from legacy operator
tasks. This module owns identity and membership primitives; execution remains
disabled for customer-owned configurations until a tenant-aware worker exists.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


SESSION_HOURS = 12


def init_auth_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS auth_users (
            id TEXT PRIMARY KEY,
            email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_salt BLOB NOT NULL,
            password_hash BLOB NOT NULL,
            created_at TEXT NOT NULL,
            disabled INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS workspaces (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            created_by TEXT NOT NULL REFERENCES auth_users(id)
        );
        CREATE TABLE IF NOT EXISTS workspace_memberships (
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK(role IN ('owner','admin','member','viewer')),
            created_at TEXT NOT NULL,
            PRIMARY KEY(workspace_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS workspace_members_user_idx
            ON workspace_memberships(user_id, workspace_id);
        CREATE INDEX IF NOT EXISTS auth_sessions_user_idx
            ON auth_sessions(user_id, expires_at);
    """)
    conn.commit()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def _normalise_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > 254 or value.count("@") != 1:
        raise ValueError("Укажи корректный адрес электронной почты.")
    local, domain = value.split("@")
    if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        raise ValueError("Укажи корректный адрес электронной почты.")
    if any(ch.isspace() for ch in value):
        raise ValueError("Укажи корректный адрес электронной почты.")
    return value


def _password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _new_session(conn: sqlite3.Connection, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = _now()
    conn.execute(
        "INSERT INTO auth_sessions(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)",
        (hashlib.sha256(token.encode()).hexdigest(), user_id,
         _iso(now + timedelta(hours=SESSION_HOURS)), _iso(now))
    )
    return token


def register_user(conn: sqlite3.Connection, email: str, password: str, workspace_name: str) -> dict[str, Any]:
    email = _normalise_email(email)
    workspace_name = workspace_name.strip()
    if len(password) < 12:
        raise ValueError("Пароль должен содержать не менее 12 символов.")
    if len(password) > 256:
        raise ValueError("Пароль слишком длинный.")
    if not 2 <= len(workspace_name) <= 80:
        raise ValueError("Название рабочего пространства должно быть от 2 до 80 символов.")
    if conn.execute("SELECT 1 FROM auth_users WHERE email = ?", (email,)).fetchone():
        raise ValueError("Аккаунт с таким email уже существует.")

    user_id, workspace_id = str(uuid.uuid4()), str(uuid.uuid4())
    now = _iso(_now())
    salt = secrets.token_bytes(16)
    digest = _password_hash(password, salt)
    conn.execute(
        "INSERT INTO auth_users(id,email,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",
        (user_id, email, salt, digest, now)
    )
    conn.execute(
        "INSERT INTO workspaces(id,name,created_at,created_by) VALUES(?,?,?,?)",
        (workspace_id, workspace_name, now, user_id)
    )
    conn.execute(
        "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)",
        (workspace_id, user_id, "owner", now)
    )
    token = _new_session(conn, user_id)
    conn.commit()
    return {"user_id": user_id, "email": email, "workspace_id": workspace_id,
            "workspace_name": workspace_name, "role": "owner", "access_token": token,
            "token_type": "bearer", "expires_in": SESSION_HOURS * 3600}


def login_user(conn: sqlite3.Connection, email: str, password: str) -> dict[str, Any]:
    email = _normalise_email(email)
    row = conn.execute(
        "SELECT id,email,password_salt,password_hash,disabled FROM auth_users WHERE email = ?",
        (email,)
    ).fetchone()
    if not row or row["disabled"]:
        raise ValueError("Неверный email или пароль.")
    candidate = _password_hash(password, row["password_salt"])
    if not hmac.compare_digest(candidate, row["password_hash"]):
        raise ValueError("Неверный email или пароль.")
    token = _new_session(conn, row["id"])
    conn.commit()
    return {"user_id": row["id"], "email": row["email"], "access_token": token,
            "token_type": "bearer", "expires_in": SESSION_HOURS * 3600}


def get_session_user(conn: sqlite3.Connection, token: str) -> dict[str, Any] | None:
    if not token or len(token) > 256:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    row = conn.execute("""
        SELECT u.id, u.email FROM auth_sessions s
        JOIN auth_users u ON u.id = s.user_id
        WHERE s.token_hash = ? AND s.revoked_at IS NULL
          AND s.expires_at > ? AND u.disabled = 0
    """, (token_hash, _iso(_now()))).fetchone()
    return dict(row) if row else None


def revoke_session(conn: sqlite3.Connection, token: str) -> None:
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    conn.execute(
        "UPDATE auth_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
        (_iso(_now()), token_hash)
    )
    conn.commit()


def list_user_workspaces(conn: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("""
        SELECT w.id, w.name, m.role, w.created_at
        FROM workspaces w
        JOIN workspace_memberships m ON m.workspace_id = w.id
        WHERE m.user_id = ?
        ORDER BY w.created_at
    """, (user_id,)).fetchall()
    return [dict(row) for row in rows]


def create_workspace(conn: sqlite3.Connection, user_id: str, name: str) -> dict[str, Any]:
    name = name.strip()
    if not 2 <= len(name) <= 80:
        raise ValueError("Название рабочего пространства должно быть от 2 до 80 символов.")
    if not conn.execute("SELECT 1 FROM auth_users WHERE id = ? AND disabled = 0", (user_id,)).fetchone():
        raise ValueError("Пользователь не найден.")
    workspace_id, now = str(uuid.uuid4()), _iso(_now())
    conn.execute("INSERT INTO workspaces(id,name,created_at,created_by) VALUES(?,?,?,?)",
                 (workspace_id, name, now, user_id))
    conn.execute(
        "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)",
        (workspace_id, user_id, "owner", now)
    )
    conn.commit()
    return {"id": workspace_id, "name": name, "role": "owner", "created_at": now}
