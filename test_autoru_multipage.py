import re
import sys
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://auto.ru/chelyabinsk/cars/vendor-domestic/used/do-200000/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

AD_RE = re.compile(r"/cars/used/sale/[^/?#]+", re.I)
CHALLENGE_MARKERS = (
    "captcha", "smartcaptcha", "showcaptcha", "подтвердите, что вы не робот",
    "вы не робот", "smart captcha", "challenge",
)

def fetch_page(session, page):
    params = {"page": page} if page > 1 else None
    response = session.get(BASE_URL, params=params, timeout=(10, 25))
    print(f"PAGE_{page}_HTTP: {response.status_code}")
    print(f"PAGE_{page}_URL: {response.url}")
    print(f"PAGE_{page}_BYTES: {len(response.content)}")
    if response.status_code != 200:
        print(f"PAGE_{page}_RESULT: HTTP error")
        return None, []
    html = response.text
    lowered = html.lower()
    found = [marker for marker in CHALLENGE_MARKERS if marker in lowered]
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    print(f"PAGE_{page}_TITLE: {title[:140]}")
    if found:
        print(f"PAGE_{page}_CHALLENGE_MARKERS: {', '.join(found)}")
    links = []
    seen = set()
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"]
        match = AD_RE.search(urlparse(href).path)
        if not match:
            continue
        link = urljoin(response.url, match.group(0))
        if link not in seen:
            seen.add(link)
            label = anchor.get_text(" ", strip=True)
            links.append((link, label[:100]))
    print(f"PAGE_{page}_AD_LINKS: {len(links)}")
    for link, label in links[:3]:
        print(f"PAGE_{page}_SAMPLE: {label or 'без заголовка'} | {link}")
    if found and not links:
        print(f"PAGE_{page}_RESULT: CAPTCHA")
        return html, []
    return html, links

def main():
    print("AUTORU MULTIPAGE BROWSER-STYLE DIAGNOSTIC")
    print("Scope: public search pages only; no login, no CAPTCHA solving, no Telegram.")
    with requests.Session() as session:
        session.headers.update(HEADERS)
        first_html, first_links = fetch_page(session, 1)
        if not first_links:
            print("FINAL_RESULT: first page unavailable or no listing links")
            return 2
        second_html, second_links = fetch_page(session, 2)
        if not second_links:
            print("FINAL_RESULT: first page works; second page blocked or has no links")
            return 1
        overlap = len(set(x[0] for x in first_links) & set(x[0] for x in second_links))
        print(f"PAGES_OVERLAP: {overlap}")
        if overlap == len(second_links):
            print("FINAL_RESULT: second page returned the same listing links; pagination not confirmed")
            return 1
        print("FINAL_RESULT: two pages returned listing links with distinct results")
        return 0

if __name__ == "__main__":
    sys.exit(main())
