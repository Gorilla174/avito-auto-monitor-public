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
            last_received_at TEXT,
            filters_json TEXT NOT NULL DEFAULT '{}',
            message_template TEXT NOT NULL DEFAULT '📨 {{webhook_name}}\n\n{{payload}}'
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
            outcome TEXT NOT NULL DEFAULT 'sent',
            preview TEXT NOT NULL,
            error TEXT,
            UNIQUE(webhook_id, idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS workspace_webhook_events_rate_idx
            ON workspace_webhook_events(webhook_id, received_at);
        CREATE INDEX IF NOT EXISTS workspace_webhook_events_scope_idx
            ON workspace_webhook_events(workspace_id, webhook_id, received_at DESC);
    """)
    webhook_columns = {row["name"] for row in conn.execute("PRAGMA table_info(workspace_webhooks)")}
    if "filters_json" not in webhook_columns:
        conn.execute("ALTER TABLE workspace_webhooks ADD COLUMN filters_json TEXT NOT NULL DEFAULT '{}'")
    if "message_template" not in webhook_columns:
        conn.execute("ALTER TABLE workspace_webhooks ADD COLUMN message_template TEXT NOT NULL DEFAULT '📨 {{webhook_name}}\n\n{{payload}}'")
    event_columns = {row["name"] for row in conn.execute("PRAGMA table_info(workspace_webhook_events)")}
    if "outcome" not in event_columns:
        conn.execute("ALTER TABLE workspace_webhook_events ADD COLUMN outcome TEXT NOT NULL DEFAULT 'sent'")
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

def update_webhook_config(conn: sqlite3.Connection, workspace_id: str, webhook_id: str,
                          filters: dict[str, str], message_template: str) -> dict[str, Any] | None:
    import json, re
    if len(filters) > 10:
        raise ValueError("Можно задать не более 10 условий фильтра.")
    for key, value in filters.items():
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+){0,3}", key):
            raise ValueError("Поле фильтра должно быть путём JSON, например event.type.")
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError("Значение фильтра должно быть строкой до 200 символов.")
    if not 1 <= len(message_template) <= 1000:
        raise ValueError("Шаблон сообщения должен содержать от 1 до 1000 символов.")
    placeholders = re.findall(r"{{(.*?)}}", message_template)
    if any(not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+){0,3}", item) for item in placeholders):
        raise ValueError("В шаблоне допустимы только поля JSON в формате {{customer.name}}.")
    cur = conn.execute("UPDATE workspace_webhooks SET filters_json=?,message_template=? WHERE id=? AND workspace_id=?",
        (json.dumps(filters, ensure_ascii=False, sort_keys=True), message_template, webhook_id, workspace_id))
    if cur.rowcount != 1:
        return None
    conn.commit()
    return {"id": webhook_id, "filters": filters, "message_template": message_template}


def event_matches_filters(payload: dict[str, Any], filters: dict[str, str]) -> bool:
    for path, expected in filters.items():
        current: Any = payload
        for part in path.split("."):
            current = current.get(part) if isinstance(current, dict) else None
        if str(current) != expected:
            return False
    return True


def render_event_message(template: str, webhook_name: str, payload: dict[str, Any]) -> str:
    import json, re
    def replace(match: Any) -> str:
        key = match.group(1)
        if key == "webhook_name": return webhook_name
        if key == "payload": return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        current: Any = payload
        for part in key.split("."):
            current = current.get(part) if isinstance(current, dict) else None
        return "" if current is None else str(current)[:500]
    return re.sub(r"{{(.*?)}}", replace, template)


def list_webhooks(conn: sqlite3.Connection, workspace_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT w.id,w.name,w.enabled,w.created_at,w.last_received_at,
                  w.filters_json,w.message_template,COUNT(e.id) AS event_count
           FROM workspace_webhooks w
           LEFT JOIN workspace_webhook_events e ON e.webhook_id=w.id
           WHERE w.workspace_id=?
           GROUP BY w.id ORDER BY w.created_at DESC""",
        (workspace_id,)
    ).fetchall()
    import json
    return [{"id": row["id"], "name": row["name"], "enabled": row["enabled"],
             "created_at": row["created_at"], "last_received_at": row["last_received_at"],
             "filters": json.loads(row["filters_json"]), "message_template": row["message_template"],
             "event_count": row["event_count"]} for row in rows]


def get_webhook_for_auth(
    conn: sqlite3.Connection, webhook_id: str, secret: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT id,workspace_id,name,secret_hash,enabled,filters_json,message_template
           FROM workspace_webhooks WHERE id=?""", (webhook_id,)
    ).fetchone()
    if not row or not row["enabled"]:
        return None
    if not hmac.compare_digest(row["secret_hash"], _secret_hash(secret)):
        return None
    import json
    result = {key: row[key] for key in row.keys()}
    result["filters"] = json.loads(result.pop("filters_json"))
    return result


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
    existing = None
    if idempotency_key:
        existing = conn.execute(
            """SELECT id,status FROM workspace_webhook_events
               WHERE webhook_id=? AND idempotency_key=?""",
            (webhook["id"], idempotency_key)
        ).fetchone()
        # A replay of an already accepted event is not a new event and must
        # not consume the per-minute quota or be rejected by that quota.
        if existing and existing["status"] in {"processing", "delivered"}:
            conn.rollback()
            return None, True
    if recent_event_count(conn, webhook["id"], now) >= MAX_EVENTS_PER_MINUTE:
        conn.rollback()
        raise ValueError("Превышен лимит входящих событий. Повтори запрос позже.")
    if idempotency_key:
        if existing and existing["status"] == "failed":
            conn.execute(
                """UPDATE workspace_webhook_events SET status='processing',outcome='sent',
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
    conn: sqlite3.Connection, event_id: str, success: bool, error: str | None = None,
    outcome: str = "sent"
) -> None:
    conn.execute(
        """UPDATE workspace_webhook_events SET status=?,outcome=?,error=?
           WHERE id=? AND status='processing'""",
        ("delivered" if success else "failed", outcome, error[:80] if error else None, event_id)
    )
    conn.commit()


def list_webhook_events(
    conn: sqlite3.Connection, workspace_id: str, webhook_id: str, limit: int = 30
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT id,received_at,status,outcome,preview,error FROM workspace_webhook_events
           WHERE workspace_id=? AND webhook_id=?
           ORDER BY received_at DESC LIMIT ?""",
        (workspace_id, webhook_id, max(1, min(int(limit), 100)))
    ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]
