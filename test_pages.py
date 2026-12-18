import requests
from bs4 import BeautifulSoup

URL = "https://auto.drom.ru/chelyabinsk/do-200000/?distance=200"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    )
}

def main():
    print("Проверка доступности поисковой страницы Drom")
    response = requests.get(URL, headers=HEADERS, timeout=30)
    print("HTTP:", response.status_code)
    response.raise_for_status()

    body = response.text.lower()
    if len(response.text) < 1000:
        raise RuntimeError("Drom вернул слишком короткую страницу")

    blocked_markers = (
        "captcha", "капча", "проверка браузера",
        "подтвердите, что вы не робот", "robot check"
    )
    if any(marker in body for marker in blocked_markers):
        raise RuntimeError("Drom показал проверку/капчу")

    soup = BeautifulSoup(response.text, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if not title:
        raise RuntimeError("В ответе Drom отсутствует заголовок страницы")

    print("Заголовок:", title)
    print("Размер HTML:", len(response.text), "символов")
    print("Страница Drom доступна. Проверка не привязана к старому ID объявления.")

if __name__ == "__main__":
    main()

# Isolated speed-test branch trigger; no production behavior change.
