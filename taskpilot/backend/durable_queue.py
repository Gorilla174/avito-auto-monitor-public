"""Durable database-backed queue for tenant workflow execution.

The application uses its configured database adapter (PostgreSQL in the
deployed configuration, SQLite for local fallback). Delivery semantics are
at-least-once: a worker crash after an external side effect but before
acknowledgement can cause a retry. Consumers should use provider idempotency
keys where supported.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

MAX_ATTEMPTS = 5
LEASE_SECONDS = 120
BASE_RETRY_SECONDS = 5
MAX_RETRY_SECONDS = 900
MAX_PAYLOAD_BYTES = 16_384


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def init_queue_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS workflow_jobs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            workflow_id TEXT NOT NULL REFERENCES workspace_workflows(id) ON DELETE CASCADE,
            trigger_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            dedupe_key TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','running','succeeded','dead')),
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            available_at TEXT NOT NULL,
            locked_until TEXT,
            lease_token TEXT,
            resume_supported INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            finished_at TEXT,
            UNIQUE(workspace_id, dedupe_key)
        );
        CREATE INDEX IF NOT EXISTS workflow_jobs_due_idx
            ON workflow_jobs(status, available_at, locked_until);
        CREATE INDEX IF NOT EXISTS workflow_jobs_scope_idx
            ON workflow_jobs(workspace_id, workflow_id, created_at DESC);
        CREATE TABLE IF NOT EXISTS workflow_action_executions (
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            execution_id TEXT NOT NULL,
            step_index INTEGER NOT NULL CHECK(step_index >= 0),
            state TEXT NOT NULL CHECK(state IN ('started','succeeded','uncertain')),
            result_json TEXT,
            action_fingerprint TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(workspace_id, execution_id, step_index)
        );
        CREATE INDEX IF NOT EXISTS workflow_action_executions_age_idx
            ON workflow_action_executions(updated_at);
    """)
    action_columns = {row["name"] for row in conn.execute("PRAGMA table_info(workflow_action_executions)").fetchall()}
    if "action_fingerprint" not in action_columns:
        conn.execute("ALTER TABLE workflow_action_executions ADD COLUMN action_fingerprint TEXT")
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(workflow_jobs)").fetchall()}
    if "lease_token" not in columns:
        conn.execute("ALTER TABLE workflow_jobs ADD COLUMN lease_token TEXT")
    if "resume_supported" not in columns:
        conn.execute("ALTER TABLE workflow_jobs ADD COLUMN resume_supported INTEGER NOT NULL DEFAULT 0")
    conn.commit()


def enqueue_job(
    conn: sqlite3.Connection,
    workspace_id: str,
    workflow_id: str,
    trigger_type: str,
    payload: dict[str, Any],
    dedupe_key: str,
    now: datetime,
) -> dict[str, Any]:
    if trigger_type not in {"manual", "webhook", "schedule"}:
        raise ValueError("Unsupported workflow trigger.")
    if not isinstance(payload, dict):
        raise ValueError("Workflow payload must be an object.")
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("Workflow payload exceeds queue limit.")
    if not isinstance(dedupe_key, str) or not 1 <= len(dedupe_key) <= 200:
        raise ValueError("Invalid idempotency key.")
    stamp = _stamp(now)
    job_id = str(uuid.uuid4())
    conn.execute(
        """INSERT INTO workflow_jobs
           (id,workspace_id,workflow_id,trigger_type,payload_json,dedupe_key,
            resume_supported,status,attempts,max_attempts,available_at,created_at,updated_at)
           VALUES(?,?,?,?,?,?,1,'pending',0,?,?,?,?)
           ON CONFLICT(workspace_id,dedupe_key) DO NOTHING""",
        (job_id, workspace_id, workflow_id, trigger_type, encoded, dedupe_key,
         MAX_ATTEMPTS, stamp, stamp, stamp),
    )
    row = conn.execute(
        "SELECT id,status,attempts,available_at FROM workflow_jobs WHERE workspace_id=? AND dedupe_key=?",
        (workspace_id, dedupe_key),
    ).fetchone()
    conn.commit()
    return dict(row)


def enqueue_due_schedules(conn: sqlite3.Connection, now: datetime, limit: int = 50) -> int:
    """Atomically enqueue due schedules and advance their next occurrence."""
    stamp = _stamp(now)
    conn.execute("BEGIN IMMEDIATE")
    rows = conn.execute(
        """SELECT id,workspace_id,config_json,next_run_at
           FROM workspace_workflows
           WHERE status='active' AND trigger_type='schedule'
             AND next_run_at IS NOT NULL AND next_run_at<=?
           ORDER BY next_run_at LIMIT ?""",
        (stamp, max(1, min(int(limit), 200))),
    ).fetchall()
    count = 0
    for row in rows:
        config = json.loads(row["config_json"])
        interval = int(config["trigger"]["interval_minutes"])
        scheduled_for = row["next_run_at"]
        job_id = str(uuid.uuid4())
        cursor = conn.execute(
            """INSERT INTO workflow_jobs
               (id,workspace_id,workflow_id,trigger_type,payload_json,dedupe_key,
                resume_supported,status,attempts,max_attempts,available_at,created_at,updated_at)
               VALUES(?,?,?,'schedule','{}',?,1,'pending',0,?,?,?,?) 
               ON CONFLICT(workspace_id,dedupe_key) DO NOTHING""",
            (job_id, row["workspace_id"], row["id"], f"schedule:{row['id']}:{scheduled_for}",
             MAX_ATTEMPTS, stamp, stamp, stamp),
        )
        count += max(cursor.rowcount, 0)
        next_run = _stamp(now + timedelta(minutes=interval))
        conn.execute(
            """UPDATE workspace_workflows SET next_run_at=?,updated_at=?
               WHERE id=? AND status='active' AND next_run_at=?""",
            (next_run, stamp, row["id"], scheduled_for),
        )
    conn.commit()
    return count


def claim_jobs(conn: sqlite3.Connection, now: datetime, limit: int = 10) -> list[dict[str, Any]]:
    """Claim ready jobs and reclaim expired worker leases atomically."""
    stamp = _stamp(now)
    lease = _stamp(now + timedelta(seconds=LEASE_SECONDS))
    conn.execute("BEGIN IMMEDIATE")
    rows = conn.execute(
        """SELECT id FROM workflow_jobs
           WHERE attempts < max_attempts AND (
             (status='pending' AND available_at<=?) OR
             (status='running' AND locked_until IS NOT NULL AND locked_until<=?)
           )
           ORDER BY available_at,created_at LIMIT ?""",
        (stamp, stamp, max(1, min(int(limit), 100))),
    ).fetchall()
    # A worker that crashed on its final attempt must not leave a job running forever.
    conn.execute(
        """UPDATE workflow_jobs SET status='dead',locked_until=NULL,lease_token=NULL,
           last_error='WorkerLeaseExpired',updated_at=?,finished_at=?
           WHERE status='running' AND locked_until IS NOT NULL AND locked_until<=?
             AND attempts>=max_attempts""",
        (stamp, stamp, stamp),
    )
    claimed: list[dict[str, Any]] = []
    for row in rows:
        job_id = row["id"]
        lease_token = str(uuid.uuid4())
        conn.execute(
            """UPDATE workflow_jobs SET status='running',attempts=attempts+1,
               locked_until=?,lease_token=?,updated_at=? WHERE id=?""",
            (lease, lease_token, stamp, job_id),
        )
        item = conn.execute("SELECT * FROM workflow_jobs WHERE id=?", (job_id,)).fetchone()
        data = dict(item)
        data["payload"] = json.loads(data.pop("payload_json"))
        claimed.append(data)
    conn.commit()
    return claimed


def complete_job(conn: sqlite3.Connection, job_id: str, lease_token: str, now: datetime) -> bool:
    cursor = conn.execute(
        """UPDATE workflow_jobs SET status='succeeded',locked_until=NULL,lease_token=NULL,
           last_error=NULL,updated_at=?,finished_at=?
           WHERE id=? AND status='running' AND lease_token=?""",
        (_stamp(now), _stamp(now), job_id, lease_token),
    )
    conn.commit()
    return cursor.rowcount == 1


def fail_job(conn: sqlite3.Connection, job_id: str, lease_token: str, error_code: str, now: datetime, *, retryable: bool = True) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT attempts,max_attempts FROM workflow_jobs WHERE id=? AND status='running' AND lease_token=?",
        (job_id, lease_token),
    ).fetchone()
    if not row:
        return None
    attempts, maximum = int(row["attempts"]), int(row["max_attempts"])
    safe_error = "".join(ch for ch in str(error_code) if ch.isalnum() or ch in "_-")[:80] or "ExecutionError"
    if attempts >= maximum or not retryable:
        status = "dead"
        available_at = _stamp(now)
        finished_at = _stamp(now)
    else:
        status = "pending"
        delay = min(BASE_RETRY_SECONDS * (2 ** max(0, attempts - 1)), MAX_RETRY_SECONDS)
        available_at = _stamp(now + timedelta(seconds=delay))
        finished_at = None
    conn.execute(
        """UPDATE workflow_jobs SET status=?,available_at=?,locked_until=NULL,lease_token=NULL,
           last_error=?,updated_at=?,finished_at=? WHERE id=? AND status='running' AND lease_token=?""",
        (status, available_at, safe_error, _stamp(now), finished_at, job_id, lease_token),
    )
    conn.commit()
    return {"status": status, "attempts": attempts, "available_at": available_at}


def resume_dead_job(conn: sqlite3.Connection, workspace_id: str,
                    workflow_id: str, job_id: str, now: datetime) -> dict[str, Any]:
    """Requeue a failed job under the same ID, preserving successful step records.

    Only jobs created by a version that records every external side effect are
    eligible. Any unresolved started/uncertain action must be manually resolved
    before resume. The original job ID keeps the action ledger attached.
    """
    stamp = _stamp(now)
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        """SELECT status,resume_supported FROM workflow_jobs
           WHERE id=? AND workspace_id=? AND workflow_id=?""",
        (job_id, workspace_id, workflow_id),
    ).fetchone()
    if not row:
        conn.commit()
        return {"status": "not_found"}
    if not row["resume_supported"]:
        conn.commit()
        return {"status": "unsupported"}
    if row["status"] != "dead":
        conn.commit()
        return {"status": "not_dead"}
    unresolved = conn.execute(
        """SELECT COUNT(*) AS count FROM workflow_action_executions
           WHERE workspace_id=? AND execution_id=? AND state IN ('started','uncertain')""",
        (workspace_id, job_id),
    ).fetchone()["count"]
    if unresolved:
        conn.commit()
        return {"status": "unresolved", "unresolved_actions": int(unresolved)}
    cursor = conn.execute(
        """UPDATE workflow_jobs SET status='pending',attempts=0,available_at=?,
           locked_until=NULL,lease_token=NULL,last_error=NULL,updated_at=?,finished_at=NULL
           WHERE id=? AND workspace_id=? AND workflow_id=? AND status='dead'""",
        (stamp, stamp, job_id, workspace_id, workflow_id),
    )
    conn.commit()
    return {"status": "resumed" if cursor.rowcount == 1 else "not_dead"}


def list_jobs(conn: sqlite3.Connection, workspace_id: str, workflow_id: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT id,trigger_type,status,attempts,max_attempts,available_at,
                  resume_supported,last_error,created_at,updated_at,finished_at
           FROM workflow_jobs WHERE workspace_id=? AND workflow_id=?
           ORDER BY created_at DESC LIMIT ?""",
        (workspace_id, workflow_id, max(1, min(int(limit), 100))),
    ).fetchall()
    return [dict(row) for row in rows]



def list_action_executions(conn: sqlite3.Connection, workspace_id: str,
                           workflow_id: str, limit: int = 100) -> list[dict[str, Any]]:
    """List unresolved external side effects for one workflow, without payloads or secrets."""
    rows = conn.execute(
        """SELECT a.execution_id,a.step_index,a.state,a.created_at,a.updated_at,
                  j.status AS job_status,j.last_error
           FROM workflow_action_executions a
           JOIN workflow_jobs j ON j.id=a.execution_id
           WHERE a.workspace_id=? AND j.workflow_id=?
             AND a.state IN ('started','uncertain')
           ORDER BY a.updated_at DESC LIMIT ?""",
        (workspace_id, workflow_id, max(1, min(int(limit), 100))),
    ).fetchall()
    return [dict(row) for row in rows]


def confirm_action_execution_succeeded(conn: sqlite3.Connection, workspace_id: str,
                                       execution_id: str, step_index: int,
                                       now: datetime) -> bool:
    """Operator acknowledgement only; never replays the external side effect."""
    result = json.dumps({
        "status": "manually_confirmed_succeeded",
        "confirmed_by_operator": True,
    }, separators=(",", ":"))
    cursor = conn.execute(
        """UPDATE workflow_action_executions
           SET state='succeeded',result_json=?,updated_at=?
           WHERE workspace_id=? AND execution_id=? AND step_index=?
             AND state IN ('started','uncertain')""",
        (result, _stamp(now), workspace_id, execution_id, step_index),
    )
    conn.commit()
    return cursor.rowcount == 1


def begin_action_execution(conn: sqlite3.Connection, workspace_id: str,
                           execution_id: str, step_index: int,
                           action_fingerprint: str, now: datetime) -> dict[str, Any]:
    """Reserve an external side effect and bind its result to exact action config."""
    if not isinstance(execution_id, str) or not execution_id or len(execution_id) > 200:
        raise ValueError("Invalid workflow execution identifier.")
    if not isinstance(step_index, int) or isinstance(step_index, bool) or step_index < 0:
        raise ValueError("Invalid workflow action index.")
    if not isinstance(action_fingerprint, str) or len(action_fingerprint) != 64:
        raise ValueError("Invalid workflow action fingerprint.")
    stamp = _stamp(now)
    conn.execute("BEGIN IMMEDIATE")
    cursor = conn.execute(
        """INSERT INTO workflow_action_executions
           (workspace_id,execution_id,step_index,state,action_fingerprint,created_at,updated_at)
           VALUES(?,?,?,'started',?,?,?)
           ON CONFLICT(workspace_id,execution_id,step_index) DO NOTHING""",
        (workspace_id, execution_id, step_index, action_fingerprint, stamp, stamp),
    )
    row = conn.execute(
        """SELECT state,result_json,action_fingerprint FROM workflow_action_executions
           WHERE workspace_id=? AND execution_id=? AND step_index=?""",
        (workspace_id, execution_id, step_index),
    ).fetchone()
    conn.commit()
    if cursor.rowcount == 1:
        return {"state": "new"}
    if row["action_fingerprint"] != action_fingerprint:
        return {"state": "conflict"}
    return {"state": row["state"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None}


def complete_action_execution(conn: sqlite3.Connection, workspace_id: str,
                              execution_id: str, step_index: int,
                              result: dict[str, Any], now: datetime) -> bool:
    encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        encoded = json.dumps({"status": "completed", "result_omitted": True})
    cursor = conn.execute(
        """UPDATE workflow_action_executions
           SET state='succeeded',result_json=?,updated_at=?
           WHERE workspace_id=? AND execution_id=? AND step_index=? AND state='started'""",
        (encoded, _stamp(now), workspace_id, execution_id, step_index),
    )
    conn.commit()
    return cursor.rowcount == 1


def mark_action_execution_uncertain(conn: sqlite3.Connection, workspace_id: str,
                                    execution_id: str, step_index: int,
                                    now: datetime) -> bool:
    cursor = conn.execute(
        """UPDATE workflow_action_executions SET state='uncertain',updated_at=?
           WHERE workspace_id=? AND execution_id=? AND step_index=? AND state='started'""",
        (_stamp(now), workspace_id, execution_id, step_index),
    )
    conn.commit()
    return cursor.rowcount == 1
