"""Tenant-scoped execution primitives for customer workflows.

Only registered task handlers may be executed. Telegram destinations are linked
through one-time, short-lived pairing codes; customer delivery never uses the
legacy operator chat ID.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


PAIRING_TTL_MINUTES = 10
MAX_FAILURES_BEFORE_PAUSE = 3


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode("ascii", "ignore")).hexdigest()


def init_customer_runtime_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS workspace_telegram_pairings (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            created_by TEXT NOT NULL REFERENCES auth_users(id),
            code_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            consumed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS workspace_telegram_pairings_expiry_idx
            ON workspace_telegram_pairings(expires_at, consumed_at);

        CREATE TABLE IF NOT EXISTS workspace_telegram_destinations (
            workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
            chat_id TEXT NOT NULL,
            connected_by TEXT NOT NULL REFERENCES auth_users(id),
            connected_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS workspace_task_runtime (
            task_id TEXT PRIMARY KEY REFERENCES workspace_tasks(id) ON DELETE CASCADE,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
            next_run_at TEXT,
            last_run_at TEXT,
            failure_count INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS workspace_task_runtime_due_idx
            ON workspace_task_runtime(enabled, next_run_at);

        CREATE TABLE IF NOT EXISTS workspace_task_runs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            task_id TEXT NOT NULL REFERENCES workspace_tasks(id) ON DELETE CASCADE,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL CHECK(status IN ('running','success','failed')),
            result TEXT,
            error TEXT
        );
        CREATE INDEX IF NOT EXISTS workspace_task_runs_task_idx
            ON workspace_task_runs(workspace_id, task_id, started_at DESC);
    """)
    conn.commit()


def create_pairing_code(
    conn: sqlite3.Connection, workspace_id: str, user_id: str, now: datetime
) -> dict[str, Any]:
    code = secrets.token_hex(8).upper()
    created = now.isoformat()
    expires = (now + timedelta(minutes=PAIRING_TTL_MINUTES)).isoformat()
    conn.execute(
        """UPDATE workspace_telegram_pairings SET consumed_at=?
           WHERE workspace_id=? AND consumed_at IS NULL""",
        (created, workspace_id)
    )
    conn.execute(
        """INSERT INTO workspace_telegram_pairings
           (id,workspace_id,created_by,code_hash,created_at,expires_at)
           VALUES(?,?,?,?,?,?)""",
        (str(uuid.uuid4()), workspace_id, user_id, _hash_code(code), created, expires)
    )
    conn.execute(
        """DELETE FROM workspace_telegram_pairings
           WHERE workspace_id=? AND consumed_at IS NULL AND expires_at<=?""",
        (workspace_id, created)
    )
    conn.commit()
    return {"code": code, "expires_at": expires, "expires_in_seconds": PAIRING_TTL_MINUTES * 60}


def consume_pairing_code(
    conn: sqlite3.Connection, code: str, chat_id: int, now: datetime
) -> dict[str, str]:
    if not code or len(code.strip()) != 16 or not code.strip().isalnum():
        raise ValueError("Код подключения некорректен.")
    if int(chat_id) <= 0:
        raise ValueError("Подключить можно только личный Telegram-чат.")
    now_text = now.isoformat()
    row = conn.execute(
        """SELECT id,workspace_id,created_by FROM workspace_telegram_pairings
           WHERE code_hash=? AND consumed_at IS NULL AND expires_at>?""",
        (_hash_code(code), now_text)
    ).fetchone()
    if not row:
        raise ValueError("Код не найден, уже использован или истёк. Создай новый код в кабинете.")
    changed = conn.execute(
        """UPDATE workspace_telegram_pairings SET consumed_at=?
           WHERE id=? AND consumed_at IS NULL AND expires_at>?""",
        (now_text, row["id"], now_text)
    ).rowcount
    if changed != 1:
        raise ValueError("Код уже использован. Создай новый код в кабинете.")
    conn.execute(
        """INSERT INTO workspace_telegram_destinations
           (workspace_id,chat_id,connected_by,connected_at)
           VALUES(?,?,?,?)
           ON CONFLICT(workspace_id) DO UPDATE SET
             chat_id=excluded.chat_id,
             connected_by=excluded.connected_by,
             connected_at=excluded.connected_at""",
        (row["workspace_id"], str(chat_id), row["created_by"], now_text)
    )
    conn.commit()
    return {"workspace_id": row["workspace_id"], "connected_at": now_text}


def telegram_connection_status(conn: sqlite3.Connection, workspace_id: str) -> dict[str, Any]:
    row = conn.execute(
        """SELECT connected_at FROM workspace_telegram_destinations
           WHERE workspace_id=?""", (workspace_id,)
    ).fetchone()
    return {"connected": bool(row), "connected_at": row["connected_at"] if row else None}


def disconnect_telegram(conn: sqlite3.Connection, workspace_id: str) -> None:
    conn.execute("DELETE FROM workspace_telegram_destinations WHERE workspace_id=?", (workspace_id,))
    now_text = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE workspace_task_runtime SET enabled=0, next_run_at=NULL, updated_at=? WHERE workspace_id=?",
        (now_text, workspace_id)
    )
    conn.execute("UPDATE workspace_tasks SET status='paused' WHERE workspace_id=?", (workspace_id,))
    conn.commit()


def set_task_enabled(
    conn: sqlite3.Connection, workspace_id: str, task_id: str, enabled: bool,
    now: datetime, interval_minutes: int
) -> None:
    now_text = now.isoformat()
    next_run = (now + timedelta(minutes=interval_minutes)).isoformat() if enabled else None
    conn.execute(
        """INSERT INTO workspace_task_runtime
           (task_id,workspace_id,enabled,next_run_at,last_run_at,failure_count,updated_at)
           VALUES(?,?,?,?,NULL,0,?)
           ON CONFLICT(task_id) DO UPDATE SET
             enabled=excluded.enabled,
             next_run_at=excluded.next_run_at,
             failure_count=CASE WHEN excluded.enabled=1 THEN 0 ELSE workspace_task_runtime.failure_count END,
             updated_at=excluded.updated_at""",
        (task_id, workspace_id, 1 if enabled else 0, next_run, now_text)
    )
    conn.commit()


def task_runtime_state(conn: sqlite3.Connection, workspace_id: str, task_id: str) -> dict[str, Any]:
    row = conn.execute(
        """SELECT enabled,next_run_at,last_run_at,failure_count
           FROM workspace_task_runtime WHERE workspace_id=? AND task_id=?""",
        (workspace_id, task_id)
    ).fetchone()
    if not row:
        return {"execution_enabled": False, "next_run_at": None, "last_run_at": None, "failure_count": 0}
    return {
        "execution_enabled": bool(row["enabled"]),
        "next_run_at": row["next_run_at"],
        "last_run_at": row["last_run_at"],
        "failure_count": row["failure_count"],
    }


def claim_due_tasks(
    conn: sqlite3.Connection, now: datetime, limit: int = 10
) -> list[dict[str, Any]]:
    now_text = now.isoformat()
    conn.execute("BEGIN IMMEDIATE")
    rows = conn.execute(
        """SELECT t.id AS task_id,t.workspace_id,t.name,t.message,t.interval_minutes,
                  d.chat_id,r.failure_count
           FROM workspace_task_runtime r
           JOIN workspace_tasks t ON t.id=r.task_id AND t.workspace_id=r.workspace_id
           JOIN workspace_telegram_destinations d ON d.workspace_id=t.workspace_id
           WHERE r.enabled=1 AND t.status='configured'
             AND t.task_type='telegram_reminder'
             AND r.next_run_at IS NOT NULL AND r.next_run_at<=?
           ORDER BY r.next_run_at LIMIT ?""",
        (now_text, max(1, min(int(limit), 50)))
    ).fetchall()
    claimed: list[dict[str, Any]] = []
    for row in rows:
        run_id = str(uuid.uuid4())
        next_run = (now + timedelta(minutes=row["interval_minutes"])).isoformat()
        updated = conn.execute(
            """UPDATE workspace_task_runtime SET next_run_at=?,last_run_at=?,updated_at=?
               WHERE task_id=? AND enabled=1 AND next_run_at<=?""",
            (next_run, now_text, now_text, row["task_id"], now_text)
        ).rowcount
        if updated != 1:
            continue
        conn.execute(
            """INSERT INTO workspace_task_runs
               (id,workspace_id,task_id,started_at,status)
               VALUES(?,?,?,?,'running')""",
            (run_id, row["workspace_id"], row["task_id"], now_text)
        )
        claimed.append({
            "run_id": run_id, "task_id": row["task_id"],
            "workspace_id": row["workspace_id"], "name": row["name"],
            "message": row["message"], "chat_id": row["chat_id"],
            "failure_count": row["failure_count"],
        })
    conn.commit()
    return claimed


def create_manual_run(
    conn: sqlite3.Connection, workspace_id: str, task_id: str, now: datetime
) -> str:
    run_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO workspace_task_runs (id,workspace_id,task_id,started_at,status) VALUES(?,?,?,?,?)",
        (run_id, workspace_id, task_id, now.isoformat(), "running")
    )
    conn.commit()
    return run_id

def finish_manual_run(conn: sqlite3.Connection, run_id: str, success: bool, error: str | None = None) -> None:
    conn.execute(
        "UPDATE workspace_task_runs SET finished_at=?,status=?,result=?,error=? WHERE id=? AND status='running'",
        (datetime.now(timezone.utc).isoformat(), "success" if success else "failed",
         "Тестовое уведомление отправлено." if success else "Тестовое уведомление не доставлено.",
         error[:80] if error else None, run_id)
    )
    conn.commit()

def finish_task_run(
    conn: sqlite3.Connection, run_id: str, task_id: str, success: bool,
    now: datetime, error: str | None = None
) -> None:
    now_text = now.isoformat()
    status = "success" if success else "failed"
    result = "Уведомление отправлено." if success else "Не удалось отправить уведомление."
    conn.execute(
        """UPDATE workspace_task_runs
           SET finished_at=?,status=?,result=?,error=? WHERE id=? AND status='running'""",
        (now_text, status, result, error[:80] if error else None, run_id)
    )
    if success:
        conn.execute(
            """UPDATE workspace_task_runtime SET failure_count=0,updated_at=?
               WHERE task_id=?""", (now_text, task_id)
        )
    else:
        row = conn.execute(
            "SELECT failure_count FROM workspace_task_runtime WHERE task_id=?", (task_id,)
        ).fetchone()
        failures = (row["failure_count"] if row else 0) + 1
        if failures >= MAX_FAILURES_BEFORE_PAUSE:
            conn.execute(
                """UPDATE workspace_task_runtime SET enabled=0,failure_count=?,
                   next_run_at=NULL,updated_at=? WHERE task_id=?""",
                (failures, now_text, task_id)
            )
        else:
            delay = 5 * (2 ** (failures - 1))
            retry_at = (now + timedelta(minutes=delay)).isoformat()
            conn.execute(
                """UPDATE workspace_task_runtime SET failure_count=?,next_run_at=?,updated_at=?
                   WHERE task_id=?""", (failures, retry_at, now_text, task_id)
            )
    conn.commit()


def list_task_runs(
    conn: sqlite3.Connection, workspace_id: str, task_id: str, limit: int = 30
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT id,started_at,finished_at,status,result,error
           FROM workspace_task_runs WHERE workspace_id=? AND task_id=?
           ORDER BY started_at DESC LIMIT ?""",
        (workspace_id, task_id, max(1, min(int(limit), 100)))
    ).fetchall()
    return [{key: row[key] for key in row.keys()} for row in rows]
