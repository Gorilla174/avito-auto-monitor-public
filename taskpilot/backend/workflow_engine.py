"""Tenant-scoped, registry-based workflow engine. No user-supplied code is executed."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

TRIGGERS = {"manual", "webhook"}
CONDITION_OPS = {"eq", "ne", "exists", "gt", "gte", "lt", "lte", "contains"}
ACTIONS = {"telegram_message", "log"}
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
            updated_at TEXT NOT NULL
        )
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
    if not isinstance(config, dict) or set(config) - {"trigger", "conditions", "actions"}:
        raise ValueError("Конфигурация содержит неизвестные разделы.")
    trigger = config.get("trigger")
    if not isinstance(trigger, dict) or set(trigger) != {"type"} or trigger.get("type") not in TRIGGERS:
        raise ValueError("Поддерживаются только зарегистрированные триггеры manual и webhook.")
    conditions = config.get("conditions", [])
    actions = config.get("actions", [])
    if not isinstance(conditions, list) or len(conditions) > MAX_STEPS:
        raise ValueError("Слишком много условий.")
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_STEPS:
        raise ValueError("Добавь от 1 до 20 действий.")
    normalized_conditions = []
    for item in conditions:
        if not isinstance(item, dict) or set(item) - {"path", "op", "value"}:
            raise ValueError("Некорректное условие.")
        path, op = item.get("path"), item.get("op")
        if not isinstance(path, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", path):
            raise ValueError("Путь условия содержит недопустимые символы.")
        if op not in CONDITION_OPS:
            raise ValueError("Оператор условия не поддерживается.")
        normalized_conditions.append({"path": path, "op": op, "value": item.get("value")})
    normalized_actions = []
    for item in actions:
        if not isinstance(item, dict) or set(item) - {"type", "message"}:
            raise ValueError("Некорректное действие.")
        action_type = item.get("type")
        if action_type not in ACTIONS:
            raise ValueError("Действие не зарегистрировано в TaskPilot.")
        message = item.get("message", "")
        if action_type == "telegram_message" and (
            not isinstance(message, str) or not 1 <= len(message) <= 1000
        ):
            raise ValueError("Текст Telegram-сообщения должен содержать 1–1000 символов.")
        if action_type == "log":
            message = str(message)[:500]
        normalized_actions.append({"type": action_type, "message": message})
    return {
        "trigger": {"type": trigger["type"]},
        "conditions": normalized_conditions,
        "actions": normalized_actions,
    }


def create_workflow(conn: sqlite3.Connection, workspace_id: str, user_id: str,
                    name: str, description: str, config: dict[str, Any],
                    now: datetime) -> dict[str, Any]:
    clean = validate_workflow(name, config)
    workflow_id = str(uuid.uuid4())
    stamp = now.astimezone(timezone.utc).isoformat()
    conn.execute("""
        INSERT INTO workspace_workflows
        (id,workspace_id,created_by,name,description,trigger_type,config_json,status,version,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,'draft',1,?,?)
    """, (workflow_id, workspace_id, user_id, name.strip(), description[:500],
          clean["trigger"]["type"], json.dumps(clean, ensure_ascii=False), stamp, stamp))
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
                        status: str, now: datetime) -> bool:
    if status not in {"active", "paused"}:
        raise ValueError("Недопустимый статус.")
    cursor = conn.execute(
        "UPDATE workspace_workflows SET status=?, updated_at=? WHERE id=? AND workspace_id=?",
        (status, now.astimezone(timezone.utc).isoformat(), workflow_id, workspace_id)
    )
    conn.commit()
    return cursor.rowcount == 1


def condition_matches(payload: dict[str, Any], conditions: list[dict[str, Any]]) -> bool:
    for condition in conditions:
        actual = _path(payload, condition["path"])
        expected, op = condition.get("value"), condition["op"]
        try:
            if op == "exists": matched = actual is not None
            elif op == "eq": matched = actual == expected
            elif op == "ne": matched = actual != expected
            elif op == "contains": matched = expected in actual
            elif op == "gt": matched = float(actual) > float(expected)
            elif op == "gte": matched = float(actual) >= float(expected)
            elif op == "lt": matched = float(actual) < float(expected)
            elif op == "lte": matched = float(actual) <= float(expected)
            else: matched = False
        except (TypeError, ValueError):
            matched = False
        if not matched:
            return False
    return True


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
