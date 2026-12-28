"""Workspace-scoped execution for the two outbound integration actions."""
from __future__ import annotations

import json
import re
import sqlite3
from urllib.parse import unquote, urlsplit

from integration_connections import decrypt_connection_secrets
from outbound_http import post_json
from outbound_smtp import send_email


def _safe_api_url(base_url: str, path: str) -> str:
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise ValueError("Путь внешнего API некорректен.")
    if any(ord(ch) < 32 or ch in "\\?#" for ch in path):
        raise ValueError("Путь внешнего API содержит запрещённые символы.")
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("Разрешён только относительный путь API без query и fragment.")
    decoded = unquote(parsed.path)
    if (any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded)
            or any(part in {".", ".."} for part in decoded.split("/"))
            or "\\" in decoded):
        raise ValueError("Путь API содержит запрещённый сегмент.")
    clean_path = parsed.path.lstrip("/")
    if not clean_path:
        raise ValueError("Укажи путь конечной точки API.")
    return base_url.rstrip("/") + "/" + clean_path


def execute_workspace_integration_action(
    conn: sqlite3.Connection,
    workspace_id: str,
    action: dict,
    payload: dict,
    *,
    dry_run: bool,
    render,
    encryption_key=None,
    email_sender=send_email,
    http_sender=post_json,
    idempotency_key: str | None = None,
) -> dict:
    action_type = action.get("type")
    connection_id = action.get("connection_id")
    expected_provider = {"email_send": "smtp", "http_request": "http_bearer"}.get(action_type)
    if not expected_provider or not isinstance(connection_id, str) or not connection_id:
        raise ValueError("Некорректная конфигурация внешнего действия.")
    row = conn.execute(
        """SELECT provider, config_json, status FROM workspace_integrations
           WHERE id=? AND workspace_id=?""",
        (connection_id, workspace_id),
    ).fetchone()
    if not row or row["status"] == "disabled":
        raise ValueError("Подключение не найдено в этом рабочем пространстве.")
    if row["provider"] != expected_provider:
        raise ValueError("Тип подключения не соответствует действию.")
    config = json.loads(row["config_json"])

    if action_type == "email_send":
        recipients = [part.strip() for part in re.split(r"[,;]", action["recipients"]) if part.strip()]
        if not 1 <= len(recipients) <= 10:
            raise ValueError("Укажи от 1 до 10 адресов получателей.")
        subject = render(action["subject"], payload)
        body = render(action["body"], payload)
        if not subject.strip() or len(subject) > 200 or not body.strip() or len(body) > 12000:
            raise ValueError("Тема или текст письма пусты либо превышают допустимый размер.")
        if dry_run:
            return {"type": action_type, "status": "would_send", "recipients": len(recipients)}
    else:
        target_url = _safe_api_url(config["base_url"], action["path"])
        if dry_run:
            return {"type": action_type, "status": "would_send", "target": urlsplit(target_url).hostname}

    secrets_map = decrypt_connection_secrets(
        conn, workspace_id, connection_id, encryption_key=encryption_key
    )
    if not secrets_map:
        raise RuntimeError("Не удалось получить секреты подключения.")

    if action_type == "email_send":
        result = email_sender(
            host=config["host"], port=config["port"], sender_email=config["sender_email"],
            username=secrets_map["username"], password=secrets_map["password"],
            recipients=recipients, subject=subject, body=body, use_tls=config["use_tls"],
        )
    else:
        result = http_sender(
            target_url, payload, secrets_map["token"],
            **({"idempotency_key": idempotency_key} if idempotency_key else {}),
        )
    return {"type": action_type, **result}
