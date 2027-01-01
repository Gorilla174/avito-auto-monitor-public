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


PROVIDERS = {
    "openrouter": {
        "label": "OpenRouter",
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "key_env": "TASKPILOT_LLM_API_KEY",
        "model_env": "TASKPILOT_LLM_MODEL",
        "default_model": "openrouter/free",
    },
    "openai": {
        "label": "OpenAI",
        "url": "https://api.openai.com/v1/chat/completions",
        "key_env": "TASKPILOT_OPENAI_API_KEY",
        "model_env": "TASKPILOT_OPENAI_MODEL",
        "default_model": "gpt-4o-mini",
    },
}


def configured_providers() -> list[dict[str, str]]:
    """Return configured providers in the administrator-defined failover order."""
    order = [item.strip().lower() for item in os.getenv(
        "TASKPILOT_LLM_PROVIDER_ORDER", "openrouter,openai"
    ).split(",") if item.strip()]
    result = []
    seen = set()
    for provider_id in order:
        config = PROVIDERS.get(provider_id)
        if not config or provider_id in seen:
            continue
        key = os.getenv(config["key_env"], "").strip()
        if not key:
            continue
        model = os.getenv(config["model_env"], config["default_model"]).strip()
        result.append({
            "id": provider_id,
            "label": config["label"],
            "url": config["url"],
            "api_key": key,
            "model": (model or config["default_model"])[:120],
        })
        seen.add(provider_id)
    return result


def llm_is_configured() -> bool:
    return bool(configured_providers())


def llm_model_name() -> str:
    providers = configured_providers()
    return providers[0]["model"] if providers else MODEL_DEFAULT


def llm_provider_status() -> dict[str, Any]:
    providers = configured_providers()
    return {
        "configured": bool(providers),
        "provider": providers[0]["label"] if providers else "rules_fallback",
        "model": providers[0]["model"] if providers else None,
        "fallback_providers": [item["label"] for item in providers[1:]],
        "mode": "llm" if providers else "rules",
    }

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
            return {
                "planner": "llm_openrouter",
                "status": "needs_details",
                "matched_capability": capability_id,
                "matched_keywords": [],
                "confidence": confidence,
                "title": capability["title"],
                "summary": summary,
                "available_now": False,
                "draft_available": False,
                "questions": (questions + ["Как часто повторять напоминание? Укажи интервал от 15 минут до 30 дней."])[:3],
                "config": None,
                "notice": "Интервал не указан или выходит за допустимые пределы. Черновик не создан, пока частота не уточнена."
            }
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


def _request_provider(provider: dict[str, str], request: str) -> dict[str, Any]:
    body = {
        "model": provider["model"],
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
    headers = {
        "Authorization": "Bearer " + provider["api_key"],
        "Content-Type": "application/json",
    }
    if provider["id"] == "openrouter":
        headers["HTTP-Referer"] = "https://taskpilot-ai.fadehost.app"
        headers["X-Title"] = "TaskPilot AI"
    req = urllib.request.Request(provider["url"], data=encoded, headers=headers, method="POST")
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
    result = _normalise_result(raw, request)
    result["planner"] = "llm_" + provider["id"]
    usage = decoded.get("usage") if isinstance(decoded.get("usage"), dict) else {}
    prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
    total_tokens = usage.get("total_tokens")
    if not isinstance(total_tokens, int) and isinstance(prompt_tokens, int) and isinstance(completion_tokens, int):
        total_tokens = prompt_tokens + completion_tokens
    reported_cost = usage.get("cost", decoded.get("cost"))
    try:
        reported_cost = float(reported_cost) if reported_cost is not None else None
        if reported_cost is not None and (reported_cost < 0 or reported_cost > 1000):
            reported_cost = None
    except (TypeError, ValueError):
        reported_cost = None
    result["usage"] = {
        "provider": provider["id"],
        "model": provider["model"],
        "input_tokens": prompt_tokens if isinstance(prompt_tokens, int) and prompt_tokens >= 0 else None,
        "output_tokens": completion_tokens if isinstance(completion_tokens, int) and completion_tokens >= 0 else None,
        "total_tokens": total_tokens if isinstance(total_tokens, int) and total_tokens >= 0 else None,
        "cost_usd": reported_cost,
    }
    return result


def build_ai_plan(request: str) -> dict[str, Any]:
    """Try configured providers in order, then use the deterministic local planner."""
    providers = configured_providers()
    if not providers:
        return build_plan(request)

    failures = []
    for provider in providers:
        try:
            result = _request_provider(provider, request)
            result["provider_used"] = provider["label"]
            if failures:
                result["notice"] = (
                    "Основной ИИ-провайдер был недоступен; сработал резервный провайдер. "
                    + str(result.get("notice", ""))
                ).strip()
            return result
        except (
            urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError,
            ValueError, KeyError, TypeError, IndexError, json.JSONDecodeError
        ) as exc:
            failures.append(type(exc).__name__)

    fallback = build_plan(request)
    fallback["planner"] = "rules_fallback"
    fallback["notice"] = (
        "Все настроенные ИИ-провайдеры временно недоступны. "
        "Использован безопасный локальный разбор по правилам."
    )
    return fallback
