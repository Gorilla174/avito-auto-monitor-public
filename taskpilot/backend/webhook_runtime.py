"""Tenant-scoped inbound webhook integrations for business event notifications."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


MAX_EVENTS_PER_MINUTE = 30


def _secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def init_webhook_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS workspace_webhooks (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            created_by TEXT NOT NULL REFERENCES auth_users(id),
            name TEXT NOT NULL,
            secret_hash TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
            created_at TEXT NOT NULL,
            last_received_at TEXT
        );
        CREATE INDEX IF NOT EXISTS workspace_webhooks_scope_idx
            ON workspace_webhooks(workspace_id, created_at DESC);

        CREATE TABLE IF NOT EXISTS workspace_webhook_events (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            webhook_id TEXT NOT NULL REFERENCES workspace_webhooks(id) ON DELETE CASCADE,
            idempotency_key TEXT,
            received_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('processing','delivered','failed')),
            preview TEXT NOT NULL,
            error TEXT,
            UNIQUE(webhook_id, idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS workspace_webhook_events_rate_idx
            ON workspace_webhook_events(webhook_id, received_at);
        CREATE INDEX IF NOT EXISTS workspace_webhook_events_scope_idx
            ON workspace_webhook_events(workspace_id, webhook_id, received_at DESC);
    """)
    conn.commit()


def create_webhook(
    conn: sqlite3.Connection, workspace_id: str, user_id: str, name: str, now: datetime
) -> dict[str, Any]:
    clean_name = " ".join(name.strip().split())
    if not 2 <= len(clean_name) <= 80:
        raise ValueError("Название webhook должно содержать от 2 до 80 символов.")
    webhook_id = str(uuid.uuid4())
    secret = "tpwh_" + secrets.token_urlsafe(32)
    now_text = now.isoformat()
    conn.execute(
        """INSERT INTO workspace_webhooks
           (id,workspace_id,created_by,name,secret_hash,created_at)
           VALUES(?,?,?,?,?,?)""",
        (webhook_id, workspace_id, user_id, clean_name, _secret_hash(secret), now_text)
    )
    conn.commit()
    return {
        "id": webhook_id, "name": clean_name, "secret": secret,
        "endpoint": f"/api/inbound/{webhook_id}", "created_at": now_text,
    }


def list_webhooks(conn: sqlite3.Connection, workspace_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT w.id,w.name,w.enabled,w.created_at,w.last_received_at,
                  COUNT(e.id) AS event_count
           FROM workspace_webhooks w
           LEFT JOIN workspace_webhook_events e ON e.webhook_id=w.id
           WHERE w.workspace_id=?
           GROUP BY w.id ORDER BY w.created_at DESC""",
        (workspace_id,)
    ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]


def get_webhook_for_auth(
    conn: sqlite3.Connection, webhook_id: str, secret: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT id,workspace_id,name,secret_hash,enabled
           FROM workspace_webhooks WHERE id=?""", (webhook_id,)
    ).fetchone()
    if not row or not row["enabled"]:
        return None
    if not hmac.compare_digest(row["secret_hash"], _secret_hash(secret)):
        return None
    return {key: row[key] for key in row.keys()}


def disable_webhook(conn: sqlite3.Connection, workspace_id: str, webhook_id: str) -> bool:
    changed = conn.execute(
        "UPDATE workspace_webhooks SET enabled=0 WHERE id=? AND workspace_id=?",
        (webhook_id, workspace_id)
    ).rowcount
    conn.commit()
    return changed == 1


def recent_event_count(conn: sqlite3.Connection, webhook_id: str, now: datetime) -> int:
    cutoff = (now - timedelta(minutes=1)).isoformat()
    return int(conn.execute(
        """SELECT COUNT(*) FROM workspace_webhook_events
           WHERE webhook_id=? AND received_at>?""", (webhook_id, cutoff)
    ).fetchone()[0])


def reserve_webhook_event(
    conn: sqlite3.Connection, webhook: dict[str, Any], idempotency_key: str | None,
    preview: str, now: datetime
) -> tuple[str | None, bool]:
    now_text = now.isoformat()
    conn.execute("BEGIN IMMEDIATE")
    if recent_event_count(conn, webhook["id"], now) >= MAX_EVENTS_PER_MINUTE:
        conn.rollback()
        raise ValueError("Превышен лимит входящих событий. Повтори запрос позже.")
    if idempotency_key:
        existing = conn.execute(
            """SELECT id,status FROM workspace_webhook_events
               WHERE webhook_id=? AND idempotency_key=?""",
            (webhook["id"], idempotency_key)
        ).fetchone()
        if existing and existing["status"] in {"processing", "delivered"}:
            return None, True
        if existing and existing["status"] == "failed":
            conn.execute(
                """UPDATE workspace_webhook_events SET status='processing',
                   received_at=?,preview=?,error=NULL WHERE id=?""",
                (now_text, preview[:600], existing["id"])
            )
            conn.execute(
                "UPDATE workspace_webhooks SET last_received_at=? WHERE id=?",
                (now_text, webhook["id"])
            )
            conn.commit()
            return existing["id"], False

    event_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO workspace_webhook_events
           (id,workspace_id,webhook_id,idempotency_key,received_at,status,preview)
           VALUES(?,?,?,?,?,'processing',?)""",
        (event_id, webhook["workspace_id"], webhook["id"], idempotency_key,
         now_text, preview[:600])
    )
    conn.execute(
        "UPDATE workspace_webhooks SET last_received_at=? WHERE id=?",
        (now_text, webhook["id"])
    )
    conn.commit()
    return event_id, False


def finish_webhook_event(
    conn: sqlite3.Connection, event_id: str, success: bool, error: str | None = None
) -> None:
    conn.execute(
        """UPDATE workspace_webhook_events SET status=?,error=?
           WHERE id=? AND status='processing'""",
        ("delivered" if success else "failed", error[:80] if error else None, event_id)
    )
    conn.commit()


def list_webhook_events(
    conn: sqlite3.Connection, workspace_id: str, webhook_id: str, limit: int = 30
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT id,received_at,status,preview,error FROM workspace_webhook_events
           WHERE workspace_id=? AND webhook_id=?
           ORDER BY received_at DESC LIMIT ?""",
        (workspace_id, webhook_id, max(1, min(int(limit), 100)))
    ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]
