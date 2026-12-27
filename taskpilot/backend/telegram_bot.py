from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable
from pathlib import Path

POLL_STOP = threading.Event()
POLL_THREAD: threading.Thread | None = None
POLL_TOKEN = ""
COMMAND_HANDLER: Callable[[str], str] | None = None
CONNECT_HANDLER: Callable[[str, int], str] | None = None

def _save_chat_id(chat_id: int) -> None:
    db_path = os.getenv(
        "TASKPILOT_DB",
        str(Path(__file__).resolve().parents[1] / "taskpilot.sqlite3"),
    )
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path, timeout=20) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS taskpilot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO taskpilot_settings(key,value) VALUES('telegram_chat_id',?) "
            "ON CONFLICT(key) DO NOTHING",
            (str(chat_id),),
        )
        conn.commit()


def _api(token: str, method: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    payload = urllib.parse.urlencode(data or {}).encode("utf-8") if data is not None else None
    request = urllib.request.Request(url, data=payload, method="POST" if payload else "GET")
    with urllib.request.urlopen(request, timeout=35) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API call failed: {method}")
    return result


def _reply(token: str, chat_id: int, text: str) -> None:
    keyboard = {
        "keyboard": [
            [{"text": "📚 Каталог"}, {"text": "📊 Статус"}],
            [{"text": "📋 Мои задачи"}, {"text": "❓ Помощь"}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }
    _api(token, "sendMessage", {
        "chat_id": str(chat_id),
        "text": text,
        "reply_markup": json.dumps(keyboard, ensure_ascii=False),
    })


def _handle_update(token: str, update: dict[str, Any]) -> None:
    message = update.get("message") or update.get("edited_message")
    if not message or not message.get("chat"):
        return
    chat_id = message["chat"].get("id")
    text = (message.get("text") or "").strip()
    if not chat_id or not text:
        return
    button_commands = {
        "📚 Каталог": "/catalog",
        "📊 Статус": "/status",
        "📋 Мои задачи": "/tasks",
        "❓ Помощь": "/help",
    }
    text = button_commands.get(text, text)
    if not text.startswith("/"):
        return
    command = text.split()[0].split("@")[0].lower()
    if command == "/start":
        # Public /start must never grant the legacy operator role. Existing
        # operator binding is retained in SQLite; new deployments may set
        # TASKPILOT_CHAT_ID explicitly.
        _reply(
            token,
            int(chat_id),
            "Привет! Это TaskPilot AI.\n\n"
            f"Ваш Telegram chat_id: {chat_id}\n\n"
            "Чат активирован. Для привязки к компании создай код в кабинете и отправь /connect КОД.\n\n"
            "Доступные команды:\n"
            "/catalog — каталог автоматизаций\n"
            "/status — состояние сервиса\n"
            "/tasks — список задач\n"
            "/reminder МИНУТЫ | НАЗВАНИЕ | ТЕКСТ — создать напоминание\n"
            "/pause ID — приостановить задачу\n"
            "/resume ID — возобновить задачу\n"
            "/connect КОД — подключить компанию к этому личному чату\n"
            "/help — справка."
        )
    elif command == "/connect":
        if message["chat"].get("type") != "private":
            _reply(token, int(chat_id), "Подключение компании доступно только в личном чате с ботом.")
        elif CONNECT_HANDLER is None:
            _reply(token, int(chat_id), "Подключение компаний временно недоступно.")
        else:
            parts = text.split(maxsplit=1)
            if len(parts) != 2:
                _reply(token, int(chat_id), "Открой кабинет компании, создай код подключения и отправь: /connect КОД")
            else:
                try:
                    result = CONNECT_HANDLER(parts[1].strip(), int(chat_id))
                except ValueError as exc:
                    result = str(exc)
                except Exception:
                    logging.exception("TaskPilot customer Telegram pairing failed")
                    result = "Не удалось подключить чат. Попробуй создать новый код в кабинете."
                _reply(token, int(chat_id), result)
    elif command == "/help":
        _reply(
            token,
            int(chat_id),
            "TaskPilot AI — управление задачами и уведомлениями.\n"
            "/catalog — каталог автоматизаций\n"
            "/status — состояние сервиса\n"
            "/tasks — список задач\n"
            "/reminder МИНУТЫ | НАЗВАНИЕ | ТЕКСТ — создать напоминание (15–43200 минут)\n"
            "/pause ID — приостановить задачу\n"
            "/resume ID — возобновить задачу\n"
            "/connect КОД — подключить компанию к этому личному чату\n"
            "/help — эта справка.\n\n"
            "Доступны регулярные Telegram-напоминания и входящие webhook-уведомления для компаний; остальные сценарии каталога пока в разработке."
        )
    elif COMMAND_HANDLER is not None:
        db_path = os.getenv(
            "TASKPILOT_DB",
            str(Path(__file__).resolve().parents[1] / "taskpilot.sqlite3"),
        )
        with sqlite3.connect(db_path, timeout=20) as conn:
            row = conn.execute(
                "SELECT value FROM taskpilot_settings WHERE key='telegram_chat_id'"
            ).fetchone()
        operator_chat_id = str(row[0]) if row else os.getenv("TASKPILOT_CHAT_ID", "")
        if operator_chat_id and operator_chat_id == str(chat_id):
            try:
                result = COMMAND_HANDLER(text.split("@", 1)[0].strip())
            except Exception:
                logging.exception("TaskPilot Telegram command failed")
                result = "Команда не выполнена из-за внутренней ошибки. Проверь журнал сервера."
            _reply(token, int(chat_id), result)
        else:
            _reply(token, int(chat_id), "Этот чат не зарегистрирован как администратор TaskPilot. Напиши /start.")


def _poll(token: str) -> None:
    offset: int | None = None
    # Long polling and webhooks are mutually exclusive in Telegram. Clear any
    # stale webhook before starting this single polling worker.
    while not POLL_STOP.is_set():
        try:
            _api(token, "deleteWebhook", {"drop_pending_updates": "false"})
            identity = _api(token, "getMe").get("result", {})
            logging.info("TaskPilot Telegram connected as @%s", identity.get("username", "unknown"))
            break
        except Exception:
            logging.exception("TaskPilot Telegram startup check failed")
            POLL_STOP.wait(10)
    while not POLL_STOP.is_set():
        try:
            params: dict[str, Any] = {"timeout": 25, "allowed_updates": json.dumps(["message"])}
            if offset is not None:
                params["offset"] = offset
            result = _api(token, "getUpdates", params)
            for update in result.get("result", []):
                offset = max(offset or 0, int(update["update_id"]) + 1)
                try:
                    _handle_update(token, update)
                except Exception:
                    logging.exception("TaskPilot Telegram update handler failed")
        except Exception:
            if not POLL_STOP.is_set():
                logging.exception("TaskPilot Telegram polling failed")
                POLL_STOP.wait(5)


def start_polling(token: str, command_handler: Callable[[str], str] | None = None, connect_handler: Callable[[str, int], str] | None = None) -> None:
    global POLL_THREAD, POLL_TOKEN, COMMAND_HANDLER, CONNECT_HANDLER
    if POLL_THREAD and POLL_THREAD.is_alive():
        return
    POLL_TOKEN = token
    COMMAND_HANDLER = command_handler
    CONNECT_HANDLER = connect_handler
    POLL_STOP.clear()
    POLL_THREAD = threading.Thread(target=_poll, args=(token,), daemon=True, name="taskpilot-telegram")
    POLL_THREAD.start()


def stop_polling() -> None:
    POLL_STOP.set()
    if POLL_THREAD:
        POLL_THREAD.join(timeout=3)
