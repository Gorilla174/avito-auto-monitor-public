
import os
import json
import time
import re
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

from datetime import datetime, timedelta, timezone
from bs4 import BeautifulSoup
from difflib import SequenceMatcher
from urllib.parse import urlsplit, unquote

from avito_parser import get_ads, validate_drom_detail
from avito_search_parser import get_ads as get_avito_ads


# ==================================================
# НАСТРОЙКИ
# ==================================================

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def dry_run_enabled():
    """True when source search must not send Telegram messages or mutate state."""
    return os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "yes", "on")

SENT_FILE = "sent_ads.json"

MAX_SEND_PER_RUN = 20
MAX_STATUS_CHECKS_PER_RUN = 8
STATUS_REQUEST_TIMEOUT = 8
MAX_PRICE = 200000
MAX_AGE_DAYS = 10
PAGES_PER_CHANNEL = 10

DUPLICATE_SIMILARITY = 0.88

CHANNELS = [
    "carnest74",
    "perekup_174",
    "AtvoChelyabinsk",
    "bazaauto74",
    "avtodarom74",
    "cheap_avto74",
    "AUTOSALE174",
    "avto_74v",
    "avtovukup001",
    "kayfariki_2"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0"
}

MSK_TZ = timezone(timedelta(hours=3))


# ==================================================
# МАРКИ И ФИЛЬТРЫ TELEGRAM
# ==================================================

BRANDS = [
    "ваз", "лада", "газ", "уаз", "москвич",
    "toyota", "nissan", "mazda", "ford",
    "volkswagen", "opel", "hyundai", "kia",
    "renault", "mitsubishi", "honda", "bmw",
    "mercedes", "chevrolet", "skoda", "daewoo",
    "peugeot", "citroen", "audi", "volvo",
    "subaru", "suzuki", "chery", "geely",
    "great wall", "datsun", "fiat", "seat",
    "lexus", "infiniti", "land rover",
    "mini", "lifan", "калина", "приора",
    "самара", "нива", "нексия", "ланос",
    "акцент", "спектра", "мондео", "фокус"
]

EXCLUDE = [
    "продана", "продано", "продан",
    "куплю", "купим", "выкупим",
    "готовы выкупить", "запчасти",
    "разборка", "розыгрыш"
]

ACCESSORY_PATTERNS = [
    r"комплект\s+кол[её]с",
    r"комплект\s+дисков",
    r"диски\s+slik",
    r"разболтовк",
    r"продам\s+(?:диски|кол[её]са|резину|шины|покрышки)",
    r"шины?\s+r\d+",
    r"резина\s+r\d+"
]

VEHICLE_CONTEXT = [
    "авто", "автомобиль", "машина",
    "седан", "хэтчбек", "универсал",
    "внедорожник", "кроссовер",
    "на ходу", "птс", "пробег",
    "год выпуска", "владельц",
    "л.с.", "кузов", "двигатель",
    "коробка", "комплектация"
]

CHELYABINSK_COORDS = (55.1644, 61.4368)
LOCALITIES = {
    "челябинск": (55.1644, 61.4368), "копейск": (55.1167, 61.6182),
    "коркино": (54.8913, 61.4035), "еманжелинск": (54.7550, 61.3243),
    "южноуральск": (54.4425, 61.2581), "пласт": (54.3692, 60.8153),
    "троицк": (54.0844, 61.5586), "чебаркуль": (54.9749, 60.3707),
    "миасс": (55.0450, 60.1083), "златоуст": (55.1711, 59.6508),
    "сатка": (55.0425, 59.0288), "киштима": (55.7068, 60.5560),
    "касли": (55.8909, 60.7616), "озерск": (55.7632, 60.7076),
    "аргаяш": (55.4906, 60.8767), "кунашак": (55.7030, 61.5490),
    "эткуль": (54.8250, 61.5880), "увельский": (54.4447, 61.3570),
    "варна": (53.3819, 60.9750), "магнитогорск": (53.4072, 58.9791),
    "екатеринбург": (56.8389, 60.6057), "уфа": (54.7388, 55.9721),
    "курган": (55.4443, 65.3161), "оренбург": (51.7682, 55.0969),
    "тюмень": (57.1522, 65.5272),
}
LOCATION_ALIASES = {
    "челяба": "челябинск", "челяб": "челябинск",
    "челябинске": "челябинск", "копейске": "копейск",
    "магнитогорске": "магнитогорск", "магнитка": "магнитогорск",
    "миассе": "миасс", "златоусте": "златоуст",
    "чебаркуле": "чебаркуль", "троицке": "троицк",
    "южноуральске": "южноуральск", "екатеринбурге": "екатеринбург",
    "уфе": "уфа", "кургане": "курган",
}

DAMAGE_PATTERNS = (
    r"\bбит(?:ый|ая|ое|ые|ого|ую|ым|ых)\b",
    r"\bдтп\b",
    r"\bаварийн(?:ый|ая|ое|ые|ого|ую)\b",
    r"\bпод\s+восстановлени(?:е|я)\b",
    r"\bтребует\s+(?:кузовного\s+)?ремонта\b",
    r"\bкузовн(?:ой|ого)\s+ремонт\b",
    r"\bперевертыш\b",
    r"\bне\s+на\s+ходу\b",
    r"\bне\s+заводится\b",
    r"\bне\s+запускается\b",
    r"\bдвигатель\s+не\s+работает\b",
    r"\bдокументы\s+(?:утеряны|отсутствуют|не\s+в\s+порядке)\b",
    r"\bнеисправн(?:ый|ая|ое|ые)\b",
    r"\bбез\s+(?:птс|стс|документ(?:ов|ы)?)\b",
    r"\b(?:нет|отсутствуют)\s+(?:птс|стс|документ(?:ов|ы)?)\b",
    r"\bдокумент(?:ов)?\s+нет\b",
    r"\bне\s+на\s+ходу\b",
    r"\bнеисправн(?:ый|ая|ое|ые)\b",
)

def damage_reason(text):
    """Find positive damage/condition/document warnings, ignoring clear negations."""
    value = " ".join((text or "").lower().replace("ё", "е").split())
    for pattern in DAMAGE_PATTERNS:
        for match in re.finditer(pattern, value):
            before = value[max(0, match.start() - 85):match.start()]
            after = value[match.end():match.end() + 55]
            phrase = match.group(0)
            # Clear statements that the negative condition is absent.
            negated = (
                re.search(
                    r"(?:\bбез\s+|\bне\s+|\bне\s+был(?:а|о|и)?\s+|"
                    r"\bне\s+(?:участвовал[аои]?|попадал[аои]?)\s+в\s+|"
                    r"\bотсутствует\s+)$",
                    before,
                )
                or re.match(
                    r"(?:\s+[а-яё]+){0,3}\s+не\s+"
                    r"(?:был[аои]?|участвовал[аои]?|попадал[аои]?)\b",
                    after,
                )
            )
            if negated:
                continue
            start = max(0, match.start() - 55)
            end = min(len(value), match.end() + 55)
            return f"«{phrase}» ({value[start:end]})"
    return None

def distance_km(point_a, point_b):
    from math import radians, sin, cos, asin, sqrt
    lat1, lon1 = map(radians, point_a)
    lat2, lon2 = map(radians, point_b)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    value = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return int(round(6371 * 2 * asin(sqrt(value))))

def is_allowed_telegram_distance(location, distance):
    """250 km from Chelyabinsk, with Ekaterinburg explicitly allowed."""
    if not location or distance is None:
        return False
    if location.strip().lower().replace("ё", "е") == "екатеринбург":
        return True
    return distance <= 250


def get_telegram_location(text):
    value = " ".join((text or "").lower().replace("ё", "е").split())
    matches = []
    for alias, canonical in LOCATION_ALIASES.items():
        match = re.search(r"(?<![а-я])" + re.escape(alias) + r"(?![а-я])", value)
        if match:
            matches.append((match.start(), canonical))
    for name in LOCALITIES:
        match = re.search(r"(?<![а-я])" + re.escape(name) + r"(?![а-я])", value)
        if match:
            matches.append((match.start(), name))
    if not matches:
        return None, None
    canonical = min(matches, key=lambda item: item[0])[1]
    km = distance_km(CHELYABINSK_COORDS, LOCALITIES[canonical])
    return canonical.title(), km


# ==================================================
# TELEGRAM BOT
# ==================================================

def get_delivery_chat_ids():
    """Return the owner and all users who explicitly started the bot."""
    chat_ids = [str(CHAT_ID)] if CHAT_ID else []
    try:
        with open(SENT_FILE, "r", encoding="utf-8") as file:
            state = json.load(file)
        settings = state.get("settings", {}) if isinstance(state, dict) else {}
        subscribers = settings.get("subscriber_chat_ids", []) if isinstance(settings, dict) else []
        if isinstance(subscribers, list):
            for value in subscribers:
                chat_id = str(value).strip()
                if chat_id and chat_id not in chat_ids:
                    chat_ids.append(chat_id)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return chat_ids


def send_message(message, chat_id=None):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    data = {
        "chat_id": str(chat_id or CHAT_ID),
        "text": message,
        "disable_web_page_preview": False
    }
    for attempt in range(1, 4):
        try:
            result = requests.post(url, data=data, timeout=30).json()
            if result.get("ok"):
                return result.get("result", {}).get("message_id")
            print("Ошибка Telegram:", result)
            return None
        except Exception as error:
            print(f"Попытка отправки {attempt}:", error)
            if attempt < 3:
                time.sleep(10)
    return None


def send_photo(photo_url, caption, chat_id=None):
    """Send a listing photo with its clickable URL; return message id or None."""
    if not photo_url or not str(photo_url).startswith(("https://", "http://")):
        return None
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
    data = {
        "chat_id": str(chat_id or CHAT_ID),
        "photo": photo_url,
        "caption": caption[:1024],
        "disable_notification": False
    }
    for attempt in range(1, 3):
        try:
            result = requests.post(url, data=data, timeout=35).json()
            if result.get("ok"):
                return result.get("result", {}).get("message_id")
            print("Telegram sendPhoto не принял изображение:", result)
            return None
        except Exception as error:
            print(f"Попытка отправки фото {attempt}:", error)
            if attempt < 2:
                time.sleep(3)
    return None


def listing_caption(message, url):
    """Keep photo caption within Telegram's limit and retain a clickable listing URL."""
    body = (message or "").strip()
    if url and url not in body:
        body = body + "\\n🔗 " + url
    if len(body) > 950:
        body = body[:900].rstrip() + "\\n…\\n🔗 " + (url or "")
    return body[:1024]

def find_page_photo(listing_url):
    """Best-effort Open Graph image fallback for listing sources without card images."""
    if not listing_url or not listing_url.startswith(("https://", "http://")):
        return ""
    try:
        response = requests.get(listing_url, headers=HEADERS, timeout=8)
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
                from urllib.parse import urljoin
                return urljoin(listing_url, match.group(1).replace("&amp;", "&"))
    except requests.RequestException as error:
        print(f"Не удалось получить фото объявления: {error}")
    return ""





# ==================================================
# СОХРАНЕНИЕ ОТПРАВЛЕННЫХ ОБЪЯВЛЕНИЙ
# ==================================================

def load_state():
    try:
        with open(SENT_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)

        # Совместимость со старым sent_ads.json, где хранился только список ID.
        if isinstance(data, list):
            return set(str(x) for x in data), {}

        if isinstance(data, dict):
            ids = data.get("ids", [])
            messages = data.get("messages", {})
            return set(str(x) for x in ids), (
                messages if isinstance(messages, dict) else {}
            )

    except (FileNotFoundError, json.JSONDecodeError):
        pass

    return set(), {}


def get_active_search_mode(state_path=SENT_FILE):
    """Read the selected price mode; legacy state defaults to the 200k search."""
    try:
        with open(state_path, "r", encoding="utf-8") as file:
            data = json.load(file)
        settings = data.get("settings", {}) if isinstance(data, dict) else {}
        mode = settings.get("active_search_mode") if isinstance(settings, dict) else None
        return mode if mode in ("100k", "200k") else "200k"
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return "200k"


def load_sent():
    return load_state()[0]


def save_sent(sent, messages=None):
    if messages is None:
        messages = load_state()[1]

    # Preserve the selected Telegram search mode when the listing history is saved.
    settings = {}
    try:
        with open(SENT_FILE, "r", encoding="utf-8") as file:
            current_state = json.load(file)
        if isinstance(current_state, dict) and isinstance(current_state.get("settings"), dict):
            settings = current_state["settings"]
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    with open(SENT_FILE, "w", encoding="utf-8") as file:
        json.dump(
            {"ids": sorted(sent), "messages": messages, "settings": settings},
            file,
            ensure_ascii=False,
            indent=2
        )


def check_listing_status(record):
    """Return removed, active or unknown. Unknown is never grounds for deletion."""
    url = (record.get("url") or "").strip()
    source = record.get("source", "")

    if not url:
        return "unknown"

    expected_post = None
    if source == "Telegram":
        match = re.search(r"https?://t\.me/(?:s/)?([^/?#]+)/([0-9]+)", url)
        if not match:
            return "unknown"
        channel, post_id = match.groups()
        expected_post = f"{channel}/{post_id}"
        url = f"https://t.me/s/{channel}/{post_id}"

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=STATUS_REQUEST_TIMEOUT,
            allow_redirects=True
        )
    except requests.RequestException as error:
        print(f"Проверка снятия: временная ошибка {url}: {error}")
        return "unknown"

    if response.status_code in (404, 410):
        return "removed"

    # Rate limits, access blocks and server errors never confirm removal.
    if response.status_code in (403, 429, 439, 500, 502, 503, 504):
        print(
            f"Проверка снятия: сайт ограничил запрос (HTTP {response.status_code}); "
            f"объявление оставляем, статус неизвестен: {url}"
        )
        return "unknown"

    if response.status_code != 200:
        print(
            f"Проверка снятия: HTTP {response.status_code}; "
            f"статус неизвестен: {url}"
        )
        return "unknown"

    body = response.text.lower()

    if any(term in body for term in (
        "captcha", "robot check", "проверка браузера",
        "доступ ограничен", "подтвердите, что вы не робот"
    )):
        return "unknown"

    if source == "Telegram":
        soup = BeautifulSoup(response.text, "html.parser")
        found = soup.select_one(
            f'.tgme_widget_message[data-post="{expected_post}"]'
        )
        if found:
            return "active"

        removed_phrases = (
            "message not found",
            "this message is not available",
            "сообщение не найдено",
            "публикация не найдена",
            "сообщение удалено"
        )
        if any(phrase in body for phrase in removed_phrases):
            return "removed"

        # Отсутствие поста в выдаче само по себе не доказывает удаление.
        return "unknown"

    removed_phrases = (
        "объявление снято с продажи",
        "снято с продажи",
        "объявление удалено",
        "объявление не найдено",
        "страница не найдена",
        "объявление недоступно",
        "объявление больше не существует",
        "объявление продано",
        "срок размещения объявления истек",
        "срок размещения объявления истёк"
    )
    if any(phrase in body for phrase in removed_phrases):
        return "removed"

    return "active"


def check_and_delete_removed_messages():
    sent, messages = load_state()
    now = datetime.now(timezone.utc)
    changed = False
    candidates = []

    # Ограничиваем число проверок за запуск; сначала берём давно не проверявшиеся объявления.
    for listing_id, record in messages.items():
        try:
            sent_at = datetime.fromisoformat(record["sent_at"].replace("Z", "+00:00"))
        except (KeyError, ValueError, TypeError):
            continue
        age = now - sent_at.astimezone(timezone.utc)
        if age >= timedelta(hours=48):
            if not record.get("deletion_window_expired"):
                record["deletion_window_expired"] = True
                changed = True
            continue
        last_check = record.get("last_status_check")
        try:
            last_check_dt = datetime.fromisoformat(last_check.replace("Z", "+00:00")) if last_check else datetime.min.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            last_check_dt = datetime.min.replace(tzinfo=timezone.utc)
        candidates.append((last_check_dt, listing_id, record))

    candidates.sort(key=lambda item: item[0])
    selected = candidates[:MAX_STATUS_CHECKS_PER_RUN]
    if len(candidates) > len(selected):
        print(f"Проверка снятия: {len(selected)} из {len(candidates)} объявлений; остальные — в следующих запусках.")

    # Сетевые проверки независимы: выполняем ограниченным пулом, не меняя логику подтверждения.
    for _, listing_id, record in selected:
        record["last_status_check"] = now.isoformat()
        changed = True

    def safe_status_check(record):
        try:
            return check_listing_status(record)
        except Exception as error:
            print(f"Проверка статуса не удалась: {error}")
            return "unknown"

    with ThreadPoolExecutor(max_workers=min(8, len(selected) or 1)) as executor:
        status_by_id = dict(zip(
            [listing_id for _, listing_id, _ in selected],
            executor.map(safe_status_check, [record for _, _, record in selected])
        ))

    for _, listing_id, record in selected:
        status = status_by_id.get(listing_id, "unknown")
        if status == "removed":
            record["unavailable_checks"] = int(record.get("unavailable_checks", 0)) + 1
            print(f"Объявление {listing_id}: снятие подтверждено {record['unavailable_checks']}/2 проверок")
        elif status == "active":
            if record.get("unavailable_checks", 0):
                record["unavailable_checks"] = 0
            continue
        else:
            if record.get("unavailable_checks", 0):
                record["unavailable_checks"] = 0
            continue
        if record["unavailable_checks"] < 2:
            continue
        delete_url = f"https://api.telegram.org/bot{BOT_TOKEN}/deleteMessage"
        try:
            result = requests.post(delete_url, data={"chat_id": record["chat_id"], "message_id": int(record["message_id"])}, timeout=STATUS_REQUEST_TIMEOUT).json()
            if result.get("ok"):
                print(f"Удалено сообщение Telegram для объявления {listing_id}")
                messages.pop(listing_id, None)
            else:
                print(f"Telegram не удалил сообщение {listing_id}: {result.get('description', result)}")
        except Exception as error:
            print(f"Ошибка удаления сообщения {listing_id}: {error}")
    if changed:
        save_sent(sent, messages)

# ==================================================
# РАСПОЗНАВАНИЕ ЦЕНЫ
# ==================================================

def get_price(text):
    text = text.lower()
    text = text.replace("\u00a0", " ")
    text = text.replace("\u202f", " ")

    pattern = re.compile(
        r"(?:цена|денег\s+надо|стоимость|ценник)"
        r"\s*[:\-]?\s*"
        r"(?P<num>\d{1,3}(?:[\s.,]\d{3})+|\d+(?:[.,]\d+)?)"
        r"\s*"
        r"(?P<unit>млн|миллион(?:а|ов)?|"
        r"тыс(?:яч)?\.?(?:\s*р\.?)?|"
        r"т\.?\s*р\.?|"
        r"к\b|₽|руб(?:лей)?|р\.)?",
        re.IGNORECASE
    )

    match = pattern.search(text)

    if not match:
        return None

    raw = match.group("num")
    unit = (match.group("unit") or "").strip().lower()

    if unit.startswith(("млн", "миллион")):
        return 1000000

    if unit.startswith(("тыс", "т.")) or unit == "к":
        raw = raw.replace(" ", "").replace(",", ".")

        try:
            return int(float(raw) * 1000)
        except ValueError:
            return None

    raw = raw.replace(" ", "")

    if re.fullmatch(r"\d{1,3}[.,]\d{3}", raw):
        raw = raw.replace(".", "").replace(",", "")

    elif "," in raw:
        parts = raw.split(",")

        if len(parts[-1]) == 3:
            raw = "".join(parts)
        else:
            raw = ".".join(parts)

    elif "." in raw:
        parts = raw.split(".")

        if len(parts[-1]) == 3:
            raw = "".join(parts)

    try:
        number = int(float(raw))
    except ValueError:
        return None

    if not unit and number < 10000:
        return None

    return number


# ==================================================
# ПРОВЕРКА ТЕКСТА
# ==================================================

def normalize_text(text):
    text = text.lower()
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"@\w+", " ", text)
    # Не удаляем последовательности цифр с пробелами: это часто модель,
    # объём двигателя, год выпуска и пробег автомобиля, а не телефон.
    text = re.sub(r"[^a-zа-яё0-9]", " ", text)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def is_accessory_only(text):
    lower = text.lower()

    has_accessory = any(
        re.search(pattern, lower)
        for pattern in ACCESSORY_PATTERNS
    )

    if not has_accessory:
        return False

    has_vehicle_context = any(
        word in lower for word in VEHICLE_CONTEXT
    )

    return not has_vehicle_context


def get_post_date(post):
    date_element = post.select_one(
        ".tgme_widget_message_date time"
    )

    if not date_element:
        return None

    raw_date = date_element.get("datetime")

    if not raw_date:
        return None

    try:
        return datetime.fromisoformat(
            raw_date.replace("Z", "+00:00")
        )

    except ValueError:
        return None


def check_post(post, channel):
    block = post.select_one(
        ".tgme_widget_message_text"
    )

    if not block:
        return None

    text = block.get_text(" ", strip=True)
    lower = text.lower()

    bad_reason = damage_reason(text)
    if bad_reason:
        print(f"Telegram {channel}: пропуск повреждённого авто: {bad_reason}")
        return None

    if any(word in lower for word in EXCLUDE):
        return None

    has_brand = any(
        re.search(
            r"(?<!\w)" + re.escape(brand) + r"(?!\w)",
            lower
        )
        for brand in BRANDS
    )

    if not has_brand:
        return None

    if is_accessory_only(text):
        return None

    price = get_price(text)

    if price is None or price > MAX_PRICE:
        return None

    post_date = get_post_date(post)

    if post_date is None:
        return None

    now = datetime.now(timezone.utc)

    if now - post_date.astimezone(timezone.utc) > timedelta(
        days=MAX_AGE_DAYS
    ):
        return None

    location, distance = get_telegram_location(text)
    if location is None:
        print(f"Telegram {channel}: пропуск — населённый пункт не определён")
        return None
    if not is_allowed_telegram_distance(location, distance):
        print(f"Telegram {channel}: пропуск — {location}, {distance} км от Челябинска (лимит 250 км)")
        return None

    data_post = post.get("data-post", "")

    if not data_post:
        return None

    photo_url = ""
    photo_node = post.select_one(".tgme_widget_message_photo, .tgme_widget_message_video_thumb")
    if photo_node:
        style = photo_node.get("style", "")
        photo_match = re.search(r"""url\(['"]?(https?://[^)'"]+)""", style)
        if photo_match:
            photo_url = photo_match.group(1)
    if not photo_url:
        image_node = post.select_one(".tgme_widget_message_photo img, .tgme_widget_message img")
        if image_node:
            photo_url = image_node.get("src", "")

    date_element = post.select_one(
        ".tgme_widget_message_date"
    )

    link = date_element.get("href") if date_element else ""

    if not link:
        link = f"https://t.me/{data_post}"

    post_id = "tg:" + data_post

    first_line = text.split("\n")[0].strip()

    title = first_line[:100]

    if len(title) < 5:
        title = text[:100]

    return {
        "id": post_id,
        "title": title,
        "price": price,
        "location": location,
        "distance_km": distance,
        "age_days": max(
            0,
            (now - post_date.astimezone(timezone.utc)).days
        ),
        "url": link,
        "text": text,
        "source": "Telegram",
        "channel": channel,
        "photo_url": photo_url
    }


# ==================================================
# ПОИСК ОБЪЯВЛЕНИЙ В TELEGRAM-КАНАЛАХ
# ==================================================

def format_telegram_channel_health(accessible_channels, total_channels, failures):
    """Build a compact report without treating partial channel outages as total source failure."""
    lines = [
        f"Доступных Telegram-каналов: {accessible_channels} из {total_channels}",
        f"Проблемных Telegram-каналов: {len(failures)} из {total_channels}",
    ]
    for channel, reason in failures:
        lines.append(f"  - {channel}: {reason}")
    return "\n".join(lines)


def get_telegram_ads():
    print("\n" + "=" * 60)
    print("ПОИСК ОБЪЯВЛЕНИЙ В TELEGRAM-КАНАЛАХ")
    print("=" * 60)

    unique_ads = []
    seen_posts = set()

    total_found = 0
    accessible_channels = 0
    failed_channels = []

    for channel in CHANNELS:
        print("\n" + "-" * 50)
        print("КАНАЛ:", channel)

        before = None
        found = 0
        duplicates = 0
        channel_accessible = False
        failure_reason = None

        for page in range(PAGES_PER_CHANNEL):
            url = f"https://t.me/s/{channel}"

            if before:
                url += f"?before={before}"

            try:
                response = requests.get(
                    url,
                    headers=HEADERS,
                    timeout=25
                )

                if response.status_code != 200:
                    failure_reason = f"HTTP {response.status_code}"
                    print("Ошибка загрузки:", failure_reason)
                    break

                soup = BeautifulSoup(
                    response.text,
                    "html.parser"
                )

                posts = soup.select(
                    ".tgme_widget_message"
                )

                if not posts:
                    failure_reason = "публикации не распознаны (пустая страница или изменилась разметка)"
                    print("Публикации не найдены")
                    break

                ids = []

                for post in posts:
                    data_post = post.get("data-post", "")

                    if "/" in data_post:
                        try:
                            ids.append(
                                int(data_post.split("/")[-1])
                            )
                        except ValueError:
                            pass

                    if not data_post or data_post in seen_posts:
                        continue

                    seen_posts.add(data_post)

                    ad = check_post(post, channel)

                    if not ad:
                        continue

                    normalized = normalize_text(ad["text"])

                    duplicate = False

                    for old in unique_ads:
                        if old["price"] != ad["price"]:
                            continue

                        similarity = SequenceMatcher(
                            None,
                            normalized,
                            old["normalized"]
                        ).ratio()

                        if similarity >= DUPLICATE_SIMILARITY:
                            duplicate = True
                            break

                    if duplicate:
                        duplicates += 1
                        continue

                    ad["normalized"] = normalized

                    unique_ads.append(ad)

                    found += 1
                    total_found += 1

                    print("\nНАЙДЕНО ОБЪЯВЛЕНИЕ")
                    print("ЦЕНА:", ad["price"])
                    print("ТЕКСТ:", ad["text"][:300])
                    print("ССЫЛКА:", ad["url"])

                if not ids:
                    failure_reason = "не удалось распознать номера публикаций"
                    print("Не удалось определить номера публикаций")
                    break

                if not channel_accessible:
                    accessible_channels += 1
                    channel_accessible = True

                oldest = min(ids)

                if before == oldest:
                    break

                before = oldest

                print(
                    f"Страница {page + 1}: "
                    f"публикаций {len(posts)}"
                )

                time.sleep(0.5)

            except Exception as error:
                failure_reason = f"{error.__class__.__name__}: {error}"
                print("Ошибка канала:", error)
                break

        if failure_reason:
            failed_channels.append((channel, failure_reason))
        elif not channel_accessible:
            failed_channels.append((channel, "канал не вернул распознаваемые публикации"))

        print("Найдено:", found)
        print("Повторов пропущено:", duplicates)

    print("\nСВОДКА ДОСТУПНОСТИ TELEGRAM-КАНАЛОВ")
    print(format_telegram_channel_health(
        accessible_channels, len(CHANNELS), failed_channels
    ))
    print("\nВсего уникальных объявлений Telegram:", total_found)

    if accessible_channels == 0:
        raise RuntimeError(
            "Telegram: ни один канал не вернул распознаваемые публикации; "
            "возможны блокировка или изменение разметки."
        )

    return unique_ads


# ==================================================
# ЗАЩИТА ОТ ПОВТОРНЫХ ОБЪЯВЛЕНИЙ
# ==================================================

def canonical_listing_key(ad):
    """Stable listing identity, independent of URL query parameters."""
    source = str(ad.get("source", "Drom")).lower()
    url = (ad.get("url") or "").strip()
    parsed = urlsplit(url)
    path = unquote(parsed.path).rstrip("/")

    if "avito.ru" in (parsed.netloc or "").lower():
        match = re.search(r"(\d{8,})", path)
        if match:
            return "listing:avito:" + match.group(1)

    if "drom.ru" in (parsed.netloc or "").lower():
        match = re.search(r"/(\d+)\.html$", path)
        if match:
            return "listing:drom:" + match.group(1)

    if "t.me" in (parsed.netloc or "").lower():
        match = re.search(r"/(?:s/)?([^/]+)/([0-9]+)$", path)
        if match:
            return "listing:telegram:" + match.group(1).lower() + ":" + match.group(2)

    raw_id = str(ad.get("id", "")).strip()
    return f"listing:{source}:{raw_id}" if raw_id else ""


def ad_fingerprint(ad):
    """Conservative cross-source fingerprint; vehicle details may be in description."""
    title = normalize_text(str(ad.get("title", "")))
    details_text = normalize_text(str(ad.get("text", "")))
    location = normalize_text(str(ad.get("location", "")))
    try:
        price = int(ad.get("price", 0))
    except (TypeError, ValueError):
        price = 0

    if len(title) < 8 or price <= 0:
        return None

    # Avito Atom often puts mileage in the description, not the title.
    # Keep title similarity as the identity check, but extract year/mileage
    # from both fields so equivalent listings can still be compared safely.
    year, mileage = fingerprint_vehicle_details(title + " " + details_text)
    return {
        "title": title,
        "price": price,
        "location": location,
        "year": year,
        "mileage": mileage,
    }


def fingerprint_vehicle_details(title):
    """Extract year and mileage so similar model titles cannot merge different cars."""
    value = normalize_text(str(title or ""))
    year_match = re.search(r"\b((?:19|20)\d{2})\b", value)
    mileage_match = re.search(r"\b(\d{1,3}(?: \d{3})+|\d{5,6})\s*км\b", value)
    year = int(year_match.group(1)) if year_match else None
    mileage = int(re.sub(r"\D", "", mileage_match.group(1))) if mileage_match else None
    return year, mileage


def fingerprints_match(left, right):
    if not left or not right:
        return False

    p1, p2 = left.get("price", 0), right.get("price", 0)
    if not p1 or not p2 or abs(p1 - p2) / max(p1, p2) > 0.01:
        return False

    t1, t2 = left.get("title", ""), right.get("title", "")
    if min(len(t1), len(t2)) < 10:
        return False

    # Fuzzy matching is allowed only when both titles identify the same
    # production year and nearly identical mileage. Otherwise two cars of
    # the same model and price could be mistaken for one another.
    year1 = left.get("year")
    mileage1 = left.get("mileage")
    year2 = right.get("year")
    mileage2 = right.get("mileage")

    # Backward compatibility with fingerprints stored before year/mileage
    # were saved as explicit fields.
    if year1 is None or mileage1 is None:
        parsed_year, parsed_mileage = fingerprint_vehicle_details(t1)
        year1 = year1 if year1 is not None else parsed_year
        mileage1 = mileage1 if mileage1 is not None else parsed_mileage
    if year2 is None or mileage2 is None:
        parsed_year, parsed_mileage = fingerprint_vehicle_details(t2)
        year2 = year2 if year2 is not None else parsed_year
        mileage2 = mileage2 if mileage2 is not None else parsed_mileage
    if year1 is None or year2 is None or mileage1 is None or mileage2 is None:
        return False
    if year1 != year2:
        return False
    if abs(mileage1 - mileage2) / max(mileage1, mileage2, 1) > 0.02:
        return False

    if SequenceMatcher(None, t1, t2).ratio() < 0.90:
        return False

    l1, l2 = left.get("location", ""), right.get("location", "")
    if l1 and l2 and SequenceMatcher(None, l1, l2).ratio() < 0.85:
        return False

    return True


# ==================================================
# ОБЪЕДИНЕНИЕ И ОТПРАВКА
# ==================================================

def filter_ads_by_price(ads, max_price):
    """Return ads within one inclusive price ceiling."""
    return [ad for ad in ads if int(ad.get("price", 0)) <= max_price]


def process_ads(ads, mode_key="200k", max_price=MAX_PRICE):
    """Send matching ads into an independent price-mode history."""
    sent, message_records = load_state()
    new_count = 0
    mode_label = "до 200 000 ₽" if mode_key == "200k" else "до 100 000 ₽"

    # Старые записи без поля mode считаются историей основного поиска до 200 тыс.
    mode_records = {
        key: record for key, record in message_records.items()
        if record.get("mode", "200k") == mode_key
    }
    known_keys = {value for value in sent if value.startswith(mode_key + "|")}
    if mode_key == "200k":
        known_keys.update(value for value in sent if "|" not in value)
    known_fingerprints = []

    for record in mode_records.values():
        record_url = record.get("url", "")
        if record_url:
            key = canonical_listing_key({
                "url": record_url,
                "source": record.get("source", "Drom"),
                "id": ""
            })
            if key:
                known_keys.add(key)

        fingerprint = record.get("fingerprint")
        if not fingerprint and record.get("title") and record.get("price"):
            try:
                fingerprint = {
                    "title": normalize_text(str(record["title"])),
                    "price": int(record["price"]),
                    "location": normalize_text(str(record.get("location", "")))
                }
            except (TypeError, ValueError):
                fingerprint = None
        if fingerprint:
            known_fingerprints.append(fingerprint)

    print("\\nУже отправлено ранее:", len(sent))
    print("Канонических ID в истории:", len(known_keys))

    for ad in ads:
        if new_count >= MAX_SEND_PER_RUN:
            print("Достигнут лимит отправки.")
            break

        ad_id = str(ad["id"])
        canonical_key = canonical_listing_key(ad)
        fingerprint = ad_fingerprint(ad)

        if int(ad.get("price", 0)) > max_price:
            continue

        mode_ad_id = f"{mode_key}|{ad_id}"
        mode_canonical_key = f"{mode_key}|{canonical_key}" if canonical_key else ""
        if mode_ad_id in sent or (mode_key == "200k" and ad_id in sent) or (mode_canonical_key and mode_canonical_key in known_keys) or (mode_key == "200k" and canonical_key and canonical_key in sent):
            print("Повтор пропущен по ID/ссылке:", ad.get("title", ad_id))
            continue

        if fingerprint and any(
            fingerprints_match(fingerprint, old)
            for old in known_fingerprints
        ):
            print("Похожее уже отправленное объявление пропущено:",
                  ad.get("title", ad_id))
            continue

        if ad.get("source") == "Drom":
            detail_ok, detail_reason = validate_drom_detail(ad.get("url", ""))
            if not detail_ok:
                print(
                    "Drom: объявление пропущено до отправки —",
                    ad.get("title", ad_id),
                    "|",
                    detail_reason,
                )
                continue

        price = ad["price"]

        if ad.get("source") == "Telegram":
            message = (
                f"🚗 {ad['title']}\\n"
                f"💰 Цена: {price:,} ₽\\n"
                f"📍 {ad['location']} — {ad['distance_km']} км от Челябинска\\n"
                f"📡 Источник: Telegram / {ad['channel']}\\n"
                f"📅 Объявление: {ad['age_days']} дн.\\n\\n"
                f"{ad['text'][:2500]}\\n\\n"
                f"🔗 {ad['url']}"
            )
        elif ad.get("source") == "Avito":
            message = (
                f"🚗 {ad['title']}\\n"
                f"💰 Цена: {price:,} ₽\\n"
                f"📍 {ad['location']}\\n"
                f"📅 Объявление: {ad['age_days']} дн.\\n"
                f"🌐 Источник: Avito\\n"
                f"🔗 {ad['url']}"
            )
        else:
            message = (
                f"🚗 {ad['title']}\\n"
                f"💰 Цена: {price:,} ₽\\n"
                f"📍 {ad['location']}\\n"
                f"📏 Расстояние: {ad['distance_km']} км\\n"
                f"📅 Объявление: {ad['age_days']} дн.\\n"
                f"🔗 {ad['url']}"
            )

        message = f"🔎 Поиск {mode_label}\\n" + message

        if dry_run_enabled():
            print(
                f"[DRY RUN] {mode_label}: подходящее новое объявление:",
                ad.get("title", ad_id), "|", ad.get("source", "Drom"),
                "|", price, "руб.", "|", ad.get("url", "")
            )
            if mode_canonical_key:
                known_keys.add(mode_canonical_key)
            if fingerprint:
                known_fingerprints.append(fingerprint)
            new_count += 1
            continue

        recipient_chat_ids = get_delivery_chat_ids()
        delivered = []
        message_id = None
        photo_url = ad.get("photo_url", "") or find_page_photo(ad.get("url", ""))
        for recipient_chat_id in recipient_chat_ids:
            if photo_url:
                recipient_message_id = send_photo(
                    photo_url, listing_caption(message, ad.get("url", "")), recipient_chat_id
                )
                if not recipient_message_id:
                    print("Фото не отправилось, пробуем текст:", ad.get("title", ad_id))
            else:
                recipient_message_id = None
            if not recipient_message_id:
                recipient_message_id = send_message(message, recipient_chat_id)
            if recipient_message_id:
                delivered.append(recipient_chat_id)
                if str(recipient_chat_id) == str(CHAT_ID) or message_id is None:
                    message_id = recipient_message_id
            else:
                print("Не удалось отправить объявление пользователю:", recipient_chat_id)

        if message_id and delivered:
            sent.add(mode_ad_id)
            if mode_canonical_key:
                sent.add(mode_canonical_key)

            message_records[mode_ad_id] = {
                "message_id": int(message_id),
                "message": message,
                "photo_url": photo_url,
                "chat_id": CHAT_ID,
                "delivered_chat_ids": delivered,
                "url": ad["url"],
                "source": ad.get("source", "Drom"),
                "title": ad.get("title", ""),
                "price": int(price),
                "location": ad.get("location", ""),
                "fingerprint": fingerprint,
                "canonical_key": canonical_key,
                "mode": mode_key,
                "sent_at": datetime.now(timezone.utc).isoformat(),
                "unavailable_checks": 0
            }

            # Save immediately after each successful Telegram send.
            save_sent(sent, message_records)
            if mode_canonical_key:
                known_keys.add(mode_canonical_key)
            if fingerprint:
                known_fingerprints.append(fingerprint)

            new_count += 1
            print("Отправлено:", ad["title"], "|", ad.get("source", "Drom"))
            time.sleep(1)
        else:
            print("Ошибка отправки:", ad["title"])
            break

    print(f"\\nНовых объявлений отправлено ({mode_label}):", new_count)


def collect_source(source_name, fetch, all_ads, source_failures):
    """Run one source independently and retain failures for the final health report."""
    try:
        found = fetch()
        if found is None:
            raise RuntimeError("источник вернул None вместо списка объявлений")
        all_ads.extend(found)
        print(f"Источник {source_name}: успешно, найдено {len(found)} объявлений.")
        return True
    except Exception as error:
        source_failures.append((source_name, error))
        print(
            f"ОШИБКА ИСТОЧНИКА {source_name}: "
            f"{error.__class__.__name__}: {error}"
        )
        return False


# ЗАПУСК
# ==================================================

if __name__ == "__main__":

    print("=" * 60)
    print("АВТОМОБИЛЬНЫЙ МОНИТОР ЗАПУЩЕН")
    print("=" * 60)

    print("Источники: Drom + Avito + Telegram")
    print("Город поиска Drom: Челябинск")
    print("Радиус Drom: 250 км (Екатеринбург разрешён отдельно)")
    print("Максимальная цена:", MAX_PRICE, "руб.")
    print("Возраст Telegram-публикаций:", MAX_AGE_DAYS, "дней")
    print("Telegram-каналов:", len(CHANNELS))

    if dry_run_enabled():
        print("DRY_RUN включён: отправка сообщений и изменение sent_ads.json запрещены.")
    elif not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError(
            "Не заданы TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID"
        )

    if not dry_run_enabled():
        print("\nПРОВЕРКА РАНЕЕ ОТПРАВЛЕННЫХ ОБЪЯВЛЕНИЙ")
        check_and_delete_removed_messages()
    else:
        print("\nDRY_RUN: проверка снятия и удаление сообщений пропущены.")

    all_ads = []
    source_failures = []

    print("\n" + "=" * 60)
    print("ЭТАПЫ 1–3. ПАРАЛЛЕЛЬНЫЙ ПОИСК DROM, AVITO И TELEGRAM")
    print("=" * 60)

    def fetch_drom():
        ads = get_ads()
        for ad in ads:
            ad["source"] = "Drom"
        return ads

    source_jobs = {
        "Drom": fetch_drom,
        "Avito": get_avito_ads,
        "Telegram": get_telegram_ads,
    }
    # Каждый источник использует собственные HTTP-сессии; ограничиваем пул тремя задачами.
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = {
            executor.submit(fetch,): source_name
            for source_name, fetch in source_jobs.items()
        }
        for future in as_completed(futures):
            source_name = futures[future]
            collect_source(
                source_name,
                future.result,
                all_ads,
                source_failures,
            )

    print("\nСВОДКА ДОСТУПНОСТИ ИСТОЧНИКОВ")
    print(f"Успешно: {3 - len(source_failures)} из 3")
    for source_name, error in source_failures:
        print(f"НЕДОСТУПЕН {source_name}: {error.__class__.__name__}: {error}")

    # ЭТАП 4. ОТПРАВКА

    print("\n" + "=" * 60)
    print("ЭТАП 4. ОТПРАВКА ОБЪЯВЛЕНИЙ")
    print("=" * 60)

    print("Всего найдено:", len(all_ads))

    # В рабочем боте оставлен один постоянный режим: до 200 000 ₽.
    # Логика переключения сохранена в тестах для возможного возврата функции.
    process_ads(all_ads, mode_key="200k", max_price=MAX_PRICE)

    if source_failures:
        failed_names = ", ".join(name for name, _ in source_failures)
        raise RuntimeError(
            "Поиск завершён с недоступными источниками: " + failed_names
        )

    print("\nПроверка завершена. Все три источника отработали.")
