"""Tenant-scoped encrypted integration connection storage.

Secrets are encrypted at rest with Fernet. The encryption key must be supplied
through TASKPILOT_ENCRYPTION_KEY and must never be stored in the database.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken


PROVIDERS: dict[str, dict[str, Any]] = {
    "smtp": {
        "title": "Почта (SMTP)",
        "config_fields": {"host", "port", "sender_email", "use_tls"},
        "secret_fields": {"username", "password"},
    },
    "http_bearer": {
        "title": "Внешний HTTPS API (Bearer)",
        "config_fields": {"base_url"},
        "secret_fields": {"token"},
    },
}
NAME_RE = re.compile(r"^[^\x00-\x1f]{2,80}$")
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DNS_NAME_RE = re.compile(r"^(?=.{1,253}$)" + DNS_LABEL + r"(?:\." + DNS_LABEL + r")+$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fernet(key: str | bytes | None = None) -> Fernet:
    raw = key if key is not None else os.getenv("TASKPILOT_ENCRYPTION_KEY", "")
    if isinstance(raw, str):
        try:
            raw = raw.encode("ascii", "strict")
        except UnicodeEncodeError as exc:
            raise RuntimeError("TASKPILOT_ENCRYPTION_KEY имеет неверный формат Fernet.") from exc
    if not raw:
        raise RuntimeError(
            "Не задан TASKPILOT_ENCRYPTION_KEY. Создай Fernet-ключ и добавь его в переменные окружения."
        )
    try:
        return Fernet(raw)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("TASKPILOT_ENCRYPTION_KEY имеет неверный формат Fernet.") from exc


def generate_encryption_key() -> str:
    """Utility for local provisioning; the returned key must be kept outside the repo."""
    return Fernet.generate_key().decode("ascii")


def init_connection_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS workspace_integrations (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            provider TEXT NOT NULL,
            name TEXT NOT NULL,
            config_json TEXT NOT NULL,
            secret_ciphertext BLOB NOT NULL,
            status TEXT NOT NULL DEFAULT 'configured'
                CHECK(status IN ('configured','connected','error','disabled')),
            created_by TEXT NOT NULL REFERENCES auth_users(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_test_at TEXT,
            last_error TEXT,
            UNIQUE(workspace_id, provider, name)
        );
        CREATE INDEX IF NOT EXISTS workspace_integrations_scope_idx
            ON workspace_integrations(workspace_id, created_at DESC);
    """)
    conn.commit()


def _normalise(
    provider: str, name: str, config: dict[str, Any], secrets_map: dict[str, Any]
) -> tuple[str, dict[str, Any], dict[str, str]]:
    if provider not in PROVIDERS:
        raise ValueError("Этот тип подключения пока не поддерживается.")
    clean_name = name.strip()
    if not NAME_RE.fullmatch(clean_name):
        raise ValueError("Название подключения должно содержать 2–80 символов.")
    if not isinstance(config, dict) or not isinstance(secrets_map, dict):
        raise ValueError("Параметры подключения заданы некорректно.")
    spec = PROVIDERS[provider]
    if set(config) - spec["config_fields"] or set(secrets_map) - spec["secret_fields"]:
        raise ValueError("Переданы неизвестные поля подключения.")
    if set(secrets_map) != spec["secret_fields"]:
        raise ValueError("Не заполнены обязательные секретные поля подключения.")

    clean_config: dict[str, Any] = {}
    clean_secrets: dict[str, str] = {}
    for key, value in secrets_map.items():
        if not isinstance(value, str) or not value.strip() or len(value) > 4096:
            raise ValueError("Секретные поля должны быть непустым текстом до 4096 символов.")
        clean_secrets[key] = value.strip()

    if provider == "smtp":
        host = config.get("host")
        port = config.get("port", 587)
        sender = config.get("sender_email")
        use_tls = config.get("use_tls", True)
        if not isinstance(host, str) or not host.strip() or len(host) > 253:
            raise ValueError("Укажи корректный SMTP-сервер.")
        host = host.strip().rstrip(".").lower()
        if not DNS_NAME_RE.fullmatch(host):
            raise ValueError("SMTP-сервер должен быть корректным публичным доменным именем.")
        try:
            ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            pass
        else:
            raise ValueError("Для SMTP укажи доменное имя сервера, а не IP-адрес.")
        if not isinstance(port, int) or isinstance(port, bool) or port not in (465, 587):
            raise ValueError("Поддерживаются только защищённые SMTP-порты 465 и 587.")
        if (not isinstance(sender, str) or len(sender) > 254 or sender.count("@") != 1
                or any(ord(char) < 33 or ord(char) > 126 for char in sender)):
            raise ValueError("Укажи корректный адрес отправителя.")
        if use_tls is not True:
            raise ValueError("Для SMTP обязательно включение TLS.")
        clean_config = {"host": host, "port": port, "sender_email": sender.strip(), "use_tls": use_tls}
    else:
        raw_url = config.get("base_url")
        if not isinstance(raw_url, str) or len(raw_url) > 2048:
            raise ValueError("Укажи HTTPS-адрес API.")
        parsed = urlsplit(raw_url.strip())
        if (
            parsed.scheme.lower() != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Для API разрешён только HTTPS URL без логина, пароля, query и fragment.")
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address is not None:
            raise ValueError("Для API используй доменное имя; IP-адреса запрещены.")
        hostname = parsed.hostname.rstrip(".").lower()
        if not DNS_NAME_RE.fullmatch(hostname) or hostname in {"localhost", "metadata.google.internal"}:
            raise ValueError("Укажи корректное публичное доменное имя API.")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Некорректный порт API.") from exc
        if port not in (None, 443):
            raise ValueError("Пока разрешён только стандартный HTTPS-порт 443.")
        clean_config = {"base_url": raw_url.strip().rstrip("/")}

    return clean_name, clean_config, clean_secrets


def _public(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "provider": row["provider"],
        "provider_title": PROVIDERS[row["provider"]]["title"],
        "name": row["name"],
        "config": json.loads(row["config_json"]),
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "last_test_at": row["last_test_at"],
        "last_error": row["last_error"],
        "secrets_configured": True,
    }


def list_connections(conn: sqlite3.Connection, workspace_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT * FROM workspace_integrations
           WHERE workspace_id=? ORDER BY created_at DESC""",
        (workspace_id,),
    ).fetchall()
    return [_public(row) for row in rows]


def create_connection(
    conn: sqlite3.Connection, workspace_id: str, user_id: str, provider: str,
    name: str, config: dict[str, Any], secrets_map: dict[str, Any],
    *, encryption_key: str | bytes | None = None, commit: bool = True,
) -> dict[str, Any]:
    clean_name, clean_config, clean_secrets = _normalise(provider, name, config, secrets_map)
    ciphertext = _fernet(encryption_key).encrypt(
        json.dumps(clean_secrets, ensure_ascii=False).encode("utf-8")
    )
    now, connection_id = _now(), str(uuid.uuid4())
    conn.execute(
        """INSERT INTO workspace_integrations
           (id,workspace_id,provider,name,config_json,secret_ciphertext,status,
            created_by,created_at,updated_at)
           VALUES(?,?,?,?,?,?,'configured',?,?,?)""",
        (connection_id, workspace_id, provider, clean_name,
         json.dumps(clean_config, ensure_ascii=False), ciphertext, user_id, now, now),
    )
    if commit:
        conn.commit()
    row = conn.execute(
        "SELECT * FROM workspace_integrations WHERE id=? AND workspace_id=?",
        (connection_id, workspace_id),
    ).fetchone()
    return _public(row)


def update_connection(
    conn: sqlite3.Connection, workspace_id: str, connection_id: str,
    config: dict[str, Any], secrets_map: dict[str, Any] | None = None,
    *, encryption_key: str | bytes | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM workspace_integrations WHERE id=? AND workspace_id=?",
        (connection_id, workspace_id),
    ).fetchone()
    if not row:
        return None
    provider = row["provider"]
    current_config = json.loads(row["config_json"])
    merged_config = {**current_config, **(config or {})}
    if secrets_map is None:
        # Validate config independently while retaining the existing encrypted secret.
        spec = PROVIDERS[provider]
        if set(merged_config) - spec["config_fields"]:
            raise ValueError("Переданы неизвестные поля подключения.")
        _, clean_config, _ = _normalise(
            provider, row["name"], merged_config,
            {key: "placeholder-secret" for key in spec["secret_fields"]},
        )
        ciphertext = row["secret_ciphertext"]
    else:
        _, clean_config, clean_secrets = _normalise(provider, row["name"], merged_config, secrets_map)
        ciphertext = _fernet(encryption_key).encrypt(
            json.dumps(clean_secrets, ensure_ascii=False).encode("utf-8")
        )
    now = _now()
    conn.execute(
        """UPDATE workspace_integrations
           SET config_json=?,secret_ciphertext=?,status='configured',
               updated_at=?,last_error=NULL,last_test_at=NULL
           WHERE id=? AND workspace_id=?""",
        (json.dumps(clean_config, ensure_ascii=False), ciphertext, now, connection_id, workspace_id),
    )
    conn.commit()
    updated = conn.execute(
        "SELECT * FROM workspace_integrations WHERE id=? AND workspace_id=?",
        (connection_id, workspace_id),
    ).fetchone()
    return _public(updated)


def delete_connection(conn: sqlite3.Connection, workspace_id: str, connection_id: str) -> bool:
    cursor = conn.execute(
        "DELETE FROM workspace_integrations WHERE id=? AND workspace_id=?",
        (connection_id, workspace_id),
    )
    conn.commit()
    return cursor.rowcount == 1


def mark_connection_test(
    conn: sqlite3.Connection, workspace_id: str, connection_id: str,
    *, success: bool, error: str | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id FROM workspace_integrations WHERE id=? AND workspace_id=?",
        (connection_id, workspace_id),
    ).fetchone()
    if not row:
        return None
    conn.execute(
        """UPDATE workspace_integrations SET status=?,last_test_at=?,last_error=?,updated_at=?
           WHERE id=? AND workspace_id=?""",
        ("connected" if success else "error", _now(),
         (error or "")[:300] if error else None, _now(), connection_id, workspace_id),
    )
    conn.commit()
    updated = conn.execute(
        "SELECT * FROM workspace_integrations WHERE id=? AND workspace_id=?",
        (connection_id, workspace_id),
    ).fetchone()
    return _public(updated)


def decrypt_connection_secrets(
    conn: sqlite3.Connection, workspace_id: str, connection_id: str,
    *, encryption_key: str | bytes | None = None,
) -> dict[str, str] | None:
    row = conn.execute(
        """SELECT secret_ciphertext FROM workspace_integrations
           WHERE id=? AND workspace_id=?""",
        (connection_id, workspace_id),
    ).fetchone()
    if not row:
        return None
    try:
        plaintext = _fernet(encryption_key).decrypt(row["secret_ciphertext"])
        result = json.loads(plaintext.decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError("Не удалось расшифровать секрет подключения. Проверь ключ шифрования.") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Повреждён формат секретов подключения.")
    return result
