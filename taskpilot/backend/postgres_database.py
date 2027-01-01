"""PostgreSQL connection adapter used by the TaskPilot application.

The application selects PostgreSQL when DATABASE_URL (or the protected
persistent-volume URL file) is configured, and otherwise retains SQLite as a
local fallback. Keep SQL translation covered by the PostgreSQL integration
tests. Never log DATABASE_URL or connection exceptions verbatim.
"""
from __future__ import annotations

import os
import sqlite3
from urllib.parse import urlsplit

import psycopg


class PostgreSQLConfigurationError(ValueError):
    """Raised when the optional PostgreSQL configuration is unsafe or invalid."""


def configured_database_url(environ: dict[str, str] | None = None) -> str | None:
    """Return a validated PostgreSQL URL, or None when PostgreSQL is not configured."""
    env = os.environ if environ is None else environ
    value = env.get("DATABASE_URL", "").strip()
    if not value:
        override_path = env.get("TASKPILOT_DATABASE_URL_FILE", "").strip()
        if override_path:
            try:
                from pathlib import Path
                import stat
                path = Path(override_path)
                metadata = path.stat()
                if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) & 0o077:
                    raise PostgreSQLConfigurationError(
                        "The protected PostgreSQL URL file must be a regular file with mode 0600."
                    )
                value = path.read_text(encoding="utf-8").strip()
                if len(value) > 8192:
                    raise PostgreSQLConfigurationError("The protected PostgreSQL URL file is too large.")
            except FileNotFoundError:
                value = ""
            except OSError:
                raise PostgreSQLConfigurationError(
                    "The protected PostgreSQL URL file could not be read."
                ) from None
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


def check_postgres_connection(database_url: str | None = None) -> bool:
    """Perform a minimal read-only connectivity check."""
    with connect_postgres(database_url) as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            row = cursor.fetchone()
    return bool(row and row[0] == 1)
import re
from typing import Any, Iterable


class HybridRow(dict):
    """Mapping row that also preserves sqlite3.Row-style integer indexing."""
    def __init__(self, names: list[str], values: tuple[Any, ...]):
        super().__init__(zip(names, values))
        self._values = values

    def __getitem__(self, key):
        return self._values[key] if isinstance(key, int) else super().__getitem__(key)


def hybrid_row_factory(cursor):
    if cursor.description is None:
        return lambda values: values
    names = [column.name for column in cursor.description]
    return lambda values: HybridRow(names, values)


def _replace_qmark_placeholders(query: str) -> str:
    """Replace SQLite placeholders without touching quoted text or SQL comments."""
    out: list[str] = []
    i = 0
    quote: str | None = None
    line_comment = False
    block_comment = False
    while i < len(query):
        char = query[i]
        nxt = query[i + 1] if i + 1 < len(query) else ""
        if line_comment:
            out.append(char)
            if char == "\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            out.append(char)
            if char == "*" and nxt == "/":
                out.append(nxt)
                i += 2
                block_comment = False
            else:
                i += 1
            continue
        if quote:
            out.append(char)
            if char == quote:
                if nxt == quote:
                    out.append(nxt)
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if char in ("'", '"'):
            quote = char
            out.append(char)
            i += 1
        elif char == "-" and nxt == "-":
            out.extend((char, nxt))
            i += 2
            line_comment = True
        elif char == "/" and nxt == "*":
            out.extend((char, nxt))
            i += 2
            block_comment = True
        elif char == "?":
            out.append("%s")
            i += 1
        else:
            out.append(char)
            i += 1
    return "".join(out)


def translate_sql(query: str) -> str | None:
    raw = query.strip()
    upper = raw.upper()
    if upper.startswith("PRAGMA FOREIGN_KEYS"):
        return None
    if upper.startswith("PRAGMA QUICK_CHECK"):
        return "SELECT 'ok' AS integrity_check"
    match = re.fullmatch(r"PRAGMA\s+table_info\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)\s*;?", raw, re.I)
    if match:
        table = match.group(1).replace("'", "''")
        return (
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema=current_schema() "
            f"AND table_name='{table}' ORDER BY ordinal_position"
        )
    if upper.startswith("BEGIN IMMEDIATE"):
        return "BEGIN; SELECT pg_advisory_xact_lock(741928364)"
    if "COLLATE NOCASE" in upper:
        raw = re.sub(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*=\s*\?\s+COLLATE\s+NOCASE",
                     r"LOWER(\1)=LOWER(?)", raw, flags=re.I)
    raw = re.sub(r"\b([A-Za-z_][A-Za-z0-9_]*)\s+TEXT\s+NOT NULL\s+UNIQUE\s+COLLATE\s+NOCASE",
                 r"\1 TEXT NOT NULL UNIQUE", raw, flags=re.I)
    raw = re.sub(r"\b([A-Za-z_][A-Za-z0-9_]*)\s+TEXT\s+PRIMARY KEY\s+COLLATE\s+NOCASE",
                 r"\1 TEXT PRIMARY KEY", raw, flags=re.I)
    raw = re.sub(r"\b([A-Za-z_][A-Za-z0-9_]*)\s+TEXT\s+NOT NULL\s+COLLATE\s+NOCASE",
                 r"\1 TEXT NOT NULL", raw, flags=re.I)
    raw = re.sub(r"\bBLOB\b", "BYTEA", raw, flags=re.I)
    raw = re.sub(r"\b([A-Za-z_][A-Za-z0-9_]*)\.rowid\b", r"\1.created_at", raw, flags=re.I)
    return _replace_qmark_placeholders(raw)


class PostgreSQLConnection:
    def __init__(self, url: str):
        self._conn = psycopg.connect(url, row_factory=hybrid_row_factory,
                                     connect_timeout=8, application_name="taskpilot")

    def cursor(self): return self._conn.cursor()

    def execute(self, query: str, params: Iterable[Any] | None = None):
        translated = translate_sql(query)
        if translated is None:
            return self._conn.cursor()
        try:
            if translated.startswith("BEGIN; SELECT pg_advisory_xact_lock"):
                self._conn.execute("BEGIN")
                return self._conn.execute("SELECT pg_advisory_xact_lock(741928364)")
            return self._conn.execute(translated, tuple(params or ()))
        except psycopg.IntegrityError as exc:
            raise sqlite3.IntegrityError("PostgreSQL constraint violation.") from None
        except psycopg.OperationalError:
            raise sqlite3.OperationalError("PostgreSQL operation failed.") from None

    def executemany(self, query: str, params_seq):
        translated = translate_sql(query)
        if translated is None:
            return self._conn.cursor()
        return self._conn.cursor().executemany(translated, params_seq)

    def executescript(self, script: str):
        cursor = self._conn.cursor()
        for statement in script.split(";"):
            if statement.strip():
                translated = translate_sql(statement)
                if translated is not None:
                    cursor.execute(translated)
        return cursor

    def commit(self): return self._conn.commit()
    def rollback(self): return self._conn.rollback()
    def close(self): return self._conn.close()
    def __enter__(self): return self
    def __exit__(self, exc_type, exc, tb): self.close()


def connect_postgres(database_url: str | None = None):
    url = database_url if database_url is not None else configured_database_url()
    if not url:
        raise PostgreSQLConfigurationError("DATABASE_URL is not configured.")
    configured_database_url({"DATABASE_URL": url})
    try:
        return PostgreSQLConnection(url)
    except psycopg.Error:
        raise ConnectionError("Could not connect to the configured PostgreSQL database.") from None
