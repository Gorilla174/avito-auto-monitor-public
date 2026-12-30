"""One-time, guarded SQLite -> PostgreSQL data migration for TaskPilot.

Run only in a supported one-off FadeHost execution environment. Provide
TASKPILOT_MIGRATION_DATABASE_URL for this process and set
TASKPILOT_SQLITE_SOURCE to the confirmed persistent SQLite file path.
The live app's DATABASE_URL setting is not changed by this process.

The destination must be an empty PostgreSQL database. The script never prints
connection credentials, copies every user table in FK dependency order, and
verifies row counts plus deterministic content hashes before committing.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# A one-off migration URL is scoped to this process and never written to app config.
_migration_url = os.getenv("TASKPILOT_MIGRATION_DATABASE_URL", "").strip()
if _migration_url:
    # Always target the explicitly supplied one-off database, even if the process
    # inherited a different DATABASE_URL from the app environment.
    os.environ["DATABASE_URL"] = _migration_url

from app import DB_PATH, connect, init_db


def quote_identifier(value: str) -> str:
    if not value or not value.replace("_", "a").isalnum():
        raise ValueError("Unexpected database identifier.")
    return '"' + value.replace('"', '""') + '"'


def sqlite_tables(source: sqlite3.Connection) -> list[str]:
    return [
        row[0] for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]


def dependency_order(source: sqlite3.Connection, tables: list[str]) -> list[str]:
    table_set = set(tables)
    dependencies: dict[str, set[str]] = {}
    for table in tables:
        refs = {
            row[2] for row in source.execute(
                f"PRAGMA foreign_key_list({quote_identifier(table)})"
            ).fetchall()
        }
        dependencies[table] = (refs & table_set) - {table}
    ordered: list[str] = []
    remaining = set(tables)
    while remaining:
        ready = sorted(t for t in remaining if not (dependencies[t] & remaining))
        if not ready:
            raise RuntimeError("Circular foreign-key dependency found; migration stopped safely.")
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered


def columns_and_primary_key(source: sqlite3.Connection, table: str) -> tuple[list[str], list[str]]:
    rows = source.execute(f"PRAGMA table_info({quote_identifier(table)})").fetchall()
    columns = [row[1] for row in rows]
    primary = [row[1] for row in sorted((r for r in rows if r[5]), key=lambda r: r[5])]
    if not columns:
        raise RuntimeError(f"Table schema unavailable: {table}")
    return columns, primary


def digest_rows(rows: list[tuple[Any, ...]]) -> str:
    digest = hashlib.sha256()
    for row in rows:
        digest.update(json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str).encode())
        digest.update(b"\\n")
    return digest.hexdigest()


def backup_sqlite_source(source: sqlite3.Connection, path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = path.with_name(f"{path.stem}.pre-postgres-{stamp}{path.suffix}")
    backup = sqlite3.connect(str(backup_path))
    try:
        source.backup(backup)
        check = backup.execute("PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError("SQLite backup integrity check failed; migration stopped.")
        backup.commit()
    except Exception:
        backup.close()
        backup_path.unlink(missing_ok=True)
        raise
    backup.close()
    return backup_path


def migrate(source_path: str | Path | None = None) -> dict[str, int]:
    migration_url = os.getenv("TASKPILOT_MIGRATION_DATABASE_URL", "").strip()
    if not migration_url:
        raise RuntimeError("TASKPILOT_MIGRATION_DATABASE_URL is required; no migration was started.")
    # Set this only when the migration is explicitly invoked, not on module import.
    os.environ["DATABASE_URL"] = migration_url
    path = Path(source_path or os.getenv("TASKPILOT_SQLITE_SOURCE", str(DB_PATH))).resolve()
    if not path.is_file():
        raise FileNotFoundError("SQLite source database was not found; no migration was performed.")

    source = sqlite3.connect(str(path))
    source.row_factory = sqlite3.Row
    target = None
    try:
        integrity = source.execute("PRAGMA quick_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError("SQLite integrity check failed; migration stopped.")
        backup_path = backup_sqlite_source(source, path)
        print(f"SQLite safety copy created: {backup_path}")
        tables = sqlite_tables(source)
        if not tables:
            raise RuntimeError("SQLite source contains no application tables.")

        # Initialize all current PostgreSQL schemas using the application's own
        # initialization functions, without changing the configured live backend.
        init_db()
        target = connect()
        for table in tables:
            try:
                existing = target.execute(f"SELECT COUNT(*) FROM {quote_identifier(table)}").fetchone()
            except Exception as exc:
                # Report only the local table name and exception type. Never expose
                # connection strings, credentials, or raw driver error messages.
                raise RuntimeError(
                    f"PostgreSQL schema is incomplete; table unavailable: {table} "
                    f"({type(exc).__name__}). Run current schema initialization first."
                ) from None
            if int(existing[0]) != 0:
                raise RuntimeError("Destination database is not empty; refusing to overwrite data.")

        order = dependency_order(source, tables)
        copied: dict[str, int] = {}
        target.execute("BEGIN")
        for table in order:
            columns, primary = columns_and_primary_key(source, table)
            select_sql = f"SELECT {', '.join(quote_identifier(c) for c in columns)} FROM {quote_identifier(table)}"
            if primary:
                select_sql += " ORDER BY " + ", ".join(quote_identifier(c) for c in primary)
            source_rows = [tuple(row[c] for c in columns) for row in source.execute(select_sql).fetchall()]
            if source_rows:
                placeholders = ",".join("?" for _ in columns)
                insert_sql = (
                    f"INSERT INTO {quote_identifier(table)} "
                    f"({', '.join(quote_identifier(c) for c in columns)}) "
                    f"VALUES ({placeholders})"
                )
                target.executemany(insert_sql, source_rows)
            target_rows = target.execute(select_sql).fetchall()
            normalized_target = [tuple(row[c] for c in columns) for row in target_rows]
            if len(source_rows) != len(normalized_target) or digest_rows(source_rows) != digest_rows(normalized_target):
                raise RuntimeError(f"Data verification failed for table {table}; transaction rolled back.")
            copied[table] = len(source_rows)
        target.commit()
        return copied
    except Exception:
        if target is not None:
            target.rollback()
        raise
    finally:
        if target is not None:
            target.close()
        source.close()


if __name__ == "__main__":
    result = migrate()
    print("TaskPilot SQLite -> PostgreSQL migration verified.")
    for table, count in sorted(result.items()):
        print(f"{table}: {count}")
