"""SMTP delivery for account-security messages; requires explicit server-side configuration."""
from __future__ import annotations

import os
import smtplib
import socket
import ssl
from email.message import EmailMessage
from ipaddress import ip_address


def _validate_public_host(host: str) -> list[str]:
    if not host or len(host) > 253 or host.lower() in {"localhost", "localhost.localdomain"}:
        raise RuntimeError("Auth email SMTP host is not configured safely.")
    try:
        records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise RuntimeError("Auth email SMTP host could not be resolved.") from exc
    addresses = sorted({item[4][0] for item in records})
    if not addresses:
        raise RuntimeError("Auth email SMTP host has no address records.")
    for raw in addresses:
        ip = ip_address(raw)
        if not ip.is_global:
            raise RuntimeError("Auth email SMTP host resolves to a non-public address.")
    return addresses


def send_account_email(recipient: str, subject: str, body: str) -> None:
    host = os.getenv("TASKPILOT_AUTH_SMTP_HOST", "").strip()
    username = os.getenv("TASKPILOT_AUTH_SMTP_USER", "")
    password = os.getenv("TASKPILOT_AUTH_SMTP_PASSWORD", "")
    sender = os.getenv("TASKPILOT_AUTH_EMAIL_FROM", "").strip()
    port_text = os.getenv("TASKPILOT_AUTH_SMTP_PORT", "587")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise RuntimeError("Auth email SMTP port is invalid.") from exc
    if not host or not username or not password or not sender or port not in (465, 587):
        raise RuntimeError("Account email is unavailable: configure TASKPILOT_AUTH_SMTP_HOST/PORT/USER/PASSWORD and TASKPILOT_AUTH_EMAIL_FROM.")
    addresses = _validate_public_host(host)
    # Pin the TCP destination to a validated public DNS answer while retaining TLS hostname verification.
    address = addresses[0]
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject[:180]
    message.set_content(body[:8000])
    context = ssl.create_default_context()
    if port == 465:
        class PinnedSMTPSSL(smtplib.SMTP_SSL):
            def _get_socket(self, _host, _port, timeout):
                raw = socket.create_connection((address, port), timeout)
                return context.wrap_socket(raw, server_hostname=host)
        with PinnedSMTPSSL(timeout=8, context=context) as server:
            server.connect(host, port)
            server.login(username, password)
            server.send_message(message)
    else:
        class PinnedSMTP(smtplib.SMTP):
            def _get_socket(self, _host, _port, timeout):
                return socket.create_connection((address, port), timeout)
        with PinnedSMTP(timeout=8) as server:
            server.connect(host, port)
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            server.send_message(message)
