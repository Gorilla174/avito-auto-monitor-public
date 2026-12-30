import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from migration_inspector import initialize_target_schema, inspect_databases


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakePostgres:
    def __init__(self, columns, counts=None, required=None):
        self.columns = columns
        self.counts = counts or {}
        self.required = required or {}
        self.closed = False

    def execute(self, query):
        if query == "SELECT 1":
            return FakeResult([(1,)])
        if "information_schema.columns" in query:
            return FakeResult([
                {
                    "table_name": table,
                    "column_name": column,
                    "is_nullable": "NO" if column in self.required.get(table, []) else "YES",
                    "column_default": None,
                    "is_identity": "NO",
                    "is_generated": "NEVER",
                }
                for table, names in self.columns.items()
                for column in names
            ])
        if query.startswith("SELECT COUNT(*) FROM "):
            table = query.split("FROM ", 1)[1].strip('"')
            return FakeResult([(self.counts.get(table, 0),)])
        raise AssertionError("Unexpected query in read-only inspection: " + query)

    def close(self):
        self.closed = True


class MigrationInspectorTests(unittest.TestCase):
    def make_source(self):
        handle = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        path = Path(handle.name)
        handle.close()
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, name TEXT NOT NULL)")
        conn.execute("CREATE TABLE legacy_notes (id TEXT PRIMARY KEY, body TEXT)")
        conn.commit()
        conn.close()
        self.addCleanup(path.unlink, missing_ok=True)
        return path

    def test_target_schema_initialization_uses_isolated_child_environment(self):
        with patch("migration_inspector.subprocess.run") as run:
            run.return_value.returncode = 0
            initialize_target_schema("postgresql://test.invalid/db")
        args, kwargs = run.call_args
        self.assertIn("from app import init_db; init_db()", args[0])
        self.assertEqual(kwargs["env"]["DATABASE_URL"], "postgresql://test.invalid/db")
        self.assertNotEqual(os.environ.get("DATABASE_URL"), "postgresql://test.invalid/db")
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], 120)

    def test_target_schema_initialization_hides_child_output_on_failure(self):
        with patch("migration_inspector.subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = "postgresql://secret"
            run.return_value.stderr = "password=secret"
            with self.assertRaisesRegex(RuntimeError, "isolated process"):
                initialize_target_schema("postgresql://test.invalid/db")

    def test_reports_missing_legacy_table_without_writing(self):
        path = self.make_source()
        target = FakePostgres({"tasks": ["id", "name"]})
        with patch("migration_inspector.connect_postgres", return_value=target):
            result = inspect_databases(path, "postgresql://test.invalid/db")
        self.assertEqual(result["sqlite_integrity"], "ok")
        self.assertEqual(result["missing_tables"], ["legacy_notes"])
        self.assertFalse(result["compatible"])
        self.assertTrue(target.closed)
        conn = sqlite3.connect(path)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)
        finally:
            conn.close()

    def test_reports_missing_columns_and_nonempty_postgres(self):
        path = self.make_source()
        target = FakePostgres(
            {"tasks": ["id", "name", "must_fill"], "legacy_notes": ["id", "body"]},
            counts={"tasks": 1},
            required={"tasks": ["must_fill"]},
        )
        with patch("migration_inspector.connect_postgres", return_value=target):
            result = inspect_databases(path, "postgresql://test.invalid/db")
        self.assertEqual(result["missing_columns"], [])
        self.assertEqual(
            result["required_destination_columns"],
            [{"table": "tasks", "columns": ["must_fill"]}],
        )
        self.assertEqual(result["postgres_nonempty_tables"], ["tasks"])
        self.assertFalse(result["compatible"])


if __name__ == "__main__":
    unittest.main()
