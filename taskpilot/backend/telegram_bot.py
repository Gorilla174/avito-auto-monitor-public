from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from typing import Any
from pathlib import Path

POLL_STOP = threading.Event()
POLL_THREAD: threading.Thread | None = None
POLL_TOKEN = ""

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
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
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
    _api(token, "sendMessage", {"chat_id": str(chat_id), "text": text})


def _handle_update(token: str, update: dict[str, Any]) -> None:
    message = update.get("message") or update.get("edited_message")
    if not message or not message.get("chat"):
        return
    chat_id = message["chat"].get("id")
    text = (message.get("text") or "").strip()
    if not chat_id or not text.startswith("/"):
        return
    command = text.split()[0].split("@")[0].lower()
    if command == "/start":
        _save_chat_id(int(chat_id))
        _reply(
            token,
            int(chat_id),
            "Привет! Это TaskPilot AI.\n\n"
            f"Ваш Telegram chat_id: {chat_id}\n\n"
            "Сохраните этот ID в GitHub Secrets отдельным секретом "
            "TASKPILOT_CHAT_ID. Токен бота хранится отдельно в TASKPILOT_BOT_TOKEN.\n"
            "После настройки уведомления TaskPilot будут приходить сюда.\n\n"
            "Команда /help — справка."
        )
    elif command == "/help":
        _reply(
            token,
            int(chat_id),
            "TaskPilot AI — бот уведомлений для платформы автоматизации.\n"
            "/start — показать chat_id и инструкцию подключения.\n"
            "/help — эта справка.\n\n"
            "Управление задачами будет добавляться в следующих версиях."
        )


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


def start_polling(token: str) -> None:
    global POLL_THREAD, POLL_TOKEN
    if POLL_THREAD and POLL_THREAD.is_alive():
        return
    POLL_TOKEN = token
    POLL_STOP.clear()
    POLL_THREAD = threading.Thread(target=_poll, args=(token,), daemon=True, name="taskpilot-telegram")
    POLL_THREAD.start()


def stop_polling() -> None:
    POLL_STOP.set()
    if POLL_THREAD:
        POLL_THREAD.join(timeout=3)
