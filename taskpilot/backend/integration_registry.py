"""Finite integration registry and safe action dispatch for TaskPilot workflows."""
from __future__ import annotations

from typing import Any, Callable

TRIGGER_REGISTRY: dict[str, dict[str, Any]] = {
    "manual": {"title": "Ручной запуск", "provider": "core", "available": True},
    "webhook": {"title": "Входящий webhook", "provider": "webhook", "available": True},
    "schedule": {"title": "Расписание", "provider": "scheduler", "available": True},
}

ACTION_REGISTRY: dict[str, dict[str, Any]] = {
    "telegram_message": {
        "title": "Отправить сообщение в Telegram",
        "provider": "telegram",
        "available": True,
        "fields": {"message": {"type": "string", "required": True, "max_length": 1000}},
    },
    "log": {
        "title": "Записать событие в журнал",
        "provider": "core",
        "available": True,
        "fields": {"message": {"type": "string", "required": False, "max_length": 500}},
    },
    "email_send": {
        "title": "Отправить электронное письмо",
        "provider": "email",
        "available": True,
        "fields": {
            "connection_id": {"type": "string", "required": True, "max_length": 64},
            "recipients": {"type": "string", "required": True, "max_length": 2000},
            "subject": {"type": "string", "required": True, "max_length": 200},
            "body": {"type": "string", "required": True, "max_length": 12000},
        },
    },
    "http_request": {
        "title": "Вызвать внешний HTTPS API",
        "provider": "http",
        "available": True,
        "fields": {
            "connection_id": {"type": "string", "required": True, "max_length": 64},
            "path": {"type": "string", "required": True, "max_length": 1024},
        },
    },
}


def public_registry() -> dict[str, list[dict[str, Any]]]:
    """Return UI-safe capability metadata; never expose secrets or executors."""
    return {
        "triggers": [
            {"type": key, **value} for key, value in TRIGGER_REGISTRY.items()
        ],
        "actions": [
            {"type": key, **value} for key, value in ACTION_REGISTRY.items()
        ],
    }


def validate_registered_action(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict) or not isinstance(item.get("type"), str):
        raise ValueError("Некорректное действие.")
    action_type = item["type"]
    definition = ACTION_REGISTRY.get(action_type)
    if not definition or not definition["available"]:
        raise ValueError("Действие не зарегистрировано или пока недоступно.")
    allowed = {"type", *definition.get("fields", {}).keys()}
    if set(item) - allowed:
        raise ValueError("Действие содержит неизвестные параметры.")
    normalized: dict[str, Any] = {"type": action_type}
    for field, spec in definition.get("fields", {}).items():
        value = item.get(field, "")
        if not isinstance(value, str):
            raise ValueError("Параметр действия должен быть текстом.")
        if spec.get("required") and not 1 <= len(value) <= spec["max_length"]:
            raise ValueError("Обязательный текст действия имеет недопустимую длину.")
        normalized[field] = value[:spec["max_length"]]
    return normalized


def execute_registered_action(
    action: dict[str, Any],
    payload: dict[str, Any],
    *,
    dry_run: bool,
    destination: str | None,
    render: Callable[[str, dict[str, Any]], str],
    send_telegram: Callable[[str, str], None],
    execute_integration: Callable[[dict[str, Any], dict[str, Any], bool], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one validated action using injected provider capabilities."""
    action_type = action["type"]
    if action_type == "log":
        return {"type": "log", "status": "recorded", "message": action.get("message", "")}
    if action_type == "telegram_message":
        message = render(action["message"], payload)
        if dry_run:
            return {"type": action_type, "status": "would_send", "message": message}
        if not destination:
            raise RuntimeError("Telegram компании не подключён")
        send_telegram(destination, message)
        return {"type": action_type, "status": "sent"}
    if action_type in {"email_send", "http_request"}:
        if execute_integration is None:
            raise RuntimeError("Для внешнего подключения отсутствует исполнитель")
        return execute_integration(action, payload, dry_run)
    raise RuntimeError("Для действия отсутствует исполнитель")
