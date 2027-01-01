"""Safe, deterministic first-stage planner for customer automation requests.

This module deliberately selects only registered capabilities. It never generates
or executes code. The rules-based planner is a temporary baseline until a vetted
LLM provider is configured and the same output schema is validated.
"""
from __future__ import annotations

import re
from typing import Any

CAPABILITIES: dict[str, dict[str, Any]] = {
    "customer_followup": {
        "title": "Повторный контакт с клиентами",
        "status": "planned",
        "keywords": ("повторн контакт", "перезвон", "связаться с клиент", "напомнить клиент"),
    },
    "webhook_notifications": {
        "title": "Уведомления из CRM и внешних сервисов",
        "status": "available",
        "keywords": ("webhook", "вебхук", "подключить crm", "события из crm", "заявки из формы", "отправлять события в taskpilot"),
    },
    "telegram_reminder": {
        "title": "Регулярные напоминания",
        "status": "available",
        "keywords": ("напомин", "напомнить", "напомина", "уведомлен", "сообщени", "проверять каждый", "каждый день"),
    },
    "lead_notifications": {
        "title": "Уведомления о новых заявках",
        "status": "planned",
        "keywords": ("новые заяв", "входящ заяв", "лид", "обращени", "заявки"),
    },
    "lead_followup": {
        "title": "Контроль обработки заявок",
        "status": "planned",
        "keywords": ("контролировать заяв", "не отвеч", "ответ менеджер", "просроченн заяв"),
    },
    "order_status": {
        "title": "Контроль заказов",
        "status": "planned",
        "keywords": ("заказ", "отгруз", "доставк", "статус заказа"),
    },
    "deadline_tracker": {
        "title": "Контроль сроков",
        "status": "planned",
        "keywords": ("срок", "дедлайн", "просроч", "дата оплат", "срок оплат"),
    },
    "daily_digest": {
        "title": "Ежедневные отчёты",
        "status": "planned",
        "keywords": ("ежедневн отчет", "сводк", "отчет руковод", "итоги дня", "показатели за день"),
    },
    "document_intake": {
        "title": "Обработка документов",
        "status": "planned",
        "keywords": ("счет", "акт", "накладн", "документ", "извлекать данные"),
    },
    "rss_monitor": {
        "title": "Мониторинг новостей и лент",
        "status": "planned",
        "keywords": ("rss", "новости", "новые публикац", "лента"),
    },
    "competitor_monitor": {
        "title": "Мониторинг конкурентов",
        "status": "planned",
        "keywords": ("конкурент", "цены конкур", "цены на сайт", "изменение цен", "мониторить цены"),
    },
    "vehicle_monitor": {
        "title": "Мониторинг объявлений об автомобилях",
        "status": "planned",
        "keywords": ("автомобил", "машин", "авито", "дром", "объявлен"),
    },
}

def _interval_minutes(text: str) -> int | None:
    """Parse only explicit, supported recurring intervals from Russian text."""
    normalized = " ".join(text.casefold().replace("ё", "е").split())

    fixed_intervals = (
        (r"\b(?:ежедневно|каждый день|раз в день)\b", 1440),
        (r"\b(?:ежечасно|каждый час|раз в час)\b", 60),
        (r"\b(?:еженедельно|каждую неделю|раз в неделю)\b", 10080),
    )
    for pattern, minutes in fixed_intervals:
        if re.search(pattern, normalized):
            return minutes

    number_words = {
        "один": 1, "одна": 1, "одно": 1, "одну": 1,
        "два": 2, "две": 2, "три": 3, "четыре": 4,
        "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
        "девять": 9, "десять": 10,
    }
    unit_pattern = r"(минут\w*|мин\.?|час\w*|дн\w*|сут\w*|недел\w*)"
    prefix_pattern = r"(?:кажд(?:ые|ый|ую|ое)?|через|раз в)"
    match = re.search(
        prefix_pattern + r"\s*(\d{1,5}|" + "|".join(number_words) + r")\s*" + unit_pattern,
        normalized,
    )
    if not match:
        return None

    raw_amount, unit = match.group(1), match.group(2)
    amount = int(raw_amount) if raw_amount.isdigit() else number_words[raw_amount]
    if unit.startswith("мин"):
        minutes = amount
    elif unit.startswith("час"):
        minutes = amount * 60
    elif unit.startswith("недел"):
        minutes = amount * 7 * 1440
    else:
        minutes = amount * 1440
    return minutes if 15 <= minutes <= 43200 else None
def _score_capability(capability_id: str, capability: dict[str, Any], normalized: str) -> tuple[int, list[str]]:
    matches = [
        keyword.replace("ё", "е")
        for keyword in capability["keywords"]
        if keyword.replace("ё", "е") in normalized
    ]
    score = sum(min(len(keyword), 28) for keyword in matches)
    if capability_id == "telegram_reminder":
        if "напомин" in normalized or "напомни" in normalized:
            score += 18
        if _interval_minutes(normalized) is not None or "каждый день" in normalized:
            score += 10
    elif capability_id == "customer_followup":
        if "клиент" in normalized and any(word in normalized for word in ("напомин", "связ", "перезвон")):
            score += 24
    elif capability_id == "webhook_notifications":
        if any(word in normalized for word in ("webhook", "вебхук", "crm", "api")):
            score += 22
    elif capability_id == "competitor_monitor" and "конкурент" in normalized:
        score += 18
    elif capability_id == "document_intake" and any(word in normalized for word in ("документ", "счет", "акт")):
        score += 15
    return score, matches


def build_plan(request: str) -> dict[str, Any]:
    """Rank registered capabilities and return a safe, typed proposal."""
    clean = " ".join(request.strip().split())
    normalized = clean.casefold().replace("ё", "е")
    ranked = []
    for capability_id, capability in CAPABILITIES.items():
        score, matches = _score_capability(capability_id, capability, normalized)
        if score:
            ranked.append((score, capability_id, matches))
    ranked.sort(key=lambda item: (-item[0], item[1]))

    if not ranked:
        return {
            "planner": "rules_v2",
            "status": "needs_details",
            "matched_capability": None,
            "confidence": "none",
            "title": "Нужно уточнить задачу",
            "summary": "Пока не удалось сопоставить запрос с готовым типом автоматизации.",
            "available_now": False,
            "questions": [
                "Какой результат должна получать компания?",
                "Из какого сервиса или источника брать данные?",
                "Что должно запускать процесс и куда отправлять результат?"
            ],
            "config": None,
            "notice": "Это безопасный разбор по правилам, а не ответ подключённой языковой модели."
        }

    best_score, matched_id, matched_keywords = ranked[0]
    if len(ranked) > 1 and ranked[1][0] >= best_score - 2:
        alternatives = [CAPABILITIES[item[1]]["title"] for item in ranked[:3]]
        return {
            "planner": "rules_v2",
            "status": "needs_details",
            "matched_capability": None,
            "confidence": "low",
            "title": "Нужно уточнить тип автоматизации",
            "summary": "В запросе есть признаки нескольких разных процессов. Не буду выбирать сценарий наугад.",
            "available_now": False,
            "questions": [
                "Что именно нужно автоматизировать: " + "; ".join(alternatives) + "?",
                "Какой сервис является источником данных?",
                "Какой результат должен получить сотрудник?"
            ],
            "config": None,
            "notice": "После уточнения TaskPilot повторно проверит запрос по реестру доступных возможностей."
        }

    capability = CAPABILITIES[matched_id]
    confidence = "high" if best_score >= 20 and (len(ranked) == 1 or best_score - ranked[1][0] >= 5) else "medium"
    available = capability["status"] == "available"
    if not available:
        return {
            "planner": "rules_v2",
            "status": "planned",
            "matched_capability": matched_id,
            "matched_keywords": matched_keywords,
            "confidence": confidence,
            "title": capability["title"],
            "summary": "Запрос похож на эту задачу. Такой тип решения предусмотрен в каталоге, но его исполнитель и подключения ещё не реализованы.",
            "available_now": False,
            "questions": [
                "В каком сервисе или источнике находятся нужные данные?",
                "Какое событие или изменение нужно отслеживать?",
                "Куда и кому отправлять результат?"
            ],
            "config": None,
            "notice": "Планирование не означает, что автоматизация уже доступна для запуска."
        }

    if matched_id == "webhook_notifications":
        return {
            "planner": "rules_v2",
            "status": "ready",
            "matched_capability": matched_id,
            "matched_keywords": matched_keywords,
            "confidence": confidence,
            "title": capability["title"],
            "summary": "TaskPilot может принимать события из CRM, форм и других сервисов через защищённый webhook и отправлять их в Telegram компании.",
            "available_now": True,
            "draft_available": False,
            "questions": [
                "Подключи личный Telegram-чат компании в разделе интеграций.",
                "Создай webhook, скопируй адрес и секретный ключ в настройках CRM или формы.",
                "Отправляй JSON-события методом POST и используй Idempotency-Key для защиты от повторов."
            ],
            "config": None,
            "notice": "Секрет показывается только один раз. Не публикуй его и не вставляй в открытые ссылки."
        }
    interval = _interval_minutes(clean)
    config = {
        "task_type": "telegram_reminder",
        "name": clean[:77] + ("..." if len(clean) > 80 else ""),
        "message": clean[:1500],
        "interval_minutes": interval or 1440,
    }
    questions = []
    if interval is None:
        questions.append("Как часто повторять напоминание? Сейчас в черновике установлено один раз в сутки.")
    questions.append("Перед активацией привяжи Telegram-чат компании и проверь тестовую доставку.")
    return {
        "planner": "rules_v2",
        "status": "ready",
        "matched_capability": matched_id,
        "matched_keywords": matched_keywords,
        "confidence": confidence,
        "title": capability["title"],
        "summary": "Подходящий тип автоматизации найден. Подготовлен черновик конфигурации регулярного напоминания.",
        "available_now": True,
        "draft_available": True,
        "questions": questions,
        "config": config,
        "notice": "Черновик можно сохранить в рабочем пространстве. После сохранения подключи Telegram компании и нажми «Запустить». До активации уведомления не отправляются."
    }
