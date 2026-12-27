"""Network destination guardrails for future outbound integrations.

This module deliberately validates destinations only; it does not perform
network requests. The eventual transport must pin the validated IP address,
preserve TLS hostname verification, and revalidate every redirect hop.
"""
from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit


class UnsafeDestination(ValueError):
    """Raised when an outbound destination is not safe to contact."""


@dataclass(frozen=True)
class ValidatedTarget:
    scheme: str
    hostname: str
    port: int
    path: str
    addresses: tuple[str, ...]


def _is_public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    return address.is_global and not (
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_multicast or address.is_reserved or address.is_unspecified
    )


def validate_https_target(url: str, *, resolver=None) -> ValidatedTarget:
    """Validate HTTPS URL and every DNS answer; caller must pin these IPs."""
    if not isinstance(url, str) or not url or len(url) > 2048:
        raise UnsafeDestination("Некорректный адрес внешнего сервиса.")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise UnsafeDestination("Некорректный адрес или порт внешнего сервиса.") from exc

    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise UnsafeDestination("Разрешены только HTTPS-адреса.")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeDestination("Логин и пароль в URL запрещены.")
    if parsed.query or parsed.fragment:
        raise UnsafeDestination("Query и fragment в URL подключения запрещены.")
    if port not in (None, 443):
        raise UnsafeDestination("Разрешён только HTTPS-порт 443.")

    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "metadata.google.internal"} or "." not in host:
        raise UnsafeDestination("Локальные и служебные адреса запрещены.")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise UnsafeDestination("Некорректное доменное имя.") from exc

    lookup = resolver or socket.getaddrinfo
    try:
        records = lookup(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeDestination("Не удалось проверить DNS внешнего сервиса.") from exc
    addresses = tuple(sorted({record[4][0].split("%", 1)[0] for record in records}))
    if not addresses or any(not _is_public_ip(address) for address in addresses):
        raise UnsafeDestination("Домен разрешается в непубличный или небезопасный IP-адрес.")

    return ValidatedTarget(
        scheme="https", hostname=host, port=443,
        path=parsed.path or "/", addresses=addresses,
    )


def validate_redirect(current: ValidatedTarget, location: str, *, resolver=None) -> ValidatedTarget:
    """Resolve and validate a redirect as a fresh destination; never trust Location."""
    from urllib.parse import urljoin

    next_url = urljoin(
        f"{current.scheme}://{current.hostname}:{current.port}{current.path}",
        location,
    )
    return validate_https_target(next_url, resolver=resolver)
