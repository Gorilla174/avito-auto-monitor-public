"""Read-only preflight for the guarded SQLite -> PostgreSQL migration."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from postgres_database import connect_postgres


def inspect_databases(source_path: str | Path, target_url: str) -> dict[str, Any]:
    """Compare SQLite tables/columns with PostgreSQL without writing to either DB."""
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
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema=current_schema() ORDER BY table_name, ordinal_position"
        ).fetchall()
        pg_columns: dict[str, list[str]] = {}
        for row in pg_rows:
            pg_columns.setdefault(row["table_name"], []).append(row["column_name"])

        missing_tables = sorted(set(sqlite_tables) - set(pg_columns))
        missing_columns = []
        for table in sqlite_tables:
            if table not in pg_columns:
                continue
            absent = sorted(set(sqlite_columns[table]) - set(pg_columns[table]))
            if absent:
                missing_columns.append({"table": table, "columns": absent})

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
            "postgres_table_count": len(target_tables),
            "postgres_nonempty_tables": nonempty_tables,
            "compatible": not missing_tables and not missing_columns and not nonempty_tables,
        }
    finally:
        if target is not None:
            target.close()
        source.close()
