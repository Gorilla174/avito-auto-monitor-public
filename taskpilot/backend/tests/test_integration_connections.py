import json
import sqlite3
import unittest

from cryptography.fernet import Fernet

from tenant_auth import init_auth_db, register_user
from integration_connections import (
    init_connection_db, create_connection, list_connections,
    update_connection, delete_connection, decrypt_connection_secrets,
)


class IntegrationConnectionTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        init_auth_db(self.conn)
        self.owner = register_user(
            self.conn, "owner@example.com", "a-very-long-password-123", "Alpha"
        )
        self.workspace_id = self.owner["workspace_id"]
        self.other = register_user(
            self.conn, "other@example.com", "another-long-password-123", "Beta"
        )
        self.other_workspace = self.other["workspace_id"]
        init_connection_db(self.conn)
        self.key = Fernet.generate_key()

    def tearDown(self):
        self.conn.close()

    def test_smtp_secrets_are_encrypted_and_never_returned(self):
        created = create_connection(
            self.conn, self.workspace_id, self.owner["user_id"], "smtp", "Primary mail",
            {"host": "smtp.example.com", "port": 587,
             "sender_email": "robot@example.com", "use_tls": True},
            {"username": "robot", "password": "top-secret-password"},
            encryption_key=self.key,
        )
        self.assertNotIn("secrets", created)
        self.assertNotIn("password", json.dumps(created))
        stored = self.conn.execute(
            "SELECT secret_ciphertext FROM workspace_integrations WHERE id=?",
            (created["id"],),
        ).fetchone()["secret_ciphertext"]
        self.assertNotIn(b"top-secret-password", stored)
        self.assertEqual(
            decrypt_connection_secrets(
                self.conn, self.workspace_id, created["id"], encryption_key=self.key
            )["password"],
            "top-secret-password",
        )

    def test_workspace_scope_hides_other_tenant_connection(self):
        created = create_connection(
            self.conn, self.workspace_id, self.owner["user_id"], "http_bearer", "CRM",
            {"base_url": "https://api.example.com"},
            {"token": "private-token"}, encryption_key=self.key,
        )
        self.assertEqual(list_connections(self.conn, self.other_workspace), [])
        self.assertIsNone(decrypt_connection_secrets(
            self.conn, self.other_workspace, created["id"], encryption_key=self.key
        ))
        self.assertFalse(delete_connection(self.conn, self.other_workspace, created["id"]))
        self.assertEqual(len(list_connections(self.conn, self.workspace_id)), 1)

    def test_secret_rotation_reencrypts_and_replaces_credentials(self):
        created = create_connection(
            self.conn, self.workspace_id, self.owner["user_id"], "http_bearer", "CRM",
            {"base_url": "https://api.example.com"},
            {"token": "old-token"}, encryption_key=self.key,
        )
        updated = update_connection(
            self.conn, self.workspace_id, created["id"], {},
            {"token": "new-token"}, encryption_key=self.key,
        )
        self.assertEqual(updated["status"], "configured")
        self.assertEqual(
            decrypt_connection_secrets(
                self.conn, self.workspace_id, created["id"], encryption_key=self.key
            )["token"],
            "new-token",
        )

    def test_config_update_preserves_encrypted_secret(self):
        created = create_connection(
            self.conn, self.workspace_id, self.owner["user_id"], "http_bearer", "CRM",
            {"base_url": "https://api.example.com"},
            {"token": "stable-token"}, encryption_key=self.key,
        )
        update_connection(
            self.conn, self.workspace_id, created["id"],
            {"base_url": "https://v2.example.com"}, encryption_key=self.key,
        )
        self.assertEqual(
            decrypt_connection_secrets(
                self.conn, self.workspace_id, created["id"], encryption_key=self.key
            )["token"],
            "stable-token",
        )

    def test_http_connection_rejects_non_https_and_private_ip(self):
        for url in ("http://api.example.com", "https://127.0.0.1", "https://localhost"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                create_connection(
                    self.conn, self.workspace_id, self.owner["user_id"], "http_bearer", "Bad",
                    {"base_url": url}, {"token": "secret"}, encryption_key=self.key,
                )

    def test_unknown_fields_and_bad_smtp_port_are_rejected(self):
        with self.assertRaises(ValueError):
            create_connection(
                self.conn, self.workspace_id, self.owner["user_id"], "smtp", "Mail",
                {"host": "smtp.example.com", "port": 70000,
                 "sender_email": "bot@example.com"},
                {"username": "bot", "password": "secret"}, encryption_key=self.key,
            )
        with self.assertRaises(ValueError):
            create_connection(
                self.conn, self.workspace_id, self.owner["user_id"], "smtp", "Mail",
                {"host": "smtp.example.com", "sender_email": "bot@example.com",
                 "unknown": "no"},
                {"username": "bot", "password": "secret"}, encryption_key=self.key,
            )

    def test_missing_or_wrong_encryption_key_fails_closed(self):
        with self.assertRaises(RuntimeError):
            create_connection(
                self.conn, self.workspace_id, self.owner["user_id"], "http_bearer", "CRM",
                {"base_url": "https://api.example.com"}, {"token": "secret"},
                encryption_key="",
            )
        created = create_connection(
            self.conn, self.workspace_id, self.owner["user_id"], "http_bearer", "CRM",
            {"base_url": "https://api.example.com"}, {"token": "secret"},
            encryption_key=self.key,
        )
        with self.assertRaises(RuntimeError):
            decrypt_connection_secrets(
                self.conn, self.workspace_id, created["id"],
                encryption_key=Fernet.generate_key(),
            )

    def test_delete_removes_connection(self):
        created = create_connection(
            self.conn, self.workspace_id, self.owner["user_id"], "http_bearer", "CRM",
            {"base_url": "https://api.example.com"}, {"token": "secret"},
            encryption_key=self.key,
        )
        self.assertTrue(delete_connection(self.conn, self.workspace_id, created["id"]))
        self.assertEqual(list_connections(self.conn, self.workspace_id), [])


if __name__ == "__main__":
    unittest.main()
