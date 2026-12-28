"""Tenant-scoped, registry-based workflow engine. No user-supplied code is executed."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from integration_registry import ACTION_REGISTRY, TRIGGER_REGISTRY, validate_registered_action

TRIGGERS = set(TRIGGER_REGISTRY)
CONDITION_OPS = {"eq", "ne", "exists", "gt", "gte", "lt", "lte", "contains", "not_contains", "starts_with", "ends_with", "in", "is_empty", "not_empty"}
ACTIONS = {key for key, value in ACTION_REGISTRY.items() if value.get("available")}
PLACEHOLDER = re.compile(r"{{\s*([a-zA-Z0-9_.-]{1,120})\s*}}")
MAX_STEPS = 20


def init_workflow_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workspace_workflows (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            created_by TEXT NOT NULL REFERENCES auth_users(id),
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            trigger_type TEXT NOT NULL,
            config_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','active','paused')),
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            next_run_at TEXT
        )
    """)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(workspace_workflows)").fetchall()}
    if "next_run_at" not in columns:
        conn.execute("ALTER TABLE workspace_workflows ADD COLUMN next_run_at TEXT")
    conn.execute("""
        CREATE INDEX IF NOT EXISTS workspace_workflows_due_idx
        ON workspace_workflows(status, trigger_type, next_run_at)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS workspace_workflows_scope_idx
        ON workspace_workflows(workspace_id, created_at DESC)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workflow_runs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            workflow_id TEXT NOT NULL REFERENCES workspace_workflows(id) ON DELETE CASCADE,
            trigger_type TEXT NOT NULL,
            status TEXT NOT NULL,
            input_json TEXT NOT NULL,
            result_json TEXT,
            error TEXT,
            started_at TEXT NOT NULL,
            finished_at TEXT
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS workflow_runs_scope_idx
        ON workflow_runs(workspace_id, workflow_id, started_at DESC)
    """)


def _path(data: Any, path: str) -> Any:
    current = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def validate_workflow(name: str, config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(name, str) or not 2 <= len(name.strip()) <= 80:
        raise ValueError("Название сценария должно содержать от 2 до 80 символов.")
    if not isinstance(config, dict) or set(config) - {"trigger", "conditions", "condition_mode", "actions"}:
        raise ValueError("Конфигурация содержит неизвестные разделы.")
    trigger = config.get("trigger")
    if not isinstance(trigger, dict) or not isinstance(trigger.get("type"), str) or trigger.get("type") not in TRIGGERS:
        raise ValueError("Поддерживается только триггер из зарегистрированного списка.")
    conditions = config.get("conditions", [])
    actions = config.get("actions", [])
    if not isinstance(conditions, list) or len(conditions) > MAX_STEPS:
        raise ValueError("Слишком много условий.")
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_STEPS:
        raise ValueError("Добавь от 1 до 20 действий.")
    condition_mode = config.get("condition_mode", "all")
    if not isinstance(condition_mode, str) or condition_mode not in {"all", "any"}:
        raise ValueError("Логика условий должна быть all или any.")
    normalized_conditions = []
    for item in conditions:
        if not isinstance(item, dict) or set(item) - {"path", "op", "value"}:
            raise ValueError("Некорректное условие.")
        path, op = item.get("path"), item.get("op")
        if not isinstance(path, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", path):
            raise ValueError("Путь условия содержит недопустимые символы.")
        if not isinstance(op, str) or op not in CONDITION_OPS:
            raise ValueError("Оператор условия не поддерживается.")
        value = item.get("value")
        if op == "in" and (not isinstance(value, list) or len(value) > 50):
            raise ValueError("Для оператора in нужен список не более чем из 50 значений.")
        if op in {"starts_with", "ends_with"} and not isinstance(value, str):
            raise ValueError("Для starts_with и ends_with нужно текстовое значение.")
        normalized_conditions.append({"path": path, "op": op, "value": value})
    normalized_actions = []
    for item in actions:
        normalized_actions.append(validate_registered_action(item))
    normalized_trigger = {"type": trigger["type"]}
    if trigger["type"] == "schedule":
        if set(trigger) - {"type", "interval_minutes"}:
            raise ValueError("Расписание содержит неизвестные параметры.")
        interval = trigger.get("interval_minutes")
        if not isinstance(interval, int) or isinstance(interval, bool) or not 15 <= interval <= 43200:
            raise ValueError("Интервал расписания должен быть от 15 минут до 30 дней.")
        normalized_trigger["interval_minutes"] = interval
    elif set(trigger) != {"type"}:
        raise ValueError("Для этого триггера дополнительные параметры не поддерживаются.")
    return {
        "trigger": normalized_trigger,
        "conditions": normalized_conditions,
        "condition_mode": condition_mode,
        "actions": normalized_actions,
    }


def create_workflow(conn: sqlite3.Connection, workspace_id: str, user_id: str,
                    name: str, description: str, config: dict[str, Any],
                    now: datetime, *, commit: bool = True) -> dict[str, Any]:
    clean = validate_workflow(name, config)
    workflow_id = str(uuid.uuid4())
    stamp = now.astimezone(timezone.utc).isoformat()
    conn.execute("""
        INSERT INTO workspace_workflows
        (id,workspace_id,created_by,name,description,trigger_type,config_json,status,version,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,'draft',1,?,?)
    """, (workflow_id, workspace_id, user_id, name.strip(), description[:500],
          clean["trigger"]["type"], json.dumps(clean, ensure_ascii=False), stamp, stamp))
    if commit:
        conn.commit()
    return get_workflow(conn, workspace_id, workflow_id)


def update_workflow(conn: sqlite3.Connection, workspace_id: str, workflow_id: str,
                    name: str, description: str, config: dict[str, Any],
                    expected_version: int, now: datetime) -> dict[str, Any] | None:
    """Update a non-active workflow with optimistic version checking."""
    clean = validate_workflow(name, config)
    if not isinstance(expected_version, int) or isinstance(expected_version, bool) or expected_version < 1:
        raise ValueError("Некорректная версия сценария.")
    row = conn.execute(
        "SELECT status, version FROM workspace_workflows WHERE id=? AND workspace_id=?",
        (workflow_id, workspace_id)
    ).fetchone()
    if not row:
        return None
    if row["status"] == "active":
        raise ValueError("Перед редактированием поставь сценарий на паузу.")
    if row["version"] != expected_version:
        raise RuntimeError("Сценарий уже изменён. Обнови список и повтори редактирование.")
    stamp = now.astimezone(timezone.utc).isoformat()
    cursor = conn.execute(
        """UPDATE workspace_workflows
           SET name=?, description=?, trigger_type=?, config_json=?,
               version=version+1, updated_at=?, next_run_at=NULL
           WHERE id=? AND workspace_id=? AND version=? AND status!='active'""",
        (name.strip(), description[:500], clean["trigger"]["type"],
         json.dumps(clean, ensure_ascii=False), stamp, workflow_id,
         workspace_id, expected_version)
    )
    if cursor.rowcount != 1:
        raise RuntimeError("Сценарий изменился параллельно. Обнови список и повтори.")
    conn.commit()
    return get_workflow(conn, workspace_id, workflow_id)


def get_workflow(conn: sqlite3.Connection, workspace_id: str, workflow_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM workspace_workflows WHERE id=? AND workspace_id=?",
        (workflow_id, workspace_id)
    ).fetchone()
    if not row:
        return None
    item = dict(row)
    item["config"] = json.loads(item.pop("config_json"))
    return item


def list_workflows(conn: sqlite3.Connection, workspace_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM workspace_workflows WHERE workspace_id=? ORDER BY created_at DESC",
        (workspace_id,)
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["config"] = json.loads(item.pop("config_json"))
        result.append(item)
    return result


def set_workflow_status(conn: sqlite3.Connection, workspace_id: str, workflow_id: str,
                        status: str, now: datetime, *, commit: bool = True) -> bool:
    if status not in {"active", "paused"}:
        raise ValueError("Недопустимый статус.")
    stamp = now.astimezone(timezone.utc)
    row = conn.execute(
        "SELECT config_json FROM workspace_workflows WHERE id=? AND workspace_id=?",
        (workflow_id, workspace_id)
    ).fetchone()
    if not row:
        return False
    config = json.loads(row["config_json"])
    next_run = None
    if status == "active" and config["trigger"]["type"] == "schedule":
        from datetime import timedelta
        next_run = (stamp + timedelta(minutes=config["trigger"]["interval_minutes"])).isoformat()
    cursor = conn.execute(
        "UPDATE workspace_workflows SET status=?, updated_at=?, next_run_at=? WHERE id=? AND workspace_id=?",
        (status, stamp.isoformat(), next_run, workflow_id, workspace_id)
    )
    if commit:
        conn.commit()
    return cursor.rowcount == 1


def condition_matches(payload: dict[str, Any], conditions: list[dict[str, Any]],
                      mode: str = "all") -> bool:
    if not isinstance(mode, str) or mode not in {"all", "any"}:
        return False
    if not conditions:
        return True
    results = []
    for condition in conditions:
        actual = _path(payload, condition["path"])
        expected, op = condition.get("value"), condition["op"]
        try:
            if op == "exists": matched = actual is not None
            elif op == "is_empty": matched = actual is None or actual == "" or actual == [] or actual == {}
            elif op == "not_empty": matched = actual is not None and actual != "" and actual != [] and actual != {}
            elif op == "eq": matched = actual == expected
            elif op == "ne": matched = actual != expected
            elif op == "contains": matched = expected in actual
            elif op == "not_contains": matched = expected not in actual
            elif op == "starts_with": matched = isinstance(actual, str) and actual.startswith(expected)
            elif op == "ends_with": matched = isinstance(actual, str) and actual.endswith(expected)
            elif op == "in": matched = actual in expected
            elif op == "gt": matched = float(actual) > float(expected)
            elif op == "gte": matched = float(actual) >= float(expected)
            elif op == "lt": matched = float(actual) < float(expected)
            elif op == "lte": matched = float(actual) <= float(expected)
            else: matched = False
        except (TypeError, ValueError):
            matched = False
        results.append(matched)
    return all(results) if mode == "all" else any(results)


def render_message(template: str, payload: dict[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        value = _path(payload, match.group(1))
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, default=str)[:500]
        return str(value)[:500]
    return PLACEHOLDER.sub(replace, template)[:3800]


def record_run(conn: sqlite3.Connection, workspace_id: str, workflow_id: str,
               trigger_type: str, payload: dict[str, Any], now: datetime) -> str:
    run_id = str(uuid.uuid4())
    conn.execute("""
        INSERT INTO workflow_runs
        (id,workspace_id,workflow_id,trigger_type,status,input_json,started_at)
        VALUES (?,?,?,?,'running',?,?)
    """, (run_id, workspace_id, workflow_id, trigger_type,
          json.dumps(payload, ensure_ascii=False, default=str)[:20000],
          now.astimezone(timezone.utc).isoformat()))
    conn.commit()
    return run_id


def finish_run(conn: sqlite3.Connection, run_id: str, status: str,
               result: list[dict[str, Any]], error: str | None, now: datetime) -> None:
    conn.execute("""
        UPDATE workflow_runs SET status=?, result_json=?, error=?, finished_at=? WHERE id=?
    """, (status, json.dumps(result, ensure_ascii=False, default=str)[:20000],
          error, now.astimezone(timezone.utc).isoformat(), run_id))
    conn.commit()


def list_runs(conn: sqlite3.Connection, workspace_id: str, workflow_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("""
        SELECT id,trigger_type,status,result_json,error,started_at,finished_at
        FROM workflow_runs WHERE workspace_id=? AND workflow_id=?
        ORDER BY started_at DESC LIMIT 50
    """, (workspace_id, workflow_id)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["result"] = json.loads(item.pop("result_json") or "[]")
        result.append(item)
    return result


def claim_due_workflows(conn: sqlite3.Connection, now: datetime, limit: int = 10) -> list[dict[str, Any]]:
    """Atomically advance due schedules before dispatch to avoid duplicate claims."""
    from datetime import timedelta
    stamp = now.astimezone(timezone.utc)
    conn.execute("BEGIN IMMEDIATE")
    rows = conn.execute("""
        SELECT id, workspace_id, config_json
        FROM workspace_workflows
        WHERE status='active' AND trigger_type='schedule'
          AND next_run_at IS NOT NULL AND next_run_at<=?
        ORDER BY next_run_at LIMIT ?
    """, (stamp.isoformat(), limit)).fetchall()
    claimed = []
    for row in rows:
        config = json.loads(row["config_json"])
        interval = config["trigger"]["interval_minutes"]
        next_run = (stamp + timedelta(minutes=interval)).isoformat()
        cursor = conn.execute("""
            UPDATE workspace_workflows SET next_run_at=?, updated_at=?
            WHERE id=? AND status='active' AND next_run_at<=?
        """, (next_run, stamp.isoformat(), row["id"], stamp.isoformat()))
        if cursor.rowcount == 1:
            claimed.append({"workflow_id": row["id"], "workspace_id": row["workspace_id"]})
    conn.commit()
    return claimed
