import sqlite3
import unittest

from tenant_auth import (
    init_auth_db,
    register_user,
    login_user,
    get_session_user,
    revoke_session,
    list_user_workspaces,
    create_workspace,
)


class TenantAuthTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        init_auth_db(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_registration_creates_owner_workspace_and_session(self):
        result = register_user(
            self.conn, "Owner@example.com", "a-very-long-password-123", "My Company"
        )
        self.assertEqual(result["email"], "owner@example.com")
        self.assertEqual(result["role"], "owner")
        user = get_session_user(self.conn, result["access_token"])
        self.assertEqual(user["id"], result["user_id"])
        workspaces = list_user_workspaces(self.conn, result["user_id"])
        self.assertEqual(len(workspaces), 1)
        self.assertEqual(workspaces[0]["name"], "My Company")
        self.assertEqual(workspaces[0]["role"], "owner")

    def test_login_issues_a_separate_session(self):
        register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        result = login_user(self.conn, "A@example.com", "correct-horse-battery-1")
        self.assertEqual(get_session_user(self.conn, result["access_token"])["email"], "a@example.com")

    def test_invalid_password_is_rejected(self):
        register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        with self.assertRaises(ValueError):
            login_user(self.conn, "a@example.com", "incorrect-password")

    def test_duplicate_email_is_rejected_case_insensitively(self):
        register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        with self.assertRaises(ValueError):
            register_user(self.conn, "A@example.com", "another-long-password-123", "Beta")

    def test_session_can_be_revoked(self):
        result = register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        self.assertIsNotNone(get_session_user(self.conn, result["access_token"]))
        revoke_session(self.conn, result["access_token"])
        self.assertIsNone(get_session_user(self.conn, result["access_token"]))

    def test_workspace_membership_is_scoped_to_its_owner(self):
        first = register_user(self.conn, "a@example.com", "correct-horse-battery-1", "Alpha")
        second = register_user(self.conn, "b@example.com", "correct-horse-battery-2", "Beta")
        create_workspace(self.conn, first["user_id"], "Alpha Branch")
        first_ids = {item["id"] for item in list_user_workspaces(self.conn, first["user_id"])}
        second_ids = {item["id"] for item in list_user_workspaces(self.conn, second["user_id"])}
        self.assertEqual(len(first_ids), 2)
        self.assertEqual(len(second_ids), 1)
        self.assertTrue(first_ids.isdisjoint(second_ids))


if __name__ == "__main__":
    unittest.main()
