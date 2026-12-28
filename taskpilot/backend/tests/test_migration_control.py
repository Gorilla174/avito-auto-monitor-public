"""Security and isolation tests for the protected one-off migration flow."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class ProtectedMigrationFlowTests(unittest.TestCase):
    def test_migration_token_requires_a_long_exact_match(self):
        import app

        token = "a" * 48
        self.assertTrue(app._migration_token_matches(token, token))
        self.assertFalse(app._migration_token_matches(token[:-1], token))
        self.assertFalse(app._migration_token_matches("short", "short"))
        self.assertFalse(app._migration_token_matches("", token))

    def test_child_environment_is_isolated_from_live_process(self):
        import app

        parent = {
            "DATABASE_URL": "",
            "TASKPILOT_MIGRATION_DATABASE_URL": "old-value",
            "TASKPILOT_SQLITE_SOURCE": "/old/path.sqlite3",
            "OTHER_SETTING": "preserved",
        }
        source = Path("/data/storage/taskpilot.sqlite3")
        child = app._migration_child_environment(
            "postgresql://private.example/db",
            source,
            parent,
        )
        self.assertEqual(parent["DATABASE_URL"], "")
        self.assertEqual(parent["TASKPILOT_MIGRATION_DATABASE_URL"], "old-value")
        self.assertEqual(child["DATABASE_URL"], "postgresql://private.example/db")
        self.assertEqual(
            child["TASKPILOT_MIGRATION_DATABASE_URL"],
            "postgresql://private.example/db",
        )
        self.assertEqual(child["TASKPILOT_SQLITE_SOURCE"], str(source.resolve()))
        self.assertEqual(child["OTHER_SETTING"], "preserved")

    def test_maintenance_marker_survives_process_restart(self):
        import app

        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / ".taskpilot-postgres-migration"
            with patch.object(app, "MIGRATION_MARKER_PATH", marker):
                app._write_migration_marker("in-progress")
                self.assertEqual(app._read_migration_marker(), "in-progress")
                app._write_migration_marker("complete")
                self.assertEqual(app._read_migration_marker(), "complete")
                app._remove_migration_marker()
                self.assertIsNone(app._read_migration_marker())

    def test_migration_page_never_places_token_in_markup_or_url(self):
        import app

        with patch.dict(os.environ, {"TASKPILOT_MIGRATION_TOKEN": "x" * 48}):
            response = app._migration_html("Панель готова")
        self.assertEqual(response.status_code, 200)
        self.assertIn('action="/__migration/run"', response.body.decode())
        self.assertIn('name="token"', response.body.decode())
        self.assertNotIn("x" * 48, response.body.decode())
        self.assertEqual(response.headers["cache-control"], "no-store")


if __name__ == "__main__":
    unittest.main()
