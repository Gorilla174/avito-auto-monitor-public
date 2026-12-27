"""Pinned-IP SMTP delivery with mandatory TLS and strict message limits."""
from __future__ import annotations

import ipaddress
import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any

from outbound_http import CONNECT_TIMEOUT_SECONDS
from outbound_network import UnsafeDestination


MAX_SUBJECT_LENGTH = 200
MAX_BODY_LENGTH = 12000
MAX_RECIPIENTS = 10
SMTP_PORTS = {465, 587}


class SMTPDeliveryError(RuntimeError):
    """Safe SMTP error that never includes credentials or provider response text."""


def _resolve_public(host: str, port: int, resolver=None) -> tuple[str, ...]:
    if not isinstance(host, str) or not host or len(host) > 253:
        raise SMTPDeliveryError("Некорректный SMTP-сервер.")
    if not isinstance(port, int) or isinstance(port, bool) or port not in SMTP_PORTS:
        raise SMTPDeliveryError("Поддерживаются только защищённые SMTP-порты 465 и 587.")
    try:
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise SMTPDeliveryError("Некорректное имя SMTP-сервера.") from exc
    if "." not in host or host in {"localhost", "metadata.google.internal"}:
        raise SMTPDeliveryError("Локальные и служебные SMTP-серверы запрещены.")
    lookup = resolver or socket.getaddrinfo
    try:
        records = lookup(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SMTPDeliveryError("Не удалось проверить DNS SMTP-сервера.") from exc
    addresses = tuple(sorted({r[4][0].split("%", 1)[0] for r in records}))
    if not addresses:
        raise SMTPDeliveryError("SMTP-сервер не имеет DNS-адресов.")
    for value in addresses:
        try:
            ip = ipaddress.ip_address(value)
        except ValueError as exc:
            raise SMTPDeliveryError("DNS SMTP-сервера вернул некорректный адрес.") from exc
        if not ip.is_global:
            raise SMTPDeliveryError("SMTP-сервер разрешается в непубличный IP-адрес.")
    return addresses


class _PinnedSMTP(smtplib.SMTP):
    def __init__(self, pinned_ip: str, *args: Any, **kwargs: Any):
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def _get_socket(self, host, port, timeout):
        return socket.create_connection(
            (self._pinned_ip, port), timeout, self.source_address
        )


class _PinnedSMTP_SSL(smtplib.SMTP_SSL):
    def __init__(self, pinned_ip: str, *args: Any, **kwargs: Any):
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def _get_socket(self, host, port, timeout):
        raw = socket.create_connection(
            (self._pinned_ip, port), timeout, self.source_address
        )
        try:
            return self.context.wrap_socket(raw, server_hostname=host)
        except Exception:
            raw.close()
            raise


def _valid_email(value: str) -> str:
    if not isinstance(value, str) or len(value) > 254 or any(c in value for c in "\r\n"):
        raise SMTPDeliveryError("Некорректный адрес электронной почты.")
    display, address = parseaddr(value)
    if display or address != value.strip() or address.count("@") != 1:
        raise SMTPDeliveryError("Укажи адрес электронной почты без имени.")
    local, domain = address.rsplit("@", 1)
    if not local or not domain or "." not in domain or any(c.isspace() for c in address):
        raise SMTPDeliveryError("Некорректный адрес электронной почты.")
    return address


def send_email(
    *,
    host: str,
    port: int,
    sender_email: str,
    username: str,
    password: str,
    recipients: list[str],
    subject: str,
    body: str,
    use_tls: bool = True,
    resolver=None,
    smtp_factory=None,
) -> dict[str, Any]:
    """Send a plain-text email over pinned TLS SMTP; no attachments or custom headers."""
    if use_tls is not True:
        raise SMTPDeliveryError("Отправка без TLS запрещена.")
    if not isinstance(subject, str) or not 1 <= len(subject.strip()) <= MAX_SUBJECT_LENGTH:
        raise SMTPDeliveryError("Тема письма должна содержать от 1 до 200 символов.")
    if any(c in subject for c in "\r\n"):
        raise SMTPDeliveryError("Переносы строк в теме письма запрещены.")
    if not isinstance(body, str) or not body.strip() or len(body) > MAX_BODY_LENGTH:
        raise SMTPDeliveryError("Текст письма пустой или превышает лимит.")
    if not isinstance(recipients, list) or not 1 <= len(recipients) <= MAX_RECIPIENTS:
        raise SMTPDeliveryError("Нужно указать от 1 до 10 получателей.")
    sender = _valid_email(sender_email)
    clean_recipients = [_valid_email(item) for item in recipients]
    if not isinstance(username, str) or not username or len(username) > 4096:
        raise SMTPDeliveryError("Не настроен логин SMTP.")
    if not isinstance(password, str) or not password or len(password) > 4096:
        raise SMTPDeliveryError("Не настроен пароль SMTP.")

    addresses = _resolve_public(host, port, resolver)
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(clean_recipients)
    message["Subject"] = subject.strip()
    message.set_content(body)

    factory = smtp_factory
    context = ssl.create_default_context()
    try:
        if port == 465:
            smtp = (factory or _PinnedSMTP_SSL)(
                addresses[0], host=host, port=port, timeout=CONNECT_TIMEOUT_SECONDS,
                context=context,
            )
        else:
            smtp = (factory or _PinnedSMTP)(
                addresses[0], host=host, port=port, timeout=CONNECT_TIMEOUT_SECONDS,
            )
        with smtp:
            if port == 587:
                smtp.ehlo()
                smtp.starttls(context=context)
                smtp.ehlo()
            smtp.login(username, password)
            refused = smtp.send_message(message, from_addr=sender, to_addrs=clean_recipients)
            if refused:
                raise SMTPDeliveryError("SMTP-сервер отклонил одного или нескольких получателей.")
    except SMTPDeliveryError:
        raise
    except (OSError, ssl.SSLError, smtplib.SMTPException, TimeoutError) as exc:
        raise SMTPDeliveryError("Не удалось безопасно отправить письмо через SMTP.") from exc
    return {"status": "sent", "recipients": len(clean_recipients)}
