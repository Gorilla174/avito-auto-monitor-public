import re
import sys
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin

URL = "https://auto.ru/chelyabinsk/cars/used/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
}

def main():
    print("Auto.ru access diagnostic")
    try:
        response = requests.get(URL, headers=HEADERS, timeout=(10, 25))
    except requests.RequestException as exc:
        print(f"REQUEST_ERROR: {type(exc).__name__}: {exc}")
        return 2

    print(f"HTTP_STATUS: {response.status_code}")
    print(f"FINAL_URL: {response.url}")
    print(f"CONTENT_TYPE: {response.headers.get('Content-Type', '')}")
    print(f"HTML_BYTES: {len(response.content)}")

    if response.status_code != 200:
        print("RESULT: HTTP access is not available.")
        return 2

    html = response.text
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    print(f"PAGE_TITLE: {title[:180]}")

    lowered = html.lower()
    challenge_markers = (
        "captcha", "smartcaptcha", "showcaptcha", "робот", "подтвердите, что вы не робот",
        "вы не робот", "smart captcha", "challenge"
    )
    found_challenges = [marker for marker in challenge_markers if marker in lowered]
    print(f"CHALLENGE_MARKERS: {', '.join(found_challenges) if found_challenges else 'none'}")

    pattern = re.compile(r"/cars/used/sale/[^\\"'?#]+")
    links = []
    seen = set()
    for match in pattern.findall(html):
        url = urljoin(response.url, match)
        if url not in seen:
            seen.add(url)
            links.append(url)

    print(f"LISTING_LINKS: {len(links)}")
    for link in links[:5]:
        print(f"LISTING_SAMPLE: {link}")

    if found_challenges and not links:
        print("RESULT: CAPTCHA or anti-bot page; no listing cards.")
        return 2
    if not links:
        print("RESULT: HTTP page loaded, but no listing-card URLs were found.")
        return 2

    print("RESULT: Public listing HTML and individual ad URLs are accessible.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
