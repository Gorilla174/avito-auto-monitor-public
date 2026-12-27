"""Workspace-scoped, metadata-only audit trail. Never store credentials or payload bodies."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

_ALLOWED_DETAIL_KEYS = {"provider", "name", "role", "target_user_id", "status", "trigger_type", "resource_count", "target_email"}


def init_audit_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS workspace_audit_events (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            actor_id TEXT REFERENCES auth_users(id) ON DELETE SET NULL,
            event_type TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            resource_id TEXT,
            details_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS workspace_audit_scope_idx
            ON workspace_audit_events(workspace_id, created_at DESC);
    """)
    conn.commit()


def write_audit_event(
    conn: sqlite3.Connection, workspace_id: str, actor_id: str | None,
    event_type: str, resource_type: str, resource_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    if not event_type or len(event_type) > 80 or not resource_type or len(resource_type) > 40:
        raise ValueError("Invalid audit event metadata.")
    safe_details: dict[str, str | int | bool] = {}
    for key, value in (details or {}).items():
        if key not in _ALLOWED_DETAIL_KEYS:
            continue
        if isinstance(value, (str, int, bool)) and len(str(value)) <= 160:
            safe_details[key] = value
    conn.execute(
        """INSERT INTO workspace_audit_events
           (id,workspace_id,actor_id,event_type,resource_type,resource_id,details_json,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (str(uuid.uuid4()), workspace_id, actor_id, event_type, resource_type,
         resource_id, json.dumps(safe_details, ensure_ascii=False),
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def list_audit_events(
    conn: sqlite3.Connection, workspace_id: str, limit: int = 100,
) -> list[dict[str, Any]]:
    bounded = max(1, min(int(limit), 200))
    rows = conn.execute(
        """SELECT e.id,e.actor_id,u.email AS actor_email,e.event_type,e.resource_type,
                  e.resource_id,e.details_json,e.created_at
           FROM workspace_audit_events e
           LEFT JOIN auth_users u ON u.id=e.actor_id
           WHERE e.workspace_id=? ORDER BY e.created_at DESC,e.rowid DESC LIMIT ?""",
        (workspace_id, bounded),
    ).fetchall()
    return [{
        "id": row["id"], "actor_id": row["actor_id"], "actor_email": row["actor_email"],
        "event_type": row["event_type"], "resource_type": row["resource_type"],
        "resource_id": row["resource_id"], "details": json.loads(row["details_json"]),
        "created_at": row["created_at"],
    } for row in rows]
