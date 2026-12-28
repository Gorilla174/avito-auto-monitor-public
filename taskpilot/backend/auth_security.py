"""Account security primitives: one-time email tokens and persistent IP throttling."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

TOKEN_TTL_MINUTES = 30
RESET_TTL_MINUTES = 30
IP_WINDOW_SECONDS = 60
IP_MAX_REQUESTS = 60
AUTH_IP_MAX_REQUESTS = 10


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.isoformat()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def init_security_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS auth_email_tokens (
      id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
      token_hash TEXT NOT NULL UNIQUE, purpose TEXT NOT NULL CHECK(purpose IN ('verify','reset')),
      expires_at TEXT NOT NULL, consumed_at TEXT, created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS auth_email_tokens_lookup ON auth_email_tokens(token_hash,purpose,expires_at);
    CREATE TABLE IF NOT EXISTS api_ip_buckets (
      bucket_key TEXT PRIMARY KEY, window_start INTEGER NOT NULL, request_count INTEGER NOT NULL,
      blocked_until INTEGER
    );
    CREATE INDEX IF NOT EXISTS api_ip_buckets_window ON api_ip_buckets(window_start);
    """)
    # Safe migration for existing customer accounts.
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(auth_users)")}
    if "email_verified_at" not in columns:
        conn.execute("ALTER TABLE auth_users ADD COLUMN email_verified_at TEXT")
    conn.commit()


def issue_email_token(conn: sqlite3.Connection, user_id: str, purpose: str) -> str:
    if purpose not in {"verify", "reset"}:
        raise ValueError("Unsupported token purpose")
    token = secrets.token_urlsafe(40)
    now = now_utc()
    ttl = TOKEN_TTL_MINUTES if purpose == "verify" else RESET_TTL_MINUTES
    conn.execute("UPDATE auth_email_tokens SET consumed_at=? WHERE user_id=? AND purpose=? AND consumed_at IS NULL",
                 (iso(now), user_id, purpose))
    conn.execute(
      "INSERT INTO auth_email_tokens(id,user_id,token_hash,purpose,expires_at,created_at) VALUES(?,?,?,?,?,?)",
      (secrets.token_hex(16), user_id, token_hash(token), purpose, iso(now+timedelta(minutes=ttl)), iso(now))
    )
    conn.commit()
    return token


def consume_email_token(conn: sqlite3.Connection, token: str, purpose: str) -> str | None:
    if not token or len(token) > 256 or purpose not in {"verify", "reset"}:
        return None
    now = iso(now_utc())
    row = conn.execute(
      """SELECT id,user_id FROM auth_email_tokens
         WHERE token_hash=? AND purpose=? AND consumed_at IS NULL AND expires_at>?""",
      (token_hash(token), purpose, now)
    ).fetchone()
    if not row:
        return None
    cur = conn.execute(
      "UPDATE auth_email_tokens SET consumed_at=? WHERE id=? AND consumed_at IS NULL",
      (now, row["id"])
    )
    if cur.rowcount != 1:
        return None
    conn.commit()
    return row["user_id"]


def mark_email_verified(conn: sqlite3.Connection, user_id: str) -> None:
    conn.execute("UPDATE auth_users SET email_verified_at=? WHERE id=?", (iso(now_utc()), user_id))
    conn.execute("UPDATE auth_email_tokens SET consumed_at=? WHERE user_id=? AND purpose='verify' AND consumed_at IS NULL",
                 (iso(now_utc()), user_id))
    conn.commit()


def email_is_verified(conn: sqlite3.Connection, user_id: str) -> bool:
    row = conn.execute("SELECT email_verified_at FROM auth_users WHERE id=?", (user_id,)).fetchone()
    return bool(row and row["email_verified_at"])


def reset_password(conn: sqlite3.Connection, user_id: str, password: str) -> None:
    if len(password) < 12 or len(password) > 256:
        raise ValueError("Пароль должен содержать от 12 до 256 символов.")
    from tenant_auth import _password_hash
    salt = secrets.token_bytes(16)
    digest = _password_hash(password, salt)
    now = iso(now_utc())
    conn.execute("UPDATE auth_users SET password_salt=?,password_hash=? WHERE id=?", (salt,digest,user_id))
    conn.execute("UPDATE auth_sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL", (now,user_id))
    conn.execute("UPDATE auth_email_tokens SET consumed_at=? WHERE user_id=? AND consumed_at IS NULL", (now,user_id))
    conn.commit()


def consume_ip_request(conn: sqlite3.Connection, ip: str, route_class: str, now_epoch: int | None = None) -> tuple[bool,int]:
    """Atomic SQLite fixed-window limiter. Caller must provide a normalized trusted client IP."""
    if not ip or len(ip) > 64:
        ip = "unknown"
    now = int(now_epoch if now_epoch is not None else now_utc().timestamp())
    window = AUTH_IP_MAX_REQUESTS if route_class == "auth" else IP_MAX_REQUESTS
    span = IP_WINDOW_SECONDS
    key = hashlib.sha256((route_class + "|" + ip).encode()).hexdigest()
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute("SELECT window_start,request_count,blocked_until FROM api_ip_buckets WHERE bucket_key=?", (key,)).fetchone()
    if row and row["blocked_until"] and row["blocked_until"] > now:
        return False, row["blocked_until"] - now
    if not row or now - row["window_start"] >= span:
        conn.execute("""INSERT INTO api_ip_buckets(bucket_key,window_start,request_count,blocked_until)
          VALUES(?,?,1,NULL) ON CONFLICT(bucket_key) DO UPDATE SET
          window_start=excluded.window_start,request_count=1,blocked_until=NULL""", (key,now))
        conn.commit()
        return True, 0
    count = row["request_count"] + 1
    blocked_until = now + span if count > window else None
    conn.execute("UPDATE api_ip_buckets SET request_count=?,blocked_until=? WHERE bucket_key=?",
                 (count,blocked_until,key))
    conn.commit()
    return (blocked_until is None, 0 if blocked_until is None else span)
