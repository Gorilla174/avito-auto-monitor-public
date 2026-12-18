
import requests
import json
import re
import time

from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlsplit
from datetime import datetime, timedelta, timezone

BASE_URL = "https://auto.drom.ru/chelyabinsk/do-200000/"
MAX_PRICE = 200000
MAX_AGE_DAYS = 10
MAX_DISTANCE_KM = 250
MAX_PAGES = 10

LOCAL_TZ = timezone(timedelta(hours=5))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    )
}

MONTHS = {
    "января": 1, "февраля": 2, "марта": 3,
    "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9,
    "октября": 10, "ноября": 11, "декабря": 12
}

MONTH_PATTERN = "|".join(MONTHS.keys())

DATE_PATTERN = re.compile(
    r"только что|сегодня|вчера|"
    r"\d+\s*(?:минут\w*|час\w*|недел\w*|"
    r"д(?:ень|ня|ней|н\w*)|месяц\w*|лет|год\w*)\s+назад|"
    r"\d{1,2}\s+(?:" + MONTH_PATTERN + r")",
    re.IGNORECASE
)

STATUS_PATTERN = re.compile(
    r"снят(?:а|о|ы)?\s+с\s+продажи|продан(?:а|о|ы)?",
    re.IGNORECASE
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
    r"\bне\s+на\s+ходу\b",
    r"\bнеисправн(?:ый|ая|ое|ые)\b",
)

def get_damage_reason(text):
    value = " ".join((text or "").lower().replace("ё", "е").split())
    for pattern in DAMAGE_PATTERNS:
        for match in re.finditer(pattern, value):
            before = value[max(0, match.start() - 85):match.start()]
            after = value[match.end():match.end() + 55]
            phrase = match.group(0)
            negated = (
                not phrase.startswith("не ")
                and (
                    re.search(
                        r"\b(?:без|не)\s+(?:[а-я]+\s+){0,4}$|"
                        r"\bне\s+(?:был[аои]?|участвовал[аои]?|попадал[аои]?)"
                        r"(?:\s+[а-я]+){0,4}\s+в\s+$",
                        before,
                    )
                    or re.match(
                        r"(?:\s+[а-я]+){0,3}\s+не\s+"
                        r"(?:был[аои]?|участвовал[аои]?|попадал[аои]?)\b",
                        after,
                    )
                    or re.search(r"\bдтп\s+не\s+был[оаи]?\b", value)
                )
            )
            if not negated:
                start = max(0, match.start() - 70)
                end = min(len(value), match.end() + 70)
                return f"«{phrase}» ({value[start:end]})"
    return None

DISTANCE_PATTERN = re.compile(r"≈\s*(\d+)\s*км", re.IGNORECASE)


def normalize_url(url):
    return urljoin(BASE_URL, url).split("?")[0].rstrip("/")


def find_offers(data):
    results = []

    if isinstance(data, dict):
        if data.get("@type") == "Offer":
            name = data.get("name")
            price = data.get("price")
            url = data.get("url")
            image = data.get("image")
            if isinstance(image, list):
                image = image[0] if image else ""
            if isinstance(image, dict):
                image = image.get("url", "")

            if name and price and url:
                try:
                    price = int(float(price))

                    if 0 < price <= MAX_PRICE:
                        results.append({
                            "title": name,
                            "price": price,
                            "url": normalize_url(url),
                            "photo_url": image if isinstance(image, str) else ""
                        })
                except (ValueError, TypeError):
                    pass

        for value in data.values():
            results.extend(find_offers(value))

    elif isinstance(data, list):
        for item in data:
            results.extend(find_offers(item))

    return results


def get_age_days(text):
    text = text.lower()
    match = DATE_PATTERN.search(text)

    if not match:
        return None

    value = match.group(0)

    if value in ("только что", "сегодня"):
        return 0

    if value == "вчера":
        return 1

    calendar_match = re.search(
        r"(\d{1,2})\s+(" + MONTH_PATTERN + r")",
        value
    )

    if calendar_match:
        day = int(calendar_match.group(1))
        month = MONTHS[calendar_match.group(2)]
        today = datetime.now(LOCAL_TZ).date()

        try:
            published = datetime(today.year, month, day).date()
        except ValueError:
            return None

        if published > today:
            published = datetime(today.year - 1, month, day).date()

        return (today - published).days

    number_match = re.search(r"\d+", value)

    if not number_match:
        return None

    number = int(number_match.group())

    if "минут" in value or "час" in value:
        return 0

    if "недел" in value:
        return number * 7

    if "месяц" in value:
        return number * 30

    if "год" in value or "лет" in value:
        return number * 365

    if re.search(r"\bд", value):
        return number

    return None


def extract_drom_card_offers(soup):
    """Fallback parser for visible Drom listing cards when JSON-LD Offer is absent."""
    results = []
    seen = set()
    price_re = re.compile(r"(?<!\d)(\d{1,3}(?:[\s\u00a0\u202f]\d{3})+|\d{5,7})\s*₽")
    city_names = {
        "челябинск": "chelyabinsk", "копейск": "kopeysk",
        "коркино": "korkino", "еманжелинск": "emanzhelinsk",
        "южноуральск": "yuzhnouralsk", "троицк": "troitsk",
        "чебаркуль": "chebarkul", "миасс": "miass",
        "златоуст": "zlatoust", "магнитогорск": "magnitogorsk",
        "екатеринбург": "ekaterinburg",
    }

    for link in soup.find_all("a", href=True):
        href = link.get("href", "")
        if not re.search(r"/\d+\.html(?:[?#]|$)", href):
            continue
        url = normalize_url(href)
        if url in seen:
            continue

        node = link
        card_text = ""
        for _ in range(10):
            node = node.parent
            if node is None:
                break
            candidate = node.get_text(" ", strip=True)
            if price_re.search(candidate) and DATE_PATTERN.search(candidate.lower()):
                card_text = candidate
                break

        if not card_text:
            continue

        price_match = price_re.search(card_text)
        if not price_match:
            continue
        price = int(re.sub(r"\D", "", price_match.group(1)))
        if not (0 < price <= MAX_PRICE):
            continue

        title = link.get_text(" ", strip=True)
        if not title:
            title = card_text[:120]
        normalized_text = card_text.lower().replace("ё", "е")
        location = next(
            (slug for name, slug in city_names.items() if name in normalized_text),
            "",
        )
        image_node = node.select_one("img[src], img[data-src], img[srcset]")
        photo_url = ""
        if image_node:
            photo_url = image_node.get("src") or image_node.get("data-src") or ""
            if not photo_url and image_node.get("srcset"):
                photo_url = image_node.get("srcset").split(",")[0].strip().split(" ")[0]
            photo_url = urljoin("https://auto.drom.ru", photo_url) if photo_url else ""
        results.append({
            "title": title,
            "price": price,
            "url": url,
            "card_text": card_text,
            "location": location,
            "photo_url": photo_url,
        })
        seen.add(url)

    return results


def get_card_text(soup):
    cards = {}

    for link in soup.find_all("a", href=True):
        href = link["href"]

        if not re.search(r"/\d+\.html(?:\?|$)", href):
            continue

        parent = link

        for _ in range(10):
            if parent is None:
                break

            text = parent.get_text(" ", strip=True)

            if DATE_PATTERN.search(text.lower()):
                cards[normalize_url(href)] = text
                break

            parent = parent.parent

    return cards


def get_page_url(page):
    if page == 1:
        return BASE_URL + "?distance=250"

    return BASE_URL + f"page{page}/?distance=250"


DROM_LOCALITIES = {
    "chelyabinsk": (55.1644, 61.4368),
    "kopeysk": (55.1167, 61.6182),
    "korkino": (54.8913, 61.4035),
    "emanzhelinsk": (54.7550, 61.3243),
    "yuzhnouralsk": (54.4425, 61.2581),
    "troitsk": (54.0844, 61.5586),
    "chebarkul": (54.9749, 60.3707),
    "miass": (55.0450, 60.1083),
    "zlatoust": (55.1711, 59.6508),
    "magnitogorsk": (53.4072, 58.9791),
    "ekaterinburg": (56.8389, 60.6057),
}


def get_distance(card_text, location):
    # Prefer Drom's displayed distance, then resolve the city name printed
    # in the card, and only then fall back to a URL locality slug.
    match = DISTANCE_PATTERN.search(card_text or "")
    if match:
        return int(match.group(1))

    normalized = (card_text or "").lower().replace("ё", "е")
    city_names = {
        "челябинск": "chelyabinsk", "копейск": "kopeysk",
        "коркино": "korkino", "еманжелинск": "emanzhelinsk",
        "южноуральск": "yuzhnouralsk", "троицк": "troitsk",
        "чебаркуль": "chebarkul", "миасс": "miass",
        "златоуст": "zlatoust", "магнитогорск": "magnitogorsk",
        "екатеринбург": "ekaterinburg",
    }
    text_city = next((slug for name, slug in city_names.items() if name in normalized), None)
    if text_city:
        location = text_city

    coords = DROM_LOCALITIES.get((location or "").lower())
    if not coords:
        return None

    from math import radians, sin, cos, asin, sqrt
    lat1, lon1 = map(radians, (55.1644, 61.4368))
    lat2, lon2 = map(radians, coords)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    value = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return int(round(6371 * 2 * asin(sqrt(value))))


def extract_drom_listing_description(soup):
    """Extract Drom's seller-description text component, excluding reviews/site chrome."""
    for node in soup.select("span.e1kauou20"):
        description = node.get_text(" ", strip=True)
        if len(description) >= 20:
            return description
    return ""


def validate_drom_detail(url):
    """Fetch and inspect only the seller description; fail closed if it is absent."""
    try:
        response = requests.get(url, headers=HEADERS, timeout=12)
        if response.status_code != 200:
            return False, f"страница объявления вернула HTTP {response.status_code}"
        soup = BeautifulSoup(response.text, "html.parser")
        detail_text = extract_drom_listing_description(soup)
        if len(detail_text) < 20:
            return False, "описание продавца не найдено — нельзя подтвердить состояние автомобиля"
        reason = get_damage_reason(detail_text)
        if reason:
            return False, f"в описании продавца обнаружен признак повреждения: {reason}"
        return True, None
    except requests.RequestException as error:
        return False, f"не удалось проверить описание: {error.__class__.__name__}"


def get_ads():
    all_ads = {}

    session = requests.Session()
    session.headers.update(HEADERS)

    try:
        for page in range(1, MAX_PAGES + 1):
            print(f"\n========== СТРАНИЦА {page} ==========")

            response = session.get(get_page_url(page), timeout=30)
            response.raise_for_status()

            soup = BeautifulSoup(response.text, "html.parser")
            cards = get_card_text(soup)

            offers = []

            for script in soup.find_all(
                "script",
                type="application/ld+json"
            ):
                try:
                    data = json.loads(
                        script.string or script.get_text()
                    )
                    offers.extend(find_offers(data))
                except (json.JSONDecodeError, TypeError):
                    continue

            # Current Drom pages may render listing cards without JSON-LD Offer.
            # Merge a visible-card fallback so the parser does not silently report 0.
            for card_ad in extract_drom_card_offers(soup):
                offers.append(card_ad)

            unique = {
                ad["url"]: ad
                for ad in offers
            }

            print("Объявлений найдено:", len(unique))

            if not unique:
                print("Объявления не найдены. Останавливаем проверку.")
                if page == 1:
                    raise RuntimeError(
                        "Drom: первая страница не содержит распознанных объявлений; "
                        "возможно, сайт изменил разметку или вернул пустую/защитную страницу."
                    )
                break

            page_ages = []
            reject_counts = {
                "card_text_missing": 0,
                "inactive": 0,
                "damage": 0,
                "date_missing": 0,
                "too_old": 0,
                "distance_missing": 0,
                "too_far": 0,
            }
            diagnostic_samples = 0

            for ad_url, ad in unique.items():
                card_text = cards.get(ad_url, "") or ad.get("card_text", "")
                status_match = STATUS_PATTERN.search(card_text)
                damage = get_damage_reason(card_text or ad.get("title", ""))
                date_match = DATE_PATTERN.search(card_text)
                age = get_age_days(card_text)

                path_parts = [part.lower() for part in urlsplit(ad_url).path.split("/") if part]
                known_slugs = set(DROM_LOCALITIES)
                location_slug = ad.get("location") or next((part for part in path_parts if part in known_slugs), None)
                if not location_slug:
                    location_slug = path_parts[-2] if len(path_parts) >= 2 else ""
                location = location_slug.replace("-", " ").title()

                distance = get_distance(card_text, location)

                print("\n--------------------------------")
                print("Название:", ad["title"])
                print("Цена:", ad["price"], "₽")
                print("Место из ссылки:", location)
                print(
                    "Дата:",
                    date_match.group(0) if date_match else "НЕ НАЙДЕНА"
                )
                print(
                    "Возраст:",
                    str(age) + " дней" if age is not None else "НЕ ОПРЕДЕЛЁН"
                )
                print(
                    "Расстояние:",
                    str(distance) + " км" if distance is not None else "НЕ ОПРЕДЕЛЕНО"
                )
                print(
                    "Статус:",
                    "СНЯТО С ПРОДАЖИ / ПРОДАНО"
                    if status_match else "Статус не обнаружен в карточке"
                )

                if not card_text:
                    reject_counts["card_text_missing"] += 1
                    print("ВНИМАНИЕ: текст карточки не найден.")
                if not card_text and diagnostic_samples < 2:
                    print("ДИАГНОСТИКА URL:", ad_url)
                    print("ДИАГНОСТИКА JSON-LD title:", ad.get("title", "")[:120])
                    diagnostic_samples += 1

                if status_match:
                    reject_counts["inactive"] += 1
                    print("РЕШЕНИЕ: ПРОПУСК — не продаётся")
                    continue

                if damage:
                    reject_counts["damage"] += 1
                    print("Повреждения:", damage)
                    print("РЕШЕНИЕ: ПРОПУСК — битое / неисправное авто")
                    continue

                if age is None:
                    reject_counts["date_missing"] += 1
                    print("РЕШЕНИЕ: ПРОПУСК — дата не определена")
                    if diagnostic_samples < 2:
                        print("ДИАГНОСТИКА ТЕКСТА КАРТОЧКИ:", card_text[:240] or "<пусто>")
                        diagnostic_samples += 1
                    continue

                page_ages.append(age)

                if age > MAX_AGE_DAYS:
                    reject_counts["too_old"] += 1
                    print("РЕШЕНИЕ: ПРОПУСК — старше 10 дней")
                    continue

                if distance is None:
                    reject_counts["distance_missing"] += 1
                    print("РЕШЕНИЕ: ПРОПУСК — расстояние не определено")
                    continue

                if distance > MAX_DISTANCE_KM and location.lower() != "ekaterinburg":
                    reject_counts["too_far"] += 1
                    print(f"РЕШЕНИЕ: ПРОПУСК — дальше {MAX_DISTANCE_KM} км")
                    continue

                ad["id"] = ad_url.split("/")[-1]
                ad["location"] = location
                ad["age_days"] = age
                ad["distance_km"] = distance

                all_ads[ad_url] = ad

                print("РЕШЕНИЕ: ПОДХОДИТ ПО ВСЕМ ФИЛЬТРАМ")

            print("Причины отсева Drom:", reject_counts)
            print(
                "\nПодходящих объявлений на странице:",
                sum(
                    1 for ad in all_ads.values()
                    if ad["url"] in unique
                )
            )

            if page_ages and all(age > MAX_AGE_DAYS for age in page_ages):
                print("Достигнута граница 10 дней.")
                break

            time.sleep(1)

    finally:
        session.close()

    result = list(all_ads.values())

    print("\n========== ИТОГ ==========")
    print("Всего подходящих объявлений:", len(result))

    return result
