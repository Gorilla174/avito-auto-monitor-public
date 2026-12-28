"""Pinned-IP HTTPS transport for tightly bounded outbound API calls.

Only POST JSON requests are supported. Redirects are rejected (callers must
configure the final HTTPS endpoint directly), TLS certificate/hostname checks
remain enabled, and DNS answers are validated immediately before connecting.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
from typing import Any
from urllib.parse import urlsplit

from outbound_network import UnsafeDestination, validate_https_target


MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
CONNECT_TIMEOUT_SECONDS = 5


class OutboundRequestError(RuntimeError):
    """Safe, non-secret-bearing error from outbound API execution."""


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, pinned_ip: str, **kwargs: Any):
        super().__init__(host=host, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        raw = socket.create_connection(
            (self._pinned_ip, self.port), self.timeout, self.source_address
        )
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def post_json(
    url: str,
    payload: dict[str, Any],
    bearer_token: str,
    *,
    idempotency_key: str | None = None,
    resolver=None,
    connection_factory=None,
) -> dict[str, Any]:
    """POST bounded JSON to a public HTTPS host using a DNS-pinned TLS socket.

    Redirects are intentionally not followed. Any 3xx is returned as a safe
    error, preventing a redirect from changing the destination or leaking
    Authorization credentials to another host.
    """
    if not isinstance(payload, dict):
        raise OutboundRequestError("Тело запроса должно быть JSON-объектом.")
    if not isinstance(bearer_token, str) or not bearer_token or len(bearer_token) > 4096:
        raise OutboundRequestError("Не настроен токен внешнего API.")
    if idempotency_key is not None and (
        not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 200
        or any(ord(ch) < 33 or ord(ch) > 126 for ch in idempotency_key)
    ):
        raise OutboundRequestError("Некорректный ключ идемпотентности.")
    try:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise OutboundRequestError("Не удалось подготовить JSON-запрос.") from exc
    if len(body) > MAX_REQUEST_BYTES:
        raise OutboundRequestError("Размер запроса превышает допустимый лимит.")

    try:
        target = validate_https_target(url, resolver=resolver)
    except UnsafeDestination as exc:
        raise OutboundRequestError(str(exc)) from exc

    parsed = urlsplit(url)
    path = parsed.path or "/"
    factory = connection_factory or _PinnedHTTPSConnection
    connection = factory(
        target.hostname,
        target.addresses[0],
        timeout=CONNECT_TIMEOUT_SECONDS,
        context=ssl.create_default_context(),
    )
    try:
        connection.request(
            "POST", path, body=body,
            headers={
                "Authorization": "Bearer " + bearer_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "TaskPilot/1.0",
                "Connection": "close",
                **({"Idempotency-Key": idempotency_key} if idempotency_key else {}),
            },
        )
        response = connection.getresponse()
        if 300 <= response.status < 400:
            raise OutboundRequestError("Внешний API вернул перенаправление. Укажи конечный HTTPS-адрес.")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise OutboundRequestError("Ответ внешнего API превышает допустимый лимит.")
        if response.status < 200 or response.status >= 300:
            raise OutboundRequestError(f"Внешний API вернул HTTP {response.status}.")
        content_type = response.getheader("Content-Type", "")
        if "application/json" not in content_type.lower():
            return {"status": response.status, "content_type": content_type, "body": raw[:2000].decode("utf-8", "replace")}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise OutboundRequestError("Внешний API вернул некорректный JSON.")
        return {"status": response.status, "data": data}
    except OutboundRequestError:
        raise
    except (OSError, ssl.SSLError, http.client.HTTPException, TimeoutError) as exc:
        # Do not include exception text: providers sometimes echo sensitive headers/URLs.
        raise OutboundRequestError("Не удалось безопасно выполнить запрос к внешнему API.") from exc
    finally:
        connection.close()
