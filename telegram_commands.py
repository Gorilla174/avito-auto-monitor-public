"""Register Telegram bot commands and answer commands queued between monitor runs.

The GitHub Actions monitor is intentionally short-lived, so this script performs
one non-blocking getUpdates poll on every scheduled run.
"""
import json
import os
import re
import sys

import requests


STATE_FILE = "sent_ads.json"
API_TIMEOUT = 12
COMMANDS = [
    {"command": "start", "description": "Запустить бота"},
    {"command": "status", "description": "Состояние и расписание поиска"},
    {"command": "sources", "description": "Источники объявлений"},
    {"command": "help", "description": "Список команд"},
    {"command": "search200", "description": "Переключить поиск до 200 000 ₽"},
    {"command": "search100", "description": "Переключить поиск до 100 000 ₽"},
]


def requested_search_mode(text):
    """Return the requested price mode for a valid selection command."""
    match = re.match(r"^/(search200|search100)(?:@\w+)?(?:\s|$)", (text or "").strip(), re.I)
    if not match:
        return None
    return "200k" if match.group(1).lower() == "search200" else "100k"


def set_search_mode(mode, state_path=STATE_FILE):
    """Persist the selected search mode without changing sent listing history."""
    if mode not in ("100k", "200k"):
        raise ValueError("Неизвестный режим поиска")

    try:
        with open(state_path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        data = {"ids": [], "messages": {}}

    if isinstance(data, list):
        data = {"ids": [str(item) for item in data], "messages": {}}
    if not isinstance(data, dict):
        raise ValueError("Файл истории объявлений имеет неподдерживаемый формат")

    settings = data.get("settings")
    if not isinstance(settings, dict):
        settings = {}
    settings["active_search_mode"] = mode
    data["settings"] = settings

    temporary_path = state_path + ".tmp"
    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    os.replace(temporary_path, state_path)



def get_update_offset(state_path=STATE_FILE):
    """Return the next Telegram update offset persisted from the prior run."""
    try:
        with open(state_path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return None
    settings = data.get("settings", {}) if isinstance(data, dict) else {}
    value = settings.get("telegram_update_offset") if isinstance(settings, dict) else None
    return value if isinstance(value, int) and value >= 0 else None


def set_update_offset(offset, state_path=STATE_FILE):
    """Persist the next Telegram update offset without changing other state."""
    try:
        with open(state_path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        data = {"ids": [], "messages": {}}
    if isinstance(data, list):
        data = {"ids": [str(item) for item in data], "messages": {}}
    if not isinstance(data, dict):
        raise ValueError("Файл истории объявлений имеет неподдерживаемый формат")
    settings = data.get("settings")
    if not isinstance(settings, dict):
        settings = {}
    settings["telegram_update_offset"] = int(offset)
    data["settings"] = settings
    temporary_path = state_path + ".tmp"
    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    os.replace(temporary_path, state_path)


def command_reply(text):
    """Return a Russian reply for a supported Telegram command."""
    value = (text or "").strip()
    match = re.match(r"^/(start|status|sources|help|search200|search100)(?:@\w+)?(?:\s|$)", value, re.I)
    if not match:
        return None

    command = match.group(1).lower()
    if command == "search200":
        return "Выбран поиск до 200 000 ₽. Новый режим начнёт действовать при следующем запуске поиска (не позднее 5 минут)."
    if command == "search100":
        return "Выбран поиск до 100 000 ₽. Новый режим начнёт действовать при следующем запуске поиска (не позднее 5 минут)."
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
            "Привет! Я ищу автомобили в выбранном ценовом режиме. "
            "Используй /status для состояния, /sources для списка источников "
            "и /help для подсказки."
        )
    return (
        "Доступные команды:\n"
        "/search200 — поиск до 200 000 ₽\n"
        "/search100 — поиск до 100 000 ₽\n"
        "/status — состояние и расписание поиска\n"
        "/sources — источники объявлений\n"
        "/start — приветствие\n"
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

        offset = get_update_offset()
        request = {"timeout": 0, "allowed_updates": ["message", "edited_message"]}
        if offset is not None:
            request["offset"] = offset
        updates = telegram_call(token, "getUpdates", request) or []
        if not updates:
            print("Новых команд Telegram нет.")
            return 0

        for update in updates:
            update_id = update.get("update_id")
            if not isinstance(update_id, int):
                print("Пропущено обновление Telegram без корректного update_id.")
                continue

            reply = reply_for_update(update, chat_id)
            if reply:
                message = update.get("message") or update.get("edited_message") or {}
                selected_mode = requested_search_mode(message.get("text", ""))
                if selected_mode:
                    set_search_mode(selected_mode)
                    print(f"Выбран режим поиска: {selected_mode}.")
                target, reply_text = reply
                try:
                    telegram_call(
                        token,
                        "sendMessage",
                        {"chat_id": target, "text": reply_text, "disable_web_page_preview": True},
                    )
                    print(f"Ответ на команду отправлен (update_id={update_id}).")
                except Exception as error:
                    print(f"Не удалось ответить на команду update_id={update_id}: {error}")
                    break

            # Save the next offset; the next scheduled run acknowledges only
            # updates already handled here, without consuming newly arrived ones.
            set_update_offset(update_id + 1)
        return 0
    except Exception as error:
        # A Telegram API hiccup must not stop the vehicle search itself.
        print(f"Обработка команд Telegram временно недоступна: {error}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
