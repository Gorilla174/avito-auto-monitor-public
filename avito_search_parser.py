import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode

import requests
from bs4 import BeautifulSoup


# Search URL supplied by the user: Chelyabinsk, cars, up to 200,000 RUB,
# radius 250 km, newest first.
BASE_URL = os.environ.get(
    "AVITO_SEARCH_URL",
    "https://m.avito.ru/chelyabinsk/avtomobili/do-200000-rubley?radius=250"
).strip()

MAX_PRICE = 200000
MAX_AGE_DAYS = 10
MAX_DISTANCE_KM = 250
MAX_PAGES = 5
ATOM_FEED_URL = os.environ.get("AVITO_ATOM_FEED_URL", "").strip()
LOCAL_TZ = timezone(timedelta(hours=5))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Mobile Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}


def page_url(page):
    parts = urlsplit(BASE_URL)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    if page > 1:
        query["p"] = str(page)
    else:
        query.pop("p", None)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), "")
    )


def parse_price(text):
    if not text:
        return None

    value = text.lower().replace("\u00a0", " ").replace("\u202f", " ")
    match = re.search(r"(\d[\d\s]*)", value)
    if not match:
        return None

    digits = re.sub(r"\D", "", match.group(1))
    if not digits:
        return None

    try:
        price = int(digits)
    except ValueError:
        return None

    return price if 0 < price <= MAX_PRICE else None


MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}


def parse_age_days(text):
    if not text:
        return None

    value = " ".join(text.lower().split())
    now = datetime.now(LOCAL_TZ)

    if "только что" in value or "сегодня" in value:
        return 0
    if "вчера" in value:
        return 1

    match = re.search(r"(\d+)\s*(минут|час|дн|день|дня|недел)", value)
    if match:
        number = int(match.group(1))
        unit = match.group(2)
        if unit.startswith(("минут", "час")):
            return 0
        if unit.startswith("недел"):
            return number * 7
        return number

    match = re.search(r"(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)", value)
    if match:
        day = int(match.group(1))
        month = MONTHS[match.group(2)]
        try:
            published = datetime(now.year, month, day, tzinfo=LOCAL_TZ)
            if published.date() > now.date():
                published = published.replace(year=now.year - 1)
            return (now.date() - published.date()).days
        except ValueError:
            return None

    return None



# Only accept recognizable settlements. Avito's address marker can sometimes
# contain arbitrary description fragments (for example, "Печка" or "Продам").
CITY_SLUGS = {
    "chelyabinsk": "Челябинск",
    "kopeysk": "Копейск",
    "korkino": "Коркино",
    "emanzhelinsk": "Еманжелинск",
    "yuzhnouralsk": "Южноуральск",
    "plast": "Пласт",
    "troitsk": "Троицк",
    "chebarkul": "Чебаркуль",
    "miass": "Миасс",
    "zlatoust": "Златоуст",
    "satka": "Сатка",
    "kyshtym": "Кыштым",
    "kasli": "Касли",
    "ozersk": "Озёрск",
    "argayash": "Аргаяш",
    "kunashak": "Кунашак",
    "etkul": "Еткуль",
    "uvelskiy": "Увельский",
    "varna": "Варна",
    "magnitogorsk": "Магнитогорск",
    "ekaterinburg": "Екатеринбург",
    "shchuchye": "Щучье",
    "schuche": "Щучье",
    "krasnogorskiy": "Красногорский",
    "snezhinsk": "Снежинск",
    "ozersk-chelyabinsk": "Озёрск",
}

LOCALITY_COORDS = {
    "Челябинск": (55.1644, 61.4368),
    "Копейск": (55.1167, 61.6182),
    "Коркино": (54.8913, 61.4035),
    "Еманжелинск": (54.7550, 61.3243),
    "Южноуральск": (54.4425, 61.2581),
    "Пласт": (54.3692, 60.8153),
    "Троицк": (54.0844, 61.5586),
    "Чебаркуль": (54.9749, 60.3707),
    "Миасс": (55.0450, 60.1083),
    "Златоуст": (55.1711, 59.6508),
    "Сатка": (55.0425, 59.0288),
    "Кыштым": (55.7068, 60.5560),
    "Касли": (55.8909, 60.7616),
    "Озёрск": (55.7632, 60.7076),
    "Аргаяш": (55.4906, 60.8767),
    "Кунашак": (55.7030, 61.5490),
    "Еткуль": (54.8250, 61.5880),
    "Увельский": (54.4447, 61.3570),
    "Варна": (53.3819, 60.9750),
    "Магнитогорск": (53.4072, 58.9791),
    "Екатеринбург": (56.8389, 60.6057),
    "Щучье": (55.2080, 62.7470),
    "Красногорский": (54.6020, 61.2310),
    "Снежинск": (56.0850, 60.7320),
}
CHELYABINSK_COORDS = LOCALITY_COORDS["Челябинск"]


def is_allowed_location(location, distance):
    """Allow the agreed 250 km radius plus Ekaterinburg as a special direction."""
    if not location or distance is None:
        return False
    if location.strip().lower().replace("ё", "е") == "екатеринбург":
        return True
    return distance <= MAX_DISTANCE_KM


def get_distance_km(location):
    """Approximate straight-line distance from Chelyabinsk; unknown is None."""
    coords = LOCALITY_COORDS.get(location)
    if not coords:
        return None
    from math import radians, sin, cos, asin, sqrt
    lat1, lon1 = map(radians, CHELYABINSK_COORDS)
    lat2, lon2 = map(radians, coords)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    value = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return int(round(6371 * 2 * asin(sqrt(value))))


INACTIVE_LISTING_RE = re.compile(
    r"объявлени[ея]\s+(?:снято\s+с\s+продажи|удалено|продано|не\s+найдено)|"
    r"снят[аоы]?\s+с\s+продажи|объявление\s+больше\s+не\s+актуально",
    re.IGNORECASE,
)


def get_listing_location(url, address_text=""):
    """Return a known locality only; never treat arbitrary card text as a city."""
    value = " ".join((address_text or "").lower().replace("ё", "е").split())
    known_names = {
        "челябинск": "Челябинск", "копейск": "Копейск",
        "коркино": "Коркино", "еманжелинск": "Еманжелинск",
        "южноуральск": "Южноуральск", "пласт": "Пласт",
        "троицк": "Троицк", "чебаркуль": "Чебаркуль",
        "миасс": "Миасс", "златоуст": "Златоуст", "сатка": "Сатка",
        "киштым": "Кыштым", "касли": "Касли", "озерск": "Озёрск",
        "аргаяш": "Аргаяш", "кунашак": "Кунашак", "еткуль": "Еткуль",
        "увельский": "Увельский", "варна": "Варна",
        "магнитогорск": "Магнитогорск", "екатеринбург": "Екатеринбург",
        "щучье": "Щучье", "красногорский": "Красногорский",
        "снежинск": "Снежинск",
    }
    for name, display in known_names.items():
        if re.search(r"(?<![а-я])" + re.escape(name) + r"(?![а-я])", value):
            return display

    slug = urlsplit(url).path.strip("/").split("/")[0].lower()
    return CITY_SLUGS.get(slug)

def get_marker_text(card, marker):
    node = card.select_one(f'[data-marker="{marker}"]')
    return node.get_text(" ", strip=True) if node else ""


def extract_cards(soup):
    cards = soup.select('[data-marker="item"]')
    if cards:
        return cards

    # Fallback for markup variants: climb from links marked as item titles.
    found = []
    seen = set()
    for link in soup.select('a[data-marker="item-title"]'):
        card = link
        for _ in range(8):
            if card.parent is None:
                break
            card = card.parent
            if card.select_one('[data-marker="item-price"]'):
                key = str(card)
                if key not in seen:
                    seen.add(key)
                    found.append(card)
                break
    return found


def _is_negated_damage_match(value, match):
    """Return True when a damage word is explicitly negated in the text."""
    before = value[max(0, match.start() - 70):match.start()]
    after = value[match.end():match.end() + 45]

    # Negation may include a qualifier: "в серьёзных ДТП не участвовал".
    prefix_negation = re.search(
        r"\b(?:без|не)\s+(?:[а-яё]+\s+){0,4}$|"
        r"\bне\s+(?:был[аои]?|участвовал[аои]?|попадал[аои]?)"
        r"(?:\s+[а-яё]+){0,4}\s+в\s+$",
        before,
    )
    suffix_negation = re.match(
        r"(?:\s+[а-яё]+){0,3}\s+не\s+"
        r"(?:был[аои]?|участвовал[аои]?|попадал[аои]?|имеется|обнаружено)\b",
        after,
    )
    # Generic seller-service disclaimers are not evidence that this car was damaged:
    # "inform the client if there was an accident" and "vehicle history may include
    # accidents" are boilerplate, not statements about this specific listing.
    conditional_dtp_reference = (
        match.group(0) == "дтп"
        and (
            re.search(r"\bпри наличии(?:\s+[а-яё-]+){0,2}\s*$", before)
            or re.search(r"\bмогла?\s+включать(?:\s+[а-яё-]+){0,2}\s*$", before)
        )
    )

    # "ДТП не было" is a negative statement about the event.
    event_not_happened = bool(
        re.search(r"\bдтп\s+не\s+(?:был[оаи]?|произошло|случилось)\b", value)
    )
    return bool(
        prefix_negation or suffix_negation or event_not_happened
        or conditional_dtp_reference
    )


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
)


def _normalize_damage_text(text):
    """Normalize common Latin lookalikes found in copied Russian Avito descriptions."""
    value = (text or "").lower().replace("ё", "е")
    # Sellers often paste text with a mixed Cyrillic/Latin keyboard layout:
    # e.g. "бeз дтп" and "сeрьезныx дтп не былo". Normalize only
    # characters that are visually identical or near-identical in Russian.
    lookalikes = str.maketrans({
        "a": "а", "c": "с", "e": "е", "o": "о", "p": "р",
        "x": "х", "y": "у", "k": "к", "m": "м", "t": "т",
        "b": "в", "h": "н",
    })
    return " ".join(value.translate(lookalikes).split())


def get_damage_reason(text):
    """Return the exact positive damage match for diagnostics, or None."""
    value = _normalize_damage_text(text)
    for pattern in DAMAGE_PATTERNS:
        for match in re.finditer(pattern, value):
            if not _is_negated_damage_match(value, match):
                start = max(0, match.start() - 65)
                end = min(len(value), match.end() + 65)
                context = value[start:end]
                return f"совпадение «{match.group(0)}», фрагмент: «{context}»"
    return None


def is_damaged_listing(text):
    """Reject positive damage indicators, but ignore explicitly negated ones."""
    return get_damage_reason(text) is not None


def parse_card(card):
    title_node = card.select_one('a[data-marker="item-title"]')
    if not title_node:
        title_node = card.select_one("a[href]")
    if not title_node:
        return None

    title = title_node.get_text(" ", strip=True)
    listing_text = card.get_text(" ", strip=True)
    damage_reason = get_damage_reason(listing_text)
    if damage_reason:
        print(f"Avito: пропуск объявления «{title}»: {damage_reason}")
        return None
    href = title_node.get("href", "")
    if not title or not href:
        return None

    price_text = get_marker_text(card, "item-price")
    price = parse_price(price_text)
    if price is None:
        return None

    date_text = get_marker_text(card, "item-date")
    age_days = parse_age_days(date_text)
    # Do not forward listings whose publication age cannot be verified.
    if age_days is None or age_days > MAX_AGE_DAYS:
        return None

    url = urljoin("https://www.avito.ru", href.split("?")[0])
    address = get_listing_location(url, get_marker_text(card, "item-address"))
    distance = get_distance_km(address)
    if not is_allowed_location(address, distance):
        print(f"Avito: пропуск «{title}» — город не определён или дальше {MAX_DISTANCE_KM} км")
        return None
    item_id = re.search(r"/(\d+)(?:$|/)", urlsplit(url).path)
    if not item_id:
        item_id = re.search(r"(\d{8,})", str(card))
    if not item_id:
        return None

    return {
        "id": "avito:" + item_id.group(1),
        "title": title,
        "price": price,
        "location": address,
        "distance_km": distance,
        "age_days": age_days,
        "url": url,
        "text": title,
        "source": "Avito",
    }


def parse_atom_feed(xml_text):
    """Parse a standard Atom feed produced from the user's Avito search."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as error:
        print("Atom: не удалось разобрать XML:", error)
        return []

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries = root.findall(".//atom:entry", ns)
    if not entries:
        # Some feed generators omit the Atom namespace.
        entries = root.findall(".//entry")

    ads = []
    now = datetime.now(timezone.utc)
    for entry in entries:
        def child_text(name):
            node = entry.find(f"atom:{name}", ns)
            if node is None:
                node = entry.find(name)
            return (node.text or "").strip() if node is not None else ""

        title = child_text("title")
        summary = child_text("summary") or child_text("content")
        published = child_text("published") or child_text("updated")
        photo_url = ""
        for media_tag in entry.find_all(["thumbnail", "content"]):
            candidate = media_tag.get("url") or media_tag.get("href")
            if candidate and candidate.startswith(("https://", "http://")):
                photo_url = candidate
                break
        if not photo_url:
            for enclosure in entry.find_all("link"):
                if enclosure.get("rel") == "enclosure":
                    candidate = enclosure.get("href", "")
                    if candidate.startswith(("https://", "http://")):
                        photo_url = candidate
                        break
        if not photo_url:
            summary_soup = BeautifulSoup(summary, "html.parser")
            image = summary_soup.select_one("img[src]")
            if image:
                photo_url = image.get("src", "")
        link_node = entry.find("atom:link", ns)
        if link_node is None:
            link_node = entry.find("link")
        href = link_node.get("href", "") if link_node is not None else ""
        if not href:
            href = child_text("id")
        url = urljoin("https://www.avito.ru", href)
        if not title or not url.startswith(("https://www.avito.ru/", "http://www.avito.ru/")):
            continue

        # Prefer an explicit price with a currency marker to avoid mistaking
        # a model year or engine size for the listing price.
        combined = BeautifulSoup(f"{title} {summary}", "html.parser").get_text(" ", strip=True)
        if INACTIVE_LISTING_RE.search(combined):
            print(f"Avito Atom: пропуск неактуального объявления «{title}»")
            continue
        damage_reason = get_damage_reason(combined)
        if damage_reason:
            print(f"Avito Atom: пропуск объявления «{title}»: {damage_reason}")
            continue
        price_match = re.search(
            r"(\d[\d\s\u00a0\u202f]*)\s*(?:₽|руб(?:\.|лей|ля|ль)?)",
            combined,
            re.IGNORECASE,
        )
        price = parse_price(price_match.group(1)) if price_match else None
        if price is None:
            continue

        age_days = None
        if published:
            try:
                pub_dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                age_delta = now - pub_dt.astimezone(timezone.utc)
                if age_delta < timedelta(0) or age_delta > timedelta(days=MAX_AGE_DAYS):
                    continue
                age_days = age_delta.days
            except ValueError:
                age_days = parse_age_days(published)
        if age_days is None or age_days > MAX_AGE_DAYS:
            continue

        raw_id = child_text("id") or url
        id_match = re.search(r"(\d{8,})", raw_id + " " + url)
        if not id_match:
            continue

        location = get_listing_location(url, summary)
        distance = get_distance_km(location)
        if not is_allowed_location(location, distance):
            print(f"Avito Atom: пропуск «{title}» — город не определён или дальше {MAX_DISTANCE_KM} км")
            continue
        ads.append({
            "id": "avito:" + id_match.group(1),
            "title": title,
            "price": price,
            "location": location,
            "distance_km": distance,
            "age_days": age_days,
            "url": url.split("?")[0],
            "text": combined[:1000],
            "source": "Avito",
            "photo_url": photo_url,
        })

    return ads


def get_ads_from_atom(session):
    print("\\n========== AVITO: ATOM-ЛЕНТА ==========")
    if not ATOM_FEED_URL:
        print("Atom-лента не настроена: секрет AVITO_ATOM_FEED_URL отсутствует.")
        return None
    try:
        response = session.get(ATOM_FEED_URL, timeout=30)
        response.raise_for_status()
        parsed = parse_atom_feed(response.text)
        print(f"Atom: записей в ленте обработано, подходящих объявлений: {len(parsed)}")
        return parsed
    except (requests.RequestException, ET.ParseError) as error:
        print("Atom-лента недоступна или некорректна:", error)
        return None


def get_ads():
    ads = {}
    session = requests.Session()
    session.headers.update(HEADERS)

    try:
        atom_ads = get_ads_from_atom(session)
        atom_available = atom_ads is not None
        for ad in atom_ads or []:
            ads[ad["id"]] = ad
        if atom_ads:
            print("Avito: используем объявления из Atom-ленты; прямой запрос к сайту не нужен.")
            return list(ads.values())

        direct_pages_read = 0
        for page in range(1, MAX_PAGES + 1):
            url = page_url(page)
            print(f"\n========== AVITO: СТРАНИЦА {page} ==========")
            response = session.get(url, timeout=30)

            if response.status_code in (403, 429):
                message = (
                    f"Avito ограничил автоматический запрос: HTTP "
                    f"{response.status_code}."
                )
                print(message)
                if direct_pages_read == 0 and not atom_available:
                    raise RuntimeError(message)
                break

            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            page_cards = extract_cards(soup)

            if not page_cards:
                body_text = soup.get_text(" ", strip=True).lower()
                if any(word in body_text for word in ("капча", "captcha", "робот")):
                    message = "Avito показал проверку/капчу."
                else:
                    message = (
                        "Карточки объявлений не найдены: возможно, Avito "
                        "изменил разметку или отдал пустую страницу."
                    )
                print(message)
                if page == 1 and not atom_available:
                    raise RuntimeError(message)
                break

            direct_pages_read += 1
            page_count = 0
            for card in page_cards:
                ad = parse_card(card)
                if ad and ad["id"] not in ads:
                    ads[ad["id"]] = ad
                    page_count += 1

            print(
                f"Карточек на странице: {len(page_cards)}; "
                f"подходят по цене и дате: {page_count}"
            )

            if len(page_cards) < 5:
                break
            time.sleep(1)

    except requests.RequestException as error:
        print("Ошибка запроса Avito:", error)
        if not atom_available and direct_pages_read == 0:
            raise RuntimeError(
                f"Atom-лента и прямой поиск Avito недоступны: {error}"
            ) from error
    finally:
        session.close()

    result = list(ads.values())
    print("\nПодходящих объявлений Avito:", len(result))
    return result
