"""Brevo transactional email delivery over HTTPS for account-security messages."""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import ssl
from email.utils import parseaddr
from ipaddress import ip_address
from typing import Callable


BREVO_HOST = "api.brevo.com"
BREVO_PATH = "/v3/smtp/email"
MAX_RESPONSE_BYTES = 64 * 1024
MAX_BODY_CHARS = 8000


class AuthEmailError(RuntimeError):
    """Safe, user-facing account-email delivery error."""


def _resolve_public_addresses(host: str = BREVO_HOST) -> list[str]:
    if host != BREVO_HOST:
        raise AuthEmailError("Account email provider host is not allowed.")
    try:
        records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise AuthEmailError("Account email provider could not be resolved.") from exc
    addresses = sorted({item[4][0] for item in records})
    if not addresses:
        raise AuthEmailError("Account email provider has no address records.")
    for raw in addresses:
        try:
            address = ip_address(raw)
        except ValueError as exc:
            raise AuthEmailError("Account email provider returned an invalid address.") from exc
        if not address.is_global:
            raise AuthEmailError("Account email provider resolved to a non-public address.")
    return addresses


def _valid_email(value: str) -> bool:
    if not value or len(value) > 254 or any(ch in value for ch in "\r\n"):
        return False
    _name, address = parseaddr(value)
    return bool(
        address == value.strip()
        and re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", address)
    )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a validated DNS address while verifying TLS for api.brevo.com."""

    def __init__(self, host: str, address: str, *, timeout: float, context: ssl.SSLContext):
        super().__init__(host, 443, timeout=timeout, context=context)
        self._pinned_address = address

    def connect(self) -> None:
        raw = socket.create_connection(
            (self._pinned_address, 443), self.timeout, self.source_address
        )
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def send_account_email(recipient: str, subject: str, body: str) -> None:
    """Send one verification/reset email; credentials are read only from env."""
    api_key = os.getenv("TASKPILOT_BREVO_API_KEY", "").strip()
    sender = os.getenv("TASKPILOT_AUTH_EMAIL_FROM", "").strip()
    sender_name = os.getenv("TASKPILOT_AUTH_EMAIL_FROM_NAME", "TaskPilot AI").strip()

    if not api_key or len(api_key) > 512 or any(ch in api_key for ch in "\r\n"):
        raise AuthEmailError("Account email is unavailable: configure TASKPILOT_BREVO_API_KEY.")
    if not _valid_email(sender):
        raise AuthEmailError("Account email is unavailable: configure a verified TASKPILOT_AUTH_EMAIL_FROM.")
    if not _valid_email(recipient):
        raise AuthEmailError("Account email recipient is invalid.")
    if not subject or len(subject) > 180 or any(ch in subject for ch in "\r\n"):
        raise AuthEmailError("Account email subject is invalid.")
    if not isinstance(body, str) or not body or len(body) > MAX_BODY_CHARS:
        raise AuthEmailError("Account email body is invalid.")
    if not sender_name or len(sender_name) > 80 or any(ch in sender_name for ch in "\r\n"):
        raise AuthEmailError("Account email sender name is invalid.")

    address = _resolve_public_addresses()[0]
    payload = json.dumps({
        "sender": {"name": sender_name, "email": sender},
        "to": [{"email": recipient}],
        "subject": subject,
        "textContent": body,
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    context = ssl.create_default_context()
    connection = _PinnedHTTPSConnection(BREVO_HOST, address, timeout=10, context=context)
    try:
        connection.request(
            "POST",
            BREVO_PATH,
            body=payload,
            headers={
                "accept": "application/json",
                "content-type": "application/json",
                "api-key": api_key,
                "content-length": str(len(payload)),
                "connection": "close",
            },
        )
        response = connection.getresponse()
        response_body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(response_body) > MAX_RESPONSE_BYTES:
            raise AuthEmailError("Account email provider returned an oversized response.")
        if response.status not in (200, 201):
            # Do not expose provider response text, request details, or credentials.
            raise AuthEmailError(f"Account email provider rejected the message (HTTP {response.status}).")
        try:
            result = json.loads(response_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthEmailError("Account email provider returned an invalid response.") from exc
        if not isinstance(result, dict) or not isinstance(result.get("messageId"), str):
            raise AuthEmailError("Account email provider did not confirm message acceptance.")
    except AuthEmailError:
        raise
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        raise AuthEmailError("Account email provider could not be reached securely.") from exc
    finally:
        connection.close()
