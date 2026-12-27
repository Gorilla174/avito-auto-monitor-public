import os
import tempfile
import unittest
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi import HTTPException

import app as taskpilot
from tenant_auth import register_user


class CustomerIntegrationConnectionApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = taskpilot.DB_PATH
        self.original_key = os.environ.get("TASKPILOT_ENCRYPTION_KEY")
        os.environ["TASKPILOT_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
        taskpilot.DB_PATH = Path(self.temp_dir.name) / "connections-api.sqlite3"
        taskpilot.init_db()
        with taskpilot.db() as conn:
            self.owner = register_user(
                conn, "owner@example.com", "a-very-long-password-123", "Alpha"
            )
            self.viewer = register_user(
                conn, "viewer@example.com", "another-long-password-123", "Viewer"
            )
            conn.execute(
                "INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)",
                (self.owner["workspace_id"], self.viewer["user_id"], "viewer", "2026-01-01T00:00:00+00:00"),
            )
            conn.commit()
        self.workspace_id = self.owner["workspace_id"]
        self.owner_user = {"id": self.owner["user_id"]}
        self.viewer_user = {"id": self.viewer["user_id"]}

    def tearDown(self):
        taskpilot.DB_PATH = self.original_db
        if self.original_key is None:
            os.environ.pop("TASKPILOT_ENCRYPTION_KEY", None)
        else:
            os.environ["TASKPILOT_ENCRYPTION_KEY"] = self.original_key
        self.temp_dir.cleanup()

    def test_owner_can_create_and_list_without_secret_values(self):
        created = taskpilot.customer_connections_create(
            self.workspace_id,
            taskpilot.IntegrationConnectionCreateRequest(
                provider="http_bearer",
                name="CRM",
                config={"base_url": "https://api.example.com"},
                secrets={"token": "sensitive-token"},
            ),
            self.owner_user,
        )
        self.assertNotIn("secrets", created)
        self.assertNotIn("sensitive-token", str(created))
        listed = taskpilot.customer_connections_list(self.workspace_id, self.owner_user)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["name"], "CRM")
        self.assertNotIn("token", str(listed[0]))

    def test_viewer_cannot_create_or_delete_connections(self):
        with self.assertRaises(HTTPException) as denied:
            taskpilot.customer_connections_create(
                self.workspace_id,
                taskpilot.IntegrationConnectionCreateRequest(
                    provider="http_bearer", name="CRM",
                    config={"base_url": "https://api.example.com"},
                    secrets={"token": "sensitive-token"},
                ),
                self.viewer_user,
            )
        self.assertEqual(denied.exception.status_code, 403)

    def test_non_member_cannot_list_connections(self):
        with self.assertRaises(HTTPException) as denied:
            taskpilot.customer_connections_list(
                self.viewer["workspace_id"], self.owner_user
            )
        self.assertEqual(denied.exception.status_code, 404)

    def test_owner_can_delete_connection(self):
        created = taskpilot.customer_connections_create(
            self.workspace_id,
            taskpilot.IntegrationConnectionCreateRequest(
                provider="http_bearer", name="CRM",
                config={"base_url": "https://api.example.com"},
                secrets={"token": "sensitive-token"},
            ),
            self.owner_user,
        )
        result = taskpilot.customer_connections_delete(
            self.workspace_id, created["id"], self.owner_user
        )
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(taskpilot.customer_connections_list(self.workspace_id, self.owner_user), [])


if __name__ == "__main__":
    unittest.main()
