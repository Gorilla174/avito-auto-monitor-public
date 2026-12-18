"""Opt-in Telegram subscriptions for new car listings."""
import json
import os
import re
import sys
import time
import requests
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed

STATE_FILE = "sent_ads.json"
API_TIMEOUT = 12
COMMANDS = [
    {"command": "start", "description": "Подключить получение объявлений"},
    {"command": "stop", "description": "Отключить получение объявлений"},
    {"command": "status", "description": "Состояние и расписание поиска"},
    {"command": "sources", "description": "Источники объявлений"},
    {"command": "latest", "description": "Показать 100 последних объявлений"},
    {"command": "help", "description": "Список команд"},
]


def load_state(state_path=STATE_FILE):
    try:
        with open(state_path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {"ids": [], "messages": {}, "settings": {}}
    if isinstance(data, list):
        data = {"ids": [str(item) for item in data], "messages": {}, "settings": {}}
    if not isinstance(data, dict):
        data = {"ids": [], "messages": {}, "settings": {}}
    data.setdefault("ids", [])
    data.setdefault("messages", {})
    if not isinstance(data.get("settings"), dict):
        data["settings"] = {}
    return data


def save_state(data, state_path=STATE_FILE):
    temporary_path = state_path + ".tmp"
    with open(temporary_path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    os.replace(temporary_path, state_path)


def get_subscribers(state_path=STATE_FILE):
    values = load_state(state_path)["settings"].get("subscriber_chat_ids", [])
    return [str(value) for value in values] if isinstance(values, list) else []


def add_subscriber(chat_id, state_path=STATE_FILE):
    data = load_state(state_path)
    subscribers = data["settings"].get("subscriber_chat_ids", [])
    if not isinstance(subscribers, list):
        subscribers = []
    chat_id = str(chat_id)
    if chat_id not in [str(value) for value in subscribers]:
        subscribers.append(chat_id)
    data["settings"]["subscriber_chat_ids"] = subscribers
    save_state(data, state_path)
    return chat_id in [str(value) for value in subscribers]


def remove_subscriber(chat_id, state_path=STATE_FILE):
    data = load_state(state_path)
    subscribers = data["settings"].get("subscriber_chat_ids", [])
    if not isinstance(subscribers, list):
        subscribers = []
    data["settings"]["subscriber_chat_ids"] = [
        str(value) for value in subscribers if str(value) != str(chat_id)
    ]
    save_state(data, state_path)


def get_update_offset(state_path=STATE_FILE):
    value = load_state(state_path)["settings"].get("telegram_update_offset")
    return value if isinstance(value, int) and value >= 0 else None


def set_update_offset(offset, state_path=STATE_FILE):
    data = load_state(state_path)
    current = data["settings"].get("telegram_update_offset")
    if not isinstance(current, int) or current < 0:
        current = -1
    # Telegram update offsets must only move forward; a stale nested poll
    # must never make an already handled command eligible again.
    data["settings"]["telegram_update_offset"] = max(current, int(offset))
    save_state(data, state_path)


def find_page_photo(listing_url):
    """Best-effort fallback for older records or feeds without an image URL."""
    if not listing_url or not listing_url.startswith(("https://", "http://")):
        return ""
    try:
        response = requests.get(
            listing_url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=4,
        )
        if response.status_code != 200:
            return ""
        html = response.text[:500000]
        patterns = (
            r"""<meta[^>]+property=["']og:image["'][^>]+content=["']([^"']+)""",
            r"""<meta[^>]+content=["']([^"']+)["'][^>]+property=["']og:image["']""",
            r"""<meta[^>]+name=["']twitter:image["'][^>]+content=["']([^"']+)""",
        )
        for pattern in patterns:
            match = re.search(pattern, html, re.I)
            if match:
                return urljoin(listing_url, match.group(1).replace("&amp;", "&"))
    except requests.RequestException as error:
        print(f"Не удалось получить фото со страницы объявления: {error}")
    return ""


def resolve_missing_photos(listings, executor):
    """Fetch missing Open Graph photos concurrently so /latest stays within workflow time."""
    pending = {
        executor.submit(find_page_photo, item.get("url", "")): item
        for item in listings if not item.get("photo_url") and item.get("url")
    }
    if not pending:
        return
    try:
        for future in as_completed(pending, timeout=6):
            item = pending[future]
            try:
                item["photo_url"] = future.result() or ""
            except Exception:
                item["photo_url"] = ""
    except TimeoutError:
        pass


def get_latest_records(limit=100, state_path=STATE_FILE):
    """Return newest listing records with saved photo and URL, newest first."""
    records = load_state(state_path).get("messages", {})
    if not isinstance(records, dict):
        return []
    ordered = sorted(records.values(), key=lambda item: str(item.get("sent_at", "")), reverse=True)
    results = []
    for record in ordered:
        if not isinstance(record, dict):
            continue
        item = dict(record)
        message = item.get("message")
        if not message:
            title = item.get("title", "Объявление")
            price = item.get("price")
            location = item.get("location", "")
            url = item.get("url", "")
            price_text = f"{int(price):,} ₽" if str(price or "").isdigit() else "Цена не указана"
            message = f"🚗 {title}\n💰 {price_text}\n📍 {location}\n🔗 {url}"
        item["message"] = message
        if message.strip():
            results.append(item)
        if len(results) >= max(0, int(limit)):
            break
    return results


def get_latest_messages(limit=5, state_path=STATE_FILE):
    """Backward-compatible text-only view used by tests and older integrations."""
    return [item["message"] for item in get_latest_records(limit, state_path)]


def command_reply(text):
    value = (text or "").strip()
    match = re.match(r"^/(start|stop|status|sources|latest|help)(?:@\w+)?(?:\s|$)", value, re.I)
    if not match:
        return None
    command = match.group(1).lower()
    if command == "start":
        return (
            "Готово! Этот чат подключён к рассылке новых объявлений.\n"
            "Ищу автомобили до 200 000 ₽ в радиусе 250 км от Челябинска.\n"
            "Поиск работает автоматически каждые 5 минут.\n"
            "Отключить сообщения: /stop"
        )
    if command == "stop":
        return "Подписка отключена. Чтобы снова получать объявления, отправь /start."
    if command == "sources":
        return (
            "Источники поиска:\n"
            "• Drom — объявления Челябинска и окрестностей\n"
            "• Avito — через Atom RSS\n"
            "• Telegram — открытые автомобильные каналы"
        )
    if command == "status":
        return (
            "Бот активен. Поиск автомобилей запускается внешним планировщиком "
            "каждые 5 минут. Новые результаты отправляются подписанным чатам."
        )
    if command == "latest":
        return "Сейчас отправлю до 100 последних найденных объявлений."
    return (
        "Доступные команды:\n"
        "/start — подключить получение объявлений\n"
        "/stop — отключить получение объявлений\n"
        "/status — состояние и расписание поиска\n"
        "/sources — источники объявлений\n"
        "/latest — показать до 100 последних объявлений\n"
        "/help — эта подсказка"
    )


def reply_for_update(update):
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    if chat.get("type") != "private" or sender.get("is_bot"):
        return None
    reply = command_reply(message.get("text", ""))
    if not reply:
        return None
    command = message.get("text", "").strip().split()[0].split("@")[0].lower()
    return str(chat.get("id", "")), reply, command


def telegram_call(token, method, data):
    url = f"https://api.telegram.org/bot{token}/{method}"
    response = requests.post(url, json=data, timeout=API_TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(payload.get("description", f"Telegram {method} failed"))
    return payload.get("result")


def process_pending_commands_during_latest(token, active_chat_id, state_path=STATE_FILE, call=None):
    """Poll Telegram during /latest so /stop can interrupt the remaining history."""
    telegram = call or telegram_call
    offset = get_update_offset(state_path)
    request = {"timeout": 0, "allowed_updates": ["message", "edited_message"]}
    if offset is not None:
        request["offset"] = offset
    updates = telegram(token, "getUpdates", request) or []
    stopped_active_chat = False

    for update in updates:
        update_id = update.get("update_id")
        if not isinstance(update_id, int):
            continue
        reply = reply_for_update(update)
        if reply:
            target, reply_text, command = reply
            if command == "/start":
                add_subscriber(target, state_path)
            elif command == "/stop":
                remove_subscriber(target, state_path)
                if target == str(active_chat_id):
                    stopped_active_chat = True
            telegram(token, "sendMessage", {
                "chat_id": target,
                "text": reply_text,
                "disable_web_page_preview": True,
            })
        set_update_offset(update_id + 1, state_path)
    return stopped_active_chat


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    owner_chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not owner_chat_id:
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
                continue
            reply = reply_for_update(update)
            if reply:
                target, reply_text, command = reply
                if command == "/start":
                    add_subscriber(target)
                    print("Подписчик добавлен.")
                elif command == "/stop":
                    remove_subscriber(target)
                    print("Подписчик отключён.")
                try:
                    telegram_call(
                        token, "sendMessage",
                        {"chat_id": target, "text": reply_text, "disable_web_page_preview": True},
                    )
                    if command == "/latest":
                        # Mark /latest handled before the long send loop, so polling
                        # during delivery can receive a new /stop command.
                        set_update_offset(update_id + 1)
                        latest = get_latest_records(limit=100)
                        if latest:
                            with ThreadPoolExecutor(max_workers=20) as executor:
                                resolve_missing_photos(latest, executor)
                            for index, listing in enumerate(latest):
                                listing_message = listing["message"]
                                url = listing.get("url", "")
                                photo_url = listing.get("photo_url", "")
                                caption = listing_message
                                if url and url not in caption:
                                    caption += f"\n🔗 {url}"
                                if len(caption) > 950:
                                    caption = caption[:900].rstrip() + f"\n…\n🔗 {url}"
                                sent = False
                                if photo_url and photo_url.startswith(("https://", "http://")):
                                    try:
                                        telegram_call(token, "sendPhoto", {
                                            "chat_id": target, "photo": photo_url,
                                            "caption": caption[:1024],
                                        })
                                        sent = True
                                    except Exception as photo_error:
                                        print(f"Фото в /latest не отправилось, будет текст: {photo_error}")
                                if not sent:
                                    telegram_call(token, "sendMessage", {
                                        "chat_id": target, "text": listing_message,
                                        "disable_web_page_preview": False,
                                    })
                                if index < len(latest) - 1:
                                    time.sleep(1)
                                    try:
                                        if process_pending_commands_during_latest(token, target):
                                            print(f"/latest остановлена командой /stop после {index + 1} объявлений.")
                                            break
                                    except Exception as poll_error:
                                        print(f"Не удалось проверить /stop во время /latest: {poll_error}")
                        else:
                            telegram_call(
                                token, "sendMessage",
                                {"chat_id": target, "text": "В сохранённой истории пока нет объявлений."},
                            )
                    print(f"Ответ на команду отправлен (update_id={update_id}).")
                except Exception as error:
                    print(f"Не удалось ответить на команду update_id={update_id}: {error}")
                    break
            current_offset = get_update_offset()
            if current_offset is None or current_offset < update_id + 1:
                set_update_offset(update_id + 1)
        return 0
    except Exception as error:
        print(f"Обработка команд Telegram временно недоступна: {error}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
