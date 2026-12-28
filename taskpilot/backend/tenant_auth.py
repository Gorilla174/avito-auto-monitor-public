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
        CREATE TABLE IF NOT EXISTS auth_login_attempts (
            email TEXT PRIMARY KEY COLLATE NOCASE,
            failures INTEGER NOT NULL,
            window_started_at TEXT NOT NULL,
            blocked_until TEXT
        );
        CREATE TABLE IF NOT EXISTS workspace_invites (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            email TEXT NOT NULL COLLATE NOCASE,
            role TEXT NOT NULL CHECK(role IN ('admin','member','viewer')),
            token_hash TEXT NOT NULL UNIQUE,
            created_by TEXT NOT NULL REFERENCES auth_users(id),
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            accepted_at TEXT
        );
        CREATE INDEX IF NOT EXISTS workspace_invites_workspace_idx
            ON workspace_invites(workspace_id, created_at DESC);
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


LOGIN_FAILURE_LIMIT = 5
LOGIN_FAILURE_WINDOW_MINUTES = 15


def login_user(conn: sqlite3.Connection, email: str, password: str) -> dict[str, Any]:
    email = _normalise_email(email)
    now = _now()
    now_text = _iso(now)
    attempts = conn.execute(
        "SELECT failures, window_started_at, blocked_until FROM auth_login_attempts WHERE email=?",
        (email,)
    ).fetchone()
    if attempts and attempts["blocked_until"] and attempts["blocked_until"] > now_text:
        raise ValueError("Слишком много неудачных попыток. Попробуй снова через 15 минут.")

    row = conn.execute(
        "SELECT id,email,password_salt,password_hash,disabled FROM auth_users WHERE email = ?",
        (email,)
    ).fetchone()
    valid = False
    if row and not row["disabled"]:
        candidate = _password_hash(password, row["password_salt"])
        valid = hmac.compare_digest(candidate, row["password_hash"])
    if not valid:
        if attempts and now - datetime.fromisoformat(attempts["window_started_at"]) < timedelta(minutes=LOGIN_FAILURE_WINDOW_MINUTES):
            failures = attempts["failures"] + 1
            window_start = attempts["window_started_at"]
        else:
            failures = 1
            window_start = now_text
        blocked_until = _iso(now + timedelta(minutes=LOGIN_FAILURE_WINDOW_MINUTES)) if failures >= LOGIN_FAILURE_LIMIT else None
        conn.execute(
            """INSERT INTO auth_login_attempts(email,failures,window_started_at,blocked_until)
               VALUES(?,?,?,?)
               ON CONFLICT(email) DO UPDATE SET
                 failures=excluded.failures,
                 window_started_at=excluded.window_started_at,
                 blocked_until=excluded.blocked_until""",
            (email, failures, window_start, blocked_until)
        )
        conn.commit()
        raise ValueError("Неверный email или пароль.")
    conn.execute("DELETE FROM auth_login_attempts WHERE email=?", (email,))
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




INVITE_HOURS = 72
WORKSPACE_ROLES = {"owner", "admin", "member", "viewer"}


def create_workspace_invite(
    conn: sqlite3.Connection, workspace_id: str, actor_id: str,
    email: str, role: str, *, commit: bool = True
) -> dict[str, Any]:
    email = _normalise_email(email)
    if role not in {"admin", "member", "viewer"}:
        raise ValueError("Можно назначить роль admin, member или viewer.")
    membership = conn.execute(
        "SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?",
        (workspace_id, actor_id)
    ).fetchone()
    if not membership or membership["role"] not in {"owner", "admin"}:
        raise PermissionError("Только владелец или администратор может приглашать сотрудников.")
    if role == "admin" and membership["role"] != "owner":
        raise PermissionError("Назначать администраторов может только владелец.")
    existing = conn.execute(
        """SELECT 1 FROM workspace_memberships m
           JOIN auth_users u ON u.id=m.user_id
           WHERE m.workspace_id=? AND u.email=?""",
        (workspace_id, email)
    ).fetchone()
    if existing:
        raise ValueError("Этот пользователь уже состоит в рабочем пространстве.")
    token = secrets.token_urlsafe(32)
    now = _now()
    invite_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO workspace_invites
           (id,workspace_id,email,role,token_hash,created_by,created_at,expires_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (invite_id, workspace_id, email, role,
         hashlib.sha256(token.encode()).hexdigest(), actor_id,
         _iso(now), _iso(now + timedelta(hours=INVITE_HOURS)))
    )
    if commit:
        conn.commit()
    return {"invite_id": invite_id, "email": email, "role": role,
            "token": token, "expires_at": _iso(now + timedelta(hours=INVITE_HOURS))}


def accept_workspace_invite(
    conn: sqlite3.Connection, token: str, user_id: str
) -> dict[str, Any]:
    if not token or len(token) > 256:
        raise ValueError("Приглашение недействительно или истекло.")
    user = conn.execute(
        "SELECT email FROM auth_users WHERE id=? AND disabled=0", (user_id,)
    ).fetchone()
    if not user:
        raise ValueError("Пользователь не найден.")
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    invite = conn.execute(
        """SELECT * FROM workspace_invites
           WHERE token_hash=? AND accepted_at IS NULL AND expires_at>?""",
        (token_hash, _iso(_now()))
    ).fetchone()
    if not invite or invite["email"].lower() != user["email"].lower():
        raise ValueError("Приглашение недействительно, истекло или предназначено другому email.")
    conn.execute(
        """INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at)
           VALUES(?,?,?,?)""",
        (invite["workspace_id"], user_id, invite["role"], _iso(_now()))
    )
    conn.execute(
        "UPDATE workspace_invites SET accepted_at=? WHERE id=? AND accepted_at IS NULL",
        (_iso(_now()), invite["id"])
    )
    conn.commit()
    return {"workspace_id": invite["workspace_id"], "role": invite["role"]}


def change_workspace_member_role(
    conn: sqlite3.Connection, workspace_id: str, actor_id: str,
    target_user_id: str, new_role: str
) -> None:
    if new_role not in WORKSPACE_ROLES:
        raise ValueError("Неизвестная роль.")
    actor = conn.execute(
        "SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?",
        (workspace_id, actor_id)
    ).fetchone()
    target = conn.execute(
        "SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?",
        (workspace_id, target_user_id)
    ).fetchone()
    if not actor or actor["role"] != "owner":
        raise PermissionError("Изменять роли участников может только владелец.")
    if not target:
        raise ValueError("Участник не найден.")
    if target["role"] == "owner" or new_role == "owner":
        raise ValueError("Роль владельца нельзя передать через эту операцию.")
    conn.execute(
        "UPDATE workspace_memberships SET role=? WHERE workspace_id=? AND user_id=?",
        (new_role, workspace_id, target_user_id)
    )
    conn.commit()


def remove_workspace_member(
    conn: sqlite3.Connection, workspace_id: str, actor_id: str,
    target_user_id: str
) -> None:
    actor = conn.execute(
        "SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?",
        (workspace_id, actor_id)
    ).fetchone()
    target = conn.execute(
        "SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?",
        (workspace_id, target_user_id)
    ).fetchone()
    if not actor or actor["role"] != "owner":
        raise PermissionError("Удалять участников может только владелец.")
    if not target:
        raise ValueError("Участник не найден.")
    if target["role"] == "owner" or actor_id == target_user_id:
        raise ValueError("Нельзя удалить владельца рабочего пространства.")
    conn.execute(
        "DELETE FROM workspace_memberships WHERE workspace_id=? AND user_id=?",
        (workspace_id, target_user_id)
    )
    conn.commit()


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
