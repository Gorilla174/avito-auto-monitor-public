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
    match = re.search(r"(?:кажд(?:ые|ый|ую)|через|раз в)\s*(\d{1,5})\s*(минут\w*|мин\.?|час\w*|дн\w*|сут\w*)", text, re.IGNORECASE)
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if unit.startswith(("мин",)):
        minutes = amount
    elif unit.startswith("час"):
        minutes = amount * 60
    else:
        minutes = amount * 1440
    return minutes if 15 <= minutes <= 43200 else None

def build_plan(request: str) -> dict[str, Any]:
    """Match a request to a registered capability and return a safe draft."""
    clean = " ".join(request.strip().split())
    normalized = clean.casefold().replace("ё", "е")
    matched_id = None
    for capability_id, capability in CAPABILITIES.items():
        if any(keyword.replace("ё", "е") in normalized for keyword in capability["keywords"]):
            matched_id = capability_id
            break

    if not matched_id:
        return {
            "planner": "rules_v1",
            "status": "needs_details",
            "matched_capability": None,
            "title": "Нужно уточнить задачу",
            "summary": "Пока не удалось уверенно сопоставить запрос с зарегистрированным типом автоматизации.",
            "available_now": False,
            "questions": [
                "Какой результат должна получать компания?",
                "Откуда TaskPilot должен брать данные?",
                "Как часто или при каком событии нужно выполнять действие?"
            ],
            "config": None,
            "notice": "Это предварительный разбор по правилам, а не ответ языковой модели."
        }

    capability = CAPABILITIES[matched_id]
    available = capability["status"] == "available"
    if not available:
        return {
            "planner": "rules_v1",
            "status": "planned",
            "matched_capability": matched_id,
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
            "planner": "rules_v1",
            "status": "ready",
            "matched_capability": matched_id,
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
    questions.append("Уведомления клиентских автоматизаций пока не подключены к Telegram. Перед запуском потребуется безопасно привязать канал компании.")
    return {
        "planner": "rules_v1",
        "status": "ready",
        "matched_capability": matched_id,
        "title": capability["title"],
        "summary": "Подходящий тип автоматизации найден. Подготовлен черновик конфигурации регулярного напоминания.",
        "available_now": True,
        "draft_available": True,
        "questions": questions,
        "config": config,
        "notice": "Черновик можно сохранить в рабочем пространстве. После сохранения подключи Telegram компании и нажми «Запустить». До активации уведомления не отправляются."
    }
