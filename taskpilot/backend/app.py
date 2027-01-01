from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import subprocess
import sys
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from auth_security import (init_security_db, issue_email_token, consume_email_token, mark_email_verified, email_is_verified, reset_password, consume_ip_request)
from auth_mailer import send_account_email
from fastapi.staticfiles import StaticFiles
from postgres_database import configured_database_url, connect_postgres
from pydantic import BaseModel, Field, field_validator
from tenant_auth import (
    init_auth_db, register_user, login_user, get_session_user, revoke_session,
    list_user_workspaces, create_workspace, create_workspace_invite,
    accept_workspace_invite, change_workspace_member_role, remove_workspace_member
)
from workflow_planner import build_plan
from ai_planner import build_ai_plan, llm_provider_status
from customer_runtime import (init_customer_runtime_db, create_pairing_code, consume_pairing_code, telegram_connection_status, disconnect_telegram, set_task_enabled, task_runtime_state, claim_due_tasks, finish_task_run, create_manual_run, finish_manual_run, list_task_runs)
from workflow_engine import (init_workflow_db, create_workflow, update_workflow, list_workflows, get_workflow, condition_matches, render_message, record_run, finish_run, list_runs, set_workflow_status, claim_due_workflows)
from durable_queue import (init_queue_db, enqueue_job, enqueue_due_schedules, claim_jobs,
                           complete_job, fail_job, list_jobs, begin_action_execution,
                           complete_action_execution, mark_action_execution_uncertain,
                           list_action_executions, confirm_action_execution_succeeded,
                           resume_dead_job)
from integration_registry import public_registry, execute_registered_action
from integration_connections import (init_connection_db, list_connections, create_connection, update_connection, delete_connection)
from audit_log import init_audit_db, write_audit_event, list_audit_events
from integration_action_executor import execute_workspace_integration_action
from webhook_runtime import (init_webhook_db, create_webhook, update_webhook_config, event_matches_filters, render_event_message, list_webhooks, get_webhook_for_auth, disable_webhook, reserve_webhook_event, finish_webhook_event, list_webhook_events)
from plan_entitlements import init_entitlements_db, workspace_entitlements, require_capacity, reserve_ai_request, begin_capacity_transaction, QuotaExceeded

BASE_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = BASE_DIR / "frontend"
FADEHOST_DATA_ROOT = Path("/data")
FADEHOST_VOLUME_AVAILABLE = FADEHOST_DATA_ROOT.exists()
DEFAULT_DATA_DIR = Path(os.getenv(
    "TASKPILOT_DATA_DIR",
    str(FADEHOST_DATA_ROOT / "storage" if FADEHOST_VOLUME_AVAILABLE else BASE_DIR)
)).resolve()
if FADEHOST_VOLUME_AVAILABLE and (
    not DEFAULT_DATA_DIR.is_relative_to(FADEHOST_DATA_ROOT.resolve())
    or DEFAULT_DATA_DIR.is_relative_to((FADEHOST_DATA_ROOT / "app").resolve())
):
    raise RuntimeError("TASKPILOT_DATA_DIR must be inside FadeHost's persistent /data volume")
CONFIGURED_DB_PATH = Path(os.getenv("TASKPILOT_DB", str(DEFAULT_DATA_DIR / "taskpilot.sqlite3")))
if FADEHOST_VOLUME_AVAILABLE and (
    not CONFIGURED_DB_PATH.resolve().is_relative_to(FADEHOST_DATA_ROOT.resolve())
    or CONFIGURED_DB_PATH.resolve().is_relative_to((FADEHOST_DATA_ROOT / "app").resolve())
):
    # Older releases stored SQLite under /data/app (the deployable code checkout).
    # Move it using SQLite's backup API at startup, then keep using /data/storage.
    LEGACY_DB_PATH = CONFIGURED_DB_PATH if CONFIGURED_DB_PATH.is_absolute() else (Path.cwd() / CONFIGURED_DB_PATH)
    DB_PATH = DEFAULT_DATA_DIR / "taskpilot.sqlite3"
else:
    LEGACY_DB_PATH = None
    DB_PATH = CONFIGURED_DB_PATH

# The one-deploy migration writes this protected URL file on the persistent volume.
# DATABASE_URL from the platform environment always takes precedence.
os.environ["TASKPILOT_DATABASE_URL_FILE"] = str(DB_PATH.parent / ".taskpilot-postgres-url")
API_KEY = os.getenv("TASKPILOT_API_KEY", "")
TELEGRAM_TOKEN = os.getenv("TASKPILOT_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TASKPILOT_CHAT_ID", "")
from telegram_bot import start_polling, stop_polling
from command_bridge import start_command_bridge, stop_command_bridge
STOP_EVENT = threading.Event()
WORKER_THREAD: threading.Thread | None = None
CUSTOMER_WORKER_THREAD: threading.Thread | None = None
DB_LOCK = threading.Lock()
MIGRATION_STATE_LOCK = threading.Condition()
MIGRATION_EXECUTION_LOCK = threading.Lock()
MIGRATION_MAINTENANCE = threading.Event()
MIGRATION_COMPLETED = False
MIGRATION_READINESS_PASSED = False
ACTIVE_API_REQUESTS = 0
MIN_INTERVAL_MINUTES = 15
MAX_INTERVAL_MINUTES = 43200


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.isoformat()


def prepare_persistent_database() -> None:
    """Move an existing app-checkout SQLite database into FadeHost's durable volume."""
    if configured_database_url():
        return
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        return
    candidates = []
    if LEGACY_DB_PATH is not None:
        candidates.append(LEGACY_DB_PATH)
    old_default = BASE_DIR / "taskpilot.sqlite3"
    if old_default != DB_PATH:
        candidates.append(old_default)
    for source in candidates:
        if source.exists() and source.is_file():
            source_conn = sqlite3.connect(str(source), timeout=20)
            target_conn = sqlite3.connect(str(DB_PATH), timeout=20)
            try:
                source_conn.backup(target_conn)
                target_conn.commit()
                check = target_conn.execute("PRAGMA quick_check").fetchone()
                if not check or check[0] != "ok":
                    target_conn.close()
                    DB_PATH.unlink(missing_ok=True)
                    raise RuntimeError("SQLite integrity check failed during persistent-volume migration")
            finally:
                source_conn.close()
                target_conn.close()
            break


def connect() -> sqlite3.Connection:
    database_url = configured_database_url()
    if database_url:
        return connect_postgres(database_url)  # type: ignore[return-value]
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS taskpilot_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        # Persist the GitHub command bridge cursor in PostgreSQL as well.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS command_bridge_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                task_type TEXT NOT NULL,
                message TEXT NOT NULL,
                interval_minutes INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                next_run_at TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_run_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS task_runs (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                result TEXT,
                error TEXT,
                FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
            )
        """)
        init_auth_db(conn)
        init_security_db(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS workspace_tasks (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                created_by TEXT NOT NULL REFERENCES auth_users(id),
                name TEXT NOT NULL,
                task_type TEXT NOT NULL,
                message TEXT NOT NULL,
                interval_minutes INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'configured'
                    CHECK(status IN ('configured', 'paused')),
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS workspace_tasks_scope_idx
            ON workspace_tasks(workspace_id, created_at DESC)
        """)
        init_customer_runtime_db(conn)
        init_webhook_db(conn)
        init_workflow_db(conn)
        init_queue_db(conn)
        init_connection_db(conn)
        init_audit_db(conn)
        init_entitlements_db(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS workspace_ai_usage (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
                user_id TEXT REFERENCES auth_users(id) ON DELETE SET NULL,
                provider TEXT NOT NULL,
                model TEXT,
                input_tokens INTEGER,
                output_tokens INTEGER,
                total_tokens INTEGER,
                cost_usd REAL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS workspace_ai_usage_scope_idx
            ON workspace_ai_usage(workspace_id, created_at DESC)
        """)
        conn.commit()


def require_api_key(authorization: str | None = Header(default=None)) -> None:
    if not API_KEY:
        raise HTTPException(status_code=503, detail="Server API key is not configured")
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(supplied, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid API key")


class TaskCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    task_type: str = Field(default="telegram_reminder")
    message: str = Field(min_length=1, max_length=1500)
    interval_minutes: int = Field(ge=MIN_INTERVAL_MINUTES, le=MAX_INTERVAL_MINUTES)

    @field_validator("task_type")
    @classmethod
    def only_supported_type(cls, value: str) -> str:
        if value != "telegram_reminder":
            raise ValueError("This task type is not executable in MVP 0.1")
        return value

    @field_validator("name", "message")
    @classmethod
    def trim_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be empty")
        return value


def task_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def telegram_send(message: str) -> None:
    chat_id = TELEGRAM_CHAT_ID
    # Keep an existing legacy operator destination if present. Public /start
    # no longer grants operator privileges; fresh deployments use TASKPILOT_CHAT_ID.
    try:
        with db() as conn:
            row = conn.execute(
                "SELECT value FROM taskpilot_settings WHERE key = 'telegram_chat_id'"
            ).fetchone()
        if row:
            chat_id = row["value"]
    except sqlite3.OperationalError:
        pass
    if not TELEGRAM_TOKEN or not chat_id:
        raise RuntimeError("Telegram is not configured: set TASKPILOT_CHAT_ID for the legacy operator destination")
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message
    }).encode()
    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError("Telegram rejected the message")


def execute_task(task_id: str) -> None:
    with DB_LOCK:
        with db() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ? AND status = 'active'",
                (task_id,)
            ).fetchone()
            if row is None:
                return
            started = now_utc()
            run_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO task_runs
                   (id, task_id, started_at, status)
                   VALUES (?, ?, ?, 'running')""",
                (run_id, task_id, iso(started))
            )
            next_run = iso(started + timedelta(minutes=row["interval_minutes"]))
            conn.execute(
                "UPDATE tasks SET last_run_at = ?, next_run_at = ? WHERE id = ?",
                (iso(started), next_run, task_id)
            )
            conn.commit()

    status = "success"
    result = "Notification delivered"
    error = None
    try:
        telegram_send(f"🔔 TaskPilot\n{row['name']}\n\n{row['message']}")
    except Exception as exc:
        status = "failed"
        result = "Notification was not delivered"
        error = type(exc).__name__

    with DB_LOCK:
        with db() as conn:
            conn.execute(
                """UPDATE task_runs
                   SET finished_at = ?, status = ?, result = ?, error = ?
                   WHERE id = ?""",
                (iso(now_utc()), status, result, error, run_id)
            )
            conn.commit()



def telegram_send_to_chat(chat_id: str, message: str) -> None:
    """Send a customer notification to its own workspace-linked Telegram chat."""
    if not TELEGRAM_TOKEN:
        raise RuntimeError("Telegram bot is not configured")
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({"chat_id": str(chat_id), "text": message}).encode()
    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError("Telegram rejected the customer notification")


def get_telegram_operator_chat_id() -> str:
    """Read the legacy operator chat binding through the active database adapter."""
    try:
        with db() as conn:
            row = conn.execute(
                "SELECT value FROM taskpilot_settings WHERE key = 'telegram_chat_id'"
            ).fetchone()
        if row and row["value"]:
            return str(row["value"])
    except Exception:
        logging.exception("TaskPilot Telegram operator lookup failed")
    return TELEGRAM_CHAT_ID


def handle_customer_telegram_connect(code: str, chat_id: int) -> str:
    with db() as conn:
        result = consume_pairing_code(conn, code, chat_id, now_utc())
        workspace = conn.execute("SELECT name FROM workspaces WHERE id=?", (result["workspace_id"],)).fetchone()
    name = workspace["name"] if workspace else "рабочее пространство"
    return f"Готово! Этот Telegram-чат подключён к компании «{name}». Теперь уведомления её автоматизаций будут приходить сюда."


def customer_scheduler_loop() -> None:
    """Poll and execute only enabled, registered tenant workflows."""
    while not STOP_EVENT.is_set():
        try:
            with db() as conn:
                due = claim_due_tasks(conn, now_utc(), limit=10)
                enqueue_due_schedules(conn, now_utc(), limit=50)
                jobs = claim_jobs(conn, now_utc(), limit=10)
            for job in jobs:
                if STOP_EVENT.is_set():
                    break
                try:
                    outcomes = _dispatch_registered_workflows(
                        job["workspace_id"], job["payload"], job["trigger_type"],
                        dry_run=False, only_workflow_id=job["workflow_id"], raise_on_failure=True,
                        execution_id=job["id"],
                    )
                    with db() as conn:
                        complete_job(conn, job["id"], job["lease_token"], now_utc())
                except Exception as exc:
                    cause = exc.__cause__ or exc
                    permanent = isinstance(cause, (ValueError, TypeError, KeyError))
                    logging.warning("Queued workflow job failed: %s", type(cause).__name__)
                    with db() as conn:
                        fail_job(conn, job["id"], job["lease_token"], type(cause).__name__, now_utc(), retryable=not permanent)
            for task in due:
                if STOP_EVENT.is_set():
                    break
                try:
                    message = "🔔 TaskPilot · " + task["name"] + "\n\n" + task["message"]
                    telegram_send_to_chat(task["chat_id"], message)
                    with db() as conn:
                        finish_task_run(conn, task["run_id"], task["task_id"], True, now_utc())
                except Exception as exc:
                    logging.exception("Customer workflow delivery failed")
                    with db() as conn:
                        finish_task_run(conn, task["run_id"], task["task_id"], False, now_utc(), type(exc).__name__)
        except Exception:
            logging.exception("TaskPilot customer worker iteration failed")
        STOP_EVENT.wait(5)
def handle_github_command(command: str) -> str:
    """Strict allowlist for commands received from the public GitHub issue."""
    import shlex

    raw = command.strip()
    if raw == "/catalog":
        items = catalog()
        lines = ["📚 КАТАЛОГ TASKPILOT", ""]
        for index, item in enumerate(items, start=1):
            status = "✅ Доступно сейчас" if item["status"] == "available" else "🛠 В разработке"
            lines.append(f"{index}. {item['title']}")
            lines.append(f"   {item['category']} · {status}")
            lines.append(f"   {item['description']}")
            if item.get("requirements"):
                lines.append("   Нужно: " + ", ".join(item["requirements"]))
            lines.append("")
        lines.append("Чтобы создать доступное напоминание:")
        lines.append("/reminder 60 | Название | Текст сообщения")
        lines.append("Остальные сценарии пока показаны как планы и ещё не запускаются.")
        return "\n".join(lines)
    if raw == "/help":
        return (
            "Доступные команды:\n"
            "/catalog — каталог автоматизаций\n"
            "/status — состояние TaskPilot\n"
            "/tasks — список задач\n"
            "/reminder МИНУТЫ | НАЗВАНИЕ | ТЕКСТ — создать регулярное Telegram-уведомление (15–43200 минут)\n"
            "/pause ID — приостановить задачу\n"
            "/resume ID — возобновить задачу\n\n"
            "Удаление, произвольный код и управление сервером отключены."
        )
    if raw == "/status":
        with db() as conn:
            total = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            active = conn.execute("SELECT COUNT(*) FROM tasks WHERE status='active'").fetchone()[0]
        return f"API: работает\nЗадач: {total}\nАктивных: {active}"
    if raw == "/tasks":
        with db() as conn:
            rows = conn.execute(
                "SELECT id, name, interval_minutes, status FROM tasks ORDER BY created_at DESC LIMIT 20"
            ).fetchall()
        if not rows:
            return "Задач пока нет."
        return "\n\n".join(
            f"{row['name']} — {row['status']}, каждые {row['interval_minutes']} мин.\nID: {row['id']}"
            for row in rows
        )
    if raw.startswith("/reminder "):
        payload_text = raw[len("/reminder "):]
        parts = [part.strip() for part in payload_text.split("|", 2)]
        if len(parts) != 3 or not parts[0].isdigit():
            return "Формат: /reminder МИНУТЫ | НАЗВАНИЕ | ТЕКСТ"
        minutes = int(parts[0])
        if not MIN_INTERVAL_MINUTES <= minutes <= MAX_INTERVAL_MINUTES:
            return f"Интервал должен быть от {MIN_INTERVAL_MINUTES} до {MAX_INTERVAL_MINUTES} минут."
        payload = TaskCreate(
            name=parts[1],
            task_type="telegram_reminder",
            message=parts[2],
            interval_minutes=minutes,
        )
        created = create_task(payload)
        return f"Задача создана: {created['name']}\nИнтервал: {minutes} мин.\nID: {created['id']}"
    if raw.startswith("/pause ") or raw.startswith("/resume "):
        try:
            parts = shlex.split(raw)
        except ValueError:
            return "Не удалось разобрать команду. Проверь ID задачи."
        if len(parts) != 2:
            return "Укажи ID задачи после команды."
        task_id = parts[1]
        if parts[0] == "/pause":
            result = pause_task(task_id)
        else:
            result = resume_task(task_id)
        return f"Задача {task_id}: {result['status']}."
    return "Неизвестная команда. Напиши /help."

def scheduler_loop() -> None:
    while not STOP_EVENT.is_set():
        try:
            due: list[str] = []
            with DB_LOCK:
                with db() as conn:
                    rows = conn.execute(
                        """SELECT id FROM tasks
                           WHERE status = 'active' AND next_run_at <= ?
                           ORDER BY next_run_at LIMIT 10""",
                        (iso(now_utc()),)
                    ).fetchall()
                    due = [row["id"] for row in rows]
            for task_id in due:
                if STOP_EVENT.is_set():
                    break
                execute_task(task_id)
        except Exception:
            # Keep the scheduler alive while retaining diagnostics for the operator.
            logging.exception("TaskPilot scheduler iteration failed")
        STOP_EVENT.wait(5)


@asynccontextmanager
async def lifespan(_: FastAPI):
    global MIGRATION_COMPLETED
    prepare_persistent_database()
    marker_state = _read_migration_marker()
    rollback_requested = os.getenv("TASKPILOT_ALLOW_SQLITE_ROLLBACK", "").lower() == "true"
    if marker_state == "complete" and rollback_requested and not os.getenv("DATABASE_URL", "").strip():
        # Explicit operator opt-in is required before resuming the pre-migration SQLite copy.
        _remove_database_url_override()
        _remove_migration_marker()
        os.environ.pop("TASKPILOT_ALLOW_SQLITE_ROLLBACK", None)
        marker_state = None
    if marker_state == "in-progress" or (
        not configured_database_url() and marker_state == "complete"
    ):
        # An interrupted copy must never start either backend automatically.
        # A completed copy may start PostgreSQL only after DATABASE_URL is configured.
        MIGRATION_MAINTENANCE.set()
        MIGRATION_COMPLETED = marker_state == "complete"
    else:
        MIGRATION_COMPLETED = marker_state == "complete"
        init_db()
        MIGRATION_MAINTENANCE.clear()
        _start_background_runtime()
    yield
    if not MIGRATION_MAINTENANCE.is_set():
        stop_command_bridge()
        stop_polling()
        STOP_EVENT.set()
        if WORKER_THREAD:
            WORKER_THREAD.join(timeout=3)
        if CUSTOMER_WORKER_THREAD:
            CUSTOMER_WORKER_THREAD.join(timeout=3)


app = FastAPI(
    title="TaskPilot API",
    version="0.1.0",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan
)

SESSION_COOKIE = "taskpilot_session"
CSRF_COOKIE = "taskpilot_csrf"
COOKIE_SECURE = os.getenv("TASKPILOT_COOKIE_SECURE", "true").lower() == "true"
TRUSTED_PROXIES = {item.strip() for item in os.getenv("TASKPILOT_TRUSTED_PROXIES", "").split(",") if item.strip()}

def _is_trusted_proxy(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    for configured in TRUSTED_PROXIES:
        try:
            if "/" in configured and address in ipaddress.ip_network(configured, strict=False):
                return True
            if address == ipaddress.ip_address(configured):
                return True
        except ValueError:
            continue
    return False

def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if not _is_trusted_proxy(peer):
        return peer
    chain = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    chain.append(peer)
    # Walk from the trusted edge toward the original client; never trust a
    # forwarded value supplied by an untrusted hop.
    for candidate in reversed(chain):
        if not _is_trusted_proxy(candidate):
            try:
                return ipaddress.ip_address(candidate).compressed
            except ValueError:
                return peer
    return peer

@app.middleware("http")
async def security_middleware(request: Request, call_next):
    global ACTIVE_API_REQUESTS
    path = request.url.path
    tracked_api_request = path.startswith("/api/")
    if tracked_api_request:
        with MIGRATION_STATE_LOCK:
            if MIGRATION_MAINTENANCE.is_set():
                return Response(
                    "TaskPilot is temporarily in maintenance for a database migration.",
                    status_code=503,
                    headers={"Retry-After": "60", "Cache-Control": "no-store"},
                )
            ACTIVE_API_REQUESTS += 1
    try:
        if tracked_api_request:
            ip = _client_ip(request)
            route_class = "auth" if path.startswith("/api/auth/") else "api"
            with db() as conn:
                allowed, retry = consume_ip_request(conn, ip, route_class)
            if not allowed:
                return Response("Too many requests", status_code=429,
                                headers={"Retry-After": str(max(1, retry)), "Cache-Control": "no-store"})
            if request.method not in {"GET", "HEAD", "OPTIONS"} and request.cookies.get(SESSION_COOKIE):
                cookie_csrf = request.cookies.get(CSRF_COOKIE, "")
                header_csrf = request.headers.get("x-csrf-token", "")
                if not cookie_csrf or not header_csrf or not hmac.compare_digest(cookie_csrf, header_csrf):
                    return Response("CSRF validation failed", status_code=403,
                                    headers={"Cache-Control": "no-store"})
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'; connect-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'"
        if tracked_api_request:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response
    finally:
        if tracked_api_request:
            with MIGRATION_STATE_LOCK:
                ACTIVE_API_REQUESTS = max(0, ACTIVE_API_REQUESTS - 1)
                MIGRATION_STATE_LOCK.notify_all()

def _set_customer_cookies(response: Response, token: str) -> None:
    csrf = secrets.token_urlsafe(32)
    response.set_cookie(SESSION_COOKIE, token, max_age=12*60*60, httponly=True,
                        secure=COOKIE_SECURE, samesite="lax", path="/")
    response.set_cookie(CSRF_COOKIE, csrf, max_age=12*60*60, httponly=False,
                        secure=COOKIE_SECURE, samesite="lax", path="/")

def _clear_customer_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=COOKIE_SECURE, httponly=False, samesite="lax")



class RegisterRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=12, max_length=256)
    workspace_name: str = Field(min_length=2, max_length=80)


class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class WorkspaceInviteRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    role: str = Field(default="member")


class WorkspaceInviteAccept(BaseModel):
    token: str = Field(min_length=20, max_length=256)


class WorkspaceMemberRoleRequest(BaseModel):
    role: str = Field(min_length=3, max_length=16)


class TaskPlanRequest(BaseModel):
    request: str = Field(min_length=10, max_length=2000)


class WebhookCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class WebhookConfigRequest(BaseModel):
    filters: dict[str, str] = Field(default_factory=dict)
    message_template: str = Field(min_length=1, max_length=1000)


class IntegrationConnectionCreateRequest(BaseModel):
    provider: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=2, max_length=80)
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, Any] = Field(default_factory=dict)


class IntegrationConnectionUpdateRequest(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, Any] | None = None


class WorkflowCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    config: dict[str, Any]


class WorkflowUpdateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    config: dict[str, Any]
    expected_version: int = Field(ge=1)


class WorkflowStatusRequest(BaseModel):
    status: str




def require_customer_user(request: Request) -> dict[str, Any]:
    supplied = request.cookies.get(SESSION_COOKIE, "")
    if not supplied:
        raise HTTPException(status_code=401, detail="Требуется вход в аккаунт.")
    with db() as conn:
        user = get_session_user(conn, supplied)
        if user and not email_is_verified(conn, user["id"]):
            user = None
    if not user:
        raise HTTPException(status_code=401, detail="Сессия недействительна, email не подтверждён или срок сессии истёк.")
    return user


class EmailTokenRequest(BaseModel):
    token: str = Field(min_length=20, max_length=256)

class EmailOnlyRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)

class PasswordResetRequest(BaseModel):
    token: str = Field(min_length=20, max_length=256)
    password: str = Field(min_length=12, max_length=256)


@app.post("/api/auth/register", status_code=202)
def auth_register(payload: RegisterRequest, response: Response) -> dict[str, str]:
    try:
        with db() as conn:
            created = register_user(conn, payload.email, payload.password, payload.workspace_name)
            revoke_session(conn, created["access_token"])
            token = issue_email_token(conn, created["user_id"], "verify")
            user_email = created["email"]
        base = (os.getenv("TASKPILOT_PUBLIC_URL") or os.getenv("APP_URL") or "https://taskpilot-ai.fadehost.app").rstrip("/")
        if not base.startswith("https://"):
            raise HTTPException(status_code=503, detail="Для подтверждения email не настроен публичный HTTPS-адрес приложения.")
        send_account_email(user_email, "Подтверждение email TaskPilot",
            "Чтобы подтвердить адрес, откройте ссылку и подтвердите действие в приложении:\n"
            + base + "/#verify_token=" + urllib.parse.quote(token, safe=""))
        return {"status":"verification_required","message":"Письмо для подтверждения адреса отправлено."}
    except HTTPException:
        raise
    except RuntimeError as exc:
        logging.error("Account verification email unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Не настроена отправка системной почты. Обратитесь к администратору.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Аккаунт с таким email уже существует.") from exc


@app.post("/api/auth/verify")
def auth_verify(payload: EmailTokenRequest) -> dict[str, str]:
    with db() as conn:
        user_id = consume_email_token(conn, payload.token, "verify")
        if not user_id:
            raise HTTPException(status_code=400, detail="Ссылка подтверждения недействительна или истекла.")
        mark_email_verified(conn, user_id)
    return {"status":"verified","message":"Email подтверждён. Теперь можно войти."}


@app.post("/api/auth/verification/resend")
def auth_verification_resend(payload: EmailOnlyRequest) -> dict[str, str]:
    with db() as conn:
        row = conn.execute("SELECT id,email,email_verified_at FROM auth_users WHERE email=? COLLATE NOCASE", (payload.email.strip(),)).fetchone()
        if row and not row["email_verified_at"]:
            token = issue_email_token(conn, row["id"], "verify")
            recipient = row["email"]
        else:
            token = recipient = None
    if token:
        base = (os.getenv("TASKPILOT_PUBLIC_URL") or os.getenv("APP_URL") or "https://taskpilot-ai.fadehost.app").rstrip("/")
        if not base.startswith("https://"):
            raise HTTPException(status_code=503, detail="Не настроен публичный HTTPS-адрес.")
        try:
            send_account_email(recipient, "Подтверждение email TaskPilot",
                "Подтвердите адрес в приложении: " + base + "/#verify_token=" + urllib.parse.quote(token, safe=""))
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Системная почта временно недоступна.") from exc
    return {"status":"accepted","message":"Если аккаунт существует и не подтверждён, письмо отправлено."}


@app.post("/api/auth/password-reset/request")
def auth_password_reset_request(payload: EmailOnlyRequest) -> dict[str, str]:
    with db() as conn:
        row = conn.execute("SELECT id,email FROM auth_users WHERE email=? COLLATE NOCASE AND disabled=0", (payload.email.strip(),)).fetchone()
        if row:
            token = issue_email_token(conn, row["id"], "reset")
            recipient = row["email"]
        else:
            token = recipient = None
    if token:
        base = (os.getenv("TASKPILOT_PUBLIC_URL") or os.getenv("APP_URL") or "https://taskpilot-ai.fadehost.app").rstrip("/")
        if not base.startswith("https://"):
            raise HTTPException(status_code=503, detail="Не настроен публичный HTTPS-адрес.")
        try:
            send_account_email(recipient, "Сброс пароля TaskPilot",
                "Для сброса пароля откройте приложение: " + base + "/#reset_token=" + urllib.parse.quote(token, safe=""))
        except RuntimeError as exc:
            logging.error("Password reset email unavailable: %s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Системная почта временно недоступна.") from exc
    return {"status":"accepted","message":"Если аккаунт существует, письмо для сброса пароля отправлено."}


@app.post("/api/auth/password-reset/confirm")
def auth_password_reset_confirm(payload: PasswordResetRequest) -> dict[str, str]:
    with db() as conn:
        user_id = consume_email_token(conn, payload.token, "reset")
        if not user_id:
            raise HTTPException(status_code=400, detail="Ссылка сброса недействительна или истекла.")
        reset_password(conn, user_id, payload.password)
    return {"status":"password_reset","message":"Пароль изменён. Войдите снова."}


@app.post("/api/auth/login")
def auth_login(payload: LoginRequest, response: Response) -> dict[str, str]:
    try:
        with db() as conn:
            result = login_user(conn, payload.email, payload.password)
            if not email_is_verified(conn, result["user_id"]):
                revoke_session(conn, result["access_token"])
                raise HTTPException(status_code=403, detail="Сначала подтверди email. При необходимости запроси письмо повторно.")
        _set_customer_cookies(response, result["access_token"])
        return {"status":"authenticated","email":result["email"]}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, str]:
    supplied = request.cookies.get(SESSION_COOKIE, "")
    with db() as conn:
        revoke_session(conn, supplied)
    _clear_customer_cookies(response)
    return {"status": "logged_out"}


@app.get("/api/account/runtime-check")
def account_runtime_check(
    request: Request,
    user: dict[str, Any] = Depends(require_customer_user),
) -> dict[str, Any]:
    """Authenticated owner-only check of cookie, proxy and persistent SQLite runtime."""
    with db() as conn:
        workspaces = list_user_workspaces(conn, user["id"])
        if not any(item.get("role") == "owner" for item in workspaces):
            raise HTTPException(status_code=403, detail="Проверка доступна владельцу рабочего пространства.")
        integrity = conn.execute("PRAGMA quick_check").fetchone()
        probe = DB_PATH.parent / (".taskpilot-write-check-" + secrets.token_hex(8))
        try:
            with probe.open("x", encoding="utf-8") as handle:
                handle.write("ok")
                handle.flush()
                os.fsync(handle.fileno())
            storage_ok = probe.read_text(encoding="utf-8") == "ok"
        finally:
            probe.unlink(missing_ok=True)
    peer = request.client.host if request.client else "unknown"
    forwarded = []
    for part in request.headers.get("x-forwarded-for", "").split(",")[:10]:
        try:
            forwarded.append(ipaddress.ip_address(part.strip()).compressed)
        except ValueError:
            continue
    return {
        "cookie_session_authenticated": True,
        "cookie_secure": COOKIE_SECURE,
        "cookie_host_only": True,
        "trusted_proxy_peer_ip": peer,
        "trusted_proxy_peer_configured": _is_trusted_proxy(peer),
        "forwarded_for_hops": len(forwarded),
        "forwarded_for_chain": forwarded,
        "effective_client_ip": _client_ip(request),
        "database_path": str(DB_PATH),
        "database_on_persistent_volume": DB_PATH.resolve().is_relative_to(FADEHOST_DATA_ROOT.resolve()) if FADEHOST_VOLUME_AVAILABLE else False,
        "sqlite_integrity": integrity[0] if integrity else "unknown",
        "sqlite_write_check": "ok" if storage_ok else "failed",
    }


@app.get("/api/auth/me")
def auth_me(user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    return user


@app.get("/api/workspaces")
def auth_workspaces(user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    with db() as conn:
        return list_user_workspaces(conn, user["id"])


@app.post("/api/workspaces", status_code=201)
def auth_create_workspace(
    payload: WorkspaceCreate,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    try:
        with db() as conn:
            return create_workspace(conn, user["id"], payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc



@app.get("/api/workspaces/{workspace_id}/audit")
def workspace_audit_events(
    workspace_id: str,
    limit: int = 100,
    user: dict[str, Any] = Depends(require_customer_user),
) -> list[dict[str, Any]]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Журнал доступен владельцу и администратору.")
        return list_audit_events(conn, workspace_id, limit)


@app.get("/api/workspaces/{workspace_id}/members")
def workspace_members(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_customer_user)
) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        rows = conn.execute(
            """SELECT u.id, u.email, m.role, m.created_at
               FROM workspace_memberships m JOIN auth_users u ON u.id=m.user_id
               WHERE m.workspace_id=? ORDER BY m.created_at""",
            (workspace_id,)
        ).fetchall()
    return [dict(row) for row in rows]


@app.post("/api/workspaces/{workspace_id}/invites", status_code=201)
def workspace_invite(
    workspace_id: str,
    payload: WorkspaceInviteRequest,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    try:
        with db() as conn:
            begin_capacity_transaction(conn)
            require_capacity(conn, workspace_id, "members")
            result = create_workspace_invite(conn, workspace_id, user["id"], payload.email, payload.role, commit=False)
            write_audit_event(conn, workspace_id, user["id"], "member.invited", "invite", result["invite_id"],
                              {"role": payload.role, "target_email": payload.email})
            conn.commit()
            return result
    except QuotaExceeded as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Не удалось создать приглашение.") from exc


@app.post("/api/workspaces/invites/accept")
def workspace_invite_accept(
    payload: WorkspaceInviteAccept,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    try:
        with db() as conn:
            result = accept_workspace_invite(conn, payload.token, user["id"])
            write_audit_event(conn, result["workspace_id"], user["id"], "member.invite_accepted",
                              "member", user["id"], {"role": result["role"]})
            conn.commit()
            return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Приглашение уже использовано или участник уже добавлен.") from exc


@app.patch("/api/workspaces/{workspace_id}/members/{target_user_id}")
def workspace_member_role(
    workspace_id: str,
    target_user_id: str,
    payload: WorkspaceMemberRoleRequest,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, str]:
    try:
        with db() as conn:
            change_workspace_member_role(conn, workspace_id, user["id"], target_user_id, payload.role)
            write_audit_event(conn, workspace_id, user["id"], "member.role_changed", "member", target_user_id,
                              {"role": payload.role, "target_user_id": target_user_id})
            conn.commit()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "updated"}


@app.delete("/api/workspaces/{workspace_id}/members/{target_user_id}")
def workspace_member_remove(
    workspace_id: str,
    target_user_id: str,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, str]:
    try:
        with db() as conn:
            remove_workspace_member(conn, workspace_id, user["id"], target_user_id)
            write_audit_event(conn, workspace_id, user["id"], "member.removed", "member", target_user_id,
                              {"target_user_id": target_user_id})
            conn.commit()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "removed"}


def _workspace_role(conn: sqlite3.Connection, workspace_id: str, user_id: str) -> str | None:
    row = conn.execute(
        """SELECT role FROM workspace_memberships
           WHERE workspace_id = ? AND user_id = ?""",
        (workspace_id, user_id)
    ).fetchone()
    return row["role"] if row else None


def _customer_task_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


@app.get("/api/workspaces/{workspace_id}/tasks")
def customer_list_tasks(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_customer_user)
) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        rows = conn.execute(
            """SELECT t.*, COALESCE(r.enabled,0) AS execution_enabled,
                      r.next_run_at, r.last_run_at, COALESCE(r.failure_count,0) AS failure_count
               FROM workspace_tasks t
               LEFT JOIN workspace_task_runtime r ON r.task_id=t.id AND r.workspace_id=t.workspace_id
               WHERE t.workspace_id = ? ORDER BY t.created_at DESC""",
            (workspace_id,)
        ).fetchall()
    return [_customer_task_dict(row) for row in rows]


@app.get("/api/workspaces/{workspace_id}/plan")
def customer_workspace_plan(workspace_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        return workspace_entitlements(conn, workspace_id)


@app.post("/api/workspaces/{workspace_id}/tasks", status_code=201)
def customer_create_task(
    workspace_id: str,
    payload: TaskCreate,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    task_id, created = str(uuid.uuid4()), now_utc()
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role == "viewer":
            raise HTTPException(status_code=403, detail="Недостаточно прав для создания автоматизаций.")
        try:
            begin_capacity_transaction(conn)
            require_capacity(conn, workspace_id, "reminders")
        except QuotaExceeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        conn.execute(
            """INSERT INTO workspace_tasks
               (id, workspace_id, created_by, name, task_type, message,
                interval_minutes, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'configured', ?)""",
            (task_id, workspace_id, user["id"], payload.name, payload.task_type,
             payload.message, payload.interval_minutes, iso(created))
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM workspace_tasks WHERE id = ? AND workspace_id = ?",
            (task_id, workspace_id)
        ).fetchone()
    return _customer_task_dict(row)


@app.patch("/api/workspaces/{workspace_id}/tasks/{task_id}")
def customer_update_task(
    workspace_id: str,
    task_id: str,
    status: str,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    if status not in {"configured", "paused"}:
        raise HTTPException(status_code=422, detail="Допустимые статусы: configured, paused.")
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        row = conn.execute(
            """SELECT * FROM workspace_tasks
               WHERE id = ? AND workspace_id = ?""",
            (task_id, workspace_id)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        if role == "viewer" or (role == "member" and row["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для изменения автоматизации.")
        conn.execute(
            """UPDATE workspace_tasks SET status = ?
               WHERE id = ? AND workspace_id = ?""",
            (status, task_id, workspace_id)
        )
        if status == "paused":
            set_task_enabled(conn, workspace_id, task_id, False, now_utc(), row["interval_minutes"])
        conn.commit()
        updated = conn.execute(
            "SELECT * FROM workspace_tasks WHERE id = ? AND workspace_id = ?",
            (task_id, workspace_id)
        ).fetchone()
    return _customer_task_dict(updated)


@app.delete("/api/workspaces/{workspace_id}/tasks/{task_id}")
def customer_delete_task(
    workspace_id: str,
    task_id: str,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, str]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        row = conn.execute(
            """SELECT created_by FROM workspace_tasks
               WHERE id = ? AND workspace_id = ?""",
            (task_id, workspace_id)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        if role == "viewer" or (role == "member" and row["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для удаления автоматизации.")
        conn.execute(
            "DELETE FROM workspace_tasks WHERE id = ? AND workspace_id = ?",
            (task_id, workspace_id)
        )
        conn.commit()
    return {"status": "deleted"}



@app.get("/api/workspaces/{workspace_id}/telegram")
def customer_telegram_status(workspace_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        return telegram_connection_status(conn, workspace_id)


@app.post("/api/workspaces/{workspace_id}/telegram/pairing")
def customer_telegram_pairing(workspace_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    if not TELEGRAM_TOKEN:
        raise HTTPException(status_code=503, detail="Telegram-бот пока не настроен на сервере.")
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Подключать каналы компании может владелец или администратор.")
        return create_pairing_code(conn, workspace_id, user["id"], now_utc())


@app.delete("/api/workspaces/{workspace_id}/telegram")
def customer_telegram_disconnect(workspace_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, str]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Отключать канал компании может владелец или администратор.")
        disconnect_telegram(conn, workspace_id)
    return {"status": "disconnected"}


@app.post("/api/workspaces/{workspace_id}/tasks/{task_id}/activate")
def customer_activate_task(workspace_id: str, task_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        task = conn.execute("SELECT * FROM workspace_tasks WHERE id=? AND workspace_id=?", (task_id, workspace_id)).fetchone()
        if not task:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        if role == "viewer" or (role == "member" and task["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для запуска автоматизации.")
        if task["task_type"] != "telegram_reminder":
            raise HTTPException(status_code=422, detail="Для этого типа автоматизации ещё нет исполнителя.")
        if not telegram_connection_status(conn, workspace_id)["connected"]:
            raise HTTPException(status_code=409, detail="Сначала подключи Telegram компании.")
        conn.execute("UPDATE workspace_tasks SET status='configured' WHERE id=? AND workspace_id=?", (task_id, workspace_id))
        set_task_enabled(conn, workspace_id, task_id, True, now_utc(), task["interval_minutes"])
        return {"status": "active", "next_run_at": task_runtime_state(conn, workspace_id, task_id)["next_run_at"]}


@app.post("/api/workspaces/{workspace_id}/tasks/{task_id}/pause")
def customer_pause_task(workspace_id: str, task_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, str]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        task = conn.execute("SELECT * FROM workspace_tasks WHERE id=? AND workspace_id=?", (task_id, workspace_id)).fetchone()
        if not task:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        if role == "viewer" or (role == "member" and task["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для приостановки автоматизации.")
        conn.execute("UPDATE workspace_tasks SET status='paused' WHERE id=? AND workspace_id=?", (task_id, workspace_id))
        set_task_enabled(conn, workspace_id, task_id, False, now_utc(), task["interval_minutes"])
    return {"status": "paused"}



@app.post("/api/workspaces/{workspace_id}/tasks/{task_id}/test")
def customer_test_task(workspace_id: str, task_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, str]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        task = conn.execute("SELECT * FROM workspace_tasks WHERE id=? AND workspace_id=?", (task_id, workspace_id)).fetchone()
        if not task:
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        if role == "viewer" or (role == "member" and task["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для проверки автоматизации.")
        if not telegram_connection_status(conn, workspace_id)["connected"]:
            raise HTTPException(status_code=409, detail="Сначала подключи Telegram компании.")
        destination = conn.execute("SELECT chat_id FROM workspace_telegram_destinations WHERE workspace_id=?", (workspace_id,)).fetchone()
        run_id = create_manual_run(conn, workspace_id, task_id, now_utc())
    try:
        telegram_send_to_chat(destination["chat_id"], "🧪 TaskPilot · Проверка уведомления\n" + task["name"] + "\n\n" + task["message"])
        with db() as conn:
            finish_manual_run(conn, run_id, True)
    except Exception as exc:
        logging.exception("Customer test notification failed")
        with db() as conn:
            finish_manual_run(conn, run_id, False, type(exc).__name__)
        raise HTTPException(status_code=502, detail="Тестовое уведомление не доставлено.") from exc
    return {"status": "sent", "run_id": run_id}
@app.get("/api/workspaces/{workspace_id}/tasks/{task_id}/runs")
def customer_task_runs(workspace_id: str, task_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        if not conn.execute("SELECT 1 FROM workspace_tasks WHERE id=? AND workspace_id=?", (task_id, workspace_id)).fetchone():
            raise HTTPException(status_code=404, detail="Автоматизация не найдена.")
        return list_task_runs(conn, workspace_id, task_id)


def _execute_workspace_integration(workspace_id: str, action: dict[str, Any],
                                   payload: dict[str, Any], dry_run: bool,
                                   idempotency_key: str | None = None) -> dict[str, Any]:
    with db() as conn:
        return execute_workspace_integration_action(
            conn, workspace_id, action, payload, dry_run=dry_run, render=render_message,
            idempotency_key=idempotency_key,
        )


def _dispatch_registered_workflows(workspace_id: str, payload: dict[str, Any], trigger_type: str,
                                   dry_run: bool = False, only_workflow_id: str | None = None,
                                   raise_on_failure: bool = False,
                                   execution_id: str | None = None) -> list[dict[str, Any]]:
    """Run only active workflows whose registered trigger and conditions match."""
    with db() as conn:
        rows = conn.execute(
            """SELECT * FROM workspace_workflows
               WHERE workspace_id=? AND trigger_type=?
                 AND (?=1 OR status='active')
                 AND (? IS NULL OR id=?)""",
            (workspace_id, trigger_type, 1 if dry_run else 0, only_workflow_id, only_workflow_id)
        ).fetchall()
        destination = conn.execute(
            "SELECT chat_id FROM workspace_telegram_destinations WHERE workspace_id=?",
            (workspace_id,)
        ).fetchone()
        candidates = [dict(row) for row in rows]
    outcomes = []
    for row in candidates:
        config = json.loads(row["config_json"])
        if not condition_matches(payload, config["conditions"], config.get("condition_mode", "all")):
            outcomes.append({"workflow_id": row["id"], "status": "filtered"})
            continue
        planned = []
        run_id = None
        if not dry_run:
            with db() as conn:
                run_id = record_run(conn, workspace_id, row["id"], trigger_type, payload, now_utc())
        try:
            for step_index, action in enumerate(config["actions"]):
                if not dry_run and execution_id and action.get("type") in {"telegram_message", "email_send", "http_request"}:
                    with db() as ledger_conn:
                        reservation = begin_action_execution(
                            ledger_conn, workspace_id, execution_id, step_index,
                            hashlib.sha256(json.dumps(action, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest(),
                            now_utc()
                        )
                    if reservation["state"] == "succeeded":
                        planned.append(reservation["result"] or {
                            "type": action["type"], "status": "completed"
                        })
                        continue
                    if reservation["state"] != "new":
                        raise ValueError("ActionOutcomeUnknown")
                    try:
                        outcome = execute_registered_action(
                            action, payload, dry_run=False,
                            destination=destination["chat_id"] if destination else None,
                            render=render_message, send_telegram=telegram_send_to_chat,
                            execute_integration=lambda item, data, test: _execute_workspace_integration(
                                workspace_id, item, data, test,
                                idempotency_key=f"taskpilot:{execution_id}:{step_index}",
                            ),
                        )
                    except Exception:
                        with db() as ledger_conn:
                            mark_action_execution_uncertain(
                                ledger_conn, workspace_id, execution_id, step_index, now_utc()
                            )
                        raise
                    with db() as ledger_conn:
                        complete_action_execution(
                            ledger_conn, workspace_id, execution_id, step_index, outcome, now_utc()
                        )
                    planned.append(outcome)
                else:
                    planned.append(execute_registered_action(
                        action,
                        payload,
                        dry_run=dry_run,
                        destination=destination["chat_id"] if destination else None,
                        render=render_message,
                        send_telegram=telegram_send_to_chat,
                        execute_integration=lambda item, data, test: _execute_workspace_integration(
                            workspace_id, item, data, test
                        ),
                    ))
            if run_id:
                with db() as conn:
                    finish_run(conn, run_id, "success", planned, None, now_utc())
            outcomes.append({"workflow_id": row["id"], "status": "success" if not dry_run else "test", "actions": planned})
        except Exception as exc:
            logging.exception("Registered workflow execution failed")
            if run_id:
                with db() as conn:
                    finish_run(conn, run_id, "failed", planned, type(exc).__name__, now_utc())
            outcomes.append({"workflow_id": row["id"], "status": "failed", "error": type(exc).__name__})
            if raise_on_failure:
                raise RuntimeError(type(exc).__name__) from exc
    return outcomes


@app.get("/api/integrations/registry")
def integrations_registry(user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    """Return registered triggers and integration actions available to customer builders."""
    return public_registry()


@app.get("/api/workspaces/{workspace_id}/workflows")
def customer_workflow_list(workspace_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        return list_workflows(conn, workspace_id)


@app.post("/api/workspaces/{workspace_id}/workflows", status_code=201)
def customer_workflow_create(workspace_id: str, payload: WorkflowCreateRequest,
                             user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role == "viewer":
            raise HTTPException(status_code=403, detail="Недостаточно прав для создания сценария.")
        try:
            begin_capacity_transaction(conn)
            require_capacity(conn, workspace_id, "workflows")
            result = create_workflow(conn, workspace_id, user["id"], payload.name,
                                     payload.description, payload.config, now_utc(), commit=False)
            write_audit_event(conn, workspace_id, user["id"], "workflow.created",
                              "workflow", result["id"],
                              {"name": payload.name, "trigger_type": payload.config.get("trigger", {}).get("type", "unknown")})
            conn.commit()
            return result
        except QuotaExceeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.put("/api/workspaces/{workspace_id}/workflows/{workflow_id}")
def customer_workflow_update(workspace_id: str, workflow_id: str, payload: WorkflowUpdateRequest,
                             user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        workflow = get_workflow(conn, workspace_id, workflow_id)
        if not role or not workflow:
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        if role == "viewer" or (role == "member" and workflow["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для редактирования сценария.")
        try:
            updated = update_workflow(
                conn, workspace_id, workflow_id, payload.name, payload.description,
                payload.config, payload.expected_version, now_utc()
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not updated:
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        write_audit_event(conn, workspace_id, user["id"], "workflow.updated",
                          "workflow", workflow_id,
                          {"name": updated["name"], "version": updated["version"],
                           "trigger_type": updated["trigger_type"]})
        return updated


@app.patch("/api/workspaces/{workspace_id}/workflows/{workflow_id}")
def customer_workflow_status(workspace_id: str, workflow_id: str, payload: WorkflowStatusRequest,
                             user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, str]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        workflow = get_workflow(conn, workspace_id, workflow_id)
        if not role or not workflow:
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        if role == "viewer" or (role == "member" and workflow["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для изменения сценария.")
        if payload.status == "active":
            try:
                begin_capacity_transaction(conn)
                require_capacity(conn, workspace_id, "active_workflows")
            except QuotaExceeded as exc:
                if workflow["status"] != "active":
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
        if payload.status == "active" and workflow["trigger_type"] == "webhook":
            if not conn.execute("SELECT 1 FROM workspace_webhooks WHERE workspace_id=? AND enabled=1 LIMIT 1", (workspace_id,)).fetchone():
                raise HTTPException(status_code=409, detail="Сначала создай и включи входящий webhook.")
        try:
            changed = set_workflow_status(conn, workspace_id, workflow_id, payload.status, now_utc(), commit=False)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not changed:
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        write_audit_event(conn, workspace_id, user["id"], "workflow.status_changed",
                          "workflow", workflow_id, {"status": payload.status})
        conn.commit()
    return {"status": payload.status}


@app.post("/api/workspaces/{workspace_id}/workflows/{workflow_id}/test")
def customer_workflow_test(workspace_id: str, workflow_id: str,
                           payload: dict[str, Any] = {},
                           user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    if len(json.dumps(payload, ensure_ascii=False, default=str)) > 16000:
        raise HTTPException(status_code=413, detail="Тестовые данные превышают 16 КБ.")
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        workflow = get_workflow(conn, workspace_id, workflow_id)
        if not role or not workflow:
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        if role == "viewer" or (role == "member" and workflow["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для проверки сценария.")
        trigger_type = workflow["trigger_type"]
    result = _dispatch_registered_workflows(workspace_id, payload, trigger_type, dry_run=True, only_workflow_id=workflow_id)
    return next((item for item in result if item["workflow_id"] == workflow_id),
                {"workflow_id": workflow_id, "status": "filtered", "actions": []})


@app.post("/api/workspaces/{workspace_id}/workflows/{workflow_id}/run", status_code=202)
def customer_workflow_run(workspace_id: str, workflow_id: str,
                          payload: dict[str, Any] = {},
                          user: dict[str, Any] = Depends(require_customer_user),
                          idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, Any]:
    if len(json.dumps(payload, ensure_ascii=False, default=str)) > 16000:
        raise HTTPException(status_code=413, detail="Данные запуска превышают 16 КБ.")
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        workflow = get_workflow(conn, workspace_id, workflow_id)
        if not role or not workflow:
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        if role == "viewer" or (role == "member" and workflow["created_by"] != user["id"]):
            raise HTTPException(status_code=403, detail="Недостаточно прав для запуска сценария.")
        if workflow["status"] != "active" or workflow["trigger_type"] != "manual":
            raise HTTPException(status_code=409, detail="Ручной запуск доступен только активному сценарию с триггером manual.")
    request_key = idempotency_key if isinstance(idempotency_key, str) and idempotency_key else str(uuid.uuid4())
    try:
        with db() as conn:
            queued = enqueue_job(conn, workspace_id, workflow_id, "manual", payload,
                                 "manual:" + workflow_id + ":" + request_key, now_utc())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"workflow_id": workflow_id, "job_id": queued["id"], "status": queued["status"],
            "attempts": queued["attempts"]}


@app.get("/api/workspaces/{workspace_id}/workflows/{workflow_id}/runs")
def customer_workflow_runs(workspace_id: str, workflow_id: str,
                           user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]) or not get_workflow(conn, workspace_id, workflow_id):
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        return list_runs(conn, workspace_id, workflow_id)


@app.get("/api/workspaces/{workspace_id}/workflows/{workflow_id}/jobs")
def customer_workflow_jobs(workspace_id: str, workflow_id: str,
                           user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]) or not get_workflow(conn, workspace_id, workflow_id):
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        return list_jobs(conn, workspace_id, workflow_id)


@app.post("/api/workspaces/{workspace_id}/workflows/{workflow_id}/jobs/{job_id}/resume")
def customer_workflow_job_resume(
    workspace_id: str, workflow_id: str, job_id: str,
    user: dict[str, Any] = Depends(require_customer_user),
) -> dict[str, Any]:
    """Safely resume a dead job using its original per-step execution ledger."""
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role or not get_workflow(conn, workspace_id, workflow_id):
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Возобновлять остановленные запуски может владелец или администратор.")
        result = resume_dead_job(conn, workspace_id, workflow_id, job_id, now_utc())
        if result["status"] == "not_found":
            raise HTTPException(status_code=404, detail="Запуск не найден.")
        if result["status"] == "unsupported":
            raise HTTPException(status_code=409, detail="Этот запуск создан до включения безопасного восстановления. Повторный запуск заблокирован.")
        if result["status"] == "not_dead":
            raise HTTPException(status_code=409, detail="Возобновить можно только остановленный запуск.")
        if result["status"] == "unresolved":
            raise HTTPException(status_code=409, detail="Сначала разберись со всеми неопределёнными внешними действиями.")
        write_audit_event(
            conn, workspace_id, user["id"], "workflow.job_resumed",
            "workflow_job", job_id, {"workflow_id": workflow_id},
        )
        return {"status": "queued", "job_id": job_id}


@app.get("/api/workspaces/{workspace_id}/workflows/{workflow_id}/action-executions")
def customer_workflow_action_executions(
    workspace_id: str, workflow_id: str,
    user: dict[str, Any] = Depends(require_customer_user),
) -> list[dict[str, Any]]:
    """Expose unresolved external actions to workspace owners/admins only."""
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role or not get_workflow(conn, workspace_id, workflow_id):
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Разбирать неопределённые действия может владелец или администратор.")
        return list_action_executions(conn, workspace_id, workflow_id)


@app.post("/api/workspaces/{workspace_id}/workflows/{workflow_id}/action-executions/{execution_id}/{step_index}/resolve")
def customer_workflow_action_execution_resolve(
    workspace_id: str, workflow_id: str, execution_id: str, step_index: int,
    payload: dict[str, Any],
    user: dict[str, Any] = Depends(require_customer_user),
) -> dict[str, str]:
    """Record operator confirmation without replaying an external side effect."""
    if payload != {"resolution": "confirmed_succeeded"}:
        raise HTTPException(status_code=422, detail="Допустимое решение: confirmed_succeeded.")
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role or not get_workflow(conn, workspace_id, workflow_id):
            raise HTTPException(status_code=404, detail="Сценарий не найден.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Разбирать неопределённые действия может владелец или администратор.")
        job = conn.execute(
            "SELECT status FROM workflow_jobs WHERE id=? AND workspace_id=? AND workflow_id=?",
            (execution_id, workspace_id, workflow_id),
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="Запуск не найден.")
        if job["status"] != "dead":
            raise HTTPException(
                status_code=409,
                detail="Подтверждать внешнее действие можно только после остановки запуска.",
            )
        if not confirm_action_execution_succeeded(
            conn, workspace_id, execution_id, step_index, now_utc()
        ):
            raise HTTPException(status_code=409, detail="Действие уже разрешено или не требует подтверждения.")
        write_audit_event(
            conn, workspace_id, user["id"], "workflow.action_manually_confirmed",
            "workflow_action", execution_id,
            {"step_index": step_index, "resolution": "confirmed_succeeded"},
        )
        return {"status": "confirmed_succeeded"}


@app.get("/api/workspaces/{workspace_id}/connections")
def customer_connections_list(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_customer_user),
) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        return list_connections(conn, workspace_id)


@app.post("/api/workspaces/{workspace_id}/connections", status_code=201)
def customer_connections_create(
    workspace_id: str,
    payload: IntegrationConnectionCreateRequest,
    user: dict[str, Any] = Depends(require_customer_user),
) -> dict[str, Any]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Подключать сервисы может владелец или администратор.")
        try:
            begin_capacity_transaction(conn)
            require_capacity(conn, workspace_id, "connections")
            result = create_connection(
                conn, workspace_id, user["id"], payload.provider, payload.name,
                payload.config, payload.secrets, commit=False,
            )
            write_audit_event(conn, workspace_id, user["id"], "connection.created",
                              "connection", result["id"],
                              {"provider": payload.provider, "name": payload.name})
            conn.commit()
            return result
        except QuotaExceeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Подключение с таким именем уже существует.") from exc


@app.patch("/api/workspaces/{workspace_id}/connections/{connection_id}")
def customer_connections_update(
    workspace_id: str,
    connection_id: str,
    payload: IntegrationConnectionUpdateRequest,
    user: dict[str, Any] = Depends(require_customer_user),
) -> dict[str, Any]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Подключение не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Изменять подключения может владелец или администратор.")
        try:
            result = update_connection(
                conn, workspace_id, connection_id, payload.config, payload.secrets,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not result:
            raise HTTPException(status_code=404, detail="Подключение не найдено.")
        write_audit_event(conn, workspace_id, user["id"], "connection.updated",
                          "connection", connection_id,
                          {"provider": result["provider"], "name": result["name"]})
        return result


@app.delete("/api/workspaces/{workspace_id}/connections/{connection_id}")
def customer_connections_delete(
    workspace_id: str,
    connection_id: str,
    user: dict[str, Any] = Depends(require_customer_user),
) -> dict[str, str]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Подключение не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Удалять подключения может владелец или администратор.")
        existing = conn.execute("SELECT provider,name FROM workspace_integrations WHERE id=? AND workspace_id=?",
                                 (connection_id, workspace_id)).fetchone()
        if not delete_connection(conn, workspace_id, connection_id):
            raise HTTPException(status_code=404, detail="Подключение не найдено.")
        write_audit_event(conn, workspace_id, user["id"], "connection.deleted",
                          "connection", connection_id,
                          {"provider": existing["provider"], "name": existing["name"]})
    return {"status": "deleted"}


@app.get("/api/workspaces/{workspace_id}/webhooks")
def customer_webhook_list(workspace_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        return list_webhooks(conn, workspace_id)


@app.post("/api/workspaces/{workspace_id}/webhooks", status_code=201)
def customer_webhook_create(workspace_id: str, payload: WebhookCreateRequest, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Создавать интеграции может владелец или администратор.")
        try:
            result = create_webhook(conn, workspace_id, user["id"], payload.name, now_utc())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result

@app.patch("/api/workspaces/{workspace_id}/webhooks/{webhook_id}")
def customer_webhook_update(workspace_id: str, webhook_id: str, payload: WebhookConfigRequest, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, Any]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Webhook не найден.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Настраивать интеграции может владелец или администратор.")
        try:
            result = update_webhook_config(conn, workspace_id, webhook_id, payload.filters, payload.message_template)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not result:
            raise HTTPException(status_code=404, detail="Webhook не найден.")
    return result

@app.delete("/api/workspaces/{workspace_id}/webhooks/{webhook_id}")
def customer_webhook_revoke(workspace_id: str, webhook_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> dict[str, str]:
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Webhook не найден.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Отключать интеграции может владелец или администратор.")
        if not disable_webhook(conn, workspace_id, webhook_id):
            raise HTTPException(status_code=404, detail="Webhook не найден.")
    return {"status": "revoked"}


@app.get("/api/workspaces/{workspace_id}/webhooks/{webhook_id}/events")
def customer_webhook_event_list(workspace_id: str, webhook_id: str, user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Webhook не найден.")
        if not conn.execute("SELECT 1 FROM workspace_webhooks WHERE id=? AND workspace_id=?", (webhook_id, workspace_id)).fetchone():
            raise HTTPException(status_code=404, detail="Webhook не найден.")
        return list_webhook_events(conn, workspace_id, webhook_id)


@app.post("/api/inbound/{webhook_id}")
async def receive_customer_webhook(
    webhook_id: str, request: Request,
    authorization: str | None = Header(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")
) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16384:
            raise HTTPException(status_code=413, detail="Размер события превышает 16 КБ.")
        raw.extend(chunk)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Ожидается корректный JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Корневой JSON должен быть объектом.")
    if idempotency_key and (len(idempotency_key) > 128 or any(ord(ch) < 32 for ch in idempotency_key)):
        raise HTTPException(status_code=422, detail="Некорректный Idempotency-Key.")
    secret = (authorization or "").removeprefix("Bearer ").strip()
    with db() as conn:
        webhook = get_webhook_for_auth(conn, webhook_id, secret)
        if not webhook:
            raise HTTPException(status_code=401, detail="Неверный ключ или webhook отключён.")
        destination = conn.execute("SELECT chat_id FROM workspace_telegram_destinations WHERE workspace_id=?", (webhook["workspace_id"],)).fetchone()
        if not destination:
            raise HTTPException(status_code=409, detail="Сначала подключи Telegram компании в кабинете TaskPilot.")
        preview = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        try:
            event_id, duplicate = reserve_webhook_event(conn, webhook, idempotency_key, preview, now_utc())
        except ValueError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        if duplicate:
            return {"status": "duplicate", "delivered": False}
    if not event_matches_filters(payload, webhook["filters"]):
        with db() as conn:
            finish_webhook_event(conn, event_id, True, outcome="filtered")
        return {"status": "filtered", "event_id": event_id}
    message = render_event_message(webhook["message_template"], webhook["name"], payload)
    if len(message) > 3800:
        message = message[:3790] + "… [событие сокращено]"
    with db() as conn:
        workflows = conn.execute(
            """SELECT id FROM workspace_workflows
               WHERE workspace_id=? AND trigger_type='webhook' AND status='active'""",
            (webhook["workspace_id"],)
        ).fetchall()
        for workflow in workflows:
            enqueue_job(conn, webhook["workspace_id"], workflow["id"], "webhook", payload,
                        "webhook:" + event_id + ":" + workflow["id"], now_utc())
    try:
        telegram_send_to_chat(destination["chat_id"], message)
    except Exception as exc:
        logging.exception("Inbound customer webhook delivery failed")
        with db() as conn:
            finish_webhook_event(conn, event_id, False, type(exc).__name__)
        raise HTTPException(status_code=502, detail="Событие принято, но уведомление не доставлено. Повтори запрос с тем же Idempotency-Key.") from exc
    with db() as conn:
        finish_webhook_event(conn, event_id, True)
    return {"status": "delivered", "event_id": event_id,
            "queued_workflows": len(workflows)}
@app.post("/api/workspaces/{workspace_id}/plan")
def customer_plan_task(
    workspace_id: str,
    payload: TaskPlanRequest,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    """Create a safe, non-executing workflow proposal for the current workspace."""
    request_id = str(uuid.uuid4())
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        try:
            reserve_ai_request(conn, workspace_id, user["id"], request_id, iso(now_utc()))
        except QuotaExceeded as exc:
            raise HTTPException(
                status_code=429,
                detail=f"Месячный лимит запросов планировщика исчерпан: {exc.used} из {exc.limit}. Лимит обновится в начале следующего месяца."
            ) from exc
    try:
        result = build_ai_plan(payload.request)
    except Exception:
        with db() as conn:
            conn.execute(
                "UPDATE workspace_ai_usage SET status='failed' WHERE id=?", (request_id,)
            )
            conn.commit()
        raise
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    provider = str(usage.get("provider") or ("rules_fallback" if result.get("planner") == "rules_fallback" else "rules"))
    model = usage.get("model")
    status = "completed" if result.get("planner", "").startswith("llm_") else "rules_fallback"
    with db() as conn:
        conn.execute(
            """UPDATE workspace_ai_usage
               SET provider=?, model=?, input_tokens=?, output_tokens=?, total_tokens=?,
                   cost_usd=?, status=? WHERE id=?""",
            (
                provider, model, usage.get("input_tokens"), usage.get("output_tokens"),
                usage.get("total_tokens"), usage.get("cost_usd"), status, request_id
            )
        )
        conn.commit()
    return result


@app.get("/api/workspaces/{workspace_id}/ai/usage")
def customer_ai_usage(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    """Return workspace-scoped AI usage and provider-reported cost totals."""
    with db() as conn:
        role = _workspace_role(conn, workspace_id, user["id"])
        if not role:
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
        if role not in {"owner", "admin"}:
            raise HTTPException(status_code=403, detail="Статистика расходов доступна владельцу и администратору.")
        month_start = now_utc().replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        totals = conn.execute(
            """SELECT COUNT(*) AS requests,
                      COALESCE(SUM(input_tokens), 0) AS input_tokens,
                      COALESCE(SUM(output_tokens), 0) AS output_tokens,
                      COALESCE(SUM(total_tokens), 0) AS total_tokens,
                      SUM(cost_usd) AS reported_cost_usd,
                      SUM(CASE WHEN cost_usd IS NULL AND status='completed' THEN 1 ELSE 0 END) AS unknown_cost_requests
               FROM workspace_ai_usage WHERE workspace_id=?""",
            (workspace_id,)
        ).fetchone()
        monthly = conn.execute(
            """SELECT COUNT(*) AS requests,
                      COALESCE(SUM(total_tokens), 0) AS total_tokens,
                      SUM(cost_usd) AS reported_cost_usd,
                      SUM(CASE WHEN cost_usd IS NULL AND status='completed' THEN 1 ELSE 0 END) AS unknown_cost_requests
               FROM workspace_ai_usage WHERE workspace_id=? AND created_at>=?""",
            (workspace_id, month_start)
        ).fetchone()
        providers = conn.execute(
            """SELECT provider, model, COUNT(*) AS requests,
                      COALESCE(SUM(total_tokens), 0) AS total_tokens,
                      SUM(cost_usd) AS reported_cost_usd
               FROM workspace_ai_usage WHERE workspace_id=?
               GROUP BY provider, model ORDER BY requests DESC""",
            (workspace_id,)
        ).fetchall()
    return {
        "currency": "USD",
        "cost_basis": "provider_reported_only",
        "totals": dict(totals),
        "current_month": dict(monthly),
        "by_provider": [dict(row) for row in providers],
        "notice": "Стоимость показывается только если провайдер вернул её в ответе. Для остальных запросов сумма неизвестна и не оценивается."
    }


@app.get("/api/workspaces/{workspace_id}/ai/status")
def customer_ai_status(
    workspace_id: str,
    user: dict[str, Any] = Depends(require_customer_user)
) -> dict[str, Any]:
    with db() as conn:
        if not _workspace_role(conn, workspace_id, user["id"]):
            raise HTTPException(status_code=404, detail="Рабочее пространство не найдено.")
    status = llm_provider_status()
    configured = status["configured"]
    return {
        **status,
        "notice": (
            "Текст задачи будет передан внешнему AI-провайдеру. При сбое используется следующий настроенный провайдер. Не отправляй пароли, секреты и персональные данные клиентов."
            if configured else
            "Ключи AI-провайдеров не настроены. Пока используется локальный разбор по правилам."
        )
    }


@app.get("/api/customer/catalog")
def customer_catalog(user: dict[str, Any] = Depends(require_customer_user)) -> list[dict[str, Any]]:
    """Catalog available to authenticated customer accounts."""
    return catalog()


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": "0.1.0"}


@app.get("/api/catalog", dependencies=[Depends(require_api_key)])
def catalog() -> list[dict[str, Any]]:
    """Catalog with explicit availability for supported reminder and webhook features."""
    return [
        {
            "id": "telegram_reminder",
            "title": "Регулярные напоминания",
            "category": "Коммуникации",
            "description": "Отправляет сообщения сотруднику или владельцу в Telegram по расписанию.",
            "workflow": "Задаёте текст и интервал — TaskPilot отправляет сообщение автоматически.",
            "status": "available",
            "minimum_interval_minutes": MIN_INTERVAL_MINUTES
        },
        {
            "id": "webhook_notifications",
            "title": "Уведомления из CRM и внешних сервисов",
            "category": "Интеграции",
            "description": "Принимает события из CRM, форм и других систем по защищённому webhook и отправляет их в Telegram компании.",
            "workflow": "Подключить источник → задать условия отбора → настроить текст сообщения → получать только нужные события.",
            "status": "available",
            "requirements": ["Telegram компании", "Возможность отправлять HTTPS-запросы из внешнего сервиса"]
        },
        {
            "id": "lead_notifications",
            "title": "Новые заявки без задержек",
            "category": "Продажи",
            "description": "Собирает обращения из подключённых каналов и уведомляет ответственного.",
            "workflow": "Источник заявки → карточка обращения → уведомление → контроль ответа.",
            "status": "planned",
            "requirements": ["Подключение формы, почты или CRM"]
        },
        {
            "id": "lead_followup",
            "title": "Контроль обработки заявок",
            "category": "Продажи",
            "description": "Напоминает менеджеру о заявках, на которые ещё не ответили.",
            "workflow": "Получение статуса заявки → проверка срока → напоминание ответственному.",
            "status": "planned",
            "requirements": ["Источник заявок", "Статусы обработки"]
        },
        {
            "id": "customer_followup",
            "title": "Повторный контакт с клиентом",
            "category": "Клиенты",
            "description": "Помогает не забывать о согласованных повторных звонках и сообщениях.",
            "workflow": "Дата следующего контакта → напоминание менеджеру → отметка результата.",
            "status": "planned",
            "requirements": ["Карточка клиента или CRM"]
        },
        {
            "id": "order_status",
            "title": "Контроль заказов",
            "category": "Операции",
            "description": "Отслеживает этапы заказа и сообщает о задержках.",
            "workflow": "Изменение статуса → проверка срока → уведомление о просрочке.",
            "status": "planned",
            "requirements": ["Таблица заказов или CRM"]
        },
        {
            "id": "deadline_tracker",
            "title": "Контроль сроков и задач",
            "category": "Операции",
            "description": "Напоминает о дедлайнах, оплатах, продлениях и обязательных действиях.",
            "workflow": "Список сроков → расписание → предупреждение до и после дедлайна.",
            "status": "planned",
            "requirements": ["Источник дат и сроков"]
        },
        {
            "id": "daily_digest",
            "title": "Ежедневный отчёт руководителю",
            "category": "Аналитика",
            "description": "Собирает показатели за день и отправляет краткую сводку.",
            "workflow": "Сбор данных → подсчёт показателей → отчёт в Telegram.",
            "status": "planned",
            "requirements": ["Подключённые источники данных"]
        },
        {
            "id": "document_intake",
            "title": "Разбор входящих документов",
            "category": "Документы",
            "description": "Извлекает реквизиты и ключевые поля из счетов, актов и заявок.",
            "workflow": "Получение файла → распознавание → проверка → структурированная запись.",
            "status": "planned",
            "requirements": ["Хранилище файлов", "Модуль распознавания"]
        },
        {
            "id": "rss_monitor",
            "title": "Мониторинг новостей и публикаций",
            "category": "Мониторинг",
            "description": "Следит за RSS-лентами и сообщает о новых публикациях.",
            "workflow": "Проверка ленты → поиск новых записей → уведомление.",
            "status": "planned",
            "requirements": ["RSS-адреса"]
        },
        {
            "id": "competitor_monitor",
            "title": "Мониторинг конкурентов",
            "category": "Мониторинг",
            "description": "Отслеживает изменения цен, ассортимента и предложений конкурентов.",
            "workflow": "Проверка открытых источников → сравнение изменений → сводка.",
            "status": "planned",
            "requirements": ["Список источников", "Правила доступа к данным"]
        },
        {
            "id": "vehicle_monitor",
            "title": "Мониторинг автомобильных объявлений",
            "category": "Мониторинг",
            "description": "Ищет объявления по заданным параметрам и присылает подходящие варианты.",
            "workflow": "Фильтры → сбор объявлений → проверка дублей → уведомление.",
            "status": "planned",
            "requirements": ["Отдельный адаптер источников", "Защита от блокировок"]
        }
    ]


@app.get("/api/tasks", dependencies=[Depends(require_api_key)])
def list_tasks() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC"
        ).fetchall()
    return [task_dict(row) for row in rows]


@app.post("/api/tasks", dependencies=[Depends(require_api_key)], status_code=201)
def create_task(payload: TaskCreate) -> dict[str, Any]:
    task_id = str(uuid.uuid4())
    created = now_utc()
    next_run = created + timedelta(minutes=payload.interval_minutes)
    with db() as conn:
        conn.execute(
            """INSERT INTO tasks
               (id, name, task_type, message, interval_minutes,
                status, next_run_at, created_at)
               VALUES (?, ?, ?, ?, ?, 'active', ?, ?)""",
            (
                task_id, payload.name, payload.task_type, payload.message,
                payload.interval_minutes, iso(next_run), iso(created)
            )
        )
        conn.commit()
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return task_dict(row)


@app.post("/api/tasks/{task_id}/run", dependencies=[Depends(require_api_key)])
def run_task(task_id: str) -> dict[str, str]:
    execute_task(task_id)
    return {"status": "accepted", "message": "Task execution was attempted"}


@app.post("/api/tasks/{task_id}/pause", dependencies=[Depends(require_api_key)])
def pause_task(task_id: str) -> dict[str, str]:
    with db() as conn:
        cur = conn.execute(
            "UPDATE tasks SET status = 'paused' WHERE id = ?", (task_id,)
        )
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"status": "paused"}


@app.post("/api/tasks/{task_id}/resume", dependencies=[Depends(require_api_key)])
def resume_task(task_id: str) -> dict[str, str]:
    with db() as conn:
        cur = conn.execute(
            """UPDATE tasks SET status = 'active', next_run_at = ?
               WHERE id = ?""",
            (iso(now_utc() + timedelta(minutes=MIN_INTERVAL_MINUTES)), task_id)
        )
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"status": "active"}


@app.delete("/api/tasks/{task_id}", dependencies=[Depends(require_api_key)])
def delete_task(task_id: str) -> dict[str, str]:
    with db() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"status": "deleted"}


@app.get("/api/tasks/{task_id}/runs", dependencies=[Depends(require_api_key)])
def task_runs(task_id: str) -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            """SELECT * FROM task_runs WHERE task_id = ?
               ORDER BY started_at DESC LIMIT 50""",
            (task_id,)
        ).fetchall()
    return [task_dict(row) for row in rows]


@app.get("/")
def index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/manifest.webmanifest")
def manifest() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "sw.js", media_type="application/javascript")


app.mount("/assets", StaticFiles(directory=FRONTEND_DIR), name="assets")



MIGRATION_MARKER_PATH = DB_PATH.parent / ".taskpilot-postgres-migration"
DATABASE_URL_OVERRIDE_PATH = DB_PATH.parent / ".taskpilot-postgres-url"
MIGRATION_THREAD: threading.Thread | None = None
MIGRATION_LAST_MESSAGE = ""


def _write_database_url_override(database_url: str) -> None:
    """Persist the verified PostgreSQL URL securely so cutover needs no second deploy."""
    from postgres_database import configured_database_url

    configured_database_url({"DATABASE_URL": database_url})
    DATABASE_URL_OVERRIDE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = DATABASE_URL_OVERRIDE_PATH.with_name(DATABASE_URL_OVERRIDE_PATH.name + ".tmp")
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(database_url + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, DATABASE_URL_OVERRIDE_PATH)
        directory_fd = os.open(str(DATABASE_URL_OVERRIDE_PATH.parent), os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _remove_database_url_override() -> None:
    DATABASE_URL_OVERRIDE_PATH.unlink(missing_ok=True)


def _read_migration_marker() -> str | None:
    try:
        value = MIGRATION_MARKER_PATH.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return value if value in {"in-progress", "complete"} else "in-progress"


def _write_migration_marker(state: str) -> None:
    if state not in {"in-progress", "complete"}:
        raise ValueError("Invalid migration marker state.")
    MIGRATION_MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = MIGRATION_MARKER_PATH.with_name(MIGRATION_MARKER_PATH.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(state + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, MIGRATION_MARKER_PATH)


def _remove_migration_marker() -> None:
    MIGRATION_MARKER_PATH.unlink(missing_ok=True)


def _migration_html(
    message: str = "",
    *,
    allow_submit: bool = True,
    refresh_seconds: int | None = None,
) -> HTMLResponse:
    safe_message = (
        message.replace("&", "&amp;").replace("<", "&lt;")
        .replace(">", "&gt;").replace('"', "&quot;")
    )
    refresh = (
        f'<meta http-equiv="refresh" content="{int(refresh_seconds)}">'
        if refresh_seconds else ""
    )
    form = (
        '<form method="post" action="/__migration/inspect">'
        '<label>Одноразовый ключ миграции — для безопасной проверки<br>'
        '<input type="password" name="token" autocomplete="off" required '
        'minlength="32" maxlength="256" style="width:100%;padding:12px;margin:10px 0">'
        '</label><button type="submit" style="padding:12px 18px">Проверить базы без переноса</button></form>'
        '<hr><form method="post" action="/__migration/readiness">'
        '<label>Одноразовый ключ миграции — проверка готовности<br>'
        '<input type="password" name="token" autocomplete="off" required '
        'minlength="32" maxlength="256" style="width:100%;padding:12px;margin:10px 0">'
        '</label><button type="submit" style="padding:12px 18px">Проверить готовность к переносу</button></form>'
        '<hr><form method="post" action="/__migration/run">'
        '<label>Одноразовый ключ миграции<br>'
        '<input type="password" name="token" autocomplete="off" required '
        'minlength="32" maxlength="256" style="width:100%;padding:12px;margin:10px 0">'
        '</label><button type="submit" style="padding:12px 18px">Начать перенос данных</button></form>'
        if allow_submit else ""
    )
    page = f"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{refresh}<title>TaskPilot — перенос базы</title>
<body style="font:16px system-ui;max-width:680px;margin:40px auto;padding:0 18px;line-height:1.5">
<h1>Перенос TaskPilot на PostgreSQL</h1>
<p>Операция остановит фоновые задания, создаст проверенную копию SQLite,
перенесёт данные и сверит содержимое таблиц. После успеха приложение автоматически
переключится на PostgreSQL и возобновит работу без второго развертывания.</p>
<p role="status" id="migration-status">{safe_message}</p>{form}
<p><strong>Важно:</strong> не обновляйте и не закрывайте страницу во время переноса.
Ключ вводится только в это поле и не добавляется в адрес страницы.</p>
<script>
async function submitMigration(event, form) {{
  event.preventDefault();
  const status = document.getElementById("migration-status");
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  status.textContent = "Отправляем защищённый запрос на запуск переноса…";
  try {{
    const response = await fetch(form.action, {{
      method: "POST",
      headers: {{ "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" }},
      body: new URLSearchParams(new FormData(form)).toString(),
      credentials: "same-origin",
      cache: "no-store"
    }});
    const html = await response.text();
    document.open();
    document.write(html);
    document.close();
  }} catch (error) {{
    status.textContent = "Не удалось отправить запрос. Перенос не подтверждён. Не нажимайте повторно; обновите панель и проверьте журнал приложения.";
    button.disabled = false;
  }}
  return false;
}}
</script>
</body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def _migration_token_matches(supplied: str, expected: str | None = None) -> bool:
    configured = expected if expected is not None else os.getenv("TASKPILOT_MIGRATION_TOKEN", "")
    return bool(configured and len(configured) >= 32 and hmac.compare_digest(supplied, configured))


def _migration_child_environment(
    migration_url: str,
    source_path: str | Path,
    parent_environment: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build an isolated child-process environment without mutating the live app."""
    child = dict(os.environ if parent_environment is None else parent_environment)
    child["TASKPILOT_MIGRATION_DATABASE_URL"] = migration_url
    child["TASKPILOT_SQLITE_SOURCE"] = str(Path(source_path).resolve())
    child["DATABASE_URL"] = migration_url
    return child


def _start_background_runtime() -> None:
    global WORKER_THREAD, CUSTOMER_WORKER_THREAD
    STOP_EVENT.clear()
    WORKER_THREAD = threading.Thread(target=scheduler_loop, daemon=True, name="taskpilot-legacy-worker")
    WORKER_THREAD.start()
    CUSTOMER_WORKER_THREAD = threading.Thread(
        target=customer_scheduler_loop, daemon=True, name="taskpilot-customer-worker"
    )
    CUSTOMER_WORKER_THREAD.start()
    if TELEGRAM_TOKEN.strip():
        logging.info("TaskPilot Telegram polling is being started (token configured).")
        start_polling(
            TELEGRAM_TOKEN.strip(),
            handle_github_command,
            handle_customer_telegram_connect,
            get_telegram_operator_chat_id,
        )
    else:
        logging.error("TaskPilot Telegram polling was NOT started: TASKPILOT_BOT_TOKEN is empty.")
    start_command_bridge(handle_github_command, telegram_send)


def _stop_background_runtime() -> bool:
    STOP_EVENT.set()
    stop_command_bridge()
    stop_polling()
    for worker in (WORKER_THREAD, CUSTOMER_WORKER_THREAD):
        if worker and worker.is_alive():
            worker.join(timeout=35)
    return not any(worker and worker.is_alive() for worker in (WORKER_THREAD, CUSTOMER_WORKER_THREAD))


def _perform_database_migration() -> None:
    """Run the long migration outside the HTTP request lifetime."""
    global MIGRATION_COMPLETED, MIGRATION_LAST_MESSAGE
    marker_written = False
    runtime_stopped = False
    subprocess_started = False
    try:
        with MIGRATION_STATE_LOCK:
            drained = MIGRATION_STATE_LOCK.wait_for(lambda: ACTIVE_API_REQUESTS == 0, timeout=45)
        if not drained:
            with MIGRATION_STATE_LOCK:
                MIGRATION_MAINTENANCE.clear()
            MIGRATION_LAST_MESSAGE = (
                "Не удалось дождаться завершения текущих запросов за 45 секунд. "
                "Перенос не запускался; приложение продолжило работу."
            )
            return

        runtime_stopped = _stop_background_runtime()
        if not runtime_stopped:
            _write_migration_marker("in-progress")
            marker_written = True
            MIGRATION_LAST_MESSAGE = (
                "Фоновые задания не остановились штатно. Перенос не запускался; "
                "приложение оставлено в режиме обслуживания."
            )
            return

        _write_migration_marker("in-progress")
        marker_written = True
        migration_url = os.getenv("TASKPILOT_MIGRATION_DATABASE_URL", "").strip()
        script_path = Path(__file__).with_name("migrate_sqlite_to_postgres.py")
        child_env = _migration_child_environment(migration_url, DB_PATH)
        command = [sys.executable, str(script_path)]
        subprocess_started = True
        completed = subprocess.run(
            command,
            cwd=str(Path(__file__).parent),
            env=child_env,
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
        if completed.returncode != 0:
            def _safe_diagnostic(value: str) -> str:
                # Child output can include driver diagnostics; never expose database credentials.
                import re
                cleaned = re.sub(
                    r"(?i)(postgres(?:ql)?://)[^\s\"'<>]+",
                    r"\1[REDACTED]",
                    value or "",
                )
                return "\n".join(cleaned.splitlines()[-30:]) or "(empty)"
            logging.error(
                "TaskPilot database migration subprocess failed (exit=%s). stdout_tail=%s stderr_tail=%s",
                completed.returncode,
                _safe_diagnostic(completed.stdout),
                _safe_diagnostic(completed.stderr),
            )
            _remove_migration_marker()
            marker_written = False
            _start_background_runtime()
            runtime_stopped = False
            with MIGRATION_STATE_LOCK:
                MIGRATION_MAINTENANCE.clear()
            MIGRATION_LAST_MESSAGE = (
                "Перенос завершился ошибкой. Скрипт откатил транзакцию PostgreSQL; "
                "исходная SQLite-база сохранена, приложение снова работает на SQLite. "
                "Перед повторной попыткой нужно разобраться с причиной."
            )
            return

        # Persist the private URL only after the child verified every migrated table.
        # The app then switches its own new connections to PostgreSQL without another deploy.
        _write_database_url_override(migration_url)
        from postgres_database import check_postgres_connection
        if not check_postgres_connection():
            raise RuntimeError("PostgreSQL health check failed after migration.")
        init_db()
        _start_background_runtime()
        _write_migration_marker("complete")
        MIGRATION_COMPLETED = True
        with MIGRATION_STATE_LOCK:
            MIGRATION_MAINTENANCE.clear()
        MIGRATION_LAST_MESSAGE = (
            "УСПЕХ: перенос и проверка завершены. TaskPilot уже переключён на PostgreSQL "
            "и возобновил работу без второго развертывания. Резервная копия SQLite сохранена."
        )
    except subprocess.TimeoutExpired:
        logging.error("TaskPilot database migration subprocess timed out; maintenance marker retained.")
        MIGRATION_LAST_MESSAGE = (
            "Перенос превысил 30 минут или процесс был прерван. Приложение оставлено в режиме "
            "обслуживания, чтобы SQLite не изменялась. Проверьте PostgreSQL и резервную копию "
            "до любого дальнейшего действия."
        )
    except Exception as exc:
        logging.exception("TaskPilot protected migration worker failed: %s", type(exc).__name__)
        if marker_written and subprocess_started:
            # The child may have committed; never resume SQLite or retry automatically.
            try:
                _stop_background_runtime()
            except Exception:
                logging.exception("TaskPilot workers could not be stopped after cutover error.")
            MIGRATION_LAST_MESSAGE = (
                "Состояние переноса требует проверки. Приложение оставлено в режиме обслуживания; "
                "не запускайте перенос повторно."
            )
        else:
            if marker_written:
                _remove_migration_marker()
            if runtime_stopped:
                try:
                    _start_background_runtime()
                except Exception:
                    logging.exception("TaskPilot background runtime could not be restarted.")
                    MIGRATION_LAST_MESSAGE = (
                        "Перенос не запускался, но фоновые службы не удалось восстановить. "
                        "Приложение оставлено в режиме обслуживания."
                    )
                    _write_migration_marker("in-progress")
                    return
            with MIGRATION_STATE_LOCK:
                MIGRATION_MAINTENANCE.clear()
            MIGRATION_LAST_MESSAGE = (
                "Внутренняя ошибка до запуска переноса. Исходная SQLite-база не изменена. "
                "Проверьте журнал приложения перед новой попыткой."
            )
    finally:
        MIGRATION_EXECUTION_LOCK.release()


@app.get("/__migration-control", response_class=HTMLResponse)
def migration_control_page() -> HTMLResponse:
    if not os.getenv("TASKPILOT_MIGRATION_TOKEN"):
        return _migration_html("Панель закрыта: не задан TASKPILOT_MIGRATION_TOKEN.", allow_submit=False)
    if not os.getenv("TASKPILOT_MIGRATION_DATABASE_URL"):
        return _migration_html("Не задан TASKPILOT_MIGRATION_DATABASE_URL.", allow_submit=False)
    marker_state = _read_migration_marker()
    if MIGRATION_COMPLETED or marker_state == "complete":
        return _migration_html(
            MIGRATION_LAST_MESSAGE or (
                "Перенос завершён. TaskPilot уже работает на PostgreSQL без второго развертывания."
            ),
            allow_submit=False,
        )
    if marker_state is None and MIGRATION_EXECUTION_LOCK.locked():
        return _migration_html(
            "Подготовка переноса: завершаются текущие запросы и останавливаются фоновые задания.",
            allow_submit=False,
            refresh_seconds=5,
        )
    if marker_state == "in-progress":
        if MIGRATION_EXECUTION_LOCK.locked():
            return _migration_html(
                MIGRATION_LAST_MESSAGE or "Перенос выполняется. Страница обновится автоматически.",
                allow_submit=False,
                refresh_seconds=5,
            )
        return _migration_html(
            MIGRATION_LAST_MESSAGE or (
                "Обнаружена незавершённая миграция. Повторный запуск заблокирован; "
                "сначала нужно проверить состояние PostgreSQL и резервной копии."
            ),
            allow_submit=False,
        )
    return _migration_html(
        MIGRATION_LAST_MESSAGE or "Панель готова. Запускайте перенос только один раз.",
        allow_submit=True,
    )


@app.post("/__migration/inspect", response_class=HTMLResponse)
async def inspect_database_migration(request: Request) -> HTMLResponse:
    """Prepare destination schema, then inspect source/destination without copying user data."""
    if not os.getenv("TASKPILOT_MIGRATION_TOKEN") or not os.getenv("TASKPILOT_MIGRATION_DATABASE_URL"):
        return _migration_html("Не настроены обязательные переменные миграции. Проверка не выполнена.", allow_submit=False)
    raw_bytes = await request.body()
    if len(raw_bytes) > 2048:
        return HTMLResponse("Request too large.", status_code=413, headers={"Cache-Control": "no-store"})
    supplied = urllib.parse.parse_qs(raw_bytes.decode("utf-8", "replace")).get("token", [""])[0]
    if not _migration_token_matches(supplied):
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><h1>Доступ запрещён</h1><p>Ключ неверен.</p>",
            status_code=403, headers={"Cache-Control": "no-store"},
        )
    if configured_database_url():
        return _migration_html(
            "Проверка остановлена: приложение уже использует PostgreSQL, а не SQLite.",
            allow_submit=False,
        )
    if not DB_PATH.is_file():
        return _migration_html("Проверка остановлена: файл SQLite не найден.", allow_submit=False)
    if FADEHOST_VOLUME_AVAILABLE and (
        not DB_PATH.resolve().is_relative_to(FADEHOST_DATA_ROOT.resolve())
        or DB_PATH.resolve().is_relative_to((FADEHOST_DATA_ROOT / "app").resolve())
    ):
        return _migration_html(
            "Проверка остановлена: SQLite не находится в постоянном хранилище /data.",
            allow_submit=False,
        )
    try:
        from migration_inspector import initialize_target_schema, inspect_databases
        migration_url = os.getenv("TASKPILOT_MIGRATION_DATABASE_URL", "").strip()
        # Prepare missing current-app tables in PostgreSQL in a child process.
        # The live app process keeps using SQLite; only schema DDL is performed.
        initialize_target_schema(migration_url)
        result = inspect_databases(DB_PATH, migration_url)
        lines = [
            "ПРОВЕРКА ЗАВЕРШЕНА. Данные не копировались. Схема PostgreSQL подготовлена.",
            f"SQLite: целостность {result['sqlite_integrity']}; таблиц: {result['sqlite_table_count']}.",
            f"PostgreSQL: таблиц: {result['postgres_table_count']}.",
        ]
        if result["missing_tables"]:
            lines.append("Нет таблиц в PostgreSQL: " + ", ".join(result["missing_tables"]))
        if result["missing_columns"]:
            lines.append("Нет столбцов в PostgreSQL: " + "; ".join(
                item["table"] + " → " + ", ".join(item["columns"])
                for item in result["missing_columns"]
            ))
        if result["required_destination_columns"]:
            lines.append("Обязательные столбцы PostgreSQL без источника: " + "; ".join(
                item["table"] + " → " + ", ".join(item["columns"])
                for item in result["required_destination_columns"]
            ))
        if result["postgres_nonempty_tables"]:
            lines.append("В PostgreSQL уже есть данные: " + ", ".join(result["postgres_nonempty_tables"]))
        if result["compatible"]:
            lines.append("Схемы совместимы, PostgreSQL пуст. Можно переходить к отдельной проверке готовности.")
        else:
            lines.append("ПЕРЕНОС НЕ ЗАПУСКАТЬ. Сначала устранить перечисленные несовпадения.")
        return _migration_html("\\n".join(lines), allow_submit=True)
    except Exception as exc:
        logging.warning("TaskPilot read-only migration preflight failed: %s", type(exc).__name__)
        return _migration_html(
            "Проверка не завершена: ошибка чтения одной из баз (" + type(exc).__name__ + "). "
            "Данные не копировались; подготовка схемы могла быть выполнена частично. Проверьте журнал приложения.",
            allow_submit=True,
        )


@app.post("/__migration/readiness", response_class=HTMLResponse)
async def check_database_migration_readiness(request: Request) -> HTMLResponse:
    """Check migration prerequisites without copying data or changing app routing."""
    if not os.getenv("TASKPILOT_MIGRATION_TOKEN") or not os.getenv("TASKPILOT_MIGRATION_DATABASE_URL"):
        return _migration_html("Проверка готовности невозможна: не настроены переменные миграции.", allow_submit=False)
    raw_bytes = await request.body()
    if len(raw_bytes) > 2048:
        return HTMLResponse("Request too large.", status_code=413, headers={"Cache-Control": "no-store"})
    supplied = urllib.parse.parse_qs(raw_bytes.decode("utf-8", "replace")).get("token", [""])[0]
    if not _migration_token_matches(supplied):
        return HTMLResponse("<!doctype html><meta charset=utf-8><h1>Доступ запрещён</h1>", status_code=403, headers={"Cache-Control": "no-store"})
    global MIGRATION_READINESS_PASSED
    MIGRATION_READINESS_PASSED = False
    if configured_database_url() or not DB_PATH.is_file():
        return _migration_html("Проверка остановлена: приложение уже использует PostgreSQL или SQLite не найден.", allow_submit=False)
    if FADEHOST_VOLUME_AVAILABLE and not DB_PATH.resolve().is_relative_to(FADEHOST_DATA_ROOT.resolve()):
        return _migration_html("Проверка остановлена: SQLite не находится в постоянном хранилище /data.", allow_submit=False)
    if MIGRATION_COMPLETED or _read_migration_marker() is not None or MIGRATION_EXECUTION_LOCK.locked():
        return _migration_html("Проверка остановлена: миграция уже начата, завершена или выполняется.", allow_submit=False)
    try:
        import shutil
        import tempfile
        from migration_inspector import inspect_databases
        source_size = DB_PATH.stat().st_size
        free_bytes = shutil.disk_usage(DB_PATH.parent).free
        checks = [("SQLite-файл доступен", True),
                  ("Свободное место для резервной копии", free_bytes >= max(source_size * 2, 10 * 1024 * 1024))]
        probe_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix=".taskpilot-migration-check-", dir=DB_PATH.parent, delete=False) as probe:
                probe.write(b"taskpilot-migration-readiness")
                probe.flush()
                os.fsync(probe.fileno())
                probe_path = Path(probe.name)
            checks.append(("Каталог SQLite доступен для записи", True))
        finally:
            if probe_path is not None:
                probe_path.unlink(missing_ok=True)
        with sqlite3.connect(str(DB_PATH), timeout=10) as source:
            integrity = source.execute("PRAGMA quick_check").fetchone()[0]
            fk_errors = source.execute("PRAGMA foreign_key_check").fetchall()
        checks.append(("Целостность SQLite", integrity == "ok"))
        checks.append(("Связи SQLite (foreign keys)", not fk_errors))
        result = inspect_databases(DB_PATH, os.getenv("TASKPILOT_MIGRATION_DATABASE_URL", "").strip())
        checks.append(("Схемы баз совместимы", result["compatible"]))
        checks.append(("PostgreSQL пуст", not result["postgres_nonempty_tables"]))
        checks.append(("Миграция ещё не начиналась", _read_migration_marker() is None and not MIGRATION_COMPLETED))
        lines = ["ПРОВЕРКА ГОТОВНОСТИ ЗАВЕРШЕНА. Данные не копировались и приложение не переключалось."]
        lines.extend(("✓ " if ok else "ОШИБКА: ") + name for name, ok in checks)
        lines.append(f"Свободно места: {free_bytes // (1024 * 1024)} МБ; размер SQLite: {source_size // (1024 * 1024)} МБ.")
        readiness_ok = all(ok for _, ok in checks)
        MIGRATION_READINESS_PASSED = readiness_ok
        lines.append("ГОТОВО К ПЕРЕНОСУ: все проверки пройдены." if readiness_ok else "ПЕРЕНОС НЕ ЗАПУСКАТЬ: есть непрошедшие проверки.")
        return _migration_html("\\n".join(lines), allow_submit=readiness_ok)
    except Exception as exc:
        MIGRATION_READINESS_PASSED = False
        logging.warning("TaskPilot migration readiness check failed: %s", type(exc).__name__)
        return _migration_html("Проверка готовности не завершена: " + type(exc).__name__ + ". Данные не копировались.", allow_submit=False)

@app.get("/__migration/run", response_class=HTMLResponse)
def migration_run_get() -> HTMLResponse:
    # A browser opening this endpoint directly must never start a migration.
    # Return a safe explanation instead of FastAPI's opaque 405 JSON response.
    return _migration_html(
        "Открыт адрес запуска без POST-запроса. Перенос не запускался. "
        "Вернитесь в панель переноса и отправьте форму кнопкой.",
        allow_submit=True,
    )


@app.post("/__migration/run", response_class=HTMLResponse)
async def run_database_migration(request: Request) -> HTMLResponse:
    global MIGRATION_READINESS_PASSED
    if not os.getenv("TASKPILOT_MIGRATION_TOKEN") or not os.getenv("TASKPILOT_MIGRATION_DATABASE_URL"):
        return _migration_html("Не настроены обязательные переменные миграции. Ничего не изменено.", allow_submit=False)
    raw_bytes = await request.body()
    if len(raw_bytes) > 2048:
        return HTMLResponse("Request too large.", status_code=413, headers={"Cache-Control": "no-store"})
    raw_body = raw_bytes.decode("utf-8", "replace")
    supplied = urllib.parse.parse_qs(raw_body).get("token", [""])[0]
    if not _migration_token_matches(supplied):
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><h1>Доступ запрещён</h1><p>Ключ неверен.</p>",
            status_code=403, headers={"Cache-Control": "no-store"},
        )
    if not MIGRATION_READINESS_PASSED:
        return _migration_html("Перенос заблокирован: сначала выполните успешную проверку готовности.", allow_submit=False)
    if configured_database_url():
        return _migration_html(
            "ОШИБКА: приложение уже настроено на DATABASE_URL. Для безопасного переноса "
            "текущая версия должна продолжать работать на SQLite. Ничего не запущено.",
            allow_submit=False,
        )
    if not DB_PATH.is_file():
        return _migration_html("ОШИБКА: текущая SQLite-база не найдена. Ничего не запущено.", allow_submit=False)
    if FADEHOST_VOLUME_AVAILABLE and (
        not DB_PATH.resolve().is_relative_to(FADEHOST_DATA_ROOT.resolve())
        or DB_PATH.resolve().is_relative_to((FADEHOST_DATA_ROOT / "app").resolve())
    ):
        return _migration_html(
            "ОШИБКА: база не находится в постоянном хранилище /data. Перенос остановлен.",
            allow_submit=False,
        )
    script_path = Path(__file__).with_name("migrate_sqlite_to_postgres.py")
    if not script_path.is_file():
        return _migration_html("Не найден скрипт миграции. Ничего не запущено.", allow_submit=False)
    if MIGRATION_COMPLETED or _read_migration_marker() is not None:
        return _migration_html(
            "Уже существует отметка о начатой или завершённой миграции. "
            "Повторный запуск запрещён до проверки состояния базы.",
            allow_submit=False,
        )
    if not MIGRATION_EXECUTION_LOCK.acquire(blocking=False):
        return _migration_html("Перенос уже запущен.", allow_submit=False)
    MIGRATION_READINESS_PASSED = False

    global MIGRATION_THREAD, MIGRATION_LAST_MESSAGE
    with MIGRATION_STATE_LOCK:
        MIGRATION_MAINTENANCE.set()
    MIGRATION_LAST_MESSAGE = "Запрос принят. Перенос запущен в отдельном фоновом процессе."
    try:
        MIGRATION_THREAD = threading.Thread(
            target=_perform_database_migration,
            daemon=True,
            name="taskpilot-database-migration",
        )
        MIGRATION_THREAD.start()
    except Exception:
        with MIGRATION_STATE_LOCK:
            MIGRATION_MAINTENANCE.clear()
        MIGRATION_EXECUTION_LOCK.release()
        raise
    response = _migration_html(
        "Перенос запущен. Не закрывайте приложение; эта страница будет обновляться каждые 5 секунд.",
        allow_submit=False,
        refresh_seconds=5,
    )
    return HTMLResponse(response.body, status_code=202, headers=dict(response.headers))
