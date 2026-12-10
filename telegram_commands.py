"""Register Telegram bot commands and answer commands queued between monitor runs.

The GitHub Actions monitor is intentionally short-lived, so this script performs
one non-blocking getUpdates poll on every scheduled run.
"""
import os
import re
import sys

import requests


API_TIMEOUT = 12
COMMANDS = [
    {"command": "start", "description": "Запустить бота"},
    {"command": "status", "description": "Состояние и расписание поиска"},
    {"command": "sources", "description": "Источники объявлений"},
    {"command": "help", "description": "Список команд"},
]


def command_reply(text):
    """Return a Russian reply for a supported Telegram command."""
    value = (text or "").strip()
    match = re.match(r"^/(start|status|sources|help)(?:@\w+)?(?:\s|$)", value, re.I)
    if not match:
        return None

    command = match.group(1).lower()
    if command == "sources":
        return (
            "Источники поиска:\n"
            "• Drom — объявления Челябинска и окрестностей\n"
            "• Avito — через Atom RSS\n"
            "• Telegram — открытые автомобильные каналы"
        )
    if command == "status":
        return (
            "Бот отвечает на команды. Поиск автомобилей запускается "
            "внешним планировщиком каждые 5 минут. Результаты поиска "
            "отправляются отдельными сообщениями."
        )
    if command == "start":
        return (
            "Привет! Я ищу подходящие автомобили до 200 000 ₽. "
            "Используй /status для состояния, /sources для списка источников "
            "и /help для подсказки."
        )
    return (
        "Доступные команды:\n"
        "/start — приветствие\n"
        "/status — состояние и расписание поиска\n"
        "/sources — источники объявлений\n"
        "/help — эта подсказка"
    )


def reply_for_update(update, target_chat_id):
    """Return (chat_id, text) only for commands in the configured chat."""
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    if str(chat.get("id", "")) != str(target_chat_id):
        return None

    sender = message.get("from") or {}
    if sender.get("is_bot"):
        return None

    reply = command_reply(message.get("text", ""))
    if not reply:
        return None

    return str(chat["id"]), reply


def telegram_call(token, method, data):
    url = f"https://api.telegram.org/bot{token}/{method}"
    response = requests.post(url, json=data, timeout=API_TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", f"Telegram {method} failed"))
    return payload.get("result")


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram-команды пропущены: не заданы секреты.")
        return 0

    try:
        try:
            telegram_call(token, "setMyCommands", {"commands": COMMANDS})
            print("Меню команд Telegram зарегистрировано.")
        except Exception as error:
            print(f"Не удалось обновить меню команд: {error}")

        updates = telegram_call(
            token,
            "getUpdates",
            {"timeout": 0, "allowed_updates": ["message", "edited_message"]},
        ) or []
        if not updates:
            print("Новых команд Telegram нет.")
            return 0

        last_acknowledged = None
        for update in updates:
            update_id = update.get("update_id")
            reply = reply_for_update(update, chat_id)
            if reply:
                target, text = reply
                try:
                    telegram_call(
                        token,
                        "sendMessage",
                        {"chat_id": target, "text": text, "disable_web_page_preview": True},
                    )
                    print(f"Ответ на команду отправлен (update_id={update_id}).")
                except Exception as error:
                    print(f"Не удалось ответить на команду update_id={update_id}: {error}")
                    break
            if isinstance(update_id, int):
                last_acknowledged = update_id

        # Acknowledge only updates whose handling completed successfully.
        if last_acknowledged is not None:
            telegram_call(token, "getUpdates", {
                "offset": last_acknowledged + 1,
                "timeout": 0,
                "allowed_updates": ["message", "edited_message"],
            })
        return 0
    except Exception as error:
        # A Telegram API hiccup must not stop the vehicle search itself.
        print(f"Обработка команд Telegram временно недоступна: {error}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
