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
                self.assertEqual(login["user"]["id"], user["user_id"])
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM workspace_memberships").fetchone()[0],
                    1,
                )


if __name__ == "__main__":
    unittest.main()
