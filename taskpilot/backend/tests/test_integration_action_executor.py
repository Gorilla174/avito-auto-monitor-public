import json
import sqlite3
import unittest
from cryptography.fernet import Fernet

from integration_connections import init_connection_db, create_connection
from integration_action_executor import execute_workspace_integration_action


class IntegrationActionExecutorTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
            CREATE TABLE workspaces(id TEXT PRIMARY KEY);
            CREATE TABLE auth_users(id TEXT PRIMARY KEY);
            INSERT INTO workspaces VALUES ('w1');
            INSERT INTO workspaces VALUES ('w2');
            INSERT INTO auth_users VALUES ('u1');
        """)
        init_connection_db(self.conn)
        self.key = Fernet.generate_key()
        self.smtp = create_connection(
            self.conn, "w1", "u1", "smtp", "Mail",
            {"host":"smtp.example.com","port":587,"sender_email":"from@example.com","use_tls":True},
            {"username":"smtp-user","password":"smtp-secret"}, encryption_key=self.key,
        )
        self.http = create_connection(
            self.conn, "w1", "u1", "http_bearer", "API",
            {"base_url":"https://api.example.com/v1"},
            {"token":"api-secret"}, encryption_key=self.key,
        )
        self.calls = []

    def render(self, template, payload):
        return template.replace("{{name}}", str(payload.get("name", "")))

    def email_sender(self, **kwargs):
        self.calls.append(("email", kwargs))
        return {"status":"sent","recipients":len(kwargs["recipients"])}

    def http_sender(self, url, payload, token, **kwargs):
        self.calls.append(("http", url, payload, token, kwargs))
        return {"status":200,"data":{"ok":True}}

    def execute(self, action, payload=None, dry_run=False, workspace="w1"):
        return execute_workspace_integration_action(
            self.conn, workspace, action, payload or {"name":"Alex"},
            dry_run=dry_run, render=self.render, encryption_key=self.key,
            email_sender=self.email_sender, http_sender=self.http_sender,
            idempotency_key="taskpilot:test:0",
        )

    def test_smtp_action_uses_only_workspace_connection_and_never_returns_secret(self):
        result = self.execute({"type":"email_send","connection_id":self.smtp["id"],
            "recipients":"a@example.com,b@example.com","subject":"Hello {{name}}","body":"Hi {{name}}"})
        self.assertEqual(result, {"type":"email_send","status":"sent","recipients":2})
        self.assertEqual(self.calls[0][1]["username"], "smtp-user")
        self.assertEqual(self.calls[0][1]["password"], "smtp-secret")
        self.assertNotIn("smtp-secret", json.dumps(result))

    def test_http_action_uses_configured_https_host_and_bearer_secret(self):
        result = self.execute({"type":"http_request","connection_id":self.http["id"],"path":"events"})
        self.assertEqual(result["status"], 200)
        self.assertEqual(self.calls[0][1], "https://api.example.com/v1/events")
        self.assertEqual(self.calls[0][3], "api-secret")
        self.assertEqual(self.calls[0][4], {"idempotency_key": "taskpilot:test:0"})
        self.assertNotIn("api-secret", json.dumps(result))

    def test_cross_workspace_connection_is_not_found(self):
        with self.assertRaisesRegex(ValueError, "не найдено"):
            self.execute({"type":"email_send","connection_id":self.smtp["id"],
                "recipients":"a@example.com","subject":"Hi","body":"Hello"}, workspace="w2")
        self.assertEqual(self.calls, [])

    def test_provider_mismatch_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "не соответствует"):
            self.execute({"type":"email_send","connection_id":self.http["id"],
                "recipients":"a@example.com","subject":"Hi","body":"Hello"})
        self.assertEqual(self.calls, [])

    def test_dry_run_does_not_decrypt_or_send(self):
        result = self.execute({"type":"http_request","connection_id":self.http["id"],"path":"events"}, dry_run=True)
        self.assertEqual(result["status"], "would_send")
        self.assertEqual(self.calls, [])

    def test_rejects_absolute_or_traversal_api_paths(self):
        for path in ("https://evil.example/x", "../admin", "events?x=1", "//evil.example/x",
                     "%2e%2e/admin", "events%00/admin", "events%0d%0aHeader:value"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.execute({"type":"http_request","connection_id":self.http["id"],"path":path})
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
