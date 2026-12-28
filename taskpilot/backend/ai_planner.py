"""Optional OpenRouter-backed natural-language planner.

The model may classify intent and ask questions, but it cannot create handlers,
execute code, choose arbitrary integrations, or override server capability status.
Without credentials or on provider failure the deterministic planner remains active.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any

from workflow_planner import CAPABILITIES, build_plan

API_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL_DEFAULT = "openrouter/free"
REQUEST_TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 16_000

SYSTEM_PROMPT = """Ты — помощник TaskPilot AI для проектирования автоматизаций бизнеса.
Определи основную задачу пользователя только среди переданного реестра capability_id.
Не выдумывай интеграции и не обещай функции со статусом planned.
Если данных недостаточно или запрос неоднозначен, верни capability_id=null и задай
до трёх коротких уточняющих вопросов.
Для telegram_reminder извлеки интервал в минутах только если он явно задан.
Не создавай код, SQL, команды, URL, токены или секреты. Верни только JSON по схеме."""

CAPABILITY_IDS = tuple(CAPABILITIES.keys())
PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "capability_id": {"type": ["string", "null"], "enum": [*CAPABILITY_IDS, None]},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "summary": {"type": "string"},
        "questions": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        "interval_minutes": {"type": ["integer", "null"]},
    },
    "required": ["capability_id", "confidence", "summary", "questions", "interval_minutes"],
}


def llm_is_configured() -> bool:
    return bool(os.getenv("TASKPILOT_LLM_API_KEY", "").strip())


def llm_model_name() -> str:
    value = os.getenv("TASKPILOT_LLM_MODEL", MODEL_DEFAULT).strip()
    return value[:120] if value else MODEL_DEFAULT


def _normalise_result(raw: dict[str, Any], request: str) -> dict[str, Any]:
    capability_id = raw.get("capability_id")
    if capability_id is None:
        questions = [str(item).strip()[:300] for item in raw.get("questions", []) if str(item).strip()][:3]
        return {
            "planner": "llm_openrouter",
            "status": "needs_details",
            "matched_capability": None,
            "confidence": raw.get("confidence") if raw.get("confidence") in {"low", "medium", "high"} else "low",
            "title": "Нужно уточнить задачу",
            "summary": str(raw.get("summary", "")).strip()[:1200] or "ИИ не смог однозначно определить тип автоматизации.",
            "available_now": False,
            "questions": questions or [
                "Какой результат должна получать компания?",
                "Из какого сервиса или источника брать данные?",
                "Что должно запускать процесс и куда отправлять результат?"
            ],
            "config": None,
            "notice": "ИИ запросил уточнения. Никакие автоматизации не созданы и не запущены."
        }
    if capability_id not in CAPABILITIES:
        result = build_plan(request)
        result["planner"] = "rules_fallback"
        result["notice"] = "ИИ вернул неизвестный тип задачи. Использован безопасный разбор по правилам."
        return result

    capability = CAPABILITIES[capability_id]
    questions = [str(item).strip()[:300] for item in raw.get("questions", []) if str(item).strip()][:3]
    confidence = raw.get("confidence")
    if confidence not in {"low", "medium", "high"}:
        confidence = "low"
    summary = str(raw.get("summary", "")).strip()[:1200]
    if not summary:
        summary = "Задача классифицирована ИИ и проверена по реестру TaskPilot."

    if capability["status"] != "available":
        return {
            "planner": "llm_openrouter",
            "status": "planned",
            "matched_capability": capability_id,
            "matched_keywords": [],
            "confidence": confidence,
            "title": capability["title"],
            "summary": summary,
            "available_now": False,
            "questions": questions or [
                "Из какого сервиса брать данные?",
                "Какое событие или изменение отслеживать?",
                "Куда отправлять результат?"
            ],
            "config": None,
            "notice": "ИИ предложил тип задачи, но исполнитель ещё не реализован. Запуск недоступен."
        }

    if capability_id == "webhook_notifications":
        return {
            "planner": "llm_openrouter",
            "status": "ready",
            "matched_capability": capability_id,
            "matched_keywords": [],
            "confidence": confidence,
            "title": capability["title"],
            "summary": summary,
            "available_now": True,
            "draft_available": False,
            "questions": questions or [
                "Подключи Telegram компании.",
                "Создай webhook и добавь его URL и секрет в CRM.",
                "Отправляй JSON-события методом POST."
            ],
            "config": None,
            "notice": "ИИ не создаёт подключения и не запускает интеграции автоматически."
        }

    if capability_id == "telegram_reminder":
        interval = raw.get("interval_minutes")
        if not isinstance(interval, int) or isinstance(interval, bool) or not 15 <= interval <= 43200:
            interval = 1440
            questions = (questions + ["Как часто повторять напоминание? В черновике указан интервал 24 часа."])[:3]
        config = {
            "task_type": "telegram_reminder",
            "name": request.strip()[:77] + ("..." if len(request.strip()) > 80 else ""),
            "message": request.strip()[:1500],
            "interval_minutes": interval,
        }
        return {
            "planner": "llm_openrouter",
            "status": "ready",
            "matched_capability": capability_id,
            "matched_keywords": [],
            "confidence": confidence,
            "title": capability["title"],
            "summary": summary,
            "available_now": True,
            "draft_available": True,
            "questions": questions,
            "config": config,
            "notice": "ИИ подготовил только черновик. Перед активацией проверь текст, интервал и Telegram компании."
        }

    result = build_plan(request)
    result["planner"] = "rules_fallback"
    result["notice"] = "Для этой доступной возможности пока нет безопасного шаблона конфигурации. Использован стандартный разбор."
    return result


def build_ai_plan(request: str) -> dict[str, Any]:
    """Use OpenRouter when configured; never fail the planning endpoint."""
    api_key = os.getenv("TASKPILOT_LLM_API_KEY", "").strip()
    if not api_key:
        return build_plan(request)

    model = llm_model_name()
    body = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 700,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({
                "request": request[:2000],
                "capabilities": [
                    {"id": key, "title": value["title"], "status": value["status"]}
                    for key, value in CAPABILITIES.items()
                ]
            }, ensure_ascii=False)},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "taskpilot_plan",
                "strict": True,
                "schema": PLAN_SCHEMA,
            },
        },
    }
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=encoded,
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "HTTP-Referer": "https://taskpilot-ai.fadehost.app",
            "X-Title": "TaskPilot AI",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
        if len(payload) > MAX_RESPONSE_BYTES:
            raise ValueError("LLM response is too large")
        decoded = json.loads(payload.decode("utf-8"))
        content = decoded["choices"][0]["message"]["content"]
        if not isinstance(content, str) or len(content) > 8000:
            raise ValueError("LLM returned an invalid response")
        raw = json.loads(content)
        if not isinstance(raw, dict):
            raise ValueError("LLM response must be an object")
        return _normalise_result(raw, request)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, IndexError, json.JSONDecodeError):
        fallback = build_plan(request)
        fallback["planner"] = "rules_fallback"
        fallback["notice"] = "ИИ-провайдер временно недоступен или вернул некорректный ответ. Использован безопасный разбор по правилам."
        return fallback
