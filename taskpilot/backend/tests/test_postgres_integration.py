"""Real PostgreSQL integration test; skipped unless CI provides a disposable DB."""
import os
import unittest
from unittest.mock import patch

POSTGRES_URL = os.getenv("TASKPILOT_TEST_POSTGRES_URL")


@unittest.skipUnless(POSTGRES_URL, "Disposable PostgreSQL service is not configured")
class PostgreSQLApplicationIntegrationTests(unittest.TestCase):
    def test_full_application_schema_and_tenant_auth_roundtrip(self):
        import app
        from tenant_auth import register_user, login_user

        with patch.dict(os.environ, {"DATABASE_URL": POSTGRES_URL}):
            app.init_db()
            with app.db() as conn:
                user = register_user(
                    conn,
                    "Postgres-Integration@example.test",
                    "A-long-test-password-2026",
                    "PostgreSQL Test Workspace",
                )
                found = conn.execute(
                    "SELECT id,email FROM auth_users WHERE email=? COLLATE NOCASE",
                    ("POSTGRES-INTEGRATION@EXAMPLE.TEST",),
                ).fetchone()
                self.assertEqual(found["id"], user["user_id"])
                self.assertEqual(found["email"], "postgres-integration@example.test")
                login = login_user(
                    conn,
                    "POSTGRES-INTEGRATION@example.test",
                    "A-long-test-password-2026",
                )
                self.assertEqual(login["user_id"], user["user_id"])
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM workspace_memberships").fetchone()[0],
                    1,
                )

    def test_postgres_feature_modules_roundtrip_and_idempotent_init(self):
        import uuid
        from datetime import datetime, timezone
        from cryptography.fernet import Fernet
        import app
        from tenant_auth import register_user
        from workflow_engine import create_workflow, record_run, finish_run, list_runs
        from durable_queue import enqueue_job, claim_jobs, complete_job, list_jobs
        from webhook_runtime import create_webhook, get_webhook_for_auth, reserve_webhook_event, finish_webhook_event, list_webhook_events
        from integration_connections import create_connection, list_connections
        from audit_log import write_audit_event, list_audit_events
        from plan_entitlements import workspace_entitlements

        with patch.dict(os.environ, {"DATABASE_URL": POSTGRES_URL}):
            # Initialization must be safe to repeat against an existing schema.
            app.init_db()
            app.init_db()
            now = datetime.now(timezone.utc)
            suffix = uuid.uuid4().hex
            with app.db() as conn:
                user = register_user(
                    conn, f"pg-{suffix}@example.test",
                    "A-long-test-password-2026", "PostgreSQL Feature Workspace",
                )
                workspace_id, user_id = user["workspace_id"], user["user_id"]

                workflow = create_workflow(
                    conn, workspace_id, user_id, "PG integration workflow", "",
                    {"trigger": {"type": "manual"}, "conditions": [],
                     "actions": [{"type": "log", "message": "integration test"}]},
                    now,
                )
                run_id = record_run(conn, workspace_id, workflow["id"], "manual", {"source": "ci"}, now)
                finish_run(conn, run_id, "success", [{"type": "log", "status": "ok"}], None, now)
                self.assertEqual(list_runs(conn, workspace_id, workflow["id"])[0]["status"], "success")

                queued = enqueue_job(
                    conn, workspace_id, workflow["id"], "manual",
                    {"source": "postgres-ci"}, f"pg-ci-{suffix}", now,
                )
                claimed = claim_jobs(conn, now)
                job = next(item for item in claimed if item["id"] == queued["id"])
                self.assertTrue(complete_job(conn, job["id"], job["lease_token"], now))
                self.assertEqual(list_jobs(conn, workspace_id, workflow["id"])[0]["status"], "succeeded")

                webhook = create_webhook(conn, workspace_id, user_id, "PG CI webhook", now)
                authenticated = get_webhook_for_auth(conn, webhook["id"], webhook["secret"])
                event_id, duplicate = reserve_webhook_event(
                    conn, authenticated, f"event-{suffix}", '{"event":"created"}', now,
                )
                self.assertFalse(duplicate)
                finish_webhook_event(conn, event_id, True)
                self.assertEqual(list_webhook_events(conn, workspace_id, webhook["id"])[0]["status"], "delivered")

                encryption_key = Fernet.generate_key()
                connection = create_connection(
                    conn, workspace_id, user_id, "http_bearer", "PG CI API",
                    {"base_url": "https://api.example.test"},
                    {"token": "integration-secret"}, encryption_key=encryption_key,
                )
                self.assertEqual(list_connections(conn, workspace_id)[0]["id"], connection["id"])

                write_audit_event(
                    conn, workspace_id, user_id, "integration.tested",
                    "integration", connection["id"], {"provider": "http_bearer"},
                )
                self.assertEqual(list_audit_events(conn, workspace_id)[0]["event_type"], "integration.tested")
                self.assertEqual(workspace_entitlements(conn, workspace_id)["plan_id"], "free")


    def test_sqlite_to_postgres_migration_copies_and_verifies_real_rows(self):
        import sqlite3
        import tempfile
        import uuid
        from pathlib import Path
        from urllib.parse import urlsplit, urlunsplit
        import psycopg
        from psycopg import sql

        # Use a separate disposable database: the application integration tests
        # above intentionally populate TASKPILOT_TEST_POSTGRES_URL.
        database_name = "taskpilot_migration_" + uuid.uuid4().hex[:12]
        admin = psycopg.connect(POSTGRES_URL, autocommit=True)
        source_file = None
        backup_files = []
        created = False
        try:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
            created = True
            parts = urlsplit(POSTGRES_URL)
            migration_url = urlunsplit(parts._replace(path="/" + database_name))

            with tempfile.NamedTemporaryFile(prefix="taskpilot-migration-", suffix=".sqlite3", delete=False) as handle:
                source_file = Path(handle.name)
            source = sqlite3.connect(source_file)
            try:
                source.executescript("""
                    CREATE TABLE taskpilot_settings (
                        key TEXT PRIMARY KEY, value TEXT NOT NULL
                    );
                    CREATE TABLE tasks (
                        id TEXT PRIMARY KEY, name TEXT NOT NULL, task_type TEXT NOT NULL,
                        message TEXT NOT NULL, interval_minutes INTEGER NOT NULL,
                        status TEXT NOT NULL DEFAULT 'active', next_run_at TEXT NOT NULL,
                        created_at TEXT NOT NULL, last_run_at TEXT
                    );
                    CREATE TABLE task_runs (
                        id TEXT PRIMARY KEY, task_id TEXT NOT NULL,
                        started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
                        result TEXT, error TEXT,
                        FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
                    );
                """)
                source.execute(
                    "INSERT INTO taskpilot_settings(key,value) VALUES(?,?)",
                    ("telegram_chat_id", "ci-chat"),
                )
                source.execute(
                    """INSERT INTO tasks
                       (id,name,task_type,message,interval_minutes,status,next_run_at,created_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
                    ("task-1", "CI migration task", "telegram_reminder", "test payload",
                     15, "active", "2026-01-01T00:15:00+00:00", "2026-01-01T00:00:00+00:00"),
                )
                source.execute(
                    """INSERT INTO task_runs
                       (id,task_id,started_at,status,result)
                       VALUES(?,?,?,?,?)""",
                    ("run-1", "task-1", "2026-01-01T00:01:00+00:00", "success", "copied"),
                )
                source.commit()
            finally:
                source.close()

            with patch.dict(os.environ, {
                "TASKPILOT_MIGRATION_DATABASE_URL": migration_url,
                "DATABASE_URL": "",
            }):
                from migrate_sqlite_to_postgres import migrate
                copied = migrate(source_file)

            self.assertEqual(copied, {"taskpilot_settings": 1, "tasks": 1, "task_runs": 1})
            from postgres_database import connect_postgres
            with connect_postgres(migration_url) as migrated:
                self.assertEqual(
                    migrated.execute("SELECT value FROM taskpilot_settings WHERE key=?",
                                     ("telegram_chat_id",)).fetchone()[0],
                    "ci-chat",
                )
                self.assertEqual(
                    migrated.execute("SELECT name FROM tasks WHERE id=?", ("task-1",)).fetchone()[0],
                    "CI migration task",
                )
                self.assertEqual(
                    migrated.execute("SELECT result FROM task_runs WHERE id=?", ("run-1",)).fetchone()[0],
                    "copied",
                )
        finally:
            if source_file is not None:
                backup_files = list(source_file.parent.glob(source_file.stem + ".pre-postgres-*" + source_file.suffix))
                source_file.unlink(missing_ok=True)
                for backup in backup_files:
                    backup.unlink(missing_ok=True)
            if created:
                admin.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database_name))
                )
            admin.close()


if __name__ == "__main__":
    unittest.main()
