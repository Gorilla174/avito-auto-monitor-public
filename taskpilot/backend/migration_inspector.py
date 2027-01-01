"""Read-only preflight for the guarded SQLite -> PostgreSQL migration."""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

from postgres_database import connect_postgres


def initialize_target_schema(target_url: str) -> None:
    """Initialize current-app tables in an isolated process targeting PostgreSQL."""
    if not target_url.strip():
        raise ValueError("Migration target URL is required.")
    child_env = os.environ.copy()
    child_env["DATABASE_URL"] = target_url.strip()
    completed = subprocess.run(
        [sys.executable, "-c", "from app import init_db; init_db()"],
        cwd=str(Path(__file__).resolve().parent),
        env=child_env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if completed.returncode != 0:
        # Child output may contain connection details; never expose it.
        raise RuntimeError("PostgreSQL schema initialization failed in isolated process.")


def inspect_databases(source_path: str | Path, target_url: str) -> dict[str, Any]:
    """Compare SQLite and PostgreSQL schemas after target schema initialization."""
    path = Path(source_path).resolve()
    if not path.is_file():
        raise FileNotFoundError("SQLite source database was not found.")
    source = sqlite3.connect(str(path), timeout=10)
    source.row_factory = sqlite3.Row
    target = None
    try:
        integrity = source.execute("PRAGMA quick_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError("SQLite integrity check failed.")

        sqlite_tables = [
            row[0] for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        if not sqlite_tables:
            raise RuntimeError("SQLite source contains no application tables.")

        sqlite_columns = {}
        for table in sqlite_tables:
            sqlite_columns[table] = [
                row[1] for row in source.execute(
                    f'PRAGMA table_info("{table.replace(chr(34), chr(34)*2)}")'
                ).fetchall()
            ]

        target = connect_postgres(target_url)
        target.execute("SELECT 1").fetchone()
        pg_rows = target.execute(
            "SELECT table_name, column_name, is_nullable, column_default, "
            "is_identity, is_generated FROM information_schema.columns "
            "WHERE table_schema=current_schema() ORDER BY table_name, ordinal_position"
        ).fetchall()
        pg_columns: dict[str, list[str]] = {}
        pg_required: dict[str, list[str]] = {}
        for row in pg_rows:
            table = row["table_name"]
            column = row["column_name"]
            pg_columns.setdefault(table, []).append(column)
            if (
                row["is_nullable"] == "NO"
                and row["column_default"] is None
                and row["is_identity"] == "NO"
                and row["is_generated"] == "NEVER"
            ):
                pg_required.setdefault(table, []).append(column)

        missing_tables = sorted(set(sqlite_tables) - set(pg_columns))
        missing_columns = []
        required_destination_columns = []
        for table in sqlite_tables:
            if table not in pg_columns:
                continue
            absent = sorted(set(sqlite_columns[table]) - set(pg_columns[table]))
            if absent:
                missing_columns.append({"table": table, "columns": absent})
            required_extra = sorted(set(pg_required.get(table, [])) - set(sqlite_columns[table]))
            if required_extra:
                required_destination_columns.append({"table": table, "columns": required_extra})

        # A migration is permitted only into a completely empty destination.
        target_tables = sorted(pg_columns)
        nonempty_tables = []
        for table in target_tables:
            safe = '"' + table.replace('"', '""') + '"'
            count = target.execute(f"SELECT COUNT(*) FROM {safe}").fetchone()[0]
            if int(count) > 0:
                nonempty_tables.append(table)

        return {
            "sqlite_integrity": integrity,
            "sqlite_table_count": len(sqlite_tables),
            "sqlite_tables": sqlite_tables,
            "missing_tables": missing_tables,
            "missing_columns": missing_columns,
            "required_destination_columns": required_destination_columns,
            "postgres_table_count": len(target_tables),
            "postgres_nonempty_tables": nonempty_tables,
            "compatible": (
                not missing_tables and not missing_columns
                and not required_destination_columns and not nonempty_tables
            ),
        }
    finally:
        if target is not None:
            target.close()
        source.close()
