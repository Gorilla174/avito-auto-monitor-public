"""Workspace plan entitlements and quota accounting.

Billing is intentionally not connected yet. Every workspace starts on the
free development plan; plan changes must come from a future verified billing
webhook or an audited operator action, never from browser input.
"""
from __future__ import annotations

import sqlite3
from typing import Any


PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "title": "Бесплатный",
        "limits": {
            "workflows": 3,
            "active_workflows": 1,
            "reminders": 3,
            "connections": 2,
            "members": 1,
        },
    },
    "starter": {
        "title": "Старт",
        "limits": {
            "workflows": 15,
            "active_workflows": 5,
            "reminders": 15,
            "connections": 5,
            "members": 3,
        },
    },
    "business": {
        "title": "Бизнес",
        "limits": {
            "workflows": 100,
            "active_workflows": 40,
            "reminders": 100,
            "connections": 25,
            "members": 15,
        },
    },
    "professional": {
        "title": "Профессиональный",
        "limits": {
            "workflows": 500,
            "active_workflows": 250,
            "reminders": 500,
            "connections": 100,
            "members": 100,
        },
    },
}


class QuotaExceeded(ValueError):
    def __init__(self, resource: str, limit: int, used: int):
        self.resource = resource
        self.limit = limit
        self.used = used
        super().__init__(
            f"Достигнут лимит тарифа: {used} из {limit}. "
            "Отключи ненужные объекты или выбери другой тариф после подключения оплаты."
        )


def init_entitlements_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workspace_subscriptions (
            workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
            plan_id TEXT NOT NULL DEFAULT 'free',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK(status IN ('active','trialing','past_due','canceled')),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.commit()


def _usage(conn: sqlite3.Connection, workspace_id: str) -> dict[str, int]:
    counts = {
        "workflows": ("workspace_workflows", "workspace_id=?"),
        "active_workflows": ("workspace_workflows", "workspace_id=? AND status='active'"),
        "reminders": ("workspace_tasks", "workspace_id=?"),
        "connections": ("workspace_integrations", "workspace_id=?"),
        "members": ("workspace_memberships", "workspace_id=?"),
    }
    result: dict[str, int] = {}
    for key, (table, where) in counts.items():
        row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", (workspace_id,)).fetchone()
        result[key] = int(row[0])
    return result


def workspace_entitlements(conn: sqlite3.Connection, workspace_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT plan_id,status,updated_at FROM workspace_subscriptions WHERE workspace_id=?",
        (workspace_id,),
    ).fetchone()
    subscription_status = row["status"] if row else "active"
    plan_id = row["plan_id"] if row else "free"
    if plan_id not in PLANS or subscription_status not in {"active", "trialing"}:
        plan_id = "free"
    plan = PLANS[plan_id]
    usage = _usage(conn, workspace_id)
    limits = dict(plan["limits"])
    return {
        "plan_id": plan_id,
        "plan_title": plan["title"],
        "subscription_status": subscription_status,
        "billing_enabled": False,
        "updated_at": row["updated_at"] if row else None,
        "usage": usage,
        "limits": limits,
        "resources": {
            key: {
                "used": usage[key],
                "limit": limit,
                "remaining": max(0, limit - usage[key]),
                "reached": usage[key] >= limit,
            }
            for key, limit in limits.items()
        },
    }


def require_capacity(conn: sqlite3.Connection, workspace_id: str, resource: str) -> None:
    if resource not in PLANS["free"]["limits"]:
        raise ValueError("Неизвестный ресурс квоты.")
    snapshot = workspace_entitlements(conn, workspace_id)
    used = snapshot["usage"][resource]
    limit = snapshot["limits"][resource]
    if used >= limit:
        raise QuotaExceeded(resource, limit, used)
