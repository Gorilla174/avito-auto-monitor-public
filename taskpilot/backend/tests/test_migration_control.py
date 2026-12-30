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

    def test_postgres_url_override_is_private_and_readable(self):
        import stat
        import app
        from postgres_database import configured_database_url

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".taskpilot-postgres-url"
            with patch.object(app, "DATABASE_URL_OVERRIDE_PATH", path):
                url = "postgresql://user:pass@db.example.test/taskpilot"
                app._write_database_url_override(url)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(
                    configured_database_url({"TASKPILOT_DATABASE_URL_FILE": str(path)}),
                    url,
                )
                app._remove_database_url_override()
                self.assertFalse(path.exists())

    def test_postgres_url_override_rejects_permissive_permissions(self):
        from postgres_database import PostgreSQLConfigurationError, configured_database_url

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".taskpilot-postgres-url"
            path.write_text("postgresql://user:pass@db.example.test/taskpilot", encoding="utf-8")
            path.chmod(0o644)
            with self.assertRaises(PostgreSQLConfigurationError):
                configured_database_url({"TASKPILOT_DATABASE_URL_FILE": str(path)})

    def test_migration_page_never_places_token_in_markup_or_url(self):
        import app

        with patch.dict(os.environ, {"TASKPILOT_MIGRATION_TOKEN": "x" * 48}):
            response = app._migration_html("Панель готова")
        self.assertEqual(response.status_code, 200)
        html = response.body.decode()
        self.assertIn('action="/__migration/run"', html)
        self.assertIn('name="token"', html)
        self.assertIn('method: "POST"', html)
        self.assertIn('fetch(form.action', html)
        self.assertNotIn("x" * 48, html)
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_migration_run_has_safe_get_handler_and_post_handler(self):
        import app

        methods_by_path = {}
        for route in app.app.routes:
            path = getattr(route, "path", None)
            methods = getattr(route, "methods", set())
            if path == "/__migration/run":
                methods_by_path.setdefault(path, set()).update(methods)
        self.assertIn("GET", methods_by_path.get("/__migration/run", set()))
        self.assertIn("POST", methods_by_path.get("/__migration/run", set()))


if __name__ == "__main__":
    unittest.main()
