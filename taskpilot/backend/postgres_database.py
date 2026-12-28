"""PostgreSQL connection bootstrap for the staged SQLite migration.

This module deliberately does not switch the application database. The live
application remains on SQLite until every repository module has been migrated
and parity tests pass. Never log DATABASE_URL or connection exceptions verbatim.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row


class PostgreSQLConfigurationError(ValueError):
    """Raised when the optional PostgreSQL configuration is unsafe or invalid."""


def configured_database_url(environ: dict[str, str] | None = None) -> str | None:
    """Return a validated PostgreSQL URL, or None when PostgreSQL is not configured."""
    env = os.environ if environ is None else environ
    value = env.get("DATABASE_URL", "").strip()
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        valid_scheme = parsed.scheme in {"postgres", "postgresql"}
        valid_host = bool(parsed.hostname)
        valid_database = bool(parsed.path and parsed.path != "/")
        valid_port = parsed.port is None or 1 <= parsed.port <= 65535
    except ValueError as exc:
        raise PostgreSQLConfigurationError("DATABASE_URL is malformed.") from exc
    if not (valid_scheme and valid_host and valid_database and valid_port):
        raise PostgreSQLConfigurationError(
            "DATABASE_URL must be a valid PostgreSQL connection URL."
        )
    return value


def connect_postgres(database_url: str | None = None):
    """Open a PostgreSQL connection without exposing credentials in diagnostics."""
    url = database_url if database_url is not None else configured_database_url()
    if not url:
        raise PostgreSQLConfigurationError("DATABASE_URL is not configured.")
    # Revalidate explicit URLs too; callers must not bypass the guard.
    configured_database_url({"DATABASE_URL": url})
    try:
        return psycopg.connect(
            url,
            row_factory=dict_row,
            connect_timeout=8,
            application_name="taskpilot",
        )
    except psycopg.Error as exc:
        # Do not chain the provider exception: it may contain connection details.
        raise ConnectionError("Could not connect to the configured PostgreSQL database.") from None


def check_postgres_connection(database_url: str | None = None) -> bool:
    """Perform a minimal read-only connectivity check."""
    with connect_postgres(database_url) as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            row = cursor.fetchone()
    return bool(row and row["?column?"] == 1)
