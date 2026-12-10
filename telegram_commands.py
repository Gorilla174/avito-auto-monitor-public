import json
import os
from pathlib import Path

import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
OFFSET_FILE = Path("telegram_updates_offset.json")
API = f"https://api.telegram.org/bot{BOT_TOKEN}" if BOT_TOKEN else ""

COMMANDS = [
    {"command": "start", "description": "Открыть главное меню"},
    {"command": "status", "description": "Статус и периодичность поиска"},
    {"command": "sources", "description": "Источники объявлений"},
    {"command": "help", "description": "Справка по командам"},
]


def load_offset():
    try:
        data = json.loads(OFFSET_FILE.read_text(encoding="utf-8"))
        return max(0, int(data.get("offset", 0)))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return 0


def save_offset(offset):
    OFFSET_FILE.write_text(
        json.dumps({"offset": int(offset)}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def command_response(command):
    command = command.split("@", 1)[0].lower()
    if command in ("/start", "/help"):
        return (
            "🚗 Автомобильный монитор\n\n"
            "Ищу автомобили до 200 000 ₽, не старше 10 дней. "
            "Основной город — Челябинск, радиус — 250 км; "
            "Екатеринбург разрешён отдельно.\n\n"
            "Команды:\n"
            "/status — состояние и расписание поиска\n"
            "/sources — источники объявлений\n"
            "/help — эта справка"
        )
    if command == "/status":
        return (
            "🟢 Монитор настроен на автоматический запуск каждые 5 минут "
            "через внешний планировщик.\n"
            "Поиск: до 200 000 ₽, объявления не старше 10 дней.\n"
            "Этот ответ показывает настройки, а не подтверждает выполнение "
            "конкретного последнего цикла."
        )
    if command == "/sources":
        return (
            "📡 Источники поиска:\n"
            "• Drom\n"
            "• Avito (Atom RSS)\n"
            "• Публичные Telegram-каналы"
        )
    return None


def telegram_request(method, payload):
    response = requests.post(f"{API}/{method}", json=payload, timeout=15)
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram API error"))
    return result.get("result")


def process_commands():
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("Не заданы TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID")

    try:
        telegram_request("setMyCommands", {"commands": COMMANDS})
    except Exception as error:
        print(f"Не удалось обновить меню команд Telegram: {error}")

    offset = load_offset()
    updates = telegram_request(
        "getUpdates",
        {"offset": offset, "timeout": 0, "allowed_updates": ["message"]},
    ) or []

    next_offset = offset
    for update in updates:
        update_id = int(update.get("update_id", -1))
        next_offset = max(next_offset, update_id + 1)
        message = update.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id", ""))
        if chat_id != CHAT_ID:
            continue

        text = (message.get("text") or "").strip()
        if not text.startswith("/"):
            continue

        command = text.split()[0]
        answer = command_response(command)
        if answer:
            telegram_request(
                "sendMessage",
                {
                    "chat_id": CHAT_ID,
                    "text": answer,
                    "disable_web_page_preview": True,
                },
            )
            print(f"Обработана команда {command.split('@', 1)[0]}")

    if next_offset > offset:
        save_offset(next_offset)
    print(f"Команды Telegram: получено обновлений {len(updates)}")


if __name__ == "__main__":
    process_commands()
